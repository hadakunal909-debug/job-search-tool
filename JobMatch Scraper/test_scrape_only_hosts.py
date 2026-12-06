"""SCRAPE_ONLY_HOSTS MUST SWEEP EXACTLY THE NAMED HOSTS -- no more, no fewer, and never silently none.

bin/cron_scrape.sh --workday runs main() on the cPanel box with SCRAPE_ONLY_HOSTS set to Workday's
wd1/wd5/wd3 hosts, because Cloudflare refuses GitHub's runners there and the box reads them fine.
Three ways that goes wrong without anything looking broken, one assertion each:

  * matching the URL as a SUBSTRING takes any host that merely contains the name (the "Spoof"
    board below), and matching without the dot boundary takes wd12 for wd1 -- wd12 reads fine
    from GitHub, so the box would sweep it a second time for nothing;
  * an unset variable must leave the sweep exactly as it was, because CI runs this same main();
  * a typo that matches nothing must FAIL the run, not sweep an empty list and exit 0 forever.

The main() check asserts on the boards scrape_all was actually HANDED, not on the log line.
"""
import os, sys

os.environ["EV_OFF"] = "1"          # analytics reads this once at import (analytics.py:33)
os.environ["DISCOVER_LIMIT"] = "0"  # else main() probes real employers over the network
os.environ.setdefault("DB_REQUIRE", "")
os.environ.pop("SCRAPE_ONLY_HOSTS", None)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import scraper
from scraper import db as _db

# A SOURCES entry is the tuple (url, ats_type, company).
BOARDS = [
    ("https://acme.wd1.myworkdayjobs.com/External", "workday", "Acme"),
    ("https://beta.wd5.myworkdayjobs.com/Careers", "workday", "Beta"),
    ("https://gamma.wd3.myworkdayjobs.com/jobs", "workday", "Gamma"),
    ("https://wd5.myworkdaysite.com/recruiting/uw/UWHires", "workday", "UW"),
    ("https://delta.wd12.myworkdayjobs.com/External", "workday", "Delta"),      # NOT wd1
    ("https://eps.wd103.myworkdayjobs.com/Careers", "workday", "Eps"),          # NOT wd1 / wd3
    ("https://job-boards.greenhouse.io/zeta", "greenhouse", "Zeta"),
    ("https://notwd1.myworkdayjobs.com.evil.test/x", "workday", "Spoof"),       # host merely CONTAINS it
]
WORKDAY_HOSTS = ("wd1.myworkdayjobs.com,wd5.myworkdayjobs.com,wd3.myworkdayjobs.com,"
                 "wd1.myworkdaysite.com,wd5.myworkdaysite.com,wd3.myworkdaysite.com")
WANT = {"Acme", "Beta", "Gamma", "UW"}

fails = []


def companies(entries):
    return {e[2] for e in entries}


# --- select_hosts on its own -------------------------------------------------------------
got = companies(scraper.select_hosts(BOARDS, WORKDAY_HOSTS))
if got != WANT:
    fails.append("select_hosts picked %s, want %s" % (sorted(got), sorted(WANT)))
if scraper.select_hosts(BOARDS, "") != BOARDS or scraper.select_hosts(BOARDS, None) != BOARDS:
    fails.append("an empty spec must return every board unchanged")
if companies(scraper.select_hosts(BOARDS, " WD1.MyWorkdayJobs.com , ")) != {"Acme"}:
    fails.append("spec should be case- and whitespace-insensitive")
try:
    scraper.select_hosts(BOARDS, "wd9.myworkdayjobs.com")
    fails.append("a spec matching nothing must raise, it returned normally")
except SystemExit:
    pass


# --- wired into main(): scrape_all must be HANDED only the selected boards ----------------
def run(spec):
    handed = []

    def fake_scrape_all(sources, workers=None, progress=None, board_results=None, budget_min=None):
        handed.extend(sources)
        for e in sources:
            if board_results is not None:
                board_results.append({"entry": e, "company": e[2], "ok": True,
                                      "skipped": False, "err": None, "secs": 0.1,
                                      **scraper._pack_urls([])})
        return []

    stubs = {
        "scrape_all": fake_scrape_all,
        "custom_sources": lambda *a, **k: [],
        "load_sponsors": lambda *a, **k: set(),
        "fill_missing_jds": lambda *a, **k: (0, 0),
        "reconcile_closed": lambda *a, **k: (0, 0),
        "save_board_health": lambda *a, **k: None,
        "truncation_report": lambda *a, **k: "",
    }
    dbstubs = {
        "add_jobs": lambda rows: None,
        "update_jds": lambda m: None,
        "existing_urls": lambda *a, **k: set(),
        "urls_missing_jd": lambda *a, **k: set(),
        "blocked_company_keys": lambda *a, **k: set(),
        "load_jobs": lambda *a, **k: [],
        "prune_old_jobs": lambda *a, **k: 0,
        "stale_urls": lambda *a, **k: [],
        "set_scrape_status": lambda *a, **k: None,
        "has_remote_db": lambda: True,
        "backend_name": lambda: "stub",
    }
    old = {k: getattr(scraper, k, None) for k in stubs}
    oldb = {k: getattr(_db, k, None) for k in dbstubs}
    old_sources, old_rotate, old_slice = scraper.SOURCES, scraper.SCRAPE_ROTATE, scraper.SCRAPE_SLICE
    try:
        for k, v in stubs.items():
            setattr(scraper, k, v)
        for k, v in dbstubs.items():
            setattr(_db, k, v)
        scraper.SOURCES = list(BOARDS)
        scraper.SCRAPE_ROTATE = 0
        scraper.SCRAPE_SLICE = 0
        if spec is None:
            os.environ.pop("SCRAPE_ONLY_HOSTS", None)
        else:
            os.environ["SCRAPE_ONLY_HOSTS"] = spec
        try:
            scraper.main()
            return handed, None
        except SystemExit as e:
            return handed, e
    finally:
        os.environ.pop("SCRAPE_ONLY_HOSTS", None)
        for k, v in old.items():
            if v is not None:
                setattr(scraper, k, v)
        for k, v in oldb.items():
            if v is not None:
                setattr(_db, k, v)
        scraper.SOURCES, scraper.SCRAPE_ROTATE, scraper.SCRAPE_SLICE = old_sources, old_rotate, old_slice


handed, err = run(WORKDAY_HOSTS)
if err or companies(handed) != WANT:
    fails.append("main() with the Workday hosts handed %s (err=%s), want %s"
                 % (sorted(companies(handed)), err, sorted(WANT)))
handed, err = run(None)
if err or companies(handed) != companies(BOARDS):
    fails.append("main() with SCRAPE_ONLY_HOSTS unset must sweep every board, handed %s"
                 % sorted(companies(handed)))
handed, err = run("wd9.myworkdayjobs.com")
if err is None or handed:
    fails.append("main() with a spec matching nothing must exit before sweeping (handed %d)"
                 % len(handed))

if fails:
    print("\nFAILED")
    for f in fails:
        print("  - " + f)
    sys.exit(1)
print("\nOK  SCRAPE_ONLY_HOSTS: suffix match, unset = unchanged, no-match refuses to run")
