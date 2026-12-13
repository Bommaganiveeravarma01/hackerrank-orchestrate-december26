"""Tests for unsupported claims, late evidence and proposed expenses."""
from copy import deepcopy
import os
from pathlib import Path
import sys
import unittest

CODE = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(CODE))
from comparisons import differences
from evaluation.check_comparisons import check_design, verify_option, worked_fields
from evaluation.check_arms import audit_arms
from experiment_costs import test_options
from model import Interpreter
from planning import investigate,load_evidence
from proposals import draft_edit, segment_hypothesis, schedule
from retrieval import EvidenceStore,read_requests

DATA = Path(os.environ.get("AD_DATASET", CODE.parent/"dataset"))


def arm(count, price=50):
    return dict(result=dict(primary=dict(name="cost_per_outcome", status="confirmed"),
                            secondary=dict(status="pending"),qualifying_outcomes=count,spend_usd=price))


class ComparisonBoundaries(unittest.TestCase):
    def test_count_lift_and_price_change_are_different(self):
        diff = differences({"A":arm(10), "B":arm(25)})
        self.assertEqual(diff["primary_change_pct"],-60)
        self.assertEqual(diff["outcome_lift_pct"],150)
        self.assertNotIn("secondary_change_pp",diff)
        self.assertEqual(diff["better_primary"],"B")

    def test_unequal_spend_and_unknown_outcomes(self):
        self.assertNotIn("outcome_lift_pct",differences({"A":arm(5),"B":arm(10,200)}))
        self.assertEqual(differences({"A":arm(5),"B":{"result":None}}),{})
        pending = arm(None)
        pending["result"]["primary"]["status"]="pending"
        self.assertNotIn("better_primary",differences({"A":arm(5),"B":pending}))

    def test_hyphenated_ordinal(self):
        _,edit = draft_edit("The draft creative question is ‘does moving the first-order cue earlier help?’")
        self.assertIn("first-order cue",edit)

    def test_normalized_segment_signal(self):
        def part(id,clicks,n,ms):
            return dict(source_id=id,reference=id,cta_clicks=clicks,playbacks_at_start=n,
                        cta_per_100_starts=clicks*100/n,example_frame=dict(ms=ms,ocr=["Choose a plan"]))
        video={"playback":{"segments":[part("first",50,1000,0),part("next",10,100,6000)],
                           "peak_cta_source_id":"next"}}
        suggestion = segment_hypothesis(video)
        self.assertEqual(suggestion["source_ids"],["first","next"])
        self.assertEqual(suggestion["reference"]["ms"],6000)
        self.assertEqual(suggestion["segments"][1]["cta_per_100_starts"],10)

    def test_missing_setup_fee_fails_even_with_balanced_cost(self):
        q="Experiment costs $12 per arm plus a one-time $7 setup fee."
        option=dict(estimated_cost_usd=24,available_for_test_usd=29,media_per_arm_usd=12,
                    one_time_fee_usd=0,fits_budget=True,shortfall_usd=0,feasible=True)
        with self.assertRaisesRegex(ValueError,"setup fee"):
            verify_option(option,29,q)

    def test_suppress_false_on_time_report(self):
        q=("Report by March 13. The slot starts March 11. It costs $10 per arm. "
           "The slot takes 12 recipients, with 17 available per arm and 6 assigned per arm per day. "
           "Allow one day after delivery.")
        b=dict(deliveries=[],request=dict(case_id="trial",question=q,as_of="2026-03-01"))
        option,=test_options(b,3000)
        self.assertFalse(option["fits_deadline"])
        self.assertIsNone(schedule([option])["selected_slot"])
        option["result_date"]="2026-03-13"
        option["fits_deadline"]=True
        with self.assertRaisesRegex(ValueError,"delivery or review date"):
            verify_option(option,30,q)

    def test_proposal_costs_checked_against_worked_examples(self):
        example = dict(status="proposed",comparison_id=None,estimated_cost_usd=100,fits_budget=False)
        with self.assertRaisesRegex(ValueError,"Worked experiment"):
            worked_fields(dict(comparisons=[dict(example,fits_budget=True)]),[example])

    def test_conditional_test_with_missing_count_is_rejected(self):
        b=dict(request=dict(case_id="test",as_of="2026-02-01",
                            question="Test ad_99 only if there is a settled count of zero."),
               deliveries=[dict(scope_eligible=True,current_limit=None,ad_id="ad_99",
                                outcome=dict(count=None,settles_on="2026-02-05"))])
        with self.assertRaisesRegex(ValueError,"settled zero"):
            check_design(b,dict(comparisons=[dict(status="proposed")],creative=dict(deliveries=[])))

    def test_arm_and_proposal_mutations_in_actual_pipeline(self):
        import importlib.util
        from vision import DEFAULT_HOME,MediaIndex
        if not (DEFAULT_HOME/"models").is_dir() or not importlib.util.find_spec("rapidocr_onnxruntime"):
            self.skipTest("Local models are required to inspect real media")
        from creative import assess
        with EvidenceStore(DATA) as store:
            for r in read_requests(DATA,samples=True):
                bundle=load_evidence(store,r)
                plan=investigate(bundle,Interpreter("lexical"))
                if plan["evidence"]["experiments"] and "design" in {x["name"] for x in plan["operations"]}:
                    break
            else:
                self.fail("Expected a worked case with a historical test and follow-up")
            run=assess(store,MediaIndex(),bundle,plan)
            run["plan"]=plan
            audit_arms(bundle,run)
            check_design(bundle,run)
            altered=deepcopy(run)
            completed=next(c for c in altered["comparisons"] if c["status"]=="analyzed")
            first=completed["arms"][0]
            completed["arm_results"][first]["result"]["qualifying_outcomes"]+=1
            with self.assertRaises(ValueError):
                audit_arms(bundle,altered)
            next(c for c in run["comparisons"] if c["status"]=="proposed")["decision_rule"]="Choose the most clicks."
            with self.assertRaisesRegex(ValueError,"switch rule"):
                check_design(bundle,run)


if __name__ == "__main__":
    unittest.main()
