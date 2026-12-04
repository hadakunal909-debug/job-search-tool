"""authflow.py -- the parts of open sign-up that are not Flask routes.

Google sign-in (OpenID Connect, authorization-code flow with PKCE), the six-digit codes that
prove an email address, the email that carries them, and the username a new account is given.
The routes live in web.py with the rest of auth; everything here is a pure function or a thin
wrapper over one network call, so scripts/test_auth.py can drive all of it without a browser.

NO NEW DEPENDENCY. Google's endpoints are plain HTTPS and `requests` is already on the box;
smtplib is the standard library. The cPanel venv is Python 3.9 and every extra wheel is a thing
that can fail to install there -- the same reason auth.py hashes passwords with hashlib.

WHY THE ID TOKEN'S SIGNATURE IS NOT CHECKED. The token arrives in the body of OUR OWN POST to
Google's token endpoint, over TLS, in exchange for a one-time code plus our client secret plus
the PKCE verifier. OpenID Connect Core 3.1.3.7 allows TLS server validation in place of the
signature check in exactly that case: nobody but Google could have answered that request. What
IS checked -- issuer, audience, expiry, nonce, email_verified -- is checked because those are
the claims that say this token was minted for this app, for this sign-in, for an address Google
has actually proved. Fetching and caching Google's JWKS would add a key-rotation failure mode
and buy nothing here. If a token ever arrives by any other path (a front-channel redirect, the
browser extension) this reasoning stops holding and the signature must be verified.
"""
import base64
import datetime
import hashlib
import hmac
import json
import os
import re
import secrets
import smtplib
import ssl
import time
from email.message import EmailMessage
from urllib.parse import urlencode

# ----------------------------- Google -----------------------------
GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_ISSUERS = ("https://accounts.google.com", "accounts.google.com")
# The whole request: who you are and your email. Nothing that reads mail, Drive or contacts --
# these three are Google's "non-sensitive" scopes, which is what lets the consent screen go to
# production without Google's app-verification review.
GOOGLE_SCOPES = "openid email profile"
# How long a sign-in may sit on Google's consent screen before the state we parked in the
# session is considered stale. Generous: account choosers and 2-step prompts take a while.
OAUTH_STATE_TTL = 15 * 60
_CLOCK_SKEW = 120


class GoogleError(Exception):
    """A sign-in that must be refused. The message is safe to show the user."""


def google_config():
    """(client_id, client_secret), or None when Google sign-in is not configured.

    Both halves or neither: a client id without its secret would send people to Google and
    then fail at the token exchange, which is a worse experience than no button at all."""
    cid = (os.environ.get("GOOGLE_CLIENT_ID") or "").strip()
    sec = (os.environ.get("GOOGLE_CLIENT_SECRET") or "").strip()
    # A client id Google issued always ends in .apps.googleusercontent.com, and a secret is one
    # token. Anything else is a paste mistake -- a template placeholder left in .env, which is
    # exactly what the box held on 2026-12-04 -- and would put a button on the login page that
    # dead-ends at Google's "invalid_client" page. Treat it as not configured.
    if not cid.endswith(".apps.googleusercontent.com") or not sec or any(c in sec for c in " <>"):
        return None
    return (cid, sec)


def _b64url(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def pkce_pair():
    """(verifier, S256 challenge). PKCE on top of the client secret: it binds the returned code
    to the browser session that started the sign-in, so a code lifted from a redirect URL
    (browser history, a proxy log) is useless on its own."""
    verifier = secrets.token_urlsafe(48)
    return verifier, _b64url(hashlib.sha256(verifier.encode("ascii")).digest())


def google_auth_url(client_id, redirect_uri, state, nonce, challenge, login_hint=""):
    params = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": GOOGLE_SCOPES,
        "state": state,
        "nonce": nonce,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        # Always show the account chooser. Without it a browser signed in to one Google account
        # is silently signed in as that one, which is the wrong account surprisingly often on a
        # shared or work machine -- and there is no way back except signing out of Google.
        "prompt": "select_account",
    }
    if login_hint:
        params["login_hint"] = login_hint
    return GOOGLE_AUTH_URL + "?" + urlencode(params)


def decode_jwt_payload(token):
    """The claims of a JWT, WITHOUT verifying its signature -- see the module docstring for the
    one circumstance in which that is sound. Raises GoogleError on anything malformed."""
    try:
        part = (token or "").split(".")[1]
        part += "=" * (-len(part) % 4)
        claims = json.loads(base64.urlsafe_b64decode(part.encode("ascii")))
    except Exception:
        raise GoogleError("Google sent back a sign-in we couldn't read.")
    if not isinstance(claims, dict):
        raise GoogleError("Google sent back a sign-in we couldn't read.")
    return claims


