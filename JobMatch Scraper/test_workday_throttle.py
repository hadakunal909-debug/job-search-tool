"""Offline tests for the per-data-centre Workday throttle (scraper._WorkdayThrottle).

Why it exists: from mid-November 2026 Workday answered 429 to 300-500 of our 664 Workday boards
on every GitHub Actions run, per DATA CENTRE (wd1/wd3/wd5 failing, wd12/wd108 never). The gate
turns a 429 into a wait instead of a failed board. These tests drive it with a fake session, so
they need no network and no Workday.

    python test_workday_throttle.py
"""
import os
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("EV_OFF", "1")

import scraper  # noqa: E402

FAILS = []


def check(cond, msg):
    print(("  ok   " if cond else "  FAIL ") + msg)
    if not cond:
        FAILS.append(msg)


class Resp:
    def __init__(self, status):
        self.status_code = status


class FakeSession:
    """Answers from a script of status codes; records peak concurrency per call."""

    def __init__(self, statuses, delay=0.0):
        self.statuses = list(statuses)
        self.delay = delay
        self.lock = threading.Lock()
        self.inflight = 0
        self.peak = 0
        self.calls = 0

    def request(self, method, url, **kw):
        with self.lock:
            self.inflight += 1
            self.peak = max(self.peak, self.inflight)
            self.calls += 1
            st = self.statuses.pop(0) if self.statuses else 200
        try:
            if self.delay:
                time.sleep(self.delay)
            return Resp(st)
        finally:
            with self.lock:
                self.inflight -= 1


def fast(t, **kw):
    t.cool_base, t.cool_max = 0.05, 0.2
    return t


print("DC parsing")
check(scraper._workday_dc("abb.wd3.myworkdayjobs.com") == "wd3", "tenant host -> wd3")
check(scraper._workday_dc("wd5.myworkdaysite.com") == "wd5", "myworkdaysite host -> wd5")
check(scraper._workday_dc("job-boards.greenhouse.io") == "", "non-Workday host -> ''")
check(scraper._workday_dc("evil-myworkdayjobs.com") == "", "look-alike domain is not Workday")
check(scraper._workday_dc("myworkdayjobs.com.evil.io") == "", "Workday name as a subdomain is not Workday")

print("a 429 is a wait, not a failure")
t = fast(scraper._WorkdayThrottle(start=4, lo=1, hi=8, budget_min=0))
s = FakeSession([429, 429, 200])
r = t.request("wd1", s, "POST", "https://x.wd1.myworkdayjobs.com/wday/cxs/x/y/jobs")
check(r.status_code == 200, "request retried through two 429s and returned the 200")
check(s.calls == 3, "exactly three sends (%d)" % s.calls)
st = t.dcs["wd1"]
check(st["r429"] == 2, "two 429s counted")
check(st["limit"] < 4, "limit dropped after a 429 (now %d)" % st["limit"])

print("one cooldown window halves ONCE, however many in-flight requests hit 429")
t = fast(scraper._WorkdayThrottle(start=8, lo=1, hi=8, budget_min=0))
t.cool_base = 0.5
st = t._state("wd5")
for _ in range(4):
    t._acquire("wd5")
for _ in range(4):
    t._release("wd5", 429)
check(st["limit"] == 4, "8 -> 4 on a burst of four 429s (got %d)" % st["limit"])

print("the limit is per DC: a 429 on wd1 does not slow wd12")
t = fast(scraper._WorkdayThrottle(start=4, lo=1, hi=8, budget_min=0))
t.request("wd1", FakeSession([429, 200]), "GET", "u")
check(t.dcs["wd1"]["limit"] == 2, "wd1 halved to 2")
t.request("wd12", FakeSession([200]), "GET", "u")
check(t.dcs["wd12"]["limit"] == 4, "wd12 untouched at 4")

print("concurrency never exceeds the DC limit")
t = fast(scraper._WorkdayThrottle(start=3, lo=1, hi=3, budget_min=0))
s = FakeSession([], delay=0.03)
ths = [threading.Thread(target=t.request, args=("wd1", s, "GET", "u")) for _ in range(30)]
[x.start() for x in ths]
[x.join() for x in ths]
check(s.peak <= 3, "peak in flight %d <= 3 across 30 threads" % s.peak)
check(s.calls == 30, "all 30 requests sent")

print("successes give slots back, up to the ceiling")
t = fast(scraper._WorkdayThrottle(start=2, lo=1, hi=3, budget_min=0))
s = FakeSession([])
for _ in range(200):
    t.request("wd3", s, "GET", "u")
check(t.dcs["wd3"]["limit"] == 3, "2 -> 3 after a long clean run, capped at hi (got %d)" % t.dcs["wd3"]["limit"])

print("a request still 429 after every try comes back as the 429 response")
t = fast(scraper._WorkdayThrottle(start=4, lo=1, hi=8, budget_min=0))
old = scraper.WORKDAY_429_TRIES
scraper.WORKDAY_429_TRIES = 3
try:
    r = t.request("wd1", FakeSession([429] * 10), "GET", "u")
finally:
    scraper.WORKDAY_429_TRIES = old
check(r.status_code == 429, "returned the 429 (caller records HTTP 429)")
check(t.dcs["wd1"]["limit"] >= 1, "limit never below the floor")

print("the budget refuses new requests instead of holding the run")
t = fast(scraper._WorkdayThrottle(start=4, lo=1, hi=8, budget_min=0.0005))   # 30 ms
t.request("wd1", FakeSession([200]), "GET", "u")
time.sleep(0.06)
try:
    t.request("wd1", FakeSession([200]), "GET", "u")
    check(False, "over-budget request raised")
except scraper.WorkdayBudgetSpent:
    check(True, "over-budget request raised WorkdayBudgetSpent")
check(t.dcs["wd1"]["refused"] == 1, "refusal counted for the report")
check("wd1" in t.report(), "report names the DC")

print("SESSION routes Workday hosts through the gate and nothing else")
calls = []


class Spy:
    def request(self, dc, session, method, url, **kw):
        calls.append((dc, url))
        return Resp(200)


real = scraper._WD_THROTTLE
scraper._WD_THROTTLE = Spy()
try:
    scraper.SESSION.request("POST", "https://abb.wd3.myworkdayjobs.com/wday/cxs/abb/X/jobs", data="{}")
finally:
    scraper._WD_THROTTLE = real
check(calls and calls[0][0] == "wd3", "a Workday POST went through the throttle as wd3")

if FAILS:
    print("\n%d FAILED" % len(FAILS))
    sys.exit(1)
print("\nall Workday throttle checks passed")
