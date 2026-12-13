"""Numerical counterexamples, optimizer checks and sample regression tests."""
import csv
import os
import random
import sys
import unittest
from fractions import Fraction
from itertools import product
from pathlib import Path

CODE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CODE))
from decision import decide
from evaluation.check_decisions import audit, check_worked
from experiment_costs import test_options
from metrics import (cents, contribution, needs_asset_check, outcome_report, passes,
                     rate_details, resolve_terms, secondary_metric, show, worst_case)
from model import Interpreter
from optimizer import divisible, fixed, portfolio
from planning import investigate, load_evidence
from retrieval import EvidenceStore, read_requests

DATA = Path(os.environ.get("AD_DATASET", CODE.parent / "dataset")).resolve()


class Arithmetic(unittest.TestCase):
    def test_currency_and_unrounded_threshold(self):
        self.assertEqual(cents("17.35"), 1735)
        with self.assertRaises(ValueError):
            cents("0.001")
        x = Fraction(80001, 10000)
        self.assertEqual(show(x), 8.0)
        self.assertFalse(passes(x, "<=", 8))
        self.assertTrue(passes(Fraction(47*100, 50), ">=", 94))
        self.assertFalse(rate_details(47, 50, ">=", Fraction(94))["one_adverse_event_passes"])
        self.assertEqual(rate_details(3, 26, "<=", Fraction(12))["max_numerator"], 3)

    def test_null_zero_partial_and_future(self):
        r = dict(secondary_metric="reject", secondary_operator="<=", secondary_limit_pct="5",
                 as_of="2026-06-01", decision_deadline="2026-06-04", question="")
        def metric(**change):
            report = dict(reported_on="2026-05-30", numerator=0, denominator=20, window_days=5, settles_on=None)
            report.update(change)
            return secondary_metric([dict(delivery_date="2026-05-23", secondary=report)], r)
        self.assertTrue(metric()["meets_limit"])
        self.assertEqual(metric(numerator=None, settles_on="2026-06-05")["status"], "pending")
        self.assertEqual(metric(denominator=0)["status"], "unavailable")
        self.assertEqual(metric(reported_on="2026-05-26")["status"], "partial_window")
        self.assertIsNone(metric(reported_on="2026-06-03")["meets_limit"])

    def test_worst_case_on_fixed_denominator(self):
        text = "For a fixed 50-checkout audit at most one per open case. 1 misroute among the 48 adjudicated. Use worst-case."
        result = worst_case(text, 50, Fraction(5))
        self.assertEqual(result["worst_case_pct"], 6)
        self.assertEqual(result["additional_tolerated"], 1)
        self.assertFalse(result["worst_case_passes"])
        self.assertIsNone(worst_case(text, 51, Fraction(5)))

    def test_signed_source_wins_over_unrelated_newer_export(self):
        a = dict(event="kept", stage="outcome", reported_on="2026-10-12",
                 measurement_definition="Signed seven-day reconciliation.", count=4)
        b = dict(a, reported_on="2026-10-13", measurement_definition="All starts", count=20)
        req = dict(success_event="kept", question="Use the signed seven-day reconciliation.")
        self.assertEqual(outcome_report(dict(outcome=b, outcome_reports=[a, b]), req), a)

    def test_effective_terms_and_credits(self):
        req = dict(as_of="2026-02-10", incentive_cost_usd="1.20", outcome_value_usd="7",
                   question="Shared cap covers ad_2 and ad_3. Shared cap published and effective on 2026-02-09 is $40. "
                            "Shared cap published and effective on 2026-02-11 is $80. "
                            "Contribution terms published and effective on 2026-02-09 are $8 per qualifying unit for ad_2.")
        terms = resolve_terms(req)
        self.assertEqual(terms["shared"]["cents"], 4000)
        self.assertEqual(contribution(req, "ad_2", terms, ""), 800)
        self.assertEqual(contribution(req, "ad_3", terms, ""), 580)
        self.assertEqual(contribution(req, "ad_3", terms, "Contribution is $6.25 per qualifying order"), 505)
        self.assertTrue(needs_asset_check({"question": "Check the address visible in the image."}, ""))

    def test_experiment_is_separate_and_charges_setup_once(self):
        bundle = {"request": dict(as_of="2026-05-08", case_id="toy",
                  question="Use $12 of media per arm plus a one-time $7 setup fee."), "deliveries": []}
        option = test_options(bundle, 3000)[0]
        self.assertEqual(option["estimated_cost_usd"], 31)
        self.assertFalse(option["fits_budget"])
        self.assertNotIn("fits_deadline", option)

    def test_price_is_not_sufficient_for_timing(self):
        req = dict(as_of="2026-01-10", case_id="toy", question="Can both arms report by January 13?")
        note = ("Start January 10 and allow two days after delivery. Main costs $14 total, needs 12 "
                "people per arm, has 13 available per arm, delivers 6 per arm per day.")
        row = dict(scope_eligible=True, current_limit=dict(reason=note, limit_id="example"))
        option = test_options({"request": req, "deliveries": [row]}, 1500)[0]
        self.assertTrue(option["fits_budget"])
        self.assertFalse(option["fits_deadline"])
        self.assertEqual(option["result_date"], "2026-01-14")


