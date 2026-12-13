"""Counterexamples where using a proxy, a stale snapshot or a simple mean misleads."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from diagnostics import diagnostic
from decision import pooled_history
from metrics import rate_details
from fractions import Fraction


class TestDiagnostics(unittest.TestCase):
    def setUp(self):
        self.req = dict(case_id="trial", as_of="2027-01-31", question="", success_event="download",
                        secondary_metric="failed", objective="cost_per_outcome")
        self.bundle = dict(request=self.req, scopes=[], deliveries=[])
        self.result = dict(decision_metrics=[], alternatives=[])

    def add(self, area, cost, count, starts, bad=1, total=20):
        aid = "test_" + area
        self.bundle["scopes"].append(dict(scope_id=area, eligible=1, region=area))
        o = dict(report_id="done"+area, count=count, event="download", stage="outcome",
                 reported_on="2027-01-15")
        s = dict(report_id="audit"+area, reported_on="2027-01-15", metric="failed",
                 numerator=bad, denominator=total)
        self.bundle["deliveries"].append(dict(scope_id=area, ad_id=aid, delivery_id=area+"-delivery",
                                              outcome=o, outcome_reports=[o], secondary=s,
                                              secondary_reports=[s], clicks=starts+1))
        self.result["alternatives"].append(dict(scope_id=area, ad_id=aid, allocated_usd=10, blockers=[]))
        secondary = dict(value=100*bad/total, limit=5, operator="<=", status="confirmed",
                         **rate_details(bad, total, "<=", Fraction(5)))
        f = dict(event="guide_form_submitted", count=starts, source_id="forms"+area,
                 outcomes_per_100=100*count/starts)
        m = dict(ad_variant_id=aid, scope=dict(scope_id=area), secondary=secondary,
                 spend_usd=cost, qualifying_outcomes=count, funnel=[f])
        self.result["decision_metrics"].append(m)
        return dict(paid=cost*100, quantity=count, metric=m)

    def run_request(self, text):
        self.req["question"] = text
        return diagnostic(self.bundle, self.result)

    def test_unequal_groups_use_totals(self):
        funded = [self.add("north", 50, 5, 25), self.add("east", 20, 15, 75)]
        self.result["funded_cohort_history"] = pooled_history(funded)
        result = self.run_request("Report one cost-per-download figure.")
        self.assertIn("$3.50", result["summary"])
        self.assertIn("$0.70", result["summary"])
        self.assertIn("formseast", {r["source_id"] for r in result["refs"]})
        self.assertAlmostEqual(result["calculations"]["pooled"]["mean_of_costs_usd"], 5.67)

    def test_funnel_reversal_and_correction(self):
        self.add("north", 50, 5, 25)
        self.add("east", 50, 15, 20)
        q = "Why do forms and the final result disagree?"
        self.assertIn("overtake", self.run_request(q)["summary"])
        row = self.bundle["deliveries"][0]
        row["outcome_reports"].append(dict(row["outcome"], count=18, reported_on="2027-01-10",
                                            report_id="old"))
        answer = self.run_request(q)
        self.assertIn("from 18 to 5", answer["summary"])
        self.assertIn("old", {r["source_id"] for r in answer["refs"]})

    def test_fixed_denominator(self):
        self.add("north", 50, 5, 25)
        result = self.run_request("Check one additional return.")
        self.assertIn("2/20 (10%)", result["summary"])
        self.assertIn("fails", result["summary"])

    def test_generic_request_has_no_diagnostic(self):
        self.add("north", 50, 5, 25)
        result = self.run_request("Which ad would you book?")
        self.assertEqual(result["summary"], "")
        self.assertEqual(result["refs"], [])


if __name__ == "__main__":
    unittest.main()
