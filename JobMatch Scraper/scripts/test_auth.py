#!/usr/bin/env python3
"""Open sign-up, end to end: email + code, Google, forgot-password, add-email, delete-account.

Every flow is driven through the real routes with Flask's test client, against the LOCAL-FILE
backend redirected into a temp directory -- no database, no network, no real inbox. Outgoing
mail is captured by replacing web._send_mail, and Google's token endpoint by replacing
authflow.google_exchange (the parsing half of which is tested on its own, with a fake POST).

What this suite exists to hold, each one a way an auth flow is usually broken:

  * a code is single-use, expires, and dies after CODE_MAX_ATTEMPTS wrong guesses
  * signing up with a registered address creates nothing and says nothing different
  * forgot-password says nothing about whether the address exists
  * a Google token is refused unless issuer, audience, nonce and email_verified all hold
  * Google reaches an EXISTING account by its proved email instead of making a second one
  * a new account can never be given an admin's username, in any letter case
  * deleting your account removes it, and refuses without the password / for an admin
  * the links we email are never built from the request's Host header

    python scripts/test_auth.py
"""
import os
import re
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
os.environ.setdefault("EV_OFF", "1")           # analytics.py reads it once, at import
for _k in ("PG_DSN", "DB_PROXY_URL", "DB_PROXY_SECRET", "SMTP_HOST", "SMTP_USER", "SMTP_PASS",
           "PUBLIC_URL", "SIGNUPS_OPEN", "SIGNUP_MAX_ACCOUNTS"):
    os.environ.pop(_k, None)
os.environ["GOOGLE_CLIENT_ID"] = "cid-123.apps.googleusercontent.com"
os.environ["GOOGLE_CLIENT_SECRET"] = "shh"

import auth                                    # noqa: E402
import authflow                                # noqa: E402
import db                                      # noqa: E402
import web                                     # noqa: E402

assert not db.has_remote_db(), "this suite must never run against a real database"

fails = []


def check(label, ok, extra=""):
    print("  %s  %s%s" % ("ok " if ok else "FAIL", label, ("  " + str(extra)) if extra else ""))
    if not ok:
        fails.append(label)


# ---- isolation ------------------------------------------------------------------------------
TMP = tempfile.mkdtemp(prefix="jm_auth_")
for _name in dir(db):
    if _name.endswith("_FILE") and isinstance(getattr(db, _name), str):
        setattr(db, _name, os.path.join(TMP, os.path.basename(getattr(db, _name))))

web.app.config["TESTING"] = True
web._ADMIN_USERS = {"boss"}                     # explicit allowlist: no "sole account" admin
MAIL = []
_REAL_SEND_MAIL = web._send_mail                # kept: its dev-mail branch is tested at the end
web._send_mail = lambda msg: (MAIL.append(msg), "")[1]


def plain(m):
    """The text/plain body -- every message must be complete without its HTML."""
    return m.get_body(preferencelist=("plain",)).get_content()


def html_of(m):
    part = m.get_body(preferencelist=("html",))
    return part.get_content() if part is not None else ""


def last_code():
    """The six digits in the most recent captured email, or ""."""
    if not MAIL:
        return ""
    m = re.search(r"\b(\d{6})\b", plain(MAIL[-1]))
    return m.group(1) if m else ""


def client():
    return web.app.test_client()


def sess(c):
    with c.session_transaction() as s:
        return dict(s)


def csrf(c):
    with c.session_transaction() as s:
        s.setdefault("_csrf", "tok-test")
        return s["_csrf"]


def reset_store():
    for f in os.listdir(TMP):
        os.remove(os.path.join(TMP, f))
    MAIL.clear()
    web._account_cache.clear()
    web._accounts_cache.update(map=None, at=0.0)
    web._ext_hits.clear()


# =============================================================================================
print("\nauthflow, the pure parts")
check("email is lowercased", authflow.norm_email("  Kunal@Gmail.COM ") == "kunal@gmail.com")
for bad in ("", "kunal", "kunal@", "@gmail.com", "kunal@gmail", "a b@c.com", "x@-bad-.com"):
    check("rejects %r" % bad, authflow.norm_email(bad) == "")
check("plus-tags are kept (not Gmail-folded)",
      authflow.norm_email("a.b+jobs@x.org") == "a.b+jobs@x.org")

taken = {"alex", "kunal08singh"}
is_taken = lambda c: c.lower() in taken
check("username from the local part", authflow.derive_username("Sam.Lee@x.com", is_taken) == "sam.lee")
check("+tag dropped from the username", authflow.derive_username("sam+jobs@x.com", is_taken) == "sam")
check("taken name gets a number", authflow.derive_username("alex@x.com", is_taken) == "alex2")
check("case-insensitive collision with an existing name",
      authflow.derive_username("Kunal08Singh@x.com", is_taken) == "kunal08singh2")
