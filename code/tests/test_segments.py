"""Synthetic counterexamples and local cutoff-filtered integration checks."""
import json
import os
from pathlib import Path
import sys
import unittest

CODE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CODE))
from retrieval import EvidenceStore, read_requests
from segments import analyze_segments

DATA = Path(os.environ.get("AD_DATASET", CODE.parent / "dataset"))


def row(start, end, starts, finishes, clicks):
    return dict(delivery_id="d", segment_report_id=str(start), segment_start_ms=start,
                segment_end_ms=end, playbacks_at_start=starts, playbacks_at_end=finishes,
                cta_clicks=clicks, reported_on="2025-09-05")


def delivery(*rows):
    return dict(delivery_id="d", video_starts=100, video_segments=rows,
                current_limit={"reason": "The played portion has a maximum 3-second slot.",
                               "limit_id": "quote"})


class SegmentTests(unittest.TestCase):
    def test_original_offsets_and_click_denominators(self):
        data = delivery(row(13000, 15000, 60, 45, 4), row(12000, 13000, 100, 60, 5))
        result = analyze_segments(data)
        self.assertEqual(result["windows"], [[12000, 15000]])
        self.assertTrue(result["fits_duration"])
        self.assertEqual(result["duration_ms"], 3000)
        later = result["segments"][1]
        self.assertEqual(later["reference"], "00:13–00:15")
        self.assertEqual(later["retention_pct"], 75)
        self.assertEqual(later["cta_per_100_starts"], 6.67)
        self.assertEqual(result["peak_cta_source_id"], later["source_id"])
        self.assertEqual(result["peak_minus_first_per_100_starts"], 1.67)
        data["current_limit"]["reason"] = "The played portion may run at most 2.9 seconds."
        self.assertFalse(analyze_segments(data)["fits_duration"])

    def test_coverage_gaps_and_missing_clicks(self):
        data = delivery(row(0, 1000, 100, 70, 0), row(1500, 3000, 70, 40, None),
                        row(3000, 9000, 0, 0, 0))
        result = analyze_segments(data)
        self.assertEqual(result["windows"], [[0, 1000], [1500, 3000]])
        self.assertEqual(result["window_basis"], "measured_segments")
        self.assertIsNone(result["fits_duration"])
        self.assertEqual([s["cta_per_100_starts"] for s in result["segments"]], [0, None, None])
        self.assertEqual(analyze_segments(delivery())["windows"], [])

    def test_no_inference_from_telemetry_alone(self):
        data = delivery(row(61750, 62780, 100, 92, 3))
        data["current_limit"] = {"reason": "Maximum 1-second placement.", "limit_id": "spec"}
        result = analyze_segments(data)
        self.assertEqual(result["segments"][0]["reference"], "01:01.75–01:02.78")
        self.assertIsNone(result["fits_duration"])
        data["ab_tests"] = [{"comparison_id": "comparison", "changed_element": "See delivery playback window."}]
        self.assertFalse(analyze_segments(data)["fits_duration"])
        data["video_starts"] = 150
        self.assertIsNone(analyze_segments(data)["fits_duration"])

    def test_keep_only_current_snapshot_per_range(self):
        old = row(0, 1000, 100, 60, 5)
        revised = dict(old, cta_clicks=3, reported_on="2025-09-06", segment_report_id="revised")
        result = analyze_segments(delivery(revised, old))
        self.assertEqual(len(result["segments"]), 1)
        self.assertEqual(result["peak_cta_source_id"], "revised")
        with self.assertRaises(ValueError):
            analyze_segments(delivery(dict(old, delivery_id="other")))

    def test_visible_delivery_records(self):
        count = 0
        with EvidenceStore(DATA) as store:
            for sample in (False, True):
                for request in read_requests(DATA, samples=sample):
                    for item in store.retrieve(request)["deliveries"]:
                        result = analyze_segments(item)
                        json.dumps(result, allow_nan=False)
                        records = {r["segment_report_id"]:r for r in item["video_segments"]}
                        for segment in result["segments"]:
                            source = records[segment["source_id"]]
                            self.assertLessEqual(source["reported_on"], request["as_of"])
                            if source["playbacks_at_start"]:
                                self.assertTrue(any(a <= segment["start_ms"] < segment["end_ms"] <= b
                                                    for a,b in result["windows"]))
                            count += 1
        self.assertGreater(count, 0)
