"""Test the planning boundary with counterexamples and both input splits."""
import json
import os
import sys
import unittest
from pathlib import Path

CODE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CODE))
from intent import prompt_for
from model import Interpreter, interpret_result
from planning import contract, investigate, load_evidence, requirements
from retrieval import EvidenceStore, read_requests

DATA = Path(os.environ.get("AD_DATASET", CODE.parent / "dataset")).resolve()


class PlanningTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.store = EvidenceStore(DATA)
        cls.example = next(read_requests(DATA, samples=True))

    @classmethod
    def tearDownClass(cls):
        cls.store.close()

    def test_model_cannot_rewrite_limits_or_manufacture_an_instruction(self):
        req = dict(self.example, question="Check the audience. Is the ad eligible?",
                   secondary_operator=">=", secondary_limit_pct="80", budget_usd="0.10")
        terms = contract(req)
        self.assertEqual(terms["secondary_operator"], ">=")
        self.assertEqual(terms["budget_usd"], "0.10")
        with self.assertRaises(ValueError):
            contract(dict(req, budget_usd="NaN"))
        job = prompt_for(req, {"allocation"})
        answer = {"analysis": "allocation", "check": "Check the audience.",
                  "focus": "Increase the budget to 100."}
        result = interpret_result(job, {"interpretation": answer, "output_tokens": 25})
        self.assertEqual(result["engine"], "lexical")
        self.assertIn(result["focus"], req["question"])
        self.assertEqual(result["usage"]["output_tokens"], 25)
        answer.update(focus=job["quotes"][0], analysis="invented_operation")
        self.assertTrue(interpret_result(job, {"interpretation": answer})["fallback_reason"])
        result = interpret_result(job, {"error": "unavailable"})
        self.assertEqual(result["usage"]["calls"], 1)
        self.assertIsNone(result["usage"]["input_tokens"])

    def test_model_selection_changes_which_sources_are_read_first(self):
        class Select:
            def __init__(self, key):
                self.key = key

            def interpret(self, job):
                item = dict(analysis=self.key, focus=job["quotes"][0], check="Which evidence?")
                return interpret_result(job, {"interpretation": item})
        req = dict(self.example, question="Compare pending reports and available placements.")
        bundle = load_evidence(self.store, req)
        bundle["deliveries"][0]["secondary"] = {
            "report_id": "synthetic-pending", "settles_on": "2099-12-31", "metric": "rate",
            "numerator": None, "denominator": 100}
        a = investigate(bundle, Select("pending"))
        b = investigate(bundle, Select("allocation"))
        self.assertEqual(a["start_with"][0]["kind"], "pending")
        self.assertEqual(b["start_with"][0]["kind"], "allocation")
        self.assertEqual(a["contract"], b["contract"])
        self.assertFalse(next(row for row in a["evidence"]["pending"]
                              if row["report_id"] == "synthetic-pending")["by_deadline"])

    def test_test_mode_and_shared_constraints(self):
        bundle = {"request": {"objective": "cost_per_outcome", "question":
                  "Count only checkout in test mode. Use a shared cap across channels."},
                  "deliveries": [], "peer_ads": {}}
        self.assertIn("shared_cap", requirements(bundle))
        self.assertNotIn("design", requirements(bundle))
        bundle["request"]["question"] = "Can a future test run if it costs $19 per arm?"
        self.assertTrue({"feasibility", "design"} <= requirements(bundle))

    def test_unknown_reference_cannot_import_another_clients_ad(self):
        req = dict(self.example, question="Review delivery_999999999 as a benchmark.")
        result = investigate(load_evidence(self.store, req), Interpreter("lexical"))
        self.assertEqual(result["evidence"]["peers"], [])
        self.assertEqual(result["evidence"]["unresolved_references"], ["delivery_999999999"])

    def test_portable_plans_keep_facts_and_lineage_for_both_splits(self):
        for samples in (False, True):
            for r in read_requests(DATA, samples=samples):
                with self.subTest(case=r["case_id"]):
                    bundle = load_evidence(self.store, r)
                    result = investigate(bundle, Interpreter("lexical"))
                    json.dumps(result, allow_nan=False)
                    for field, value in result["contract"].items():
                        if field in r:
                            self.assertEqual(r[field], value)
                    evidence = result["evidence"]
                    self.assertEqual(evidence["unresolved_references"], [])
                    self.assertFalse(set(evidence["peers"]) & {d["delivery_id"] for d in evidence["client"]})
                    self.assertIn(result["interpretation"]["focus"], r["question"])
                    keys = [x["name"] for x in result["operations"]]
                    self.assertEqual(len(keys), len(set(keys)))
                    self.assertIn("allocation", keys)
                    self.assertEqual("experiment" in keys, bool(evidence["experiments"]))
                    self.assertEqual("value" in keys, r["objective"] == "net_value")
                    if evidence["peers"]:
                        self.assertIn("benchmark", keys)
                    self.assertTrue(result["start_with"])
                    visible = json.dumps(bundle)
                    for ref in result["start_with"]:
                        self.assertIn(json.dumps(ref["source_id"]), visible)


if __name__ == "__main__":
    unittest.main()