def validate_claims(claims, client_id, nonce, now=None):
    """"" when this ID token is good for this sign-in, else the reason it is not."""
    now = time.time() if now is None else now
    if claims.get("iss") not in GOOGLE_ISSUERS:
        return "issuer"
    aud = claims.get("aud")
    if not (aud == client_id or (isinstance(aud, list) and client_id in aud)):
        return "audience"
    try:
        if float(claims.get("exp") or 0) < now - _CLOCK_SKEW:
            return "expired"
        if float(claims.get("iat") or 0) > now + _CLOCK_SKEW:
            return "issued in the future"
    except (TypeError, ValueError):
        return "timestamps"
    # The nonce is what ties this token to the session that started the sign-in. Compared in
    # constant time because it is, functionally, a secret.
    if not nonce or not hmac.compare_digest(str(claims.get("nonce") or ""), str(nonce)):
        return "nonce"
    if not claims.get("sub"):
        return "subject"
    # A Google account CAN carry an address Google has not verified (an account made with a
    # third-party email, never confirmed). Linking on such an address would let anyone claim
    # anyone's JobMatch account by typing their email into a Google sign-up form.
    if str(claims.get("email_verified")).lower() != "true":
        return "email not verified"
    if not norm_email(claims.get("email") or ""):
        return "email"
    return ""


def google_exchange(code, client_id, client_secret, redirect_uri, verifier, post=None):
    """Trade the authorization code for an ID token; returns its claims (unvalidated -- call
    validate_claims). `post` is injectable so the tests never touch the network."""
    if post is None:
        import requests
        post = requests.post
    try:
        resp = post(GOOGLE_TOKEN_URL, data={
            "code": code, "client_id": client_id, "client_secret": client_secret,
            "redirect_uri": redirect_uri, "grant_type": "authorization_code",
            "code_verifier": verifier}, timeout=15)
    except Exception:
        raise GoogleError("Couldn't reach Google. Try again.")
    try:
        body = resp.json()
    except Exception:
        body = {}
    if resp.status_code != 200 or not body.get("id_token"):
        # invalid_grant is the common one: the code was already used (a double-clicked
        # redirect) or sat too long. Asking again is always the fix.
        raise GoogleError("Google didn't accept that sign-in. Try again.")
    return decode_jwt_payload(body["id_token"])


# ----------------------------- emails and codes -----------------------------
# Deliberately loose. The only real test of an address is a code arriving at it; this exists to
# refuse obvious typos ("name@gmail", "name gmail.com") before spending a send on them.
_EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
                       r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+$")


def norm_email(raw):
    """The canonical form we store and compare, or "" if this cannot be an address.

    Lowercased whole. The local part is technically case-sensitive, but no mainstream provider
    treats it that way, and storing "Kunal@" and "kunal@" as two accounts is a support problem
    every real site has decided against. Dots and +tags are NOT folded: that is Gmail-specific,
    and folding them for everyone would merge distinct addresses at other providers."""
    e = (raw or "").strip().lower()
    if len(e) > 254 or not _EMAIL_RE.match(e):
        return ""
    return e


CODE_DIGITS = 6
CODE_TTL = 15 * 60                # a code is good for 15 minutes
CODE_MAX_ATTEMPTS = 5             # wrong guesses per code; then a new one must be sent
RESEND_GAP = 60                   # seconds between sends to one address
SENDS_PER_WINDOW = 5              # codes per address per window...
SEND_WINDOW = 60 * 60             # ...of an hour
PURPOSES = ("signup", "reset", "link")


def new_code():
    return "%0*d" % (CODE_DIGITS, secrets.randbelow(10 ** CODE_DIGITS))


def clean_code(raw):
    """What the user typed, reduced to its digits -- people paste "123 456" and "123-456"."""
    return re.sub(r"\D", "", raw or "")[:CODE_DIGITS]


def code_mac(secret, purpose, email, code):
    """What is stored instead of the code. Keyed on the app secret, so a copy of the auth_codes
    table cannot be brute-forced offline: a six-digit space is a million guesses, which is
    nothing for an unkeyed hash and impossible without the key."""
    msg = "%s|%s|%s" % (purpose, email, code)
    return hmac.new(str(secret).encode(), msg.encode(), hashlib.sha256).hexdigest()


