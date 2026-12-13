"""Mutate admissible decisions without invoking the production allocator."""
from fractions import Fraction
from itertools import product
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from evaluation.check_objective import verify, _bound


def fixture(quantities, question="", mode="divisible", budget=100):
    r = dict(question=question, as_of="2026-02-01", budget_usd=budget,
             objective="max_confirmed_outcomes", secondary_operator="<=", secondary_limit_pct="10")
    b = dict(request=r, scopes=[], deliveries=[])
    trace = dict(mode=mode, alternatives=[], decision_metrics=[], allocations=[],
                 unallocated_budget_usd=budget)
    for i, qty in enumerate(quantities, 1):
        ad, sid = f"ad_{i}", f"scope_{i}"
        b["scopes"].append(dict(scope_id=sid, region=f"Market {i}", eligible=True, max_spend_usd=100))
        b["deliveries"].append(dict(scope_id=sid, ad_id=ad, spend_usd=100, limit_history=[],
                                    outcome=dict(count=qty, settles_on=None, reported_on="2026-01-31")))
        trace["alternatives"].append(dict(scope_id=sid, ad_id=ad, cap_usd=100, blockers=[],
                                          allocated_usd=0))
        trace["decision_metrics"].append(dict(scope={"scope_id":sid}, ad_variant_id=ad,
                                               spend_usd=100, qualifying_outcomes=qty,
                                               primary=dict(status="confirmed"),
                                               secondary=dict(meets_limit=True)))
    return b, trace


def plan(b, trace, *amounts):
    trace["unallocated_budget_usd"] = b["request"]["budget_usd"] - sum(amounts)
    trace["allocations"] = []
    for row, amount in zip(trace["alternatives"], amounts):
        row["allocated_usd"] = amount
        if amount:
            trace["allocations"].append(dict(ad_variant_id=row["ad_id"], scope={"scope_id":row["scope_id"]},
                                             allocation_usd=amount))


class ObjectiveAudit(unittest.TestCase):
    def test_valid_but_dominated_or_unnecessarily_held(self):
        b, t = fixture([11, 12])
        plan(b, t, 0, 100)
        self.assertIn("upper bound", verify(b,t))
        for split in [(1,99), (0,99), (0,0)]:
            plan(b,t,*split)
            with self.assertRaisesRegex(ValueError, "Suboptimal"):
                verify(b,t)

    def test_inferred_capacity(self):
        b, t = fixture([20, 3])
        b["deliveries"][0]["limit_history"] = [dict(effective_on="2026-01-20", reported_on="2026-01-20",
                                                      remaining_capacity=3)]
        plan(b,t,15,85)
        with self.assertRaisesRegex(ValueError, "fulfillment cap"):
            verify(b,t)
        t["alternatives"][0]["cap_usd"] = 15
        verify(b,t)

    def test_shared_cap_uses_latest_available_revision(self):
        b, t = fixture([12, 11, 5], "The shared cap covers ad_1 and ad_2. "
                       "The shared cap published and effective on 2026-01-01 was $70. "
                       "The shared cap published and effective on 2026-04-10 is $80.")
        t["shared_cap"] = dict(ads=["ad_1", "ad_2"], max_spend_usd=70, effective_on="2026-01-01")
        plan(b,t,70,0,30)
        verify(b,t)
        plan(b,t,69,1,30)
        with self.assertRaisesRegex(ValueError, "Suboptimal"):
            verify(b,t)
        t["shared_cap"]["max_spend_usd"] = 80
        with self.assertRaisesRegex(ValueError, "Shared cap"):
            verify(b,t)

    def test_exact_upper_bound_against_exhaustive_cent_enumeration(self):
        # Highest isolated return competes with both local and shared inventory.
        scores = {("A","shared"):Fraction(10,3), ("B","shared"):3,
                  ("A","open"):3, ("B","open"):1}
        caps = dict.fromkeys(scores, 3)
        scopes = {"A":3,"B":3}
        for budget, group_cap in product(range(7), range(5)):
            brute = max(sum(x*v for x,v in zip(amounts, scores.values()))
                        for amounts in product(range(4), repeat=4)
                        if sum(amounts) <= budget and sum(amounts[:2]) <= group_cap
                        and sum(amounts[::2]) <= 3 and sum(amounts[1::2]) <= 3)
            self.assertEqual(_bound(scores,caps,budget,scopes,{"shared"},group_cap), brute)

    def test_fixed_booking_uses_whole_outcomes(self):
        b,t = fixture([16,11], "No partial blocks.", mode="fixed")
        for d, a, m, price, count in zip(b["deliveries"], t["alternatives"], t["decision_metrics"],
                                          [60,100], [9,11]):
            d["limit_history"] = [dict(effective_on="2026-01-01", reported_on="2026-01-01",
                                       max_spend_usd=price)]
            a["cap_usd"] = price
            m["forecast"] = dict(price_usd=price, qualifying_outcomes=count)
        plan(b,t,0,100)
        verify(b,t)
        for split in [(0,99),(60,0),(60,40)]:
            plan(b,t,*split)
            with self.assertRaisesRegex(ValueError, "fixed booking"):
                verify(b,t)

    def test_portfolio_uses_projected_combined_counts_and_local_caps(self):
        b,t = fixture([2,3], "Two fixed booking options. Spend $50 on ad_1 in Market 1 for "
                      "8 qualifying orders from 20 installs with 3 expected uninstalls. "
                      "Spend $50 on ad_2 in Market 2 for 7 qualifying orders from 20 installs "
                      "with 1 expected uninstall.", mode="portfolio")
        legs = [dict(ad_id=f"ad_{i}", scope_id=f"scope_{i}", amount_usd=50, outcomes=count,
                     numerator=n, denominator=20) for i,count,n in [(1,8,3),(2,7,1)]]
        t["portfolios"] = [dict(placements=rows, outcomes=count, numerator=n, denominator=d,
                                passes=ok, selected=selected, rate_pct=100*n/d)
                           for rows,count,n,d,ok,selected in [
                               (legs[:1],8,3,20,False,False), (legs[1:],7,1,20,True,False),
                               (legs,15,4,40,True,True)]]
        plan(b,t,50,50)
        verify(b,t)
        plan(b,t,0,50)
        t["portfolios"][1]["selected"] = True
        t["portfolios"][2]["selected"] = False
        with self.assertRaisesRegex(ValueError, "Suboptimal"):
            verify(b,t)
        b["request"]["question"] += " Apply a 12% uninstall cap in every funded market."
        t["portfolios"][2]["passes"] = False
        verify(b,t)
        t["portfolios"].pop()
        with self.assertRaisesRegex(ValueError, "forecast"):
            verify(b,t)
