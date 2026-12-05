#!/usr/bin/env python3
"""dbproxy's authentication and its refusals.

This endpoint is the one piece of the migration that is reachable from the public internet, so
the assertions that matter are the negative ones: what it must NOT do when the caller is lying.
A wrong answer here is not a broken feature, it is somebody else's writes landing in the
database — so every check below is a way the endpoint could be attacked or misused, and the
round-trip test at the end exists only to prove the refusals aren't refusing everything.

No Flask and no database: dbproxy.handle takes the backend as an argument precisely so this
can run anywhere, including CI, where there are no credentials.

    python scripts/test_dbproxy.py
"""
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import dbproxy
import pgrest

SECRET = "test-secret-value"
fails, ran = [], []


def check(label, ok, got=None):
    ran.append(label)
    print("  %s  %s" % ("ok " if ok else "FAIL", label))
    if not ok:
        fails.append(label)
        if got is not None:
            print("        got: %s" % (got,))


class FakeBackend:
    """Records what reached it. Anything appearing here got past every guard."""

    def __init__(self):
        self.calls = []

    def _mk(self, method):
        def f(url, headers=None, params=None, data=None, timeout=None):
            self.calls.append((method, url, params, (headers or {}).get("Prefer"), data))
            if method == "HEAD":
                return pgrest.Response(200, None, {"Content-Range": "0-9/10"})
            return pgrest.Response(200, [{"url": "u1", "title": "T"}])
        return f

    def __getattr__(self, name):
        if name in ("get", "post", "patch", "delete", "head"):
            return self._mk(name.upper())
        raise AttributeError(name)


def envelope(**kw):
    e = {"method": "GET", "table": "jobs", "params": {"select": "url"}, "prefer": "", "body": None}
    e.update(kw)
    return json.dumps(e, separators=(",", ":")).encode("utf-8")


def call(raw, secret=SECRET, ts=None, sig=None, backend=None, now=None):
    ts = ts if ts is not None else "%d" % int(time.time())
    sig = sig if sig is not None else dbproxy.sign(SECRET, ts, raw)
    return dbproxy.handle(raw, ts, sig, secret, backend or FakeBackend(), now)


print("=" * 74)
print("AUTHENTICATION")
print("=" * 74)
raw = envelope()
st, _ = call(raw)
check("a correctly signed request is accepted", st == 200, st)

st, body = call(raw, sig="0" * 64)
check("a wrong signature is rejected", st == 401 and "signature" in body["error"], (st, body))

st, body = call(raw, sig=None if False else dbproxy.sign("some-other-secret", "%d" % int(time.time()), raw))
check("a signature from a DIFFERENT secret is rejected", st == 401, (st, body))

tampered = envelope(table="users")
st, body = call(tampered, sig=dbproxy.sign(SECRET, "%d" % int(time.time()), raw))
check("a body edited after signing is rejected", st == 401, (st, body))

old = "%d" % (int(time.time()) - dbproxy.MAX_SKEW - 60)
st, body = call(raw, ts=old, sig=dbproxy.sign(SECRET, old, raw))
check("a correctly signed but STALE request is rejected (replay window)",
      st == 401 and "stale" in body["error"], (st, body))

st, body = call(raw, ts="not-a-number", sig=dbproxy.sign(SECRET, "not-a-number", raw))
check("a non-numeric timestamp is rejected", st == 401, (st, body))

st, body = call(raw, sig="")
check("a missing signature is rejected", st == 401, (st, body))

st, body = dbproxy.handle(raw, "1", "x", "", FakeBackend())
check("with no secret configured the endpoint is OFF, not merely unauthenticated",
      st == 503, (st, body))

# The signature must gate everything: a request that would be refused on its content must still
# be refused as UNAUTHENTICATED when unsigned, never with a hint about why the content was bad.
st, body = call(envelope(table="pg_shadow"), sig="0" * 64)
check("an unsigned request is refused before its content is judged",
      st == 401 and "table" not in body["error"], (st, body))