check("never an admin's name, in any case",
      authflow.derive_username("BOSS@x.com", is_taken, {"Boss"}).lower() != "boss")
check("never a reserved name", authflow.derive_username("admin@x.com", is_taken) == "admin2")
check("a one-letter local part is padded", authflow.derive_username("q@x.com", is_taken) == "user")
check("junk characters stripped", authflow.derive_username("ü!x@y.com", is_taken) == "user")

SECRET = "s3cret"
now = time.time()
row = authflow.code_row(SECRET, "a@b.co", "signup", "123456", "hash", None, now)
check("stored row holds no plain code", "123456" not in repr(row))
check("right code is ok", authflow.check_code(SECRET, row, "a@b.co", "signup", "123 456", now) == "ok")
check("wrong code is wrong", authflow.check_code(SECRET, row, "a@b.co", "signup", "123457", now) == "wrong")
check("code is bound to its purpose",
      authflow.check_code(SECRET, row, "a@b.co", "reset", "123456", now) == "wrong")
check("code is bound to its address",
      authflow.check_code(SECRET, row, "c@b.co", "signup", "123456", now) == "wrong")
check("expired after the TTL",
      authflow.check_code(SECRET, row, "a@b.co", "signup", "123456", now + authflow.CODE_TTL + 1)
      == "expired")
locked = dict(row, attempts=authflow.CODE_MAX_ATTEMPTS)
check("locked after max attempts, even with the right code",
      authflow.check_code(SECRET, locked, "a@b.co", "signup", "123456", now) == "locked")
check("missing row", authflow.check_code(SECRET, None, "a@b.co", "signup", "123456") == "missing")

why, wait, _ = authflow.send_allowed(row, now + 5)
check("resend inside the gap is refused as 'gap'", why == "gap" and 0 < wait <= 61, (why, wait))
why, _, _ = authflow.send_allowed(row, now + authflow.RESEND_GAP + 1)
check("resend after the gap is allowed", why == "")
capped = dict(row, sends=authflow.SENDS_PER_WINDOW)
why, _, _ = authflow.send_allowed(capped, now + authflow.RESEND_GAP + 1)
check("hourly cap refuses as 'cap'", why == "cap")
why, _, _ = authflow.send_allowed(capped, now + authflow.SEND_WINDOW + 1)
check("the cap resets after the window", why == "")
nxt = authflow.code_row(SECRET, "a@b.co", "signup", "654321", "", dict(row, attempts=3), now + 70)
check("a new code resets attempts and counts the send",
      nxt["attempts"] == 0 and nxt["sends"] == 2 and nxt["created_at"] == row["created_at"])

v, ch = authflow.pkce_pair()
import base64, hashlib                          # noqa: E401,E402
check("PKCE challenge is S256 of the verifier",
      ch == base64.urlsafe_b64encode(hashlib.sha256(v.encode()).digest()).rstrip(b"=").decode())
url = authflow.google_auth_url("cid", "https://h/cb", "st", "no", ch)
check("auth URL asks only for openid email profile",
      "scope=openid+email+profile" in url and "code_challenge_method=S256" in url
      and "prompt=select_account" in url)

CID = os.environ["GOOGLE_CLIENT_ID"]

# A placeholder left in .env must hide the button, not send people to Google's error page.
_real = (os.environ["GOOGLE_CLIENT_ID"], os.environ["GOOGLE_CLIENT_SECRET"])
check("google_config is on with a real-shaped client", authflow.google_config() == _real)
for _cid, _sec in (("<from step 2>", "<from step 2>"), (CID, "<from step 2>"),
                   ("123-abc", _real[1]), (CID, "")):
    os.environ["GOOGLE_CLIENT_ID"], os.environ["GOOGLE_CLIENT_SECRET"] = _cid, _sec
    check("google_config is OFF for id=%r secret=%r" % (_cid, _sec), authflow.google_config() is None)
os.environ["GOOGLE_CLIENT_ID"], os.environ["GOOGLE_CLIENT_SECRET"] = _real


def claims(**over):
    c = {"iss": "https://accounts.google.com", "aud": CID, "sub": "g-1001",
         "email": "Gina@Gmail.com", "email_verified": True, "nonce": "N",
         "exp": time.time() + 600, "iat": time.time()}
    c.update(over)
    return {k: v for k, v in c.items() if v is not None}


