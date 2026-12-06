"""Deloitte detail pages: two JobPosting records on one page must not blank the description."""
import unittest
from unittest.mock import Mock, patch

from scraper import deloitte

URL = "https://apply.deloitte.com/en_US/careers/JobDetail/377433"
PAGE = """<html><body><h2>Senior Consultant - 377433</h2>
<script type="application/ld+json">{"@type":"JobPosting","title":"A","description":"x"}</script>
<script type="application/ld+json">{"@type":"JobPosting","title":"B","description":"y"}</script>
<article class="article article--details"><div class="article__header">hdr</div></article>
<article class="article article--details"><div class="article__view">
<h3>Position Summary</h3><p>Lead audit remediation.</p><h3>Qualifications</h3><p>Five years.</p>
</div></article></body></html>"""


class DeloitteTests(unittest.TestCase):
    def test_reads_visible_sections_despite_two_jsonld_records(self):
        text, date = deloitte.extract(PAGE, URL)
        self.assertIn("Position Summary", text)
        self.assertIn("Five years.", text)
        self.assertEqual(date, "")

    def test_page_for_another_requisition_is_refused(self):
        self.assertEqual(deloitte.extract(PAGE, URL.replace("377433", "111111")), ("", ""))

    def test_non_posting_url_is_refused(self):
        self.assertEqual(deloitte.extract(PAGE, "https://apply.deloitte.com/en_US/careers/Home"), ("", ""))

    def test_http_error_returns_nothing(self):
        with patch("scraper._safe_get", return_value=Mock(status_code=404, text=PAGE)):
            self.assertEqual(deloitte.detail_jd(URL), ("", ""))


if __name__ == "__main__":
    unittest.main()
