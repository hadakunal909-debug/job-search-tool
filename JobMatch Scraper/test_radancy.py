"""Public Radancy pagination: complete, partial, duplicate and fallback responses."""
import unittest
from unittest.mock import patch
from types import SimpleNamespace
import scraper
from scraper import radancy


URL = "https://jobs.example.com/search-jobs"


def html(page, ids, pages=2, total=2):
    return ('<section id="search-results" data-total-pages="%d" data-current-page="%d" '
            'data-total-job-results="%d" data-search-results-module-name="Search Results" '
            'data-ajax-url="/search-jobs/results"><ul id="search-results-list">%s</ul></section>' %
            (pages, page, total, ''.join('<li><a href="/job/city/engineer/1/%s"><h2>Engineer %s</h2>'
             '<span class="job-location">Austin, Texas</span></a></li>' % (i, i) for i in ids)))


class Response:
    url = URL
    def __init__(self, text="", payload=None):
        self.text, self.payload = text, payload
    def json(self):
        if self.payload is None:
            raise ValueError("not JSON")
        return self.payload


class RadancyTests(unittest.TestCase):
    def test_linked_listing_is_fingerprinted_once(self):
        page = SimpleNamespace(status_code=200, url='https://example.com/careers',
                               text='<a href="/search-jobs">Jobs</a>' * 5)
        with patch.object(scraper, '_safe_get', return_value=page), patch.object(scraper, 'detect_radancy', return_value=None) as detect:
            self.assertIsNone(scraper.detect_linked_ats(page.url))
        detect.assert_called_once_with('https://example.com/search-jobs')

    def test_complete_pagination_deduplicates_first_page(self):
        responses = [Response(html(1, [1])), Response(payload={"results": html(1, [1])}),
                     Response(payload={"results": html(2, [2])})]
        with patch.object(radancy, "_get", side_effect=responses):
            rows = radancy.scrape_radancy(URL)
        self.assertTrue(rows.complete)
        self.assertEqual([r["title"] for r in rows], ["Engineer 1", "Engineer 2"])

    def test_later_failure_retains_jobs_and_marks_incomplete(self):
        with patch.object(radancy, "_get", side_effect=[Response(html(1, [1])), Response(payload={"results": html(1, [1])}), RuntimeError("403")]), patch("scraper.note_truncation"):
            rows = radancy.scrape_radancy(URL)
        self.assertFalse(rows.complete)
        self.assertEqual(len(rows), 1)
        self.assertIn("page 2", rows.reason)

    def test_heading_wrapped_job_links_paginate_and_keep_locations(self):
        def heading_page(page, job_id):
            original = html(page, [job_id])
            return original.replace(
                '<a href="/job/city/engineer/1/%s"><h2>Engineer %s</h2>' % (job_id, job_id),
                '<h2><a class="search-results-list__job-link" '
                'href="/job/city/engineer/1/%s">Engineer %s</a></h2>' % (job_id, job_id),
            ).replace('</span></a>', '</span>')

        first, second = heading_page(1, 1), heading_page(2, 2)
        responses = [Response(first), Response(payload={"results": first}),
                     Response(payload={"results": second})]
        with patch.object(radancy, "_get", side_effect=responses):
            rows = radancy.scrape_radancy(URL)
        self.assertTrue(rows.complete)
        self.assertEqual([r["title"] for r in rows], ["Engineer 1", "Engineer 2"])
        self.assertEqual([r["location"] for r in rows], ["Austin, Texas"] * 2)

        with patch.object(radancy, "_get", side_effect=[
            Response(first), Response(payload={"results": first}), RuntimeError("403")
        ]), patch("scraper.note_truncation"):
            partial = radancy.scrape_radancy(URL)
        self.assertFalse(partial.complete)
        self.assertEqual(len(partial), 1)
        self.assertIn("page 2", partial.reason)

    def test_link_is_the_title_inside_a_card_div_that_holds_the_location(self):
        # Barclays: <div class="list-item"><a class="job-title--link"><strong>Title</strong></a>
        # <div class="job-location">..</div></div> -- no heading, no <li>. This shape returned 0 rows.
        def card(i, place):
            return ('<div class="list-item"><a class="headline-3 job-title--link" data-job-id="%d" '
                    'href="/job/city/engineer/13015/%d"><strong>Engineer %d</strong></a>'
                    '<div class="job-location"> %s</div></div>' % (i, i, i, place))
        page = ('<section id="search-results" data-total-pages="1" data-current-page="1" '
                'data-total-job-results="2" data-search-results-module-name="Search Results" '
                'data-ajax-url="/search-jobs/results"><div id="search-results-list">%s%s</div>'
                '</section>' % (card(1, "Whippany, New Jersey, United States"),
                                card(2, "Pune, India")))
        rows = radancy._rows(radancy.BeautifulSoup(page, "html.parser"), URL)
        self.assertEqual([(r["title"], r["location"]) for r in rows],
                         [("Engineer 1", "Whippany, New Jersey, United States"),
                          ("Engineer 2", "Pune, India")])

    def test_a_bare_link_list_never_borrows_the_first_location(self):
        # Two job links share one parent: that parent cannot speak for either of them.
        page = ('<section id="search-results" data-total-pages="1" data-current-page="1" '
                'data-total-job-results="2" data-search-results-module-name="Search Results" '
                'data-ajax-url="/search-jobs/results"><div id="search-results-list">'
                '<a class="job-title--link" href="/job/a/x/1/1">Engineer 1</a>'
                '<a class="job-title--link" href="/job/a/x/1/2">Engineer 2</a>'
                '<div class="job-location">Austin, Texas</div></div></section>')
        rows = radancy._rows(radancy.BeautifulSoup(page, "html.parser"), URL)
        self.assertEqual([r["location"] for r in rows], ["", ""])

    def test_wrong_page_cannot_claim_completeness(self):
        with patch.object(radancy, "_get", side_effect=[Response(html(1, [1])), Response(payload={"results": html(1, [1])}), Response(payload={"results": html(1, [2])})]), patch("scraper.note_truncation"):
            rows = radancy.scrape_radancy(URL)
        self.assertFalse(rows.complete)
        self.assertEqual(len(rows), 1)

    def test_ajax_failure_falls_back_to_public_page(self):
        with patch.object(radancy, "_get", side_effect=[Response(html(1, [1])), RuntimeError("no AJAX"), Response(html(2, [2]))]):
            rows = radancy.scrape_radancy(URL)
        self.assertTrue(rows.complete)
        self.assertEqual(len(rows), 2)


if __name__ == "__main__":
    unittest.main()