st, body = dbproxy.handle(raw, "1", "bad-sig", SECRET, FakeBackend(), local_ok=False)
check("an unsigned caller cannot learn whether the proxy has a database",
      st == 401 and "PG_DSN" not in body["error"], (st, body))

st, body = call(raw, backend=FakeBackend(), now=None)
check("...while a SIGNED caller gets the real 503 when it doesn't",
      dbproxy.handle(raw, "%d" % int(time.time()),
                     dbproxy.sign(SECRET, "%d" % int(time.time()), raw),
                     SECRET, FakeBackend(), local_ok=False)[0] == 503, st)

print()
print("=" * 74)
print("WHAT IT REFUSES TO PROXY")
print("=" * 74)
for tbl in ("pg_shadow", "pg_catalog.pg_user", "information_schema.tables", "other_tenant"):
    st, body = call(envelope(table=tbl))
    check("table not on the allowlist: %s" % tbl, st == 403, (st, body))

st, body = call(envelope(table="rpc/pg_sleep"))
check("an rpc that is not allowlisted is refused", st == 403, (st, body))

print()
print("=" * 74)
print("THE PRIVACY BOUNDARY: personal tables answer 403 (owner's decision, 2026-12-05)")
print("=" * 74)
# GitHub must not read users' personal data. The key this endpoint accepts lives in GitHub
# Actions, whose logs are public, so every table that holds a person's data is refused here --
# for EVERY method, because a write is as much a reach into an account as a read. Each refusal
# is checked against a backend that records what reached it: an empty record is the proof.
for tbl in ("users", "profiles", "resumes", "resume_files", "applications", "user_jobs",
            "user_scores", "learned_answers", "auth_codes", "events", "events_daily",
            "tailored_cache", "admin_audit", "wishlist", "brain_companies"):
    for method, params in (("GET", {"select": "*"}), ("HEAD", {"select": "url"}),
                           ("POST", {}), ("PATCH", {"username": "eq.x"}),
                           ("DELETE", {"url": "eq.x"})):
        be = FakeBackend()
        st, body = call(envelope(table=tbl, method=method, params=params,
                                 body=[{"x": 1}] if method in ("POST", "PATCH") else None),
                        backend=be)
        if not (st == 403 and not be.calls):
            check("%s %s is refused and never reaches the database" % (method, tbl), False,
                  (st, body, be.calls))
            break
    else:
        check("%-16s refused for GET/HEAD/POST/PATCH/DELETE, nothing reached the db" % tbl, True)
check("PERSONAL_TABLES and ALLOWED_TABLES do not overlap",
      not (dbproxy.PERSONAL_TABLES & dbproxy.ALLOWED_TABLES))
for tbl in ("users", "profiles", "resumes", "resume_files", "applications", "user_jobs",
            "user_scores", "learned_answers", "auth_codes", "events_daily"):
    check("%s is named in PERSONAL_TABLES" % tbl, tbl in dbproxy.PERSONAL_TABLES)
for rpc in ("db_stats", "ev_usage"):
    st, body = call(envelope(table="rpc/%s" % rpc))
    check("rpc/%s (admin-panel usage data) is refused" % rpc, st == 403, (st, body))
# ...and the boundary does not refuse the public half: every table a scrape step calls.
for tbl in ("jobs", "boards", "blocked_companies", "scrape_status", "companies",
            "data_versions", "job_descriptions", "job_facts", "job_terms", "job_categories",
            "jobspy_findings"):
    st, body = call(envelope(table=tbl))
    check("public job table %s still answers" % tbl, st == 200, (st, body))

st, body = call(envelope(method="TRACE"))
check("an unsupported method is refused", st == 400, (st, body))

st, body = call(envelope(method="DELETE", params={}))
check("an UNFILTERED delete is refused by the translator, not proxied",
      st == 400 and "refused" in body["error"], (st, body))

