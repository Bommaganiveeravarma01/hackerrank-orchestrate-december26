"""File contract, trace provenance and end-to-end challenge tests with changed evidence."""
from copy import deepcopy
import importlib.util
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

CODE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CODE))
from agent import solve
from evaluation.check_evidence import Archive
from evaluation.main import review
from evaluation.usage import usage_report
from model import Interpreter
from records import checked_header, compact, decode, keyed, read_predictions, write_predictions
from retrieval import EvidenceStore, read_requests
from run import run
from vision import DEFAULT_HOME, MediaIndex

DATA = Path(os.environ.get("AD_DATASET", CODE.parent / "dataset")).resolve()


class RecordContract(unittest.TestCase):
    def test_preserve_source_template(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            template = root/"output.csv"
            template.write_text("header",encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "outside"):
                run(root, template, root.parent, "lexical")
            self.assertEqual(template.read_text(encoding="utf-8"), "header")

    def test_strict_json(self):
        for raw in ('{"amount":1,"amount":2}', '{"value":NaN}', '[Infinity]'):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                decode(raw)

    def test_coverage(self):
        def row(cid):
            return {"case_id": cid}
        expected = {"x":0, "y":0}
        for corrupt in (["x","x"], ["x","z"], ["x"]):
            with self.subTest(ids=corrupt), self.assertRaises(ValueError):
                keyed(map(row,corrupt), expected, "trace")

    def test_csv_round_trip_multilingual_and_pending(self):
        header = checked_header(DATA)
        p = {k:[] for k in header}
        p.update(case_id="synthetic", rationale='“नाशिक” and "Tea, for two"', unallocated_budget_usd=0.0)
        p["decision_metrics_json"] = [dict(value=None, count=0, terms="line one\nline two")]
        with TemporaryDirectory() as tmp:
            trace = Path(tmp)/"in.jsonl"
            csv_path = Path(tmp)/"out.csv"
            trace.write_text(compact(dict(case_id=p["case_id"],recommendation=p))+"\n",encoding="utf-8")
            write_predictions(trace,csv_path,header)
            payload = csv_path.read_bytes()
            self.assertEqual(2,payload.count(b"\n"))
            self.assertEqual([p],list(read_predictions(csv_path,header)))
            for broken in (payload.replace(b"\n",b"\r\n"),payload.replace(b"[]",b"{}"),
                           payload.replace(b"case_id",b"wrong"),payload+b"\n"):
                csv_path.write_bytes(broken)
                with self.assertRaises(ValueError):
                    list(read_predictions(csv_path,header))

    def test_api_counters_do_not_hide_unreported_apple_tokens(self):
        usage = dict(calls=1,input_tokens=None,output_tokens=None)
        t = dict(case_id="a",creative={"usage":dict(text_tokens=12,text_calls=1)},
                 plan={"interpretation":dict(engine="lexical",fallback_reason="declined",usage=usage)})
        with TemporaryDirectory() as tmp:
            file = Path(tmp)/"trace.jsonl"
            file.write_text(compact(t)+"\n",encoding="utf-8")
            report = usage_report(file,file)
            self.assertIn("lower bounds",report)
            self.assertIn("12 known tokens",report)


@unittest.skipUnless((DEFAULT_HOME/"models").is_dir() and importlib.util.find_spec("rapidocr_onnxruntime"),
                     "A prepared local media environment is required")
class IntegratedVerdicts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.store = EvidenceStore(DATA)
        cls.header = checked_header(DATA)
        r = next(read_requests(DATA,samples=True))
        with Interpreter("lexical") as model:
            cls.original = solve(cls.store,MediaIndex(),model,r)
        cls.bundle = Archive(DATA).reconstruct(r)

    @classmethod
    def tearDownClass(cls):
        cls.store.close()

    def setUp(self):
        self.trace = deepcopy(self.original)
        self.csv = deepcopy(self.original["recommendation"])

    def verdict(self):
        return review(self.store,self.bundle,self.trace,self.header,self.csv)

    def test_full_record(self):
        self.assertEqual("PASS",self.verdict()["verdict"])

    def test_false_brief_and_changed_digest(self):
        for key in ("brief", "brief_sha256", "bundle_sha256", "cutoff"):
            self.trace = deepcopy(self.original)
            self.trace["retrieval"][key] = "wrong"
            self.assertIn("FAIL",self.verdict()["evidence"])

    def test_invented_report_and_missing_delivery(self):
        rows = self.trace["plan"]["evidence"]["client"]
        rows[0]["outcome_id"] = "future"
        self.assertIn("FAIL",self.verdict()["evidence"])
        rows.pop(0)
        self.assertIn("FAIL",self.verdict()["evidence"])

    def test_independent_errors_survive_in_one_verdict(self):
        self.trace["retrieval"]["scopes"] = []
        self.trace["decision_metrics"][0]["primary"]["value"] = -5
        self.trace["unallocated_budget_usd"] += 3
        v = self.verdict()
        self.assertEqual(v["verdict"],"FAIL")
        for field in ("evidence","reasoning","decision","output"):
            self.assertTrue(v[field].startswith("FAIL"), v[field])

    def test_written_recommendation_has_changed(self):
        self.csv["rationale"] += " Guaranteed extra sales."
        v = self.verdict()
        self.assertIn("CSV prediction differs",v["output"])
        self.trace["recommendation"] = self.csv
        self.assertIn("Final wording",self.verdict()["output"])
