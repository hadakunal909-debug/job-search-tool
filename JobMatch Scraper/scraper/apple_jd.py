"""Apple (jobs.apple.com) posting descriptions from the detail page's hydration blob.

The page is a React Router app and the generic reader sees an empty shell, but the full
posting ships inside ``window.__staticRouterHydrationData`` under
``loaderData.jobDetails.jobsData``. The record is used only when its own ``positionId`` is the
one in the URL.
"""
import re
from urllib.parse import urlparse

_ID_RE = re.compile(r"^/[a-z]{2}-[a-z]{2}/details/(\d+(?:-\d+)?)(?:/|$)")
_FIELDS = (("jobSummary", ""), ("description", "Description"),
           ("responsibilities", "Responsibilities"),
           ("minimumQualifications", "Minimum Qualifications"),
           ("preferredQualifications", "Preferred Qualifications"))


def extract(html, url):
    import core
    import scraper
    m = _ID_RE.match(urlparse(url).path or "")
    if not m:
        return ""
    data = scraper._apple_hydration(html) or {}
    jobs = (((data.get("loaderData") or {}).get("jobDetails") or {}).get("jobsData") or {})
    if not isinstance(jobs, dict):
        return ""
    pid = str(jobs.get("positionId") or jobs.get("jobNumber") or "")
    if not pid or not (m.group(1) == pid or m.group(1).split("-")[0] == pid.split("-")[0]):
        return ""
    parts = []
    for key, label in _FIELDS:
        text = core.html_to_text(str(jobs.get(key) or "")).strip()
        if text:
            parts.append((label + "\n" if label else "") + text)
    return "\n\n".join(parts)


def detail_jd(url):
    import scraper
    r = scraper._safe_get(url, timeout=30)
    return (extract(r.text, url), "") if r.status_code == 200 else ("", "")
