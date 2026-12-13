"""Historical comparison counterexamples using synthetic, self-contained records."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from evaluation.check_arms import audit_arms, check_readout


class TestArmChecks(unittest.TestCase):
    def setUp(self):
        self.req = dict(as_of="2026-01-10", decision_deadline="2026-01-12",
                        objective="cost_per_outcome", success_event="paid",
                        secondary_metric="return", secondary_operator="<=",
                        secondary_limit_pct="8", question="")
        common = dict(delivery_id="delivery", reported_on="2026-01-09", settles_on=None)
        self.row = dict(delivery_id="delivery", scope_id="market", scope_eligible=True,
                        ad_id="ad", spend_usd=30, delivery_date="2026-01-01",
                        outcome_reports=[dict(common, stage="outcome", event="paid", count=7, report_id="paid")],
                        secondary_reports=[dict(common, metric="return", numerator=4, denominator=50,
                                                window_days=7, report_id="review")],
                        ab_tests=[dict(common, comparison_id="trial", arm_id="control")])
        self.item = dict(delivery_ids=["delivery"], scope_id="market", ad_variant_id="ad", eligible=True,
                         spend_usd=30, qualifying_outcomes=7, source_ids=["market","ad","delivery","paid","review"],
                         primary=dict(name="cost_per_outcome", value=4.29, unit="USD", status="confirmed"),
                         secondary=dict(name="return", status="confirmed", numerator=4, denominator=50,
                                        value=8, unit="percent", operator="<=", limit=8, meets_limit=True))

    def test_future_revision_is_ignored(self):
        self.row["outcome_reports"].append(dict(self.row["outcome_reports"][0],
                                                count=12, reported_on="2026-01-11", report_id="late"))
        check_readout(self.req, [self.row], self.item)
        self.item["source_ids"][-2] = "late"
        with self.assertRaises(ValueError):
            check_readout(self.req, [self.row], self.item)

    def test_exact_ceiling(self):
        check_readout(self.req, [self.row], self.item)
        self.item["secondary"]["meets_limit"] = False
        with self.assertRaises(ValueError):
            check_readout(self.req, [self.row], self.item)

    def test_pending_cannot_be_passed_off_as_confirmed(self):
        self.row["secondary_reports"][0]["settles_on"] = "2026-01-12"
        with self.assertRaises(ValueError):
            check_readout(self.req, [self.row], self.item)
        self.item["secondary"].update(status="pending", value=None, numerator=None,
                                      meets_limit=None, settles_on="2026-01-12", by_deadline=True)
        check_readout(self.req, [self.row], self.item)

    def test_proposal_cannot_replace_history(self):
        result = dict(comparisons=[dict(status="proposed", comparison_id=None)])
        bundle = dict(request=self.req, deliveries=[self.row])
        with self.assertRaises(ValueError):
            audit_arms(bundle, result)
        self.row["ab_tests"][0]["reported_on"] = "2026-01-11"
        audit_arms(bundle, result)