check("good claims pass", authflow.validate_claims(claims(), CID, "N") == "")
for label, over, nonce in (("wrong issuer", {"iss": "https://evil"}, "N"),
                           ("wrong audience", {"aud": "someone-else"}, "N"),
                           ("expired", {"exp": time.time() - 3600}, "N"),
                           ("nonce mismatch", {}, "M"),
                           ("unverified email", {"email_verified": False}, "N"),
                           ("unverified email (string)", {"email_verified": "false"}, "N"),
                           ("no subject", {"sub": None}, "N"),
                           ("no email", {"email": None}, "N")):
    check("refuses: " + label, authflow.validate_claims(claims(**over), CID, nonce) != "")


def _jwt(payload):
    enc = lambda d: base64.urlsafe_b64encode(__import__("json").dumps(d).encode()).rstrip(b"=").decode()
    return "%s.%s.sig" % (enc({"alg": "RS256"}), enc(payload))


class _Resp:
    def __init__(self, status, body):
        self.status_code, self._b = status, body

    def json(self):
        return self._b


sent = {}
got = authflow.google_exchange("CODE", "cid", "sec", "https://h/cb", "VER",
                               post=lambda u, data, timeout: (sent.update(data),
                                                              _Resp(200, {"id_token": _jwt({"sub": "x"})}))[1])
check("token exchange sends the code, secret and PKCE verifier",
      sent.get("code") == "CODE" and sent.get("client_secret") == "sec"
      and sent.get("code_verifier") == "VER" and sent.get("grant_type") == "authorization_code")
check("token exchange returns the id_token's claims", got == {"sub": "x"})
try:
    authflow.google_exchange("C", "c", "s", "r", "v",
                             post=lambda u, data, timeout: _Resp(400, {"error": "invalid_grant"}))
    check("a refused exchange raises GoogleError", False)
except authflow.GoogleError:
    check("a refused exchange raises GoogleError", True)


# =============================================================================================
print("\nsign up with email + code")
reset_store()
c = client()
r = c.post("/signup", data={"email": "New.Person@Example.com", "password": "hunter22"})
check("signup redirects to the code page", r.status_code == 302 and r.location.endswith("/verify"),
      r.location)
check("one email sent, carrying a code", len(MAIL) == 1 and bool(last_code()))
check("no account exists before the code is typed",
      db.get_user_by_email("new.person@example.com") is None)
code = last_code()
wrong = "000000" if code != "000000" else "111111"
r = c.post("/verify", data={"code": wrong})
check("a wrong code re-renders with tries left", r.status_code == 200 and b"tries left" in r.data)
check("the wrong guess is counted",
      db.get_auth_code("new.person@example.com", "signup")["attempts"] == 1)
r = c.post("/verify", data={"code": code})
check("right code signs you in and goes to the feed", r.status_code == 302 and r.location.endswith("/"),
      r.location)
u = db.get_user_by_email("new.person@example.com")
check("account created with the proved email", bool(u) and u.get("username") == "new.person", u)
check("session is that account", sess(c).get("user") == "new.person")
check("password was stored hashed and works",
      u and auth.verify_password("hunter22", u.get("password_hash", "")))
check("the code was spent", db.get_auth_code("new.person@example.com", "signup") is None)

c2 = client()
r = c2.post("/login", data={"username": "NEW.PERSON@example.com", "password": "hunter22"})
check("password login by EMAIL works, any case", r.status_code == 302 and sess(c2).get("user") == "new.person")
c3 = client()
r = c3.post("/login", data={"username": "new.person", "password": "hunter22"})
check("password login by USERNAME still works", sess(c3).get("user") == "new.person")
c4 = client()
r = c4.post("/login", data={"username": "new.person@example.com", "password": "nope-nope"})
check("wrong password is refused", "user" not in sess(c4) and r.status_code == 200)

print("\nsign up with an address that already has an account")
MAIL.clear()
c = client()
# A hostile Host header: the notice is the one email whose link we build, so this is where a
# Host-header "reset poisoning" would land if _public_url trusted the request.
r = c.post("/signup", data={"email": "new.person@example.com", "password": "another1"},
           base_url="http://evil.example")
check("same redirect as a fresh sign-up", r.status_code == 302 and r.location.endswith("/verify"))
check("a notice is sent instead of a code",
      len(MAIL) == 1 and "already" in MAIL[-1]["Subject"] and not last_code())
check("the notice links the LIVE site, not the request's Host",
      "https://owlhire.org/login" in plain(MAIL[-1])
      and "https://owlhire.org/login" in html_of(MAIL[-1])
      and "evil.example" not in plain(MAIL[-1]) + html_of(MAIL[-1]))
