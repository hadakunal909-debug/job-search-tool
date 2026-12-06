"""Eightfold posting descriptions, one posting at a time.

The list endpoint carries no description and the generic page reader does not get one out of
the SPA, so every posting on an Eightfold tenant outside the boards that happen to answer
JSON-LD was stranded without text. The per-posting endpoint does carry it:

    GET https://<host>/api/apply/v2/jobs/<id>?domain=<employer domain>

``domain`` is required, and a wrong one is a 404 -- ``jobs.worley.com`` and
``explore.jobs.netflix.net`` are not their own domains. The stored URL does not carry it, but
the posting page's own links do (``...?domain=netflix.com``), so it is read from there, and
only then guessed from the host.
"""
import re
from urllib.parse import urlparse

_ID_RE = re.compile(r"^/careers/job/(\d{9,})/?$")
_DOMAIN_RE = re.compile(r"(?:domain|microsite)=([A-Za-z0-9.-]+\.[A-Za-z]{2,})")


def posting_id(url):
    m = _ID_RE.match(urlparse(url).path or "")
    return m.group(1) if m else ""


def is_eightfold_url(url):
    return bool(posting_id(url))


def _domains(host, page_html):
    seen = []
    for d in _DOMAIN_RE.findall(page_html or ""):
        if d.lower() not in seen:
            seen.append(d.lower())
    labels = host.split(".")
    if host.endswith(".eightfold.ai"):
        seen.append(labels[0] + ".com")
    elif len(labels) > 2:
        seen.append(".".join(labels[-2:]))
    return seen


def extract(payload, pid):
    """Description text from an apply/v2 response, only if it is for THIS posting."""
    import core
    if not isinstance(payload, dict) or str(payload.get("id")) != str(pid):
        return ""
    return core.html_to_text(payload.get("job_description") or "").strip()


def detail_jd(url):
    import scraper
    pid = posting_id(url)
    host = urlparse(url).hostname or ""
    if not pid:
        return "", ""
    page = scraper._safe_get(url, timeout=25)
    html = page.text if page.status_code == 200 else ""
    for dom in _domains(host, html)[:3]:
        r = scraper._safe_get("https://%s/api/apply/v2/jobs/%s" % (host, pid), timeout=25,
                              params={"domain": dom})
        if r.status_code != 200:
            continue
        try:
            text = extract(r.json(), pid)
        except ValueError:
            continue
        if text:
            return text, ""
    return "", ""
