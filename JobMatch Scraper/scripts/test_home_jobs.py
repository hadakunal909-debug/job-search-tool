#!/usr/bin/env python3
"""The real jobs on the signed-out pages: which postings, what their dates say, and where a
click goes.

What this suite holds, each one a way the job wall can quietly go wrong:

  * only open, "Sponsorship likely" postings, one per employer, no senior roles or agencies --
    the page is public and names real employers, so it makes no negative claim about anybody
  * newest first by the DATE, not the date string ("2026-9-9" sorts after "2026-12-04" as text)
  * a place that does not read as "City, ST" or "Remote" keeps the posting off the wall
  * "Posted" only on a date somebody stated; our own scrape stamp reads "3h ago"
  * the page reads a saved file and never builds rows; a request never writes that file
  * a real card links to sign-up carrying its job; an example card links to sign-up alone
  * the field covers the panel without lanes, and no card is buried under its neighbours
  * the sign-in pages show the field standing still, with no links

    python scripts/test_home_jobs.py
"""
import datetime as dt
import json
import os
import re
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
os.environ.setdefault("EV_OFF", "1")           # analytics.py reads it once, at import
for _k in ("PG_DSN", "DB_PROXY_URL", "DB_PROXY_SECRET"):
    os.environ.pop(_k, None)
os.environ.setdefault("GOOGLE_CLIENT_ID", "cid.apps.googleusercontent.com")
os.environ.setdefault("GOOGLE_CLIENT_SECRET", "shh")

import db                                      # noqa: E402
import web                                     # noqa: E402

assert not db.has_remote_db(), "this suite must never run against a real database"
fails = []


def check(label, ok, extra=""):
    print("  %s  %s%s" % ("ok " if ok else "FAIL", label, ("  " + str(extra)) if extra else ""))
    if not ok:
        fails.append(label)


TMP = tempfile.mkdtemp(prefix="jm_home_")
web._ROWS_DIR = TMP
web.app.config["TESTING"] = True


def row(i, **over):
    r = {"title": "Data Analyst %d" % i, "company": "Employer %d" % i, "location": "Boston, MA",
         "remote": False, "loc_metro": "", "closed": False, "visa_likely": "h1b",
         "sponsor_jd": "", "agency": False, "level": "", "category": "data",
         "date": "2026-11-%02d" % (1 + i % 28), "date_trusted": True, "salary_label": "",
         "strength": "", "logo": "", "logo_ar": 1, "logo_mono": False,
         "url": "https://jobs.example.com/%d" % i}
    r.update(over)
    return r


print("\nwhich postings")
rows = [row(i) for i in range(web._HOME_JOBS_N + 14)]
rows += [row(100, closed=True, date="2026-12-30"), row(101, visa_likely="", date="2026-12-30"),
         row(102, sponsor_jd="blocked", date="2026-12-30"), row(103, agency=True, date="2026-12-30"),
         row(104, level="senior", date="2026-12-30"), row(105, category="healthcare", date="2026-12-30"),
         row(106, location="ADVENTHEALTH CENTRAL TEXAS", date="2026-12-30"),
         row(107, location="Boston-MA", date="2026-12-30"),
         row(108, location="USA, NC, Cary", date="2026-12-30"),
         row(109, location="Virtual, OR", date="2026-12-30"),
         row(110, title="T" * 60, date="2026-12-30"),
         row(111, company="Employer 0", date="2026-12-29")]
pick = web._home_pick(rows)
names = [j["company"] for j in pick]
check("picks %d" % web._HOME_JOBS_N, len(pick) == web._HOME_JOBS_N, len(pick))
check("closed, no-verdict, blocked, agency, senior, off-field and bad places all left out",
      not any(n in names for n in ("Employer %d" % k for k in range(100, 111))), names[:6])
check("one posting per employer", len(set(n.lower() for n in names)) == len(names))
check("the employer's NEWEST posting is the one kept",
      pick[0]["company"] == "Employer 0" and pick[0]["title"] == "Data Analyst 111", pick[0])
check("newest first", [j["date"] for j in pick] == sorted((j["date"] for j in pick), reverse=True))
unpadded = web._home_pick([row(1, date="2026-9-9"), row(2, date="2026-12-04")], n=2)
check("dates are compared as dates, not text", [j["company"] for j in unpadded]
      == ["Employer 2", "Employer 1"], [j["company"] for j in unpadded])