c = client()                    # the evil-host cookie is not sent to localhost; start clean
c.post("/signup", data={"email": "new.person@example.com", "password": "another1"})
r = c.post("/verify", data={"code": "123456"})
check("no code works for it", b"expired" in r.data and "user" not in sess(c))
check("still exactly one account for that email",
      sum(1 for x in db.list_users() if x.get("email") == "new.person@example.com") == 1)

print("\nwrong-guess cap")
reset_store()
c = client()
c.post("/signup", data={"email": "cap@example.com", "password": "secret12"})
code = last_code()
wrong = "000000" if code != "000000" else "111111"
for _ in range(authflow.CODE_MAX_ATTEMPTS):
    c.post("/verify", data={"code": wrong})
r = c.post("/verify", data={"code": code})
check("the right code is refused after %d wrong ones" % authflow.CODE_MAX_ATTEMPTS,
      "user" not in sess(c) and b"Too many wrong tries" in r.data)
check("and no account was made", db.get_user_by_email("cap@example.com") is None)

print("\nresend")
reset_store()
c = client()
c.post("/signup", data={"email": "re@example.com", "password": "secret12"})
first = last_code()
r = c.post("/verify/resend")
check("an immediate resend does not send again", len(MAIL) == 1)
row = db.get_auth_code("re@example.com", "signup")
db.put_auth_code(dict(row, sent_at=authflow._iso(time.time() - 120)))   # pretend 2 min passed
c.post("/verify/resend")
check("after the gap a new code is sent", len(MAIL) == 2)
second = last_code()
if first != second:
    r = c.post("/verify", data={"code": first})
    check("the OLD code no longer works", "user" not in sess(c))
r = c.post("/verify", data={"code": second})
check("the new code works", sess(c).get("user") == "re")

print("\nforgot password")
reset_store()
db.create_user("legacy", auth.hash_password("oldpass1"), email="legacy@example.com")
c = client()
r = c.post("/forgot", data={"email": "nobody@example.com"})
check("unknown address: same redirect, no email",
      r.location.endswith("/verify") and len(MAIL) == 0)
r = c.get("/verify")
check("the page says 'if an account uses'", b"If an account uses" in r.data)
c = client()
c.post("/forgot", data={"email": "Legacy@Example.com"})
check("known address gets a reset code", len(MAIL) == 1 and "reset" in MAIL[-1]["Subject"])
r = c.post("/verify", data={"code": last_code(), "password": "abc"})
check("a too-short new password is refused BEFORE the code is spent",
      b"at least" in r.data and db.get_auth_code("legacy@example.com", "reset") is not None)
r = c.post("/verify", data={"code": last_code(), "password": "newpass1"})
check("reset signs you in", sess(c).get("user") == "legacy")
rec = db.get_user("legacy")
check("new password works, old one doesn't",
      auth.verify_password("newpass1", rec["password_hash"])
      and not auth.verify_password("oldpass1", rec["password_hash"]))


# =============================================================================================
print("\nGoogle")
reset_store()


def google_login(c, cl=None, link=False, tamper_state=False, captured=None):
    """Run start -> callback with a faked token exchange returning `cl` (nonce filled in)."""
    r = c.get("/auth/google" + ("?link=1" if link else ""))
    if r.status_code != 302 or "accounts.google.com" not in (r.location or ""):
        return r
    st = sess(c).get("g_oauth") or {}
    cl = dict(cl or claims(), nonce=st.get("nonce"))

    def fake(code, cid, secret, redirect_uri, verifier, post=None):
        if captured is not None:
            captured.update(redirect_uri=redirect_uri, verifier=verifier)
        return cl
    real, authflow.google_exchange = authflow.google_exchange, fake
    try:
        state = "forged" if tamper_state else st.get("state")
        return c.get("/auth/google/callback?code=abc&state=%s" % state)
    finally:
        authflow.google_exchange = real


c = client()
r = c.get("/login")
check("login page offers Google when configured", b"Continue with Google" in r.data)
cap = {}
r = google_login(c, captured=cap)
check("first Google sign-in creates an account and signs in",
      r.status_code == 302 and sess(c).get("user") == "gina", (r.location, sess(c)))
check("redirect_uri on localhost is the local callback",
      cap.get("redirect_uri", "").endswith("/auth/google/callback"))
g = db.get_user_by_google_sub("g-1001")
check("account holds the Google sub and the proved email",
      bool(g) and g.get("email") == "gina@gmail.com")
