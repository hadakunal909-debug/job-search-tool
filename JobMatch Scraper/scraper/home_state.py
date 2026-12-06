"""The state a single-state board sits in, for postings that name only a campus or a city.

WHY THIS EXISTS. is_us_location() keeps a place only when something in the string says US: a state
code, a state name, "United States". A university board that publishes "VCU Main Campus", "Columbia"
or "Twin Cities" says none of those, so every posting on it reads as non-US and the sweep drops it
as "non-US location" -- measured 2026-12-06 on the boards adopted that night: VCU kept 10 roles by
title and 0 after the location filter, Case Western 5 -> 0, University of Missouri-Columbia 19 -> 0,
Missouri S&T 7 -> 0. The failure looks identical to the employer not hiring.

The fix is knowledge only the board owner has: this host is one state. A bare place on it gets
that state appended ("Columbia" -> "Columbia, MO") and the normal filter then decides. It is
deliberately narrow:

  * keyed by board URL prefix, so adding a board elsewhere changes nothing;
  * touches a location only when is_us_location() already rejects it, it is a single bare name
    (no comma: "Doha, Qatar" is a city plus a country, not a campus) and it names no foreign
    place -- "VCU Qatar" stays foreign, a blank location stays blank (kept, as everywhere);
  * a place that already names a US state is never rewritten.
"""
import re

# The abroad campuses these universities run, which scraper.NON_US does not list. A bare "VCU Qatar"
# or "Temple Rome" would otherwise read as a campus of the home state.
_ABROAD = re.compile(r"\b(?:qatar|doha|rome|italy|tokyo|japan)\b")

# board URL prefix -> USPS state code. Longest prefix wins, so a tenant path can be listed
# before its host. Add a board only when EVERY posting on it is in that one state.
HOME_STATE = (
    ("https://careers.pageuppeople.com/1212/", "VA"),   # Virginia Commonwealth University
    ("https://employment.case.edu/", "OH"),              # Case Western Reserve University
    ("https://erecruit.umsystem.edu/", "MO"),            # University of Missouri system, 4 campuses
    ("https://hr.myu.umn.edu/", "MN"),                   # University of Minnesota
    ("https://jobs.hr.uconn.edu/", "CT"),                # University of Connecticut
    ("https://temple.taleo.net/", "PA"),                 # Temple University
)


def state_for(board_url):
    """The state code for a board URL, or None when the board is not single-state-listed."""
    url = (board_url or "").strip().lower()
    best = None
    for prefix, state in HOME_STATE:
        if url.startswith(prefix.lower()) and (best is None or len(prefix) > len(best[0])):
            best = (prefix, state)
    return best[1] if best else None


def apply(board_url, rows):
    """Append the board's state to every bare-place location in `rows`, in place. Returns the
    number of rows changed (0 for a board that is not listed)."""
    state = state_for(board_url)
    if not state or not rows:
        return 0
    import scraper                                  # lazy: scraper/__init__ imports this module
    changed = 0
    for row in rows:
        loc = (row.get("location") or "").strip()
        if not loc or scraper.is_us_location(loc):
            continue
        low = scraper._fold(loc)
        if "," in loc or scraper._NON_US_RE.search(low) or _ABROAD.search(low):
            continue
        row["location"] = "%s, %s" % (loc.rstrip(", "), state)
        changed += 1
    return changed