check("a clean metro stands in for a messy raw place",
      web._home_place(row(1, location="USA, NC, Cary", loc_metro="Raleigh-Durham, NC"))
      == "Raleigh-Durham, NC")
check("remote reads Remote", web._home_place(row(1, remote=True, location="Anywhere")) == "Remote")
check("each pick carries the posting's link", pick[0]["url"].startswith("https://jobs.example.com/"))

print("\nwhat the dates say")
now = dt.datetime(2026, 12, 4, 20, 0, tzinfo=dt.timezone.utc)
for s, trusted, want in (("2026-12-04 17:00", False, "3h ago"), ("2026-12-04 19:40", False, "Just now"),
                         ("2026-12-04", True, "Posted today"), ("2026-12-03", True, "Posted yesterday"),
                         ("2026-12-01", True, "Posted 3d ago"), ("2026-11-20", True, "Posted 2w ago"),
                         ("2026-12-02 09:00", False, "2d ago"), ("2026-9-9", True, "Posted 2mo ago"),
                         ("2026-12-04 21:00", False, "Just now"), ("garbage", True, "")):
    got = web._age_label(s, trusted, now)
    check("%r (%s) reads %r" % (s, "stated" if trusted else "our stamp", want), got == want, got)
check("our own scrape stamp never says Posted",
      not web._age_label("2026-12-04 17:00", False, now).startswith("Posted"))

print("\nthe saved file")
path = os.path.join(TMP, web._HOME_JOBS_FILE)
check("no file: the pages get nothing and use the examples", web.home_jobs() == [])
web._home_jobs_write(rows[:5])
check("a pick too short to fill the wall is not written", not os.path.exists(path))
web._home_jobs_write(rows)
check("a full pick is written", os.path.exists(path))
got = web.home_jobs()
check("and read back with an age on each", len(got) == web._HOME_JOBS_N and all("age" in j for j in got))
mt = os.stat(path).st_mtime_ns
web._home_jobs_write(rows)
check("an unchanged pick is not rewritten", os.stat(path).st_mtime_ns == mt)
check("the file is not a row file, so /reload leaves it standing",
      not web._rows_stale(web._HOME_JOBS_FILE))
with open(path, "w", encoding="utf-8") as fh:
    fh.write("{not json")
check("a corrupt file reads as none, not as an error", web.home_jobs() == [])
web._home_jobs_write(rows)

print("\nwritten where the feed's own rows are written")
# Through the real _base_rows, with _build_row standing in so these hand-made rows come out as
# themselves. /warm passes persist=True; a request served from the row file passes nothing.
_real_build = web._build_row
web._build_row = lambda j, score: dict(j, score=score)
web._jd_blocked_hosts, web._repost_clusters = set(), {}
try:
    web._jobs_cache.update(rows=rows, at=10 ** 12, fp=(len(rows), "hometest"))
    web._base_rows_cache.update(fp=None, sig=None, rows=None, by_url=None, persisted=None)
    os.remove(path)
    web._base_rows(persist=True)
    check("/warm's build writes the pick", os.path.exists(path))
    os.remove(path)
    web._base_rows(persist=True)
    check("a later /warm restores a missing pick from rows already in memory", os.path.exists(path))
    os.remove(path)
    web._base_rows_cache.update(fp=None, sig=None, rows=None, by_url=None, persisted=None)
    web._base_rows()
    check("a request served from the row file does not write it", not os.path.exists(path))
finally:
    web._build_row = _real_build
web._home_jobs_write(rows)

print("\nthe field")
# The layout is a committed file (scripts/build_home_field.py). What it must hold is what the
# owner asked for: the panel covered, no lanes, nothing buried, and the same file everywhere.
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))
import build_home_field as BF                  # noqa: E402

L = web._wall_layout()
spots = L["cards"]
with open(BF.OUT, encoding="utf-8") as fh:
    on_disk = fh.read()
fresh = BF.build()
check("static/home_field.json is what the builder makes (else: python scripts/build_home_field.py)",
      on_disk == json.dumps(fresh, separators=(",", ":"), sort_keys=True) + "\n")
check("the page reads that file", L == fresh)
check("the builder finds nothing wrong with it", not BF.problems(L), BF.problems(L))
check("never more spots than jobs in a pick, so a full pick shows no job twice",
      len(spots) <= web._HOME_JOBS_N, (len(spots), web._HOME_JOBS_N))