check("and no password", g and not g.get("password_hash"))
check("a Google-only account cannot be password-logged-in with an empty password",
      not auth.verify_password("", (g or {}).get("password_hash", "")))
c = client()
google_login(c)
check("second Google sign-in reaches the SAME account",
      sess(c).get("user") == "gina" and len(db.list_users()) == 1)
c = client()
r = google_login(c, tamper_state=True)
check("a callback with the wrong state is refused", "user" not in sess(c))
c = client()
r = google_login(c, cl=claims(sub="g-2", email="x@y.com", email_verified=False))
check("an unverified Google email is refused", "user" not in sess(c) and len(db.list_users()) == 1)
c = client()
r = c.get("/auth/google/callback?error=access_denied&state=x")
check("cancel on Google's screen comes back to login", r.location.endswith("/login"))

print("\nGoogle finds an existing account by its email")
db.create_user("pw.person", auth.hash_password("secret12"), email="pw@example.com")
c = client()
google_login(c, cl=claims(sub="g-3003", email="PW@example.com"))
check("signs into the existing account, not a new one",
      sess(c).get("user") == "pw.person" and len(db.list_users()) == 2)
check("and links the Google identity to it",
      (db.get_user("pw.person") or {}).get("google_sub") == "g-3003")
c = client()
google_login(c, cl=claims(sub="g-9999", email="pw@example.com"))
check("a DIFFERENT Google identity with that email is refused", "user" not in sess(c))

print("\nnext= is never an open redirect")
c = client()
r = c.get("/auth/google?next=//evil.example/x")
check("absolute next is dropped", (sess(c).get("g_oauth") or {}).get("next") == "")

print("\nsign-ups paused")
os.environ["SIGNUPS_OPEN"] = "0"
c = client()
r = c.post("/signup", data={"email": "late@example.com", "password": "secret12"})
check("email sign-up is refused, nothing sent", len([m for m in MAIL if m["To"] == "late@example.com"]) == 0
      and b"paused" in r.data)
c = client()
google_login(c, cl=claims(sub="g-new", email="late@example.com"))
check("a NEW Google account is refused", "user" not in sess(c))
c = client()
google_login(c)
check("an EXISTING Google account still signs in", sess(c).get("user") == "gina")
os.environ.pop("SIGNUPS_OPEN")
os.environ["SIGNUP_MAX_ACCOUNTS"] = "2"
web._accounts_cache.update(map=None, at=0.0)
check("SIGNUP_MAX_ACCOUNTS closes the door at the cap", bool(web._signups_open()))
os.environ.pop("SIGNUP_MAX_ACCOUNTS")
web._accounts_cache.update(map=None, at=0.0)

print("\nan admin's name can't be claimed")
reset_store()
db.create_user("Boss", auth.hash_password("bosspass"))
c = client()
c.post("/signup", data={"email": "boss@example.com", "password": "secret12"})
c.post("/verify", data={"code": last_code()})
me = sess(c).get("user") or ""
check("the new account is not 'boss' in any case", me and me.lower() != "boss", me)
check("and is not an admin", not web.is_admin(me))


# =============================================================================================
print("\n/profile: add an email, connect Google")
reset_store()
db.create_user("oldtimer", auth.hash_password("secret12"))
c = client()
c.post("/login", data={"username": "oldtimer", "password": "secret12"})
r = c.get("/profile")
check("profile offers to add an email", r.status_code == 200 and b"Add an email" in r.data)
check("profile offers Connect Google", b"Connect Google" in r.data)
r = c.post("/profile/email", data={"email": "old@example.com"})
check("no CSRF token, no email sent", len(MAIL) == 0)
r = c.post("/profile/email", data={"email": "old@example.com", "_csrf": csrf(c)})
check("with the token, a link code is sent", len(MAIL) == 1 and r.location.endswith("/verify"))
r = c.post("/verify", data={"code": last_code(), "_csrf": csrf(c)})
check("the proved email is stored on the account",
      (db.get_user("oldtimer") or {}).get("email") == "old@example.com")
c2 = client()
c2.post("/login", data={"username": "old@example.com", "password": "secret12"})
check("and can now be used to sign in", sess(c2).get("user") == "oldtimer")
google_login(c, cl=claims(sub="g-old", email="someone.else@gmail.com"), link=True)
check("Connect Google links the signed-in account",
      (db.get_user("oldtimer") or {}).get("google_sub") == "g-old")
check("and keeps the email it already had",
      (db.get_user("oldtimer") or {}).get("email") == "old@example.com")
c3 = client()
google_login(c3, cl=claims(sub="g-old", email="someone.else@gmail.com"))
check("Google then signs into the OLD account", sess(c3).get("user") == "oldtimer")

