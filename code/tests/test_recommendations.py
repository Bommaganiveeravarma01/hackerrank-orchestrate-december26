"""Confirm that plans preserve spending, observed evidence and launch conditions."""
from copy import deepcopy
import csv
import importlib.util
import os
from pathlib import Path
import sys
import unittest

CODE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CODE))
from creative import assess
from evaluation.check_recommendations import verify
from model import Interpreter
from optimizer import fixed
from planning import investigate, load_evidence
from recommendation import recommend, validate_plan
from retrieval import EvidenceStore, read_requests
from vision import DEFAULT_HOME, MediaIndex

DATA = Path(os.environ.get("AD_DATASET", CODE.parent / "dataset"))


class WholeBooking(unittest.TestCase):
    def test_unprofitable_booking_has_a_forecast_and_no_spend(self):
        row = dict(blocked=["nonpositive net contribution"], limit={"max_spend_usd":120},
                   key=("market","product"), cap=12000, paid=5000, quantity=5, value=800, metric={})
        chosen = fixed([row],12000,{"shared":None})
        self.assertEqual({}, chosen)
        forecast = row["metric"]["forecast"]
        self.assertEqual(12,forecast["qualifying_outcomes"])
        self.assertEqual(-24,forecast["net_value_usd"])


@unittest.skipUnless((DEFAULT_HOME/"models").is_dir() and importlib.util.find_spec("rapidocr_onnxruntime"),
                     "Requires installed local media models")
class Plans(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with (DATA/"output.csv").open(encoding="utf-8-sig",newline="") as f:
            cls.header = next(csv.reader(f))
        cls.index = MediaIndex()
        with EvidenceStore(DATA) as store, Interpreter("lexical") as model:
            for req in read_requests(DATA,samples=True):
                b = load_evidence(store,req)
                plan = investigate(b,model)
                t = assess(store,cls.index,b,plan)
                if t["allocations"]:
                    t["plan"] = plan
                    cls.bundle,cls.original = b,t
                    break
            else:
                raise AssertionError("Missing funded example")

    def setUp(self):
        self.trace = deepcopy(self.original)
        self.plan = recommend(self.bundle,self.trace)
        self.trace["recommendation"] = self.plan

    def test_independent_plan_preserves_trace_and_header(self):
        self.assertEqual(1,verify(self.bundle,self.trace,self.header)["cases"])
        self.trace.pop("recommendation")
        self.assertEqual(self.original,self.trace)
        self.assertEqual(self.header,list(self.plan))

    def test_changed_spending_and_even_a_balanced_rewrite_fail(self):
        self.plan["allocations_json"][0]["allocation_usd"] -= 1
        with self.assertRaisesRegex(ValueError,"reconcile"):
            validate_plan(self.plan,self.bundle["request"])
        self.plan["unallocated_budget_usd"] += 1
        with self.assertRaisesRegex(ValueError,"Changed allocations"):
            verify(self.bundle,self.trace,self.header)

    def test_invented_or_future_source(self):
        b = deepcopy(self.bundle)
        b["deliveries"][0]["outcome_reports"].append(dict(report_id="late",reported_on="2099-01-01"))
        refs = self.plan["evidence_refs_json"]
        for key in ("invented","late"):
            with self.subTest(key=key),self.assertRaisesRegex(ValueError,"Unknown, future"):
                refs.append(dict(source_id=key,detail="More orders"))
                verify(b,self.trace,self.header)
            refs.pop()

    def test_metrics_cannot_be_rewritten(self):
        self.plan["decision_metrics_json"][0]["primary"]["value"] = -1
        with self.assertRaisesRegex(ValueError,"Historical metrics"):
            verify(self.bundle,self.trace,self.header)

    def test_structured_arrays_must_survive(self):
        self.plan["comparisons_json"] = "[]"
        with self.assertRaisesRegex(ValueError,"Array of objects"):
            verify(self.bundle,self.trace,self.header)

    def test_required_crop_is_retained_and_cited(self):
        with EvidenceStore(DATA) as store, Interpreter("lexical") as model:
            for r in read_requests(DATA):
                b = load_evidence(store,r)
                if not any("crop" in ((d["current_limit"] or {}).get("reason") or "").lower()
                           for d in b["deliveries"]):
                    continue
                p = investigate(b,model)
                t = assess(store,self.index,b,p)
                if t["required_edits"]:
                    break
            else:
                self.fail("No required crop found")
        t["plan"] = p
        t["recommendation"] = recommend(b,t)
        verify(b,t,self.header)
        t["recommendation"]["creative_recommendations_json"] = []
        with self.assertRaisesRegex(ValueError,"Required crop omitted"):
            verify(b,t,self.header)