class Optimization(unittest.TestCase):
    def test_against_exhaustive_small_instances(self):
        rng = random.Random(29)
        for _ in range(120):
            budget = rng.randint(1, 9)
            group = dict(ads=["x"], cents=rng.randint(0, 8))
            scopes = {k: rng.randint(1, 7) for k in ("a", "b")}
            choices = [dict(key=pair, score=Fraction(rng.randint(1, 12), rng.randint(1, 5)),
                            cap=rng.randint(0, 4)) for pair in product(scopes, ["x", "y"])]
            selected = divisible(choices, budget, scopes, group)
            actual = sum(c["score"] * selected.get(c["key"], 0) for c in choices)
            expect = 0
            for amounts in product(*(range(c["cap"]+1) for c in choices)):
                ax, ay, bx, by = amounts
                if (ax + ay > scopes["a"] or bx + by > scopes["b"] or
                        ax + bx > group["cents"] or sum(amounts) > budget):
                    continue
                expect = max(expect, sum(c["score"]*n for c, n in zip(choices, amounts)))
            self.assertEqual(actual, expect)

    def test_reassignment_beats_greedy(self):
        choices = [dict(key=("a", "x"), score=10, cap=100),
                   dict(key=("a", "y"), score=9, cap=100),
                   dict(key=("b", "x"), score=8, cap=100)]
        result = divisible(choices, 200, {"a": 100, "b": 100}, {"ads": ["x"], "cents": 100})
        self.assertEqual(result, {("a", "y"): 100, ("b", "x"): 100})

    def test_fixed_booking_never_prorated(self):
        def offer(quote, n):
            return dict(key=("a",str(n)), blocked=[], quantity=n, paid=1000, value=None,
                        limit={"max_spend_usd": quote}, cap=1200, metric={})
        rows = [offer(13, 90), offer(7, 9), offer(12, 7)]
        selected = fixed(rows, 1200, {"shared":None})
        self.assertEqual(selected, {("a","7"):1200})
        self.assertEqual(rows[2]["metric"]["forecast"]["qualifying_outcomes"], 8)
        self.assertTrue(rows[0]["blocked"])

    def test_portfolio_market_rule_changes_selection(self):
        req = dict(secondary_limit_pct="10", secondary_operator="<=", question=(
            "Spend $10 on ad_3 in East for 9 qualifying orders from 10 installs with 2 expected uninstalls. "
            "Spend $10 on ad_6 in West for 6 qualifying orders from 10 installs with 0 expected uninstalls. "
            "Bundle: $8 on East ad_3 for 6 qualifying orders and $9 on West ad_6 for 7. "
            "It projects 1 uninstall from 10 East installs and 1 from 10 West installs."))
        rows = [dict(key=(i,a),region=i,cap=1000,blocked=[]) for i,a in [("East","ad_3"),("West","ad_6")]]
        def spend():
            chosen, _ = portfolio(rows, req, 2000, {"East":1000,"West":1000}, None)
            return sum(chosen.values())
        self.assertEqual(spend(), 2000)
        req["question"] += " Require a 15% uninstall cap in every funded market."
        self.assertEqual(spend(), 1700)


class Regression(unittest.TestCase):
    def test_budget_and_metric_regression(self):
        with (DATA/"sample_output.csv").open(encoding="utf-8-sig", newline="") as stream:
            examples = {r["case_id"]:r for r in csv.DictReader(stream)}
        with EvidenceStore(DATA) as store, Interpreter("lexical") as engine:
            for sample in [True, False]:
                for r in read_requests(DATA, samples=sample):
                    with self.subTest(case=r["case_id"]):
                        bundle = load_evidence(store, r)
                        plan = investigate(bundle, engine)
                        result = decide(bundle, plan)
                        self.assertEqual(audit(r, bundle, result), [])
                        self.assertFalse(result["warnings"])
                        if sample:
                            check_worked(result, examples[r["case_id"]])
                        for row in result["alternatives"]:
                            if row["blockers"]:
                                self.assertEqual(row["allocated_usd"], 0)