rects = [(c["x"], c["y"], c["w"], c["h"], c["k"]) for c in spots]
occ, _nx, _ny = BF._grid(rects)
view = [r[3:700 // BF.CELL] for r in occ[:BF.H // BF.CELL]]     # what a laptop's panel shows
cover = sum(sum(r) for r in view) / (len(view) * len(view[0]))
check("the part every screen shows is covered (owner: 'cover the entire page')", cover >= .8,
      round(cover, 2))
hole = BF.biggest_hole(rects)[0]
check("no empty patch wider than half a card", hole <= BF.MAX_PATCH, hole)
check("all four sizes are on the field", {c["k"] for c in spots} == {"s", "m", "l", "c"})
check("cards tilt both ways, so no edge lines up",
      min(c["r"] for c in spots) < -.5 and max(c["r"] for c in spots) > .5)
check("no lanes: cards start at many different places across",
      len({c["x"] // 40 for c in spots}) >= 12, sorted({c["x"] // 40 for c in spots}))
check("no two cards on the same layer, so every overlap has a card on top",
      len({c["z"] for c in spots}) == len(spots))
check("spots run top to bottom, so the keyboard meets them in reading order",
      [c["y"] for c in spots] == sorted(c["y"] for c in spots))
check("a bob never carries a card further than the builder allows",
      max(max(abs(c["bx"]), abs(c["by"])) for c in spots) <= BF.BOB)
_real_file = web._WALL_FILE
try:
    web._WALL_FILE = os.path.join(TMP, "no_such_field.json")
    check("no field file: an empty field, not an error", web._wall_layout()["cards"] == [])
    with open(web._WALL_FILE, "w", encoding="utf-8") as fh:
        fh.write("{not json")
    check("a corrupt field file: the same", web._wall_layout()["cards"] == [])
    check("and the home page still renders", web.app.test_client().get("/").status_code == 200)
finally:
    web._WALL_FILE = _real_file
    web._wall_memo.update(stat=None, field=None)
check("the real file reads again once it is back", web._wall_layout() == fresh)

print("\nthe page reads, it never builds")
calls = []
_real_base, _real_write = web._base_rows, web._home_jobs_write
web._base_rows = lambda *a, **k: calls.append("base") or []
web._home_jobs_write = lambda *a, **k: calls.append("write")
try:
    c = web.app.test_client()
    home = c.get("/").data.decode("utf-8")
    login = c.get("/login").data.decode("utf-8")
finally:
    web._base_rows, web._home_jobs_write = _real_base, _real_write
check("rendering the home and sign-in pages builds no rows and writes nothing", calls == [], calls)

print("\nwhere a click goes")
cards = re.findall(r'<a class="jcard" href="([^"]+)"', home)
check("every real card is a link (two drawings of each, for the loop)",
      len(cards) == 2 * len(spots), len(cards))
with web.app.test_request_context():
    want = web.url_for("signup", next=web.url_for("job_page", u=got[0]["url"]))
check("a card opens sign-up carrying its own job", want.replace("&", "&amp;") in home
      or want in home, want)
check("the second drawing is skipped by keyboard and screen reader",
      home.count('tabindex="-1" aria-hidden="true"') == len(spots))
compact = sum(c["k"] == "c" for c in spots)
check("a compact card leaves out the place and pay line, and only a compact one does",
      home.count('class="jc-facts"') == 2 * (len(spots) - compact), compact)
check("real jobs carry no label under the field (owner: remove 'Latest jobs')",
      'class="jw-bar"' not in home and "Latest jobs<" not in home)
check("no Pause button (owner's call): hover, focus and reduced motion stop it instead",
      "jw-pause" not in home and "Pause" not in home)
check("the sign-in page shows the field standing still: one drawing, no links",
      'class="jwall is-still"' in login and '<a class="jcard"' not in login
      and login.count('class="jtile"') == 1 and home.count('class="jtile"') == 2)

os.remove(path)
web._home_jobs_memo.update(stat=None, jobs=[])
home = web.app.test_client().get("/").data.decode("utf-8")
check("no file: the examples stand in and say so", 'jw-note">Example jobs<' in home)
check("an example card leads only to sign-up, never to a job",
      '/job?' not in home and '<a class="jcard" href="/signup">' in home)
check("the nine examples repeat until every spot holds one",
      home.count('class="jfloat ') == 2 * len(spots), home.count('class="jfloat '))

print("\n%s" % ("All home-jobs checks passed." if not fails else "%d FAILED: %s" % (len(fails), fails)))
sys.exit(1 if fails else 0)
