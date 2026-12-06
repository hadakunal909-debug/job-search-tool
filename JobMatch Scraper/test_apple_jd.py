"""Apple detail pages: description comes from the hydration record for THIS position only."""
import json
import unittest
from unittest.mock import patch

from scraper import apple_jd

URL = "https://jobs.apple.com/en-us/details/200694649/senior-software-engineer"


def page(pid="200694649"):
    data = {"loaderData": {"jobDetails": {"jobsData": {
        "positionId": pid, "jobSummary": "Summary text", "description": "<p>Build things</p>",
        "minimumQualifications": "Five years"}}}}
    inner = json.dumps(json.dumps(data))
    return "<script>window.__staticRouterHydrationData = JSON.parse(%s);</script>" % inner


class AppleJdTests(unittest.TestCase):
    def test_reads_sections_for_matching_position(self):
        text = apple_jd.extract(page(), URL)
        self.assertIn("Summary text", text)
        self.assertIn("Minimum Qualifications\nFive years", text)

    def test_other_position_or_non_detail_url_is_refused(self):
        self.assertEqual(apple_jd.extract(page("111"), URL), "")
        self.assertEqual(apple_jd.extract(page(), "https://jobs.apple.com/en-us/search"), "")

    def test_missing_blob_is_empty(self):
        self.assertEqual(apple_jd.extract("<html></html>", URL), "")


if __name__ == "__main__":
    unittest.main()
