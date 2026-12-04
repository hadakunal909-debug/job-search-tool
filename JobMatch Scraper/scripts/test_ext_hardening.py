#!/usr/bin/env python3
"""What open sign-up changed about trusting an extension token, a username and a log line.

Until 2026-12-04 every account was made by the operator, so "holds a valid extension token" meant
"is the owner or somebody the owner chose". With sign-up open it means "anybody", and the pre-launch
audit found five places that still assumed otherwise. Each section below is one of them, asserted by
BEHAVIOUR -- a route's status and body, a store's contents, a script's actual stdout -- never by
grepping the source for the fix:

  * /api/ext/bulk_jobs and /api/ext/jds write the SHARED corpus (jds can delete rows): admin only
  * the extension rate limit keys on the token the request is authenticated by, not ?token=
  * the three AI routes nothing calls are gone, so they are not a spend path with no ceiling
  * /api/ext/debug bounds every value and stops writing at a size cap
  * a deleted account's token does not work for whoever signs up with that username next,
    and a password change revokes the token
  * the scripts GitHub Actions runs print labels, not usernames or emails (the repo is public)

Offline: a temp-dir account store, no database, no network.

    python scripts/test_ext_hardening.py
"""
import io
import json
import os
import sys
import tempfile
import contextlib

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
os.environ.setdefault("EV_OFF", "1")           # analytics.py reads it once, at import
for _k in ("PG_DSN", "DB_PROXY_URL", "DB_PROXY_SECRET", "JM_LOG_NAMES"):
    os.environ.pop(_k, None)

import auth                                    # noqa: E402
import core                                    # noqa: E402
import db                                      # noqa: E402
import web                                     # noqa: E402

assert not db.has_remote_db(), "this suite must never run against a real database"

fails = []


def check(label, ok, extra=""):
    print("  %s  %s%s" % ("ok " if ok else "FAIL", label, ("  " + str(extra)) if extra else ""))
    if not ok:
        fails.append(label)


def section(title):
    print()
    print("=" * 78)
    print(title)
    print("=" * 78)


TMP = tempfile.mkdtemp(prefix="jm_ext_hard_")
for _name in dir(db):
    if _name.endswith("_FILE") and isinstance(getattr(db, _name), str):
        setattr(db, _name, os.path.join(TMP, os.path.basename(getattr(db, _name))))

web.app.config["TESTING"] = True
web._ADMIN_USERS = {"boss"}
web._rate_hit = lambda *a, **k: None           # the limiter has its own suite; see test_add_board_api
c = web.app.test_client()


def fresh():
    web._account_cache.clear()
    web._accounts_cache.update(map=None, at=0.0)


def token_for(name):
    fresh()
    with web.app.test_request_context():
        return web._ext_token(name)


db.create_user("boss", auth.hash_password("bosspass1"))
db.create_user("member", auth.hash_password("memberpass1"))
BOSS, MEMBER = token_for("boss"), token_for("member")


# ---------------------------------------------------------------------------------------------
section("the shared corpus is written by admins only")
# ---------------------------------------------------------------------------------------------
JOB = {"url": "https://example.com/jobs/1", "title": "Data Analyst", "company": "Vandal Inc",
       "location": "Boston, MA"}
for route, body in (("/api/ext/bulk_jobs", {"jobs": [JOB]}),
                    ("/api/ext/jds", {"jds": {JOB["url"]: {"jd": "x", "location": "Paris"}}})):
    r = c.post(route, json=dict(body, token=MEMBER))
    j = r.get_json() or {}
    check("%s: a member's token is refused (403)" % route, r.status_code == 403,
          "status=%r" % r.status_code)
    check("...with a reason the popup shows", "admin" in (j.get("error") or "").lower(),
          "error=%r" % j.get("error"))
    r = c.post(route, json=dict(body, token="member:" + "0" * 32))
    check("%s: a forged token is 401, not 403" % route, r.status_code == 401,
          "status=%r" % r.status_code)
    # An admin gets PAST the gate: an empty payload is the route's own 400, never the 403.
    r = c.post(route, json={"token": BOSS})
    check("%s: an admin's token passes the gate" % route, r.status_code == 400,
          "status=%r" % r.status_code)


# ---------------------------------------------------------------------------------------------
section("the rate key is the token the request authenticates with")
# ---------------------------------------------------------------------------------------------
# A POST is authenticated by the BODY token. Keying on ?token= let one caller pick a fresh key
# per request, which is no limit at all.
with web.app.test_request_context("/api/ext/detect_board?token=decoy-1", method="POST",
                                  json={"token": MEMBER}):
    check("POST: the body token, not the query string",
          web._ext_rate_key() == "t:" + MEMBER[:64], web._ext_rate_key())
