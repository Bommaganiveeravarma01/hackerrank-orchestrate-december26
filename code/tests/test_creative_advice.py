"""Creative advice must track the actual asset, clearance and proposed intervention."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from creative_advice import creative_recommendations


class TestCreativeAdvice(unittest.TestCase):
    def setUp(self):
        self.bundle = {"request": {"question": "Which ad should run?"}}
        self.row = dict(ad_id="a", scope_id="north", delivery_id="d", condition_source="review",
                        approved=True, requires_review=True, format="image", body="Try it now.",
                        cta="Learn more", requirement="Keep the product visible.")
        self.plan = dict(creative={"deliveries":[self.row]}, comparisons=[],
                         allocations=[dict(scope={"scope_id":"north"}, ad_variant_id="a", allocation_usd=5)])

    def advice(self):
        return creative_recommendations(self.bundle, self.plan)

    def test_only_relevant_actions(self):
        self.row.update(requires_review=False)
        self.assertEqual([], self.advice())
        self.row.update(requires_review=True)
        self.bundle["peer_deliveries"] = [{"delivery_id":"other"}]
        self.assertEqual([], self.advice())
        self.bundle.pop("peer_deliveries")
        self.bundle["request"]["question"] = "Is our engagement target credible?"
        self.assertEqual([], self.advice())

    def test_crop_respects_clearance(self):
        self.row.update(crop_top_pct=68, address={"top":.75, "text":"Other town"})
        self.plan["creative"]["deliveries"].append(dict(self.row, delivery_id="repeat"))
        advice, = self.advice()
        self.assertIn("top 68%", advice["proposed_change"])
        self.assertIn("CTA unchanged", advice["proposed_change"])
        self.assertIn("Other town", advice["reference"])
        self.assertIn("review", advice["source_ids"])
        self.row.update(approved=False, reasons=["visible address conflicts with market"])
        self.plan["allocations"] = []
        advice, = self.advice()
        self.assertIn("Hold", advice["proposed_change"])
        self.assertNotIn("68%", advice["proposed_change"])

    def test_video_reference_preserves_source_offsets(self):
        self.row.update(format="video", screen_evidence={"Button": {"ms":33500}},
                        playback={"windows":[[31000,34500]], "window_basis":"delivery_playback",
                                  "segments":[{"source_id":"segment"}]})
        advice, = self.advice()
        self.assertIn("Served 00:31–00:34.5", advice["reference"])
        self.assertIn("Button at 00:33.5", advice["reference"])
        self.assertIn("segment", advice["source_ids"])
        self.row["playback"]["window_basis"] = "measured_segments"
        self.assertNotIn("Served", self.advice()[0]["reference"])

    def test_preserves_gallery_position(self):
        self.row.update(format="gallery", cards=[{"card":1},{"card":2, "same_image_as":["still"]}])
        advice, = self.advice()
        self.assertIn("Card 2", advice["reference"])
        self.assertIn("still", advice["source_ids"])

    def test_video_text_with_price_keeps_qualifiers(self):
        self.row.update(format="video", reference={"ms":0, "matched_text":["starting"],
                        "ocr":["Starting at", "$8", "perperson", "for2people"]})
        advice, = self.advice()
        self.assertIn("$8 per person for 2 people", advice["reference"])
        self.assertIn("00:00", advice["reference"])

    def test_future_idea_without_existing_ad(self):
        self.row.update(requires_review=False)
        self.plan["comparisons"].append(dict(status="proposed", ad_variant_id=None,
            proposed_change="Show a packing checklist.", varied=["first image"],
            source_line="Prepare for tomorrow.", source_ids=["brief"]))
        advice, = self.advice()
        self.assertIsNone(advice["ad_variant_id"])
        self.assertEqual(["brief"], advice["source_ids"])

    def test_separate_experiment_with_segment_evidence(self):
        self.plan["comparisons"].append(dict(status="proposed", ad_variant_id="a", scope_id="north",
                                             proposed_change="Open with the logo.", varied=["opening shot"],
                                             segments=[dict(source_id="s1",reference="00:04–00:08",
                                                            playbacks_at_start=40,cta_clicks=3,
                                                            cta_per_100_starts=7.5)]))
        now, later = self.advice()
        self.assertNotIn("logo", now["proposed_change"])
        self.assertIn("test", later["proposed_change"])
        self.assertIn("7.5 per 100", later["reference"])
        self.assertTrue({"a","d","review","s1"}.issubset(later["source_ids"]))

    def test_preserve_cue_without_spending(self):
        self.plan["allocations"] = []
        advice, = self.advice()
        self.assertIn("Hold", advice["proposed_change"])
        self.assertIn("product visible", advice["reference"])


if __name__ == "__main__":
    unittest.main()