st, body = call(envelope(params={"select": "url; drop table jobs"}))
check("an identifier that isn't one is refused", st == 400, (st, body))

st, body = call(envelope(params={"title": "cs.{x}"}))
check("an operator outside the supported subset is refused", st == 400, (st, body))

st, body = call(b"{not json")
check("a malformed envelope is refused", st == 400, (st, body))

st, body = call(envelope(params=["not", "an", "object"]))
check("params that are not an object are refused", st == 400, (st, body))

print()
print("=" * 74)
print("WHAT IT DOES PROXY — the refusals above must not be refusing everything")
print("=" * 74)
b = FakeBackend()
st, body = call(envelope(params={"select": "url,title", "order": "url", "limit": 1000}), backend=b)
check("a select reaches the backend", st == 200 and len(b.calls) == 1, (st, b.calls))
check("...with its params intact",
      b.calls[0][2] == {"select": "url,title", "order": "url", "limit": 1000}, b.calls[0][2])
check("...and the rows come back", body["rows"] == [{"url": "u1", "title": "T"}], body)

b = FakeBackend()
st, body = call(envelope(method="POST", table="jobs", params={"on_conflict": "url"},
                         prefer="resolution=merge-duplicates,return=minimal",
                         body=[{"url": "u1", "title": "T"}]), backend=b)
check("an upsert reaches the backend with its Prefer header",
      st == 200 and b.calls[0][3] == "resolution=merge-duplicates,return=minimal", b.calls)
check("...and its body survives the round trip",
      json.loads(b.calls[0][4]) == [{"url": "u1", "title": "T"}], b.calls[0][4])

b = FakeBackend()
st, body = call(envelope(method="HEAD", prefer="count=exact"), backend=b)
check("a HEAD returns Content-Range, which is how table_count works",
      body["headers"]["Content-Range"] == "0-9/10", body)

print()
print("=" * 74)
print("CLIENT/SERVER AGREEMENT — the two halves must sign the same bytes")
print("=" * 74)
sent = {}


class CaptureHTTP:
    def post(self, url, data=None, timeout=None, headers=None):
        sent.update(raw=data, ts=headers.get("X-DB-Ts"), sig=headers.get("X-DB-Sig"))
        return pgrest.Response(200, {"status": 200, "rows": [], "headers": {}})


s = dbproxy.Session("https://example.test/api/db", SECRET)
s._http = CaptureHTTP()
s.get("https://x/rest/v1/jobs", headers={}, params={"select": "url"})
ok, why = dbproxy.verify(SECRET, sent["ts"], sent["raw"], sent["sig"])
check("what the client signs is what the server verifies", ok, why)
st, _ = dbproxy.handle(sent["raw"], sent["ts"], sent["sig"], SECRET, FakeBackend())
check("...and a real client request is accepted end to end", st == 200, st)

print()
print("=" * 74)
print("TRANSPORT RESILIENCE — the 2026-09-03 scrape died here")
print("=" * 74)
# That run failed three steps inside one minute, all with the same JSONDecodeError raised out
# of r.json() in _run. The proxy is a Flask route on shared cPanel hosting; when LiteSpeed in
# front of it hiccups the client gets 200 + an HTML error page, and calling .json() on that
# killed db.load_jobs() on the scrape's FIRST query -- twelve seconds after the preflight step
# had proved the database was reachable. Every check below is that minute, replayed.
dbproxy.Session._BACKOFF = 0.0        # the sleeps are the point elsewhere, not here


class Blip:
    """A canned sequence of what the front end returns. Counts attempts."""

    def __init__(self, *seq):
        self.seq, self.n = list(seq), 0

    def post(self, url, data=None, timeout=None, headers=None):
        r = self.seq[min(self.n, len(self.seq) - 1)]
        self.n += 1
        if isinstance(r, Exception):
            raise r
        return r