print("\n/profile: a Google-only account")
c = client()
google_login(c, cl=claims(sub="g-only", email="only@gmail.com"))
r = c.get("/profile")
check("offers 'Set a password' instead of 'Current password'",
      b"Set a password" in r.data and b"pw-cur" not in r.data)


# =============================================================================================
print("\ndelete account")
reset_store()
db.create_user("leaver", auth.hash_password("secret12"), email="leaver@example.com")
db.set_user_status("leaver", "https://example.com/job/1", "liked")
c = client()
c.post("/login", data={"username": "leaver", "password": "secret12"})
r = c.get("/profile")
check("profile shows the delete section", b"Delete My Account" in r.data)
c.post("/profile/delete", data={"_csrf": csrf(c), "confirm": "nope", "password": "secret12"})
check("wrong confirmation word: nothing deleted", db.get_user("leaver") is not None)
c.post("/profile/delete", data={"_csrf": csrf(c), "confirm": "DELETE", "password": "wrong!!"})
check("wrong password: nothing deleted", db.get_user("leaver") is not None)
c.post("/profile/delete", data={"confirm": "DELETE", "password": "secret12"})
check("no CSRF token: nothing deleted", db.get_user("leaver") is not None)
r = c.post("/profile/delete", data={"_csrf": csrf(c), "confirm": "delete", "password": "secret12"})
check("confirmed: account gone", db.get_user("leaver") is None)
check("its saved jobs gone", not db.get_user_statuses("leaver"))
check("signed out and sent to login", "user" not in sess(c) and r.location.endswith("/login"))
c = client()
c.post("/login", data={"username": "leaver@example.com", "password": "secret12"})
check("can't sign in any more", "user" not in sess(c))
MAIL.clear()
c = client()
c.post("/signup", data={"email": "leaver@example.com", "password": "secret12"})
check("the address is free to sign up again", bool(last_code()))
# THE NEGATIVE-CACHE TRAP, found in the browser preview: the deleted account's name is cached
# as "no such account" for 60 s, the re-sign-up is given the SAME derived name, and the new
# session's first page load used to be told "That account no longer exists".
web._account_state("leaver")                    # this worker has seen the name as gone
c.post("/verify", data={"code": last_code()})
r = c.get("/profile")
check("re-signing up straight after deleting stays signed in",
      r.status_code == 200 and sess(c).get("user") == "leaver", (r.status_code, r.location))
web._account_state("leaver")
c5 = client()
db.set_user_password("leaver", auth.hash_password("secret12"))
web._account_cache["leaver"] = (None, time.time())   # a stale miss, as above
c5.post("/login", data={"username": "leaver", "password": "secret12"})
r = c5.get("/profile")
check("password login also clears a stale miss", r.status_code == 200, (r.status_code, r.location))

db.create_user("boss", auth.hash_password("bosspass"))
c = client()
c.post("/login", data={"username": "boss", "password": "bosspass"})
r = c.get("/profile")
check("an admin is not offered delete", b"Delete My Account" not in r.data)
c.post("/profile/delete", data={"_csrf": csrf(c), "confirm": "DELETE", "password": "bosspass"})
check("and the route refuses it anyway", db.get_user("boss") is not None)


# =============================================================================================
print("\nlinks that leave the site")
with web.app.test_request_context("/", base_url="http://localhost:5000"):
    check("localhost -> its own origin",
          web._public_url("google_callback") == "http://localhost:5000/auth/google/callback")
with web.app.test_request_context("/", base_url="http://evil.example"):
    check("any other Host -> the live origin, never the header",
          web._public_url("login") == "https://owlhire.org/login")
os.environ["PUBLIC_URL"] = "https://jobs.example.org/"
with web.app.test_request_context("/", base_url="http://evil.example"):
    check("PUBLIC_URL wins", web._public_url("login") == "https://jobs.example.org/login")
os.environ.pop("PUBLIC_URL")


print("\nthe privacy page (Google's consent screen links it)")
_c = client()
_r = _c.get("/privacy")
check("/privacy is public: 200 with no session, not a redirect to /login",
      _r.status_code == 200 and b"What JobMatch keeps" in _r.data, _r.status_code)
check("login and signup both link to it",
      b'href="/privacy"' in _c.get("/login").data and b'href="/privacy"' in _c.get("/signup").data)


print("\nthe public home page (Google's brand review: visible signed out, says what, links privacy)")
_c = client()
_r = _c.get("/")
_h = _r.data.decode("utf-8", "replace")
check("/ signed out is a page, not a redirect to /login", _r.status_code == 200, _r.status_code)
check("it says what JobMatch does", "JobMatch" in _h and "sponsor" in _h.lower()
      and "career pages" in _h)
