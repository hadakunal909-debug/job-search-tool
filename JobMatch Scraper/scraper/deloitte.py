"""Deloitte US (apply.deloitte.com) posting descriptions.

The generic page reader returns nothing for these pages because each one embeds TWO
JobPosting JSON-LD records -- an internal-title copy keyed by the requisition id and an
SEO copy with the public title -- and ``core.page_jobposting`` rightly calls two different
records ambiguous. The posting itself is server-rendered, though: the last
``article--details`` block holds every section (summary, work you'll do, qualifications,
benefits) as visible text. The record is accepted only when the page's own requisition id
(the trailing number in the URL) appears in the page's identifier.
"""
import re
from urllib.parse import urlparse

from bs4 import BeautifulSoup

_ID_RE = re.compile(r"/careers/JobDetail/(?:[^/]+/)?(\d+)/?$")


def extract(html, url):
    """(description, date) from one posting page, or ('', '') when it is not that posting."""
    m = _ID_RE.search(urlparse(url).path or "")
    if not m:
        return "", ""
    soup = BeautifulSoup(html, "lxml")
    blocks = [a for a in soup.select("article.article--details")
              if a.select_one(".article__view")]
    if not blocks:
        return "", ""
    import core
    text = core._soup_text(blocks[-1]).strip()
    if m.group(1) not in soup.get_text(" ", strip=True)[:600]:
        return "", ""                        # the title bar names the requisition id
    # datePosted is deliberately not returned: on this site it reads 2026-05-21 for many
    # postings seen weeks apart, so it is a refresh stamp, not a posting date.
    return text, ""


def detail_jd(url):
    import scraper
    r = scraper._safe_get(url, timeout=25)
    if r.status_code != 200:
        return "", ""
    return extract(r.text, url)