class Raw:
    """A real HTTP response, not a pgrest.Response: .json() parses .text and may raise."""

    def __init__(self, status, text):
        self.status_code, self.text = status, text

    def json(self):
        return json.loads(self.text)


GOOD = Raw(200, json.dumps({"status": 200, "rows": [{"url": "u1"}], "headers": {}}))
HTML = Raw(200, "<html><body>503 Service Temporarily Unavailable</body></html>")
GONE = Raw(502, "<html>Bad Gateway</html>")


def through(*seq, **kw):
    """Drive Session through `seq` and return (response, attempts)."""
    s = dbproxy.Session("https://example.test/api/db", SECRET)
    s._http = Blip(*seq)
    verb = kw.pop("method", "GET").lower()
    prefer = kw.pop("prefer", None)
    r = getattr(s, verb)("https://x/rest/v1/jobs", headers={"Prefer": prefer} if prefer else {},
                         params={"select": "url"},
                         data=None if verb == "get" else json.dumps([{"url": "u1"}]))
    return r, s._http.n


r, n = through(HTML, GOOD)
check("a 200 carrying HTML is retried, not raised", r.status_code == 200 and n == 2, (r.status_code, n))
check("...and the retry's rows are returned", r.json() == [{"url": "u1"}], r.json())

r, n = through(HTML)
check("HTML on every attempt gives up as 502, still no exception",
      r.status_code == 502 and n == dbproxy.Session._ATTEMPTS, (r.status_code, n))
check("...naming the transport, so raise_for_status explains it",
      "non-JSON" in (r.json() or {}).get("message", ""), r.json())

r, n = through(GONE, GOOD)
check("a 502 from the front end is retried", r.status_code == 200 and n == 2, (r.status_code, n))

# The refusal half. _session() does not retry statuses because the proxy uses them to SPEAK,
# and that has to survive this change: retrying "403 table not allowed" three times replaces
# the server's explanation with a timeout.
r, n = through(Raw(401, '{"error":"bad signature"}'))
check("401 is NOT retried — it is the server explaining", r.status_code == 401 and n == 1, (r.status_code, n))
r, n = through(Raw(403, '{"error":"table not allowed"}'))
check("403 is NOT retried either", r.status_code == 403 and n == 1, (r.status_code, n))

# Write safety. A retry that cannot tell whether the first attempt landed must only repeat
# requests that are idempotent by construction.
r, n = through(HTML, GOOD, method="POST", prefer="resolution=merge-duplicates,return=minimal")
check("an upsert IS repeated — merge-duplicates makes it idempotent",
      r.status_code == 200 and n == 2, (r.status_code, n))
r, n = through(HTML, GOOD, method="POST", prefer="return=minimal")
check("a bare POST insert is sent ONCE — a replay would be a second audit row",
      r.status_code == 502 and n == 1, (r.status_code, n))
r, n = through(HTML, GOOD, method="PATCH", prefer="return=minimal")
check("a filtered PATCH IS repeated", r.status_code == 200 and n == 2, (r.status_code, n))

# A connection error is not a bad response; callers have always seen the transport exception
# for it and some catch it by type, so the last attempt must still raise rather than invent a
# Response that only fails later at raise_for_status().
import requests as _rq
try:
    through(_rq.exceptions.ConnectionError("host down"))
    check("a dead host still raises", False, "returned instead of raising")
except _rq.exceptions.ConnectionError:
    check("a dead host still raises ConnectionError", True)
r, n = through(_rq.exceptions.ConnectionError("blip"), GOOD)
check("...but one dropped connection is retried", r.status_code == 200 and n == 2, (r.status_code, n))

r, n = through(Raw(200, '"ok"'))
check("valid JSON that is not an envelope is refused, not .get() on a str",
      r.status_code == 502, r.status_code)

print()
if fails:
    print("FAILED (%d): %s" % (len(fails), "; ".join(fails)))
    sys.exit(1)
print("all good - %d checks" % len(ran))