with web.app.test_request_context("/api/ext/detect_board?token=decoy-2", method="POST",
                                  json={"token": MEMBER}):
    k2 = web._ext_rate_key()
check("...so changing ?token= does not change the key", k2 == "t:" + MEMBER[:64], k2)
with web.app.test_request_context("/api/ext/detect_board?token=decoy", method="POST",
                                  data="not json", content_type="text/plain"):
    check("POST with no body token: keyed on the address", web._ext_rate_key().startswith("ip:"),
          web._ext_rate_key())
with web.app.test_request_context("/api/ext/queue?token=" + MEMBER, method="GET"):
    check("GET: the query token, which is how GET routes authenticate",
          web._ext_rate_key() == "t:" + MEMBER[:64], web._ext_rate_key())


# ---------------------------------------------------------------------------------------------
section("the AI routes nothing calls are gone")
# ---------------------------------------------------------------------------------------------
for route in ("/api/ext/tailor", "/api/ext/answer", "/api/ext/vision"):
    r = c.post(route, json={"token": MEMBER, "jd": "x", "question": "x"})
    check("%s is 404" % route, r.status_code == 404, "status=%r" % r.status_code)


# ---------------------------------------------------------------------------------------------
section("/api/ext/debug bounds every value, and the file")
# ---------------------------------------------------------------------------------------------
web._EXT_DEBUG_LOG = os.path.join(TMP, "ext_debug_log.jsonl")
r = c.post("/api/ext/debug", json={"token": MEMBER, "url": "https://example.com/apply",
                                   "status": "S" * 100000, "reason": {"nested": "x" * 5000},
                                   "fields": "not a list"})
check("odd types are a 200, not a 500", r.status_code == 200, "status=%r" % r.status_code)
lines = open(web._EXT_DEBUG_LOG, encoding="utf-8").read().splitlines()
rec = json.loads(lines[-1]) if lines else {}
check("status is cut to 40 characters", len(rec.get("status", "")) == 40,
      "len=%d" % len(rec.get("status", "")))
check("a dict reason is stored as bounded text", isinstance(rec.get("reason"), str)
      and len(rec["reason"]) <= 300, "reason=%r" % str(rec.get("reason"))[:40])
check("a non-list fields is stored as []", rec.get("fields") == [], rec.get("fields"))
check("the line stays under the record bound", len(lines[-1]) <= 9000, len(lines[-1]))

web._EXT_DEBUG_MAX = os.path.getsize(web._EXT_DEBUG_LOG)    # the file is now "full"
before = os.path.getsize(web._EXT_DEBUG_LOG)
r = c.post("/api/ext/debug", json={"token": MEMBER, "status": "x"})
check("a full log is not appended to", os.path.getsize(web._EXT_DEBUG_LOG) == before,
      "grew by %d" % (os.path.getsize(web._EXT_DEBUG_LOG) - before))
check("...and the extension still gets a 200", r.status_code == 200, r.status_code)


# ---------------------------------------------------------------------------------------------
section("a token does not outlive its account or its password")
# ---------------------------------------------------------------------------------------------
draws = [db.fresh_token_epoch() for _ in range(2000)]
check("a new account's epoch is never 0", min(draws) >= 1, min(draws))
check("...and is not a constant", len(set(draws)) > 1900, len(set(draws)))

db.create_user("leaver", auth.hash_password("secret123"))
check("create_user stores a non-zero epoch",
      int((db.get_user("leaver") or {}).get("token_epoch") or 0) >= 1, db.get_user("leaver"))
old = token_for("leaver")
check("the first holder's token works", web._ext_user(old) == "leaver")
db.delete_user("leaver")
fresh()
check("...and stops when the account is deleted", web._ext_user(old) is None)
db.create_user("leaver", auth.hash_password("another123"))      # the name is free again
fresh()
check("the NEXT person to take the name is not reachable with it", web._ext_user(old) is None)
new = token_for("leaver")
check("...while their own token works", web._ext_user(new) == "leaver")

# The pre-2026-12-04 shape: an account at epoch 0 holds the unsuffixed token. Deleting it and
# signing up again must not hand that token to the new account either.
users = json.load(open(db.USERS_FILE, encoding="utf-8"))
users["legacy"] = {"password_hash": auth.hash_password("legacypass1"), "resume": ""}
json.dump(users, open(db.USERS_FILE, "w", encoding="utf-8"))
legacy0 = token_for("legacy")
check("a legacy epoch-0 account's token still works (no forced re-paste on deploy)",
      web._ext_user(legacy0) == "legacy")
db.delete_user("legacy")
db.create_user("legacy", auth.hash_password("legacypass2"))
fresh()
check("...and does not carry over to the account that reuses the name",
      web._ext_user(legacy0) is None)