def _ts(v):
    """An ISO timestamp (or a datetime) as epoch seconds; 0 when unreadable."""
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, datetime.datetime):
        dt = v
    else:
        try:
            dt = datetime.datetime.fromisoformat(str(v or "").replace("Z", "+00:00"))
        except ValueError:
            return 0.0
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=datetime.timezone.utc)
    return dt.timestamp()


def _iso(epoch):
    return datetime.datetime.fromtimestamp(epoch, datetime.timezone.utc).isoformat()


def send_allowed(prev, now=None):
    """(why_not, wait_seconds, sends_so_far) for sending another code to an address whose
    current row is `prev` (None when there is none). why_not is "" when a send is allowed,
    "gap" inside the resend gap (the last code went out moments ago), "cap" past the hourly
    limit. Callers treat those two very differently: "gap" means a good code is probably
    already in the inbox, "cap" means stop."""
    now = time.time() if now is None else now
    if not prev:
        return "", 0, 0
    sent_at, created = _ts(prev.get("sent_at")), _ts(prev.get("created_at"))
    if now - sent_at < RESEND_GAP:
        return "gap", max(int(RESEND_GAP - (now - sent_at)) + 1, 1), int(prev.get("sends") or 0)
    sends = int(prev.get("sends") or 0) if now - created < SEND_WINDOW else 0
    if sends >= SENDS_PER_WINDOW:
        return "cap", int(SEND_WINDOW - (now - created)) + 1, sends
    return "", 0, sends


def code_row(secret, email, purpose, code, payload="", prev=None, now=None):
    """The auth_codes row for a fresh code. Carries the send count forward inside the window, and
    resets `attempts` to 0 -- a new code is a new set of guesses."""
    now = time.time() if now is None else now
    _why, _wait, sends = send_allowed(prev, now)
    in_window = prev and now - _ts(prev.get("created_at")) < SEND_WINDOW
    return {"email": email, "purpose": purpose,
            "code_hash": code_mac(secret, purpose, email, code),
            "payload": payload or "",
            "expires_at": _iso(now + CODE_TTL),
            "attempts": 0,
            "sends": sends + 1,
            "sent_at": _iso(now),
            "created_at": prev.get("created_at") if in_window else _iso(now)}


def check_code(secret, row, email, purpose, code, now=None):
    """"ok", or why not: "missing", "expired", "locked", "wrong". Never says which digit."""
    now = time.time() if now is None else now
    if not row:
        return "missing"
    if _ts(row.get("expires_at")) < now:
        return "expired"
    if int(row.get("attempts") or 0) >= CODE_MAX_ATTEMPTS:
        return "locked"
    want = row.get("code_hash") or ""
    got = code_mac(secret, purpose, email, clean_code(code))
    return "ok" if (want and hmac.compare_digest(want, got)) else "wrong"


# ----------------------------- sending email -----------------------------
def smtp_config():
    """The same SMTP_* variables scraper/notify.py and the failure alerts read, so one mailbox
    serves all three. MAIL_FROM overrides the sender (e.g. "JobMatch <noreply@example.com>");
    without it, mail comes from SMTP_USER."""
    host = os.environ.get("SMTP_HOST")
    user = os.environ.get("SMTP_USER")
    pw = os.environ.get("SMTP_PASS")
    if not (host and user and pw):
        return None
    return {"host": host, "user": user, "pw": pw,
            "port": int(os.environ.get("SMTP_PORT", "587") or 587),
            "from": os.environ.get("MAIL_FROM") or user}


_SUBJECTS = {
    "signup": "%s is your JobMatch code",
    "reset": "%s is your JobMatch password reset code",
    "link": "%s is your JobMatch email code",
}
_LEADS = {
    "signup": "Use this code to finish creating your JobMatch account:",
    "reset": "Use this code to reset your JobMatch password:",
    "link": "Use this code to add this email to your JobMatch account:",
}


_HEADINGS = {
    "signup": "Confirm your email",
    "reset": "Reset your password",
    "link": "Add this email to your account",
}

