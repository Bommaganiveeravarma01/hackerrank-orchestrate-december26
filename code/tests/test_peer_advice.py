"""Counterfactual benchmarks. Use new IDs and vary a single comparison input."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from peer_advice import peer_review


def report(key, count, event="outbound_click", definition="Paid outbound clicks."):
    return dict(event=event, stage="funnel", reported_on="2026-01-08", report_id=key,
                measurement_definition=definition+" Reporting window 2026-01-01 through 2026-01-07.",
                count=count)


class PeerAdvice(unittest.TestCase):
    def setUp(self):
        scope = dict(scope_id="market", audience="commuters", region="North", channel="feed")
        self.client = dict(ad_id="shop", brand="Local", ad_copy="Shop styles on your route.")
        self.peer = dict(ad_id="example", brand="Other", ad_copy="Browse new arrivals. Get the app.")
        current = dict(delivery_id="delivery_1", scope_id="market", ad_id="shop",
                       impressions=200, clicks=102, delivery_date="2026-01-07",
                       outcome_reports=[report("current", 6)])
        self.source = dict(scope, scope_id="other", delivery_id="delivery_2", ad_id="example",
                           impressions=1000, clicks=200, delivery_date="2026-01-07",
                           outcome_reports=[report("extract", 70)])
        self.bundle = dict(scopes=[scope], deliveries=[current], ads={"shop":self.client},
                           peer_deliveries=[self.source], peer_ads={"example":self.peer},
                           request={"question":"Use delivery_2 as the reference extract."})
        self.result = dict(allocations=[dict(ad_variant_id="shop", scope=scope)])

    def review(self):
        return peer_review(self.bundle, self.result)

    def test_matched_rate_uses_reported_event_and_funded_ad(self):
        p = self.review()
        self.assertIn("7.00%", p["summary"])
        self.assertIn("3.00%", p["summary"])
        self.assertIn("window match", p["summary"])
        refs = {r["source_id"]:r["detail"] for r in p["refs"]}
        self.assertIn("70 outbound clicks from 1,000 impressions", refs["extract"])
        self.assertIn("6 outbound clicks from 200 impressions", refs["current"])
        idea, = p["creative"]
        self.assertEqual(idea["ad_variant_id"], "shop")
        self.assertEqual(idea["source_ids"], ["example", "shop"])
        self.assertIn("Browse new arrivals.", idea["reference"])

    def test_reference_owner_and_creative_owner_differ(self):
        self.bundle["deliveries"].append(dict(self.source, ad_id="archive", scope_id="market"))
        self.bundle["peer_deliveries"] = [dict(self.source, delivery_id="delivery_4")]
        note = self.review()["summary"]
        self.assertIn("delivery_2 is from the client archive", note)
        self.assertIn("Other only for creative inspiration", note)
        self.assertIn("directional benchmark", note)

    def test_brand_with_apostrophe(self):
        self.peer["brand"] = "Brewin’"
        self.assertNotIn("’’", self.review()["summary"])

    def test_window_and_event_mismatch(self):
        r = report("wide", 90, "engagement_interaction", "All interactions including reactions.")
        r["measurement_definition"] = r["measurement_definition"].replace("01-07", "01-14")
        self.source["outcome_reports"] = [r]
        summary = self.review()["summary"]
        self.assertIn("14 days", summary)
        self.assertIn("reactions", summary)
        self.assertIn("cannot set", summary)

    def test_same_length_different_dates_or_device(self):
        r = self.source["outcome_reports"][0]
        r["measurement_definition"] = r["measurement_definition"].replace("2026-01", "2025-12")
        self.assertIn("different period", self.review()["summary"])
        self.source["outcome_reports"] = [report("extract", 70)]
        self.source["device"] = "desktop"
        self.assertIn("different audience or placement", self.review()["summary"])

    def test_partial_archive_uses_actual_landing_sessions(self):
        self.source["outcome_reports"] = [
            report("engaged", 3, "landing_engaged_session", "Engaged sessions."),
            report("sessions", 60, "landing_page_session", "Final day incomplete.")]
        self.bundle["deliveries"].append(self.source)
        self.bundle["peer_deliveries"] = []
        self.bundle["peer_ads"] = {}
        p = self.review()
        self.assertIn("5.00%", p["summary"])
        self.assertIn("incomplete", p["summary"])
        self.assertIn("sessions", {r["source_id"] for r in p["refs"]})
        self.assertFalse(p["creative"])

    def test_separate_incentives_and_future_test(self):
        self.bundle["request"]["question"] = "Consider a delivery message."
        self.peer["ad_copy"] = "Up to 20% off! Free delivery."
        self.result["comparisons"] = [dict(status="proposed", ad_variant_id="shop",
                                            proposed_change="Check delivery eligibility.")]
        p = self.review()
        self.assertIn("cannot isolate", p["summary"])
        self.assertEqual(p["creative"][0]["proposed_change"], "Check delivery eligibility.")

    def test_unrelated_request_and_no_funded_delivery(self):
        self.result["allocations"] = []
        self.assertEqual(self.review(), {})
        self.assertEqual(peer_review({"request":{"question":"What should we fund?"}}, {}), {})
