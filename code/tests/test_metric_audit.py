"""Small independently specified records for detecting corrupt decision traces."""
from copy import deepcopy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from evaluation.check_metrics import verify, protection, signed_terms, unit_value


class TestMetricAudit(unittest.TestCase):
    def setUp(self):
        self.req = dict(case_id="trial", question="Use verified purchases.", as_of="2027-05-12",
                        decision_deadline="2027-05-15", budget_usd="90", objective="cost_per_outcome",
                        success_event="purchase", secondary_metric="returns", secondary_operator="<=",
                        secondary_limit_pct="5", outcome_value_usd="", incentive_cost_usd="")
        self.purchase = dict(report_id="count", event="purchase", delivery_id="traffic",
                             stage="outcome", count=12, reported_on="2027-05-10")
        self.review = dict(report_id="review", delivery_id="traffic", metric="returns", numerator=1,
                           denominator=20, window_days=7, reported_on="2027-05-10")
        self.row = dict(delivery_id="traffic", delivery_date="2027-05-01", scope_id="buyers",
                        ad_id="ad_promo", spend_usd=42, outcome_reports=[
                            dict(self.purchase, report_id="clicks", stage="funnel", event="click", count=21),
                            dict(self.purchase, report_id="old", reported_on="2027-05-09", count=17),
                            self.purchase, dict(self.purchase, report_id="future", reported_on="2027-05-13", count=18)],
                        secondary_reports=[self.review], limit_history=[], ab_tests=[])
        self.bundle = dict(request=self.req, deliveries=[self.row],
                           scopes=[dict(scope_id="buyers", region="East", eligible=1, max_spend_usd=70)])
        self.metric = dict(ad_variant_id="ad_promo", scope={"scope_id": "buyers"}, spend_usd=42,
                           qualifying_outcomes=12, primary=dict(name="cost_per_outcome", value=3.5,
                                                                unit="USD", status="confirmed"),
                           secondary=dict(name="returns", status="confirmed", value=5, unit="percent",
                                          operator="<=", limit=5, meets_limit=True, numerator=1, denominator=20,
                                          margin_pp=0, max_numerator=1, adverse_events_to_limit=0,
                                          one_adverse_event_pct=10, one_adverse_event_passes=False),
                           outcomes_per_100_usd=28.57,
                           funnel=[dict(event="click", count=21, source_id="clicks", outcomes_per_100=57.14)])
        self.alt = dict(scope_id="buyers", ad_id="ad_promo", region="East", cap_usd=70,
                        allocated_usd=0, blockers=[], source_ids=["buyers", "ad_promo", "traffic", "count", "review"])
        self.trace = dict(case_id="trial", budget_usd=90, minimum_confirmed_outcomes=1,
                          decision_metrics=[self.metric], alternatives=[self.alt])

    def test_all_alternatives_including_unfunded(self):
        self.assertIn("1 primary", verify(self.bundle, self.trace))
        for field in ("decision_metrics", "alternatives"):
            for copies in (0, 2):
                bad = deepcopy(self.trace)
                bad[field] *= copies
                with self.assertRaisesRegex(ValueError, field):
                    verify(self.bundle, bad)

    def test_report_lineage_and_wrong_arithmetic(self):
        for path, wrong in ((("primary", "value"), 3.51), (("secondary", "meets_limit"), 1),
                            (("secondary", "numerator"), 0), (("funnel", 0, "count"), 50),
                            (("secondary", "one_adverse_event_passes"), True)):
            bad = deepcopy(self.trace)
            item = bad["decision_metrics"][0]
            for member in path[:-1]:
                item = item[member]
            item[path[-1]] = wrong
            with self.assertRaises(ValueError):
                verify(self.bundle, bad)
        self.alt["source_ids"][-2] = "future"
        with self.assertRaisesRegex(ValueError, "sources"):
            verify(self.bundle, self.trace)

    def test_signed_snapshot_overrides_operational_refresh(self):
        self.req["question"] = "Use the latest signed seven-day reconciliation."
        self.purchase["measurement_definition"] = "Signed seven-day reconciliation."
        extra = dict(self.purchase, report_id="dashboard", reported_on="2027-05-11",
                     count=90, measurement_definition="Operational dashboard")
        self.row["outcome_reports"].append(extra)
        self.row["outcome"] = extra
        verify(self.bundle, self.trace)
        self.metric["qualifying_outcomes"] = 90
        with self.assertRaisesRegex(ValueError, "qualifying_outcomes"):
            verify(self.bundle, self.trace)

    def test_pending_snapshot_overrides_prior_approval(self):
        self.row["secondary_reports"].append(dict(self.review, report_id="latest", numerator=None,
                                                   reported_on="2027-05-12", settles_on="2027-05-16"))
        with self.assertRaises(ValueError):
            verify(self.bundle, self.trace)
        self.metric["secondary"] = dict(name="returns", status="pending", value=None, unit="percent",
                                        operator="<=", limit=5, meets_limit=None, numerator=None, denominator=20,
                                        settles_on="2027-05-16", by_deadline=False)
        self.alt["blockers"] = ["secondary pending"]
        self.alt["source_ids"][-1] = "latest"
        verify(self.bundle, self.trace)
        self.metric["secondary"]["numerator"] = 0
        with self.assertRaisesRegex(ValueError, "numerator"):
            verify(self.bundle, self.trace)

    def test_zero_is_distinct_from_missing(self):
        self.purchase["count"] = 0
        self.metric.update(qualifying_outcomes=0, zero_outcomes=True, outcomes_per_100_usd=0)
        self.metric["primary"].update(status="unavailable", value=None)
        self.metric["funnel"][0]["outcomes_per_100"] = 0
        self.alt["blockers"] = ["no qualifying outcomes"]
        verify(self.bundle, self.trace)
        self.metric["qualifying_outcomes"] = None
        with self.assertRaisesRegex(ValueError, "qualifying_outcomes"):
            verify(self.bundle, self.trace)

    def test_floor_at_displayed_equality_and_short_window(self):
        self.req.update(secondary_operator=">=", secondary_limit_pct="90")
        self.review.update(numerator=89999, denominator=100000)
        rate = protection([self.row], [self.review], self.req)
        self.assertEqual(rate["value"], 90)
        self.assertFalse(rate["meets_limit"])
        self.review.update(numerator=90000, reported_on="2027-05-07")
        rate = protection([self.row], [self.review], self.req)
        self.assertEqual(rate["status"], "partial_window")
        self.assertIsNone(rate["meets_limit"])

    def test_fixed_denominator_pending_bounds(self):
        self.req["question"] = ("Use the worst case for a fixed 20-checkout cohort. Each can add at most one. "
                                "There were 0 misroutes among the 19 adjudicated.")
        self.review.update(numerator=None, settles_on="2027-05-14")
        rate = protection([self.row], [self.review], self.req)
        self.assertEqual(rate["bounds"]["worst_case_pct"], 5)
        self.assertTrue(rate["meets_limit"])
        self.assertIsNone(rate["value"])
        self.req["question"] = self.req["question"].replace("0 misroutes", "1 misroute")
        self.assertFalse(protection([self.row], [self.review], self.req)["meets_limit"])

    def test_signed_values_and_incentive(self):
        self.req.update(question=("Contribution terms published and effective on 2027-05-08 are "
                                  "$8.70 per qualifying order for ad_promo and $4 for ad_other. "
                                  "Contribution terms published and effective on 2027-05-15 are $22 for ad_promo."),
                        incentive_cost_usd="0.65")
        terms = signed_terms(self.req)
        self.assertEqual(str(unit_value(self.req, "ad_promo", terms, {})), "8.70")
        before = dict(reason="Contribution is $8.70 per qualifying order before incentives.")
        self.assertEqual(str(unit_value(self.req, "ad_third", terms, before)), "8.05")

    def test_capacity_cap_uses_exact_history(self):
        self.row["limit_history"] = [dict(limit_id="approved", reported_on="2027-05-02",
                                          effective_on="2027-05-09", remaining_capacity=3),
                                     dict(limit_id="closed", reported_on="2027-05-10",
                                          effective_on="2027-05-13", remaining_capacity=0)]
        self.alt["source_ids"].append("approved")
        self.alt["cap_usd"] = 10.5
        verify(self.bundle, self.trace)
        self.alt["cap_usd"] = 11
        with self.assertRaisesRegex(ValueError, "maximum spend"):
            verify(self.bundle, self.trace)


if __name__ == "__main__":
    unittest.main()