# --- the branded template -------------------------------------------------------------------
# Every message is multipart/alternative: the plain text is still complete on its own (a code
# must survive a client that shows no HTML), and the HTML is the same words, branded. The logo
# travels INSIDE the message as a cid: attachment rather than as a URL, for three reasons: it
# shows without the "display images?" prompt most clients put in front of remote images, it
# cannot be used to tell us who opened what, and it does not depend on the site being up.
# Inline styles and tables only -- that is what survives Gmail and Outlook. No web fonts.
TAGLINE = "By a student, for students."
LOGO_CID = "jobmatch-logo@astrochakra.co"
LOGO_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                         "static", "brand", "email-logo.png")
_BLUE, _BLUE_INK, _BLUE_BG = "#1d4ed8", "#1a44bd", "#eaf1fe"
_INK, _MUTED, _LINE, _CANVAS = "#101319", "#5b6170", "#e3e5ea", "#f4f5f7"
_SANS = "-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif"
_MONO = "'IBM Plex Mono',ui-monospace,Consolas,'Courier New',monospace"


def _logo_png():
    try:
        with open(LOGO_PATH, "rb") as f:
            return f.read()
    except OSError:
        return None


def _html_page(heading, intro, code="", button=None, outro="", site_url=""):
    """One email, as HTML. `button` is (label, url). Everything passed in is escaped here."""
    from html import escape as e
    from urllib.parse import urlsplit
    logo = ('<img src="cid:%s" width="180" height="40" alt="JobMatch" '
            'style="display:block;border:0;outline:none;width:180px;height:40px">' % LOGO_CID
            if _logo_png() else
            '<span style="font:700 22px/1 %s;color:%s;letter-spacing:-0.4px">Job'
            '<span style="color:%s">Match</span></span>' % (_SANS, _INK, _BLUE))
    parts = ['<p style="margin:0 0 20px;font:16px/1.5 %s;color:%s">%s</p>' % (_SANS, _INK, e(intro))]
    if code:
        # letter-spacing also pads after the last digit; the matching left padding re-centres it.
        parts.append('<div style="margin:0 0 20px;padding:18px 0 18px 10px;background:%s;'
                     'border-radius:10px;text-align:center;font:600 32px/1 %s;letter-spacing:10px;'
                     'color:%s">%s</div>' % (_BLUE_BG, _MONO, _BLUE_INK, e(code)))
    if button:
        parts.append('<table role="presentation" cellpadding="0" cellspacing="0" border="0" '
                     'style="margin:0 0 20px"><tr><td style="background:%s;border-radius:8px">'
                     '<a href="%s" style="display:inline-block;padding:12px 22px;font:600 15px/1 %s;'
                     'color:#ffffff;text-decoration:none">%s</a></td></tr></table>'
                     % (_BLUE, e(button[1]), _SANS, e(button[0])))
    if outro:
        parts.append('<p style="margin:0;font:14px/1.5 %s;color:%s">%s</p>' % (_SANS, _MUTED, e(outro)))
    host = urlsplit(site_url).netloc if site_url else ""
    site = ('<br><a href="%s" style="color:%s;text-decoration:none">%s</a>'
            % (e(site_url), _MUTED, e(host)) if host else "")
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        '<meta name="color-scheme" content="light only"><title>%(title)s</title></head>'
        '<body style="margin:0;padding:0;background:%(canvas)s">'
        '<table role="presentation" width="100%%" cellpadding="0" cellspacing="0" border="0" '
        'style="background:%(canvas)s"><tr><td align="center" style="padding:32px 16px">'
        '<table role="presentation" width="100%%" cellpadding="0" cellspacing="0" border="0" '
        'style="max-width:480px;background:#ffffff;border:1px solid %(line)s;border-radius:12px">'
        '<tr><td style="padding:28px 32px 4px">%(logo)s</td></tr>'
        '<tr><td style="padding:20px 32px 4px">'
        '<h1 style="margin:0 0 12px;font:700 21px/1.3 %(sans)s;color:%(ink)s">%(title)s</h1>'
        '%(body)s</td></tr>'
        '<tr><td style="padding:24px 32px 28px"><div style="border-top:1px solid %(line)s;'
        'padding-top:16px;font:13px/1.6 %(sans)s;color:%(muted)s">'
        '<b style="color:%(ink)s">JobMatch</b> &middot; %(tag)s%(site)s</div></td></tr>'
        '</table></td></tr></table></body></html>'
        % {"title": e(heading), "canvas": _CANVAS, "line": _LINE, "logo": logo, "sans": _SANS,
           "ink": _INK, "muted": _MUTED, "body": "".join(parts), "tag": e(TAGLINE), "site": site})


def _message(to, sender, subject, text, html_page):
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = sender
    msg["To"] = to
    msg.set_content(text)
    msg.add_alternative(html_page, subtype="html")
    png = _logo_png()
    if png:
        msg.get_payload()[1].add_related(png, "image", "png", cid="<%s>" % LOGO_CID,
                                         filename="jobmatch.png")
    return msg


