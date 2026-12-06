"""Offline regressions for scraper.home_state: bare campus names on single-state boards."""
import unittest

import scraper
from scraper import home_state

VCU = "https://careers.pageuppeople.com/1212/cw/en-us/listing/"
MIZZOU = "https://erecruit.umsystem.edu/psc/tamext/COLUM/HRMS/c/HRS_HRAM_FL.HRS_CG_SEARCH_FL.GBL?SiteId=6"


def rows(*locs):
    return [{"title": "Data Analyst", "location": loc} for loc in locs]


class HomeState(unittest.TestCase):
    def test_bare_campus_gains_its_state_and_then_passes_the_us_filter(self):
        r = rows("VCU Main Campus", "MCV Main Campus")
        self.assertFalse(scraper.is_us_location(r[0]["location"]))     # the bug being fixed
        self.assertEqual(home_state.apply(VCU, r), 2)
        self.assertEqual([x["location"] for x in r], ["VCU Main Campus, VA", "MCV Main Campus, VA"])
        self.assertTrue(all(scraper.is_us_location(x["location"]) for x in r))

    def test_a_listed_state_is_never_rewritten(self):
        r = rows("Richmond, VA", "Columbia, MO", "Remote, United States")
        self.assertEqual(home_state.apply(VCU, r), 0)
        self.assertEqual([x["location"] for x in r],
                         ["Richmond, VA", "Columbia, MO", "Remote, United States"])

    def test_a_foreign_place_stays_foreign(self):
        r = rows("VCU Qatar", "Doha, Qatar", "Temple Rome", "London")
        home_state.apply(VCU, r)
        self.assertEqual([x["location"] for x in r], ["VCU Qatar", "Doha, Qatar", "Temple Rome", "London"])
        self.assertFalse(any(scraper.is_us_location(x["location"]) for x in r))

    def test_a_blank_location_stays_blank(self):
        r = rows("", "   ")
        self.assertEqual(home_state.apply(VCU, r), 0)
        self.assertEqual([x["location"] for x in r], ["", "   "])

    def test_an_unlisted_board_is_untouched(self):
        r = rows("Main Campus")
        self.assertEqual(home_state.apply("https://careers.pageuppeople.com/9999/cw/en-us/listing/", r), 0)
        self.assertEqual(r[0]["location"], "Main Campus")

    def test_the_missouri_system_resolves_by_host_and_the_tenant_prefix_does_not_leak(self):
        self.assertEqual(home_state.state_for(MIZZOU), "MO")
        self.assertEqual(home_state.state_for(VCU), "VA")
        self.assertIsNone(home_state.state_for("https://careers.pageuppeople.com/1213/cw/en-us/listing/"))
        self.assertIsNone(home_state.state_for(""))
        self.assertIsNone(home_state.state_for(None))

    def test_every_listed_prefix_is_https_and_a_real_state(self):
        for prefix, state in home_state.HOME_STATE:
            self.assertTrue(prefix.startswith("https://"), prefix)
            self.assertIn(state, scraper.US_STATE_ABBR, prefix)


if __name__ == "__main__":
    unittest.main()