before = token_for("leaver")
e0 = int(db.get_user("leaver")["token_epoch"])
db.set_user_password("leaver", auth.hash_password("changed123"))
fresh()
check("a password write moves the epoch by one", int(db.get_user("leaver")["token_epoch"]) == e0 + 1)
check("...so the old token is revoked", web._ext_user(before) is None)
check("...and the new one works", web._ext_user(token_for("leaver")) == "leaver")

# Through the route, the way a user does it.
pc = web.app.test_client()
pc.post("/login", data={"username": "leaver", "password": "changed123"})
held = token_for("leaver")
with pc.session_transaction() as s:
    s["_csrf"] = "t"
r = pc.post("/profile/password", data={"_csrf": "t", "current_password": "changed123",
                                       "new_password": "changed456",
                                       "confirm_password": "changed456"},
            follow_redirects=True)
fresh()
check("/profile/password revokes the token the extension held", web._ext_user(held) is None)
check("...and says so", b"extension token changed" in r.data)


# ---------------------------------------------------------------------------------------------
section("Actions logs carry labels, not names or addresses")
# ---------------------------------------------------------------------------------------------
check("log_label hides the value", "alice" not in core.log_label("alice.smith"),
      core.log_label("alice.smith"))
check("...is stable, so one account can be followed across lines",
      core.log_label("alice.smith") == core.log_label("alice.smith"))
check("...and differs between accounts", core.log_label("a") != core.log_label("b"))
os.environ["JM_LOG_NAMES"] = "1"
check("JM_LOG_NAMES=1 prints the real value for a local run",
      core.log_label("alice.smith") == "alice.smith")
os.environ.pop("JM_LOG_NAMES")

from scraper import score_users, notify       # noqa: E402

NAMES = ("alice.smith", "bob.jones")
db.list_users = lambda: [{"username": n} for n in NAMES]
db.profile_text = lambda n: "python sql tableau" if n == "alice.smith" else ""
db.resume_fp = lambda t: "fp"
db.load_jobs = lambda **k: []
score_users.score_user = lambda *a, **k: (3, 0, 0)
out = io.StringIO()
argv = sys.argv
sys.argv = ["score_users", "--dry-run"]
with contextlib.redirect_stdout(out):
    score_users.main()
sys.argv = argv
log = out.getvalue()
check("score_users names nobody", not any(n in log for n in NAMES), log[-200:])
check("...but still reports each account, by label",
      core.log_label("alice.smith") in log and core.log_label("bob.jones") in log)


def boom(n):
    raise RuntimeError("GET /rest/v1/users?username=eq.%s failed" % n)


db.profile_text = boom
out = io.StringIO()
with contextlib.redirect_stdout(out):
    score_users._profiles()
check("...even when a database error quotes the name in its URL",
      not any(n in out.getvalue() for n in NAMES), out.getvalue().strip()[:160])

EMAIL = "dana.lee@example.com"
new_file = os.path.join(TMP, "last_new_jobs.json")
json.dump([JOB], open(new_file, "w", encoding="utf-8"))
notify.NEW_FILE = new_file
notify.recipients = lambda: [("dana.lee", EMAIL, core.normalize_prefs({}))]
notify.render_digest = lambda rows, prefs, app_url="": ""
notify._score_for = lambda *a: 90
db.load_jobs_by_urls = lambda urls: []
db.profile_text = lambda n: ""
for fn in ("load_idf", "load_everify", "load_visa_tags", "load_sponsor_counts"):
    setattr(core, fn, lambda *a, **k: {})
core.digest_row = lambda job, score, *a: {"score": score, "title": job["title"],
                                          "company": job["company"], "location": job["location"]}
core.prefs_match = lambda row, prefs: True
out = io.StringIO()
argv = sys.argv
sys.argv = ["notify", "--dry-run"]
with contextlib.redirect_stdout(out):
    notify.main()
sys.argv = argv
log = out.getvalue()
check("notify's dry run reached a recipient", "WOULD SEND" in log, log.strip()[-160:])
check("...without printing their address or username", EMAIL not in log and "dana.lee" not in log,
      log.strip()[-160:])

notify.recipients = lambda: []
os.environ["ALERT_TO"] = "owner.person@example.com"
out = io.StringIO()
sys.argv = ["notify", "--dry-run"]
with contextlib.redirect_stdout(out):
    notify.main()
sys.argv = argv
os.environ.pop("ALERT_TO")
check("the legacy ALERT_TO fallback is labelled too", "owner.person" not in out.getvalue(),
      out.getvalue().strip()[:160])


print()
if fails:
    print("EXTENSION HARDENING BROKEN (%d):" % len(fails))
    for f in fails:
        print("   ", f)
    raise SystemExit(1)
print("EXTENSION HARDENING HOLDS.")
