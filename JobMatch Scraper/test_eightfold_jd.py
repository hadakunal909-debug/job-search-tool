"""Eightfold per-posting descriptions: id guard, domain discovery, wrong-posting refusal."""
import unittest
from unittest.mock import Mock, patch

from scraper import eightfold_jd as ef

URL = "https://explore.jobs.netflix.net/careers/job/790319332434"


def resp(status=200, text="", data=None):
    m = Mock(status_code=status, text=text)
    m.json.return_value = data
    return m


class EightfoldJdTests(unittest.TestCase):
    def test_only_numeric_careers_job_paths_qualify(self):
        self.assertTrue(ef.is_eightfold_url(URL))
        self.assertFalse(ef.is_eightfold_url("https://x.com/careers/job/123"))
        self.assertFalse(ef.is_eightfold_url("https://x.com/careers/search"))

    def test_domain_comes_from_page_before_host_guess(self):
        d = ef._domains("explore.jobs.netflix.net", '<a href="/c?domain=netflix.com">')
        self.assertEqual(d[0], "netflix.com")
        self.assertIn("netflix.net", d)
        self.assertEqual(ef._domains("symetra.eightfold.ai", "")[0], "symetra.com")

    def test_payload_for_another_posting_is_refused(self):
        self.assertEqual(ef.extract({"id": "1", "job_description": "<p>x</p>"}, "2"), "")
        self.assertEqual(ef.extract({"id": 790319332434, "job_description": "<p>Hello</p>"},
                                    "790319332434"), "Hello")

    def test_wrong_domain_404_then_right_domain_reads(self):
        calls = []

        def fake(url, **kw):
            if "/api/" not in url:
                return resp(200, "domain=netflix.com")
            calls.append(kw["params"]["domain"])
            if kw["params"]["domain"] == "netflix.com":
                return resp(200, data={"id": "790319332434", "job_description": "<p>Real text</p>"})
            return resp(404)
        with patch("scraper._safe_get", side_effect=fake):
            self.assertEqual(ef.detail_jd(URL), ("Real text", ""))
        self.assertEqual(calls, ["netflix.com"])


if __name__ == "__main__":
    unittest.main()
