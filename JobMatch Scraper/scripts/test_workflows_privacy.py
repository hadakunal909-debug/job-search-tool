#!/usr/bin/env python3
"""
test_workflows_privacy.py -- GitHub Actions handles public job data only.

    python scripts/test_workflows_privacy.py

The owner's decision, 2026-12-05: GitHub must not read users' personal data. Résumés, accounts,
applications and emails stay in our database and are processed only by our own server; scraping
and analysing public job postings stay on Actions. The repository and every Actions log are
public, so a regression here publishes someone's data. This fails the build if any of it comes
back:

  * a workflow that materialises a résumé, runs the per-user scorer, sends the digest or rolls
    up analytics (comments are stripped first, so explaining the history is allowed);
  * a personal table on the database proxy's allowlist, or any RPC;
  * a database test suite that signs in as a real account without being skipped over the proxy;
  * the scraper reading a résumé to decide what to search for.
"""
import builtins
import glob
import os
import re
import sys

APP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ROOT = os.path.dirname(APP)
sys.path.insert(0, APP)
sys.path.insert(0, os.path.join(APP, "scripts"))
os.chdir(APP)
os.environ["EV_OFF"] = "1"

FAILS = []


def check(name, ok, detail=""):
    print(("ok  - " if ok else "FAIL- ") + name + ("" if ok else "  [%s]" % str(detail)[:300]))
    if not ok:
        FAILS.append(name)


_COMMENT = re.compile(r"(^|\s)#.*$")


def code_lines(path):
    """The workflow without its comments: what would actually run, plus keys and names."""
    out = []
    for n, line in enumerate(open(path, encoding="utf-8"), 1):
        line = _COMMENT.sub("", line.rstrip("\n"))
        if line.strip():
            out.append((n, line))
    return out


# What may never appear in a workflow, outside a comment, and why.
FORBIDDEN = [
    (re.compile(r"RESUME_TXT"), "the résumé secret"),
    (re.compile(r"resume\.txt", re.I), "a résumé file on the runner"),
    (re.compile(r"score_users"), "the per-user scorer (now bgscore.py, on the server)"),
    (re.compile(r"scraper[./]notify|notify\.py"), "the email digest (reads every account)"),
    (re.compile(r"ev_maintain"), "the analytics rollup (per-account rows)"),
    (re.compile(r"SMOKE_USER"), "signing in as a named account"),
]

print("\n== workflows")
workflows = sorted(glob.glob(os.path.join(ROOT, ".github", "workflows", "*.yml")))
check("found the workflows", len(workflows) >= 6, workflows)
for wf in workflows:
    hits = []
    for n, line in code_lines(wf):
        for rx, why in FORBIDDEN:
            if rx.search(line):
                hits.append("%s:%d %s" % (os.path.basename(wf), n, why))
    check("%s runs nothing personal" % os.path.basename(wf), not hits, hits)

print("\n== the database proxy")
import dbproxy  # noqa: E402

check("no personal table is on the allowlist",
      not (dbproxy.ALLOWED_TABLES & dbproxy.PERSONAL_TABLES),
      sorted(dbproxy.ALLOWED_TABLES & dbproxy.PERSONAL_TABLES))
for t in ("users", "profiles", "resumes", "resume_files", "applications", "user_jobs",
          "user_scores", "learned_answers", "auth_codes", "events_daily"):
    check("%s is named personal" % t, t in dbproxy.PERSONAL_TABLES)
check("no RPC is reachable", not dbproxy.ALLOWED_RPC, sorted(dbproxy.ALLOWED_RPC))

print("\n== the database test tier")
import run_tests  # noqa: E402

for s in run_tests.SUITES:
    if s.needs != "db":
        continue
    src = open(os.path.join(APP, s.path), encoding="utf-8").read()
    if "list_users" in src or "session_transaction" in src:
        check("%s signs in as an account, so it is skipped over the proxy" % s.name,
              s.name in run_tests.ACCOUNT_SUITES)

print("\n== the scraper decides what to search for without a résumé")
real_open = builtins.open
opened = []


def spy_open(path, *a, **k):
    if "resume" in str(path).lower():
        opened.append(str(path))
    return real_open(path, *a, **k)


builtins.open = spy_open
try:
    import scraper  # noqa: E402
    extra = scraper.apply_resume_terms()
finally:
    builtins.open = real_open
check("apply_resume_terms reads no résumé file", not opened, opened)
check("...and returns every phrase of the public table",
      sorted(extra) == sorted({p for v in scraper.SKILL_TO_TERMS.values() for p in v}), extra)

print("\n%s" % ("ALL OK" if not FAILS else "%d FAILED: %s" % (len(FAILS), ", ".join(FAILS))))
sys.exit(1 if FAILS else 0)