_p = _c.get("/privacy").data.decode("utf-8", "replace")
check("what Google sign-in shares, and that nothing else is read, is on the privacy page it links",
      "email address" in _p and "Gmail" in _p)
check("and the home page itself is the headline, one line and two ways in (owner: 'keep it "
      "simple, minimalistic')", "require sponsorship" not in _h and "filing records" not in _h
      and "Gmail" not in _h)
check("it links the privacy policy, sign-up and sign-in",
      'href="/privacy"' in _h and 'href="/signup"' in _h and 'href="/login"' in _h)
check("it offers Google sign-in when Google is configured", 'href="/auth/google"' in _h)
with _c.session_transaction() as s:
    s["user"] = "nobody-by-this-name"
_r = _c.get("/")
check("signed in, / is still guarded: a vanished account is signed out, not shown the home page",
      _r.status_code == 302 and "/login" in _r.location, (_r.status_code, _r.location))


print("\nthe old addresses send people to the new one, and leave machines alone")
_c = client()
for _old in ("http://stemjobs1.astrochakra.co", "https://jobmatch.astrochakra.co"):
    _r = _c.get("/companies?q=a%20b&x=1", base_url=_old)
    check("%s: a page 301s to the same path and query on owlhire.org" % _old,
          _r.status_code == 301
          and _r.location == "https://owlhire.org/companies?q=a%20b&x=1", _r.location)
    _r = _c.get("/", base_url=_old)
    check("%s: the front door too" % _old, _r.status_code == 301
          and _r.location == "https://owlhire.org/", _r.location)
    for _m, _path in (("post", "/api/db"), ("get", "/api/feed"), ("get", "/healthz"),
                      ("get", "/warm"), ("get", "/auth/google/callback"), ("post", "/login")):
        _r = getattr(_c, _m)(_path, base_url=_old)
        check("%s %s on %s is answered in place" % (_m.upper(), _path, _old),
              _r.status_code != 301, _r.status_code)
check("www. of every name, and cPanel's companion subdomain, move as well",
      all(_c.get("/login", base_url=_b).status_code == 301
          for _b in ("http://www.stemjobs1.astrochakra.co", "http://www.jobmatch.astrochakra.co",
                     "https://www.owlhire.org", "https://owlhire.astrochakra.co")))
check("the new host itself is never redirected over https",
      _c.get("/login", base_url="https://owlhire.org").status_code == 200)
_r = _c.get("/companies?q=a%20b&x=1", base_url="http://owlhire.org")
check("plain http on the new host 301s to https, path and query kept",
      _r.status_code == 301
      and _r.location == "https://owlhire.org/companies?q=a%20b&x=1", _r.location)
check("...unless the proxy in front says the browser used https",
      _c.get("/login", base_url="http://owlhire.org",
             headers={"X-Forwarded-Proto": "https"}).status_code == 200)
for _m, _path in (("post", "/api/db"), ("get", "/healthz"), ("post", "/login")):
    _r = getattr(_c, _m)(_path, base_url="http://owlhire.org")
    check("%s %s over plain http is answered in place" % (_m.upper(), _path),
          _r.status_code != 301, _r.status_code)
check("nor is localhost", _c.get("/login").status_code == 200)


print("\nthe branded emails")
LIVE = "https://owlhire.org/login"
m = authflow.code_email("a@b.co", "482193", "signup", "JobMatch <noreply@astrochakra.co>", LIVE)
h = html_of(m)
check("multipart: a plain part AND an html part", m.is_multipart() and bool(plain(m)) and bool(h))
check("the plain part alone carries the code", "482193" in plain(m))
check("html carries the code, the heading and the tagline",
      "482193" in h and "Confirm your email" in h and authflow.TAGLINE in h)
imgs = [p for p in m.walk() if p.get_content_type() == "image/png"]
check("the logo rides INSIDE the message and the html points at it",
      len(imgs) == 1 and imgs[0]["Content-ID"] == "<%s>" % authflow.LOGO_CID
      and ("cid:" + authflow.LOGO_CID) in h)
check("no remote image anywhere (nothing to load, nothing to track)",
      not re.search(r'<img[^>]+src="https?:', h))
check("the footer names the site", "owlhire.org" in h)
for purpose, heading in (("reset", "Reset your password"), ("link", "Add this email")):
    mm = authflow.code_email("a@b.co", "000111", purpose, "x", LIVE)
    check("%s email: its own heading, and the code in both parts" % purpose,
          heading in html_of(mm) and "000111" in plain(mm) and "000111" in html_of(mm))
