"""Mutation tests on final evidence claims, separate from the production generator."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from evaluation.check_claims import verify


class ClaimChecks(unittest.TestCase):
    def setUp(self):
        self.bundle = dict(request=dict(case_id="req", as_of="2026-08-15", question="Which creative?"),
                           deliveries=[], peer_deliveries=[], scopes=[], peer_ads={},
                           ads={"local": dict(ad_copy="Try the new style.")})
        self.plan = dict(allocations_json=[dict(ad_variant_id="local")],
                         creative_recommendations_json=[], comparisons_json=[],
                         evidence_refs_json=[], rationale="Keep the offer.")
        self.trace = dict(recommendation=self.plan, creative=dict(deliveries=[]))

    def verify(self):
        return verify(self.bundle, self.trace)

    def test_no_experiment_claim(self):
        self.assertIn("No creative", self.verify())
        self.plan["rationale"] = "The headline change caused the lift."
        with self.assertRaisesRegex(ValueError, "Causal"):
            self.verify()

    def test_finding_cannot_reverse_order_or_invent_lift(self):
        def arm(n):
            return dict(result=dict(spend_usd=20, qualifying_outcomes=n,
                                    secondary=dict(status="pending")))
        finding = ("A had $20 spent, 10 qualifying outcomes. B had $20 spent, 15 qualifying outcomes. "
                   "B has the better observed primary result. At equal spend it delivered "
                   "50% more qualifying outcomes than A.")
        t = dict(status="analyzed", claim_type="isolated", varied=["caption"], assignment="randomized",
                 outstanding_reports=True, arms=["A","B"], arm_results={"A":arm(10), "B":arm(15)},
                 differences=dict(equal_spend=True, better_primary="B"), finding=finding,
                 scope_of_claim="Only the caption differs.")
        self.plan["comparisons_json"].append(t)
        self.assertIn("historical comparison", self.verify())
        for old, new in [("50%", "80%"), ("B has", "A has"), ("15 qualifying", "16 qualifying")]:
            t["finding"] = finding.replace(old, new)
            with self.assertRaises(ValueError):
                self.verify()

    def test_proposed_edit_must_match_advice(self):
        self.plan["comparisons_json"].append(dict(status="proposed", ad_variant_id="local",
                                                   proposed_change="Test a new headline."))
        with self.assertRaisesRegex(ValueError, "proposed test"):
            self.verify()

    def placement(self):
        self.bundle["deliveries"].append(dict(delivery_id="d", ad_id="local",
            current_limit=dict(limit_id="approval", reason="Keep the logo.")))
        self.trace["creative"]["deliveries"].append(dict(ad_id="local", delivery_id="d",
            requires_review=True, condition_source="approval", requirement="Keep the logo.",
            approved=True, reference=dict(ms=1400, ocr=["Local brand"]),
            playback=dict(windows=[[1000,2900]], window_basis="delivery_playback")))
        item = dict(ad_variant_id="local", proposed_change="Retain the same shot.",
                    reference="Served 00:01–00:02.9 · Frame at 00:01.4 · Keep the logo.",
                    source_ids=["d","local","approval"])
        self.plan["creative_recommendations_json"].append(item)
        self.assertIn("creative reference", self.verify())
        return item

    def test_unserved_frame(self):
        item = self.placement()
        item["reference"] = item["reference"].replace("00:01.4","00:04")
        with self.assertRaisesRegex(ValueError, "frame|timestamp"):
            self.verify()

    def test_missing_signoff(self):
        self.placement()["source_ids"].remove("approval")
        with self.assertRaisesRegex(ValueError,"sign-off|placement reference"):
            self.verify()

    def test_changed_cue_or_edit(self):
        item = self.placement()
        item["proposed_change"] = "Replace the button."
        with self.assertRaisesRegex(ValueError,"Unapproved"):
            self.verify()
        item["proposed_change"] = "Keep it."
        item["reference"] = item["reference"].replace("logo", "product")
        with self.assertRaisesRegex(ValueError, "cue"):
            self.verify()

    def test_fabricated_ocr(self):
        self.placement()["reference"] += " · OCR reads “Free delivery”"
        with self.assertRaisesRegex(ValueError,"wording"):
            self.verify()

    def test_peer_inspiration_preserves_terms(self):
        self.bundle["peer_ads"]["peer"] = dict(brand="Other",ad_copy="Free delivery today!")
        item = dict(ad_variant_id="local", reference="Other peer copy “Free delivery today!”",
                    source_ids=["peer","local"], proposed_change="Use a shorter headline.")
        self.plan["creative_recommendations_json"].append(item)
        self.assertIn("peer idea",self.verify())
        item["proposed_change"] = "Offer free delivery to all customers."
        with self.assertRaisesRegex(ValueError,"incentive"):
            self.verify()
        item["reference"] = "Other peer copy “Different headline”"
        with self.assertRaisesRegex(ValueError,"quotation"):
            self.verify()

    def test_package_cannot_identify_one_cause(self):
        self.plan["comparisons_json"].append(dict(status="analyzed", claim_type="package",
            varied=["caption","image"], assignment="randomized", differences={}, arms=[],
            finding="Individual effects are confounded.", scope_of_claim="Full variants only."))
        self.assertIn("historical comparison", self.verify())
        self.plan["rationale"] = "Changing the image caused the lift."
        with self.assertRaisesRegex(ValueError,"causal"):
            self.verify()

    def test_unequal_windows_cannot_support_transfer(self):
        self.bundle["request"]["question"] = "Use delivery_89 as a benchmark."
        self.bundle["scopes"] = [dict(scope_id="west",region="West")]
        for did,count,start in (("delivery_89",4,"01"),("today",2,"08")):
            report = dict(stage="funnel",reported_on="2026-08-15",report_id=did+"-clicks",
                          count=count,event="outbound_click",measurement_definition=(
                              f"Paid outbound clicks. Reporting window 2026-08-{start} through 2026-08-14."))
            self.bundle["deliveries"].append(dict(ad_id="local",scope_eligible=True,
                scope_id="west",impressions=100,delivery_id=did,outcome_reports=[report]))
            self.plan["evidence_refs_json"].extend([dict(source_id=did),dict(source_id=report["report_id"])])
        self.plan["rationale"] = "4.00% spans a longer period than 2.00%."
        self.assertIn("noncomparable",self.verify())
        self.plan["rationale"] = "4.00% can guide our target against 2.00%."
        with self.assertRaisesRegex(ValueError,"Benchmark"):
            self.verify()


if __name__ == "__main__":
    unittest.main()
