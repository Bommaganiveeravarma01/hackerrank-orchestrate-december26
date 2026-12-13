"""Counterfactual tests for the media to decision boundary. No scored answers are read."""
from copy import deepcopy
import importlib.util
import os
from pathlib import Path
import sys
import unittest

CODE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CODE))
from creative import assess, available, comparison_changes, review, screen_checks
from decision import decide
from evaluation.check_creative import audit
from model import Interpreter
from planning import investigate, load_evidence
from retrieval import EvidenceStore, read_requests
from vision import DEFAULT_HOME, MediaIndex

DATA = Path(os.environ.get("AD_DATASET", CODE.parent / "dataset"))


class Synthetic(unittest.TestCase):
    def test_time_boundaries(self):
        context = dict(window_basis="delivery_playback", windows=[[900, 4000]])
        self.assertFalse(available(context, 899))
        self.assertTrue(available(context, 1899, True))
        self.assertFalse(available(context, 1900, True))
        self.assertTrue(available(context, 3999))
        self.assertFalse(available(context, 4000))

    def test_price_and_terms_together(self):
        test, = screen_checks("The monthly price and three-line qualifier must be legible.").values()
        self.assertFalse(test("Starting at"))
        self.assertFalse(test("$30/mo"))
        self.assertFalse(test("$30/mo for 6 lines"))
        self.assertTrue(test("$30/mo for 3 lines"))

    def test_multiple_changes_and_repeated_deliveries(self):
        rows = [dict(delivery_id=str(i), role="client", assets=["same"], body="A" if i==0 else "B",
                     cta="Buy" if i==0 else "More") for i in range(3)]
        grouped = {"trial":{"a":["0"], "b":["1","2"]}}
        change, = comparison_changes(rows, grouped)
        self.assertTrue(change["multiple_changes"])
        self.assertEqual(change["changes"], ["caption", "cta"])
        rows[1]["cta"] = rows[2]["cta"] = "Buy"
        change, = comparison_changes(rows, grouped)
        self.assertEqual(change["changes"], ["caption"])

    def test_contradictory_copy_is_not_auto_approved(self):
        ads, deliveries = {}, []
        for name in ("blue", "pink"):
            ads[name] = dict(ad_copy=name, cta="Buy", media_paths=[])
            deliveries.append(dict(delivery_id=name, ad_id=name, scope_id="s", scope_eligible=True,
                                   current_limit={"reason":"Caption-only placement for a collection."}))
        bundle = dict(ads=ads, deliveries=deliveries, peer_ads={}, peer_deliveries=[], scopes=[],
                      request={"case_id":"temporary","question":"What qualifies?"})
        approvals, _ = review(None, None, bundle, {})
        self.assertEqual(approvals, {("s","blue"):None, ("s","pink"):None})

    def test_eligibility_and_test_condition_use_same_confirmed_report(self):
        with EvidenceStore(DATA) as store:
            r = next(read_requests(DATA, samples=True))
            b = load_evidence(store,r)
            d = next(d for d in b["deliveries"] if d["scope_eligible"])
            b["deliveries"] = [d]
            r["question"] = ("Propose a follow-up for " + d["ad_id"] +
                             " only if there is a settled count of zero.")
            b["request"] = r
            for count, settles, allowed in [(None,"2099-01-01",False),(0,"2099-01-01",False),
                                            (1,None,False),(0,None,True)]:
                d["outcome"] = dict(report_id="temporary",count=count,settles_on=settles,
                                    event=r["success_event"],measurement_definition="")
                p = investigate(b, Interpreter("lexical"))
                self.assertEqual(p["test_condition_met"], allowed)
                self.assertEqual("design" in {x["name"] for x in p["operations"]}, allowed)


@unittest.skipUnless((DEFAULT_HOME/"models").is_dir() and importlib.util.find_spec("rapidocr_onnxruntime"),
                     "Install the optional vision environment and CLIP weights for integration tests")
class RealMedia(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.index = MediaIndex()
        cls.store = EvidenceStore(DATA)
        cls.requests = list(read_requests(DATA))

    @classmethod
    def tearDownClass(cls):
        cls.store.close()

    def run_request(self, r):
        bundle = load_evidence(self.store,r)
        plan = investigate(bundle, Interpreter("lexical"))
        result = assess(self.store, self.index, bundle, plan)
        result["plan"] = plan
        audit(self.store,r,result)
        return bundle, result

    def test_verified_playback_and_negative_control(self):
        # Find a real slot from the language of the handoff without assuming any ad ID.
        for r in self.requests:
            b = load_evidence(self.store,r)
            if any("maximum" in ((d["current_limit"] or {}).get("reason") or "").lower()
                   and d["video_segments"] for d in b["deliveries"]):
                break
        else:
            self.fail("No timed slot in dataset")
        bundle, result = self.run_request(r)
        rows = [x for x in result["creative"]["deliveries"] if x["requires_review"]]
        self.assertTrue(any(x["playback"]["fits_duration"] is False for x in rows))
        self.assertTrue(result["allocations"])
        self.assertFalse(decide(bundle,result["plan"])["allocations"])
        bad = deepcopy(result)
        inspected = next(x for x in bad["creative"]["deliveries"] if x["approved"])
        inspected["reference"]["ms"] = inspected["playback"]["windows"][0][1]
        with self.assertRaisesRegex(ValueError, "unserved"):
            audit(self.store,r,bad)
        # Remove the delivery history. The master file is no longer enough.
        for d in bundle["deliveries"]:
            d["video_segments"] = []
        self.assertFalse(assess(self.store,self.index,bundle,result["plan"])["allocations"])

    def test_revoke_signed_crop_and_keep_metrics_unchanged(self):
        r = next(r for r in self.requests if "signed placement crop" in r["question"])
        original, result = self.run_request(r)
        self.assertTrue(result["required_edits"])
        changed = dict(r, question=r["question"].split("The creative team")[0] +
                       " The entire image is locked through the deadline.")
        _, blocked = self.run_request(changed)
        self.assertEqual(result["decision_metrics"], blocked["decision_metrics"])
        self.assertFalse(blocked["allocations"])
        self.assertFalse(blocked["required_edits"])
        self.assertTrue(any("visible address conflicts with market" in d["reasons"]
                            for d in blocked["creative"]["deliveries"]))

    def test_changed_file_hash_fails_audit(self):
        for r in self.requests:
            _, result = self.run_request(r)
            image = next((d for d in result["creative"]["deliveries"] if d["format"] == "image"), None)
            if image:
                image["assets"][0] = "wrong image"
                with self.assertRaisesRegex(ValueError, "media hash"):
                    audit(self.store,r,result)
                return
        self.fail("No still image in catalog")


if __name__ == "__main__":
    unittest.main()
