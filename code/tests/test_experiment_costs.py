"""Independent price, delivery, inventory and timing checks for proposed comparisons."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from experiment_costs import test_options as price_options


def quote(question, balance, note=None):
    request = dict(case_id="toy", question=question, as_of="2026-02-01",
                   decision_deadline="2026-02-03")
    deliveries = []
    if note:
        deliveries.append(dict(scope_eligible=True, current_limit=dict(limit_id="signed", reason=note)))
    return price_options(dict(request=request, deliveries=deliveries), balance)


class CostChecks(unittest.TestCase):
    def test_media_floor_and_setup_exact_to_the_cent(self):
        row, = quote("Spend $5.25 of media per arm plus a one-time $1.40 setup fee.", 1189)
        self.assertEqual(row["estimated_cost_usd"], 11.9)
        self.assertEqual(row["affordable_per_arm_usd"], 5.24)
        self.assertEqual(row["shortfall_usd"], 0.01)
        self.assertFalse(row["feasible"])
        self.assertNotIn("fits_deadline", row)

    def test_largest_slot_must_fit_both_inventory_and_time(self):
        note = ("Start February 2 and allow two more days after delivery. "
                "Large costs $31 total, needs 17 assigned users per arm, has 20 available per arm, delivers 16 per arm per day. "
                "Small costs $24 total, needs 14 per arm, can deliver 14 per arm per day, and has 15 approved unique users per arm.")
        large, small = quote("Can results settle by the February 5 readout?", 3100, note)
        self.assertTrue(large["fits_budget"])
        self.assertEqual(large["days_late"], 1)
        self.assertFalse(large["feasible"])
        self.assertEqual(small["result_date"], "2026-02-05")
        self.assertTrue(small["preferred"])
        large, small = quote("Report by February 6.", 3100, note)
        self.assertTrue(large["preferred"])
        self.assertFalse(small.get("preferred", False))
        large, small = quote("Report by February 5.", 3100, note.replace("15 approved", "12 approved"))
        self.assertEqual(small["inventory_shortfall_per_arm"], 2)
        self.assertFalse(any(o["feasible"] for o in (small, large)))

    def test_timing_can_be_in_request_without_a_database_quote(self):
        row, = quote("Start February 2. Each arm must book 20 people with 21 available per arm "
                     "and 10 assigned per arm per day. Allow one day after delivery. "
                     "Use $10 for each arm and report by February 5.", 2000)
        self.assertTrue(row["feasible"])
        self.assertEqual(row["result_date"], "2026-02-05")
        self.assertEqual(row["delivery_days"], 2)

    def test_missing_timing_does_not_prove_feasibility(self):
        row, = quote("Use $10 per arm and report by February 5.", 2000)
        self.assertTrue(row["fits_budget"])
        self.assertIsNone(row["fits_deadline"])
        self.assertFalse(row["feasible"])

    def test_booking_date_is_not_a_readout_date(self):
        row, = quote("Book the rollout on February 2. Then allow $8 per arm for the test.", 1600)
        self.assertNotIn("fits_deadline", row)
        self.assertTrue(row["feasible"])


if __name__ == "__main__":
    unittest.main()