def code_email(to, code, purpose, sender, site_url=""):
    """A one-time code. The code also leads the SUBJECT, so it can be read off the phone's
    notification without opening the message at all."""
    purpose = purpose if purpose in _LEADS else "signup"
    lead = _LEADS[purpose]
    expires = "It expires in %d minutes." % (CODE_TTL // 60)
    ignore = ("If you didn't ask for this, ignore this email. Nobody can use the code without "
              "access to your inbox.")
    text = ("%s\n\n    %s\n\n%s\n\n%s\n\n-- JobMatch. %s\n%s"
            % (lead, code, expires, ignore, TAGLINE, site_url)).rstrip() + "\n"
    return _message(to, sender, _SUBJECTS[purpose] % code, text,
                    _html_page(_HEADINGS[purpose], lead, code=code,
                               outro=expires + " " + ignore, site_url=site_url))


def notice_email(to, sender, sign_in_url):
    """Sent INSTEAD of a sign-up code when the address already has an account. The sign-up page
    shows the same "check your email" step either way, so it cannot be used to learn which
    addresses are registered -- the answer only ever reaches the inbox's owner."""
    intro = ("Someone (probably you) tried to sign up for JobMatch with this email, but it "
             "already has an account.")
    outro = ('Forgot your password? Use "Forgot password" on the sign-in page. If this wasn\'t '
             "you, you can ignore this email.")
    text = ("%s\n\nSign in here: %s\n\n%s\n\n-- JobMatch. %s\n"
            % (intro, sign_in_url, outro, TAGLINE))
    return _message(to, sender, "You already have a JobMatch account", text,
                    _html_page("You already have an account", intro,
                               button=("Sign in to JobMatch", sign_in_url), outro=outro,
                               site_url=sign_in_url))


def send(msg, cfg=None):
    """Deliver one message. Returns "" on success, else a short reason for the server log.
    Never raises: a failed send is reported to the user as "couldn't send", not as a 500."""
    cfg = cfg or smtp_config()
    if not cfg:
        return "email is not configured"
    ctx = ssl.create_default_context()
    try:
        if cfg["port"] == 465:
            with smtplib.SMTP_SSL(cfg["host"], cfg["port"], context=ctx, timeout=20) as s:
                s.login(cfg["user"], cfg["pw"])
                s.send_message(msg)
        else:
            with smtplib.SMTP(cfg["host"], cfg["port"], timeout=20) as s:
                s.starttls(context=ctx)
                s.login(cfg["user"], cfg["pw"])
                s.send_message(msg)
    except Exception as e:
        return "%s: %s" % (type(e).__name__, str(e)[:160])
    return ""


# ----------------------------- usernames for new accounts -----------------------------
# Names a self-service account may never be given. Anything an admin allowlist could plausibly
# name, plus the harness account the analytics already exclude (`parity`).
RESERVED_USERNAMES = frozenset((
    "admin", "administrator", "root", "system", "support", "help", "api", "jobmatch",
    "parity", "null", "none", "undefined", "anonymous", "test", "staff", "owner",
))
_USERNAME_OK = re.compile(r"^[A-Za-z0-9._-]{2,40}$")     # web._USERNAME_RE, kept in step


def derive_username(email, is_taken, reserved=()):
    """A username for a new account, from the local part of its email.

    CASE-INSENSITIVELY unique, and that is a security property rather than tidiness: is_admin()
    compares lowercased names against ADMIN_USERS, while the users primary key is
    case-SENSITIVE. A self-service account named "kunal08singh" beside an admin named
    "Kunal08singh" would be a different row and the same admin. `is_taken` must therefore
    answer case-insensitively, and every reserved name is compared lowercased.
    """
    local = (email or "").split("@", 1)[0].split("+", 1)[0].lower()
    base = re.sub(r"[^a-z0-9._-]", "", local).strip("._-")[:30]
    if len(base) < 2:
        base = "user"
    reserved = {r.lower() for r in reserved} | RESERVED_USERNAMES
    for i in range(1, 60):
        cand = base if i == 1 else "%s%d" % (base, i)
        if cand.lower() not in reserved and _USERNAME_OK.match(cand) and not is_taken(cand):
            return cand
    while True:              # 59 people share a prefix: stop counting and go random
        cand = "%s-%s" % (base[:24], secrets.token_hex(3))
        if cand.lower() not in reserved and not is_taken(cand):
            return cand
