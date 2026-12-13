"""Counterexamples for the boundary between a controlled edit and a package test."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from design_evidence import design_evidence


class TestDesignEvidence(unittest.TestCase):
    def setUp(self):
        self.test = dict(comparison_id="ab", arms={"A": ["left"], "B": ["right"]}, changes=["caption"])
        self.rows = []
        self.bundle = dict(scopes=[dict(scope_id="s", audience="students", eligible=1, language="en-US",
                                       region="North")], deliveries=[])
        for i, (arm, did) in enumerate([("A","left"), ("B","right")]):
            record = dict(arm_id=arm, comparison_id="ab", assignment_method="Randomized groups",
                          changed_element="Creative", held_fixed="Offer and destination held fixed.")
            self.bundle["deliveries"].append(dict(delivery_id=did, scope_id="s", delivery_date="2026-07-01",
                                                   spend_usd=40, ab_tests=[record]))
            self.rows.append(dict(delivery_id=did, ad_id=did, format="image", assets=["shared"],
                                  cta="Start", body=("Try today. " if i else "") + "For members only."))

    def run_check(self):
        return design_evidence(self.bundle, self.test, self.rows)

    def test_original_body_preserved(self):
        design = self.run_check()
        self.assertEqual(design["claim_type"], "isolated")
        self.assertIn("added opening line", design["varied"])
        self.assertIn("original body copy", design["held_fixed"])

    def test_language_plus_cta(self):
        self.test["changes"].append("cta")
        self.rows[1].update(cta="Read more", body="Prueba hoy.")
        self.bundle["deliveries"][1]["ab_tests"][0]["changed_element"] = "Primary ad copy language from English to Spanish."
        design = self.run_check()
        self.assertEqual(design["claim_type"], "package")
        self.assertIn("Spanish", str(design["varied"]))
        self.assertIn("en-US", str(design["held_fixed"]))
        self.assertNotIn("CTA", design["held_fixed"])

    def test_playback_is_distinct_from_master(self):
        self.test["changes"] = ["playback"]
        for row in self.rows:
            row.update(body="Hello.",format="video")
        design = self.run_check()
        self.assertIn("served video window", design["varied"])
        self.assertIn("source asset", design["held_fixed"])
        self.assertIn("particular visual detail", design["scope_of_claim"])

    def test_destination_does_not_follow_unchanged_button(self):
        self.test["changes"] = ["media"]
        self.bundle["deliveries"][1]["ab_tests"][0]["changed_element"] = "Different advertised edition and destination."
        self.rows[1].update(assets=["updated"], body=self.rows[0]["body"])
        design = self.run_check()
        self.assertIn("destination", design["varied"])
        self.assertNotIn("destination", design["held_fixed"])
        self.assertEqual(design["claim_type"], "package")

    def test_arbitrary_refill_blocks_pooling(self):
        self.test["arms"]["B"].append("refill")
        replacement = dict(self.bundle["deliveries"][1], delivery_id="refill")
        replacement["ab_tests"] = [dict(replacement["ab_tests"][0], assignment_method="Repeat shoppers from another group.")]
        self.bundle["deliveries"].append(replacement)
        self.rows.append(dict(self.rows[1], delivery_id="refill"))
        design = self.run_check()
        self.assertEqual(design["assignment"], "compromised")
        self.assertFalse(design["poolable_arms"]["B"])
        self.assertEqual(design["claim_type"], "descriptive")
        self.assertNotIn("total arm spend", design["held_fixed"])