n = authflow.notice_email("a@b.co", "x", LIVE + "?next=<b>")
check("notice: a sign-in button, its link escaped",
      "Sign in to JobMatch" in html_of(n) and "next=&lt;b&gt;" in html_of(n)
      and "next=<b>" not in html_of(n))
_logo = authflow.LOGO_PATH
authflow.LOGO_PATH = _logo + ".missing"
m = authflow.code_email("a@b.co", "482193", "signup", "x", LIVE)
check("no logo file -> a text wordmark, and no dangling cid: reference",
      "cid:" not in html_of(m) and "Match</span>" in html_of(m)
      and not any(p.get_content_type() == "image/png" for p in m.walk()))
authflow.LOGO_PATH = _logo
# The REAL _send_mail, in its dev branch (no database, no SMTP: prints instead of sending). Every
# check above replaces it, which is how a get_content() on the multipart message 500'd every
# local sign-up while this suite stayed green.
import contextlib, io                          # noqa: E401,E402
_err = io.StringIO()
with contextlib.redirect_stderr(_err):
    _r = _REAL_SEND_MAIL(authflow.code_email("a@b.co", "482193", "signup", "x", LIVE))
check("the real dev-mail path handles the multipart message",
      web._dev_mail() and _r == "" and "482193" in _err.getvalue(), _err.getvalue()[:120])


print("\na job clicked on the home page is where every way in ends")
# The home page's cards link to /signup?next=/job?u=<posting>. That promise is only true if the
# job survives the email code, Google's round trip and the switch to Sign In -- three places that
# each dropped it and landed on the feed until 2026-12-04.
from urllib.parse import parse_qs, quote, urlsplit      # noqa: E402
reset_store()
POSTING = "https://example.com/careers/job/1?src=a&id=2"
with web.app.test_request_context():
    WANT = web.url_for("job_page", u=POSTING)
    CARD = web.url_for("signup", next=WANT)


def _next_of(page, path):
    """The ?next= carried by the first link to `path` on a page, decoded, or None."""
    m = re.search(r'href="(%s\?[^"]*)"' % re.escape(path), page.decode("utf-8"))
    if not m:
        return None
    return (parse_qs(urlsplit(m.group(1).replace("&amp;", "&")).query).get("next") or [None])[0]


c = client()
page = c.get(CARD).data
check("sign-up keeps the job on Google's button", _next_of(page, "/auth/google") == WANT,
      _next_of(page, "/auth/google"))
check("sign-up keeps the job on the Sign in link", _next_of(page, "/login") == WANT,
      _next_of(page, "/login"))
check("sign-in keeps it on the Create an account link",
      _next_of(client().get("/login?next=" + quote(WANT, safe="")).data, "/signup") == WANT)
c.post(CARD, data={"email": "clicked@example.com", "password": "secret12"})
r = c.post("/verify", data={"code": last_code()})
check("email sign-up ends on the job, not the feed",
      r.status_code == 302 and r.location.endswith(WANT) and sess(c).get("user") == "clicked",
      r.location)
c = client()
r = c.post("/login?next=" + quote(WANT, safe=""),
           data={"username": "clicked@example.com", "password": "secret12"})
check("password sign-in ends on the job", r.status_code == 302 and r.location.endswith(WANT),
      r.location)
c = client()
c.get("/auth/google?next=" + quote(WANT, safe=""))
_st = sess(c).get("g_oauth") or {}
_real = authflow.google_exchange
authflow.google_exchange = lambda *a, **k: dict(claims(sub="g-click", email="clicker@gmail.com"),
                                                nonce=_st.get("nonce"))
try:
    r = c.get("/auth/google/callback?code=abc&state=%s" % _st.get("state"))
finally:
    authflow.google_exchange = _real
check("Google sign-in ends on the job", r.status_code == 302 and r.location.endswith(WANT),
      r.location)
c = client()
c.post("/signup?next=" + quote("//evil.example/x", safe=""),
       data={"email": "wary@example.com", "password": "secret12"})
check("a next that leaves the site is dropped before it is stored",
      (sess(c).get("pending") or {}).get("next") == "")
r = c.post("/verify", data={"code": last_code()})
check("and the account lands on the feed instead", r.status_code == 302
      and urlsplit(r.location).path == "/" and "evil" not in r.location, r.location)


print("\n%s" % ("All auth checks passed." if not fails else "%d FAILED: %s" % (len(fails), fails)))
sys.exit(1 if fails else 0)
