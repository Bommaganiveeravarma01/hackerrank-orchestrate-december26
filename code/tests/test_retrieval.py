"""Regression checks for evidence selection. No answer file is opened."""
import json
import os
import sqlite3
import sys
import unittest
from collections import defaultdict
from pathlib import Path

CODE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CODE))
from retrieval import EvidenceStore, current_limit, latest, read_requests

DATA = Path(os.environ.get("AD_DATASET", CODE.parent / "dataset")).resolve()


def scan(table):
    # Independent full-table scan. Avoid repeating the retrieval joins in the tests.
    connection = sqlite3.connect((DATA / f"{table}.sqlite").as_uri() + "?mode=ro", uri=True)
    try:
        connection.row_factory = sqlite3.Row
        return [dict(row) for row in connection.execute(f"SELECT * FROM {table}")]
    finally:
        connection.close()


def group(rows, field):
    index = defaultdict(list)
    for row in rows:
        index[row[field]].append(row)
    return index


class SelectionTests(unittest.TestCase):
    def test_revisions_pending_and_zero(self):
        rows = [
            dict(metric="returns", reported_on="2026-01-02", numerator=None),
            dict(metric="clicks", reported_on="2026-01-03", numerator=10),
            dict(metric="returns", reported_on="2026-01-01", numerator=0),
        ]
        self.assertIsNone(latest(rows, metric="missing"))
        self.assertIsNone(latest(rows, metric="returns")["numerator"])
        self.assertEqual(latest(rows[1:], metric="returns")["numerator"], 0)

    def test_require_publication_and_effective_date(self):
        history = [
            dict(effective_on="2026-01-01", reported_on="2026-01-01"),
            dict(effective_on="2026-01-04", reported_on="2026-01-02"),
            dict(effective_on="2026-01-02", reported_on="2026-01-03"),
        ]
        self.assertIsNone(current_limit(history, "2025-12-31"))
        for i, day in [(0, "02"), (2, "03"), (1, "04")]:
            self.assertEqual(current_limit(history, "2026-01-" + day), history[i])


class DatasetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.store = EvidenceStore(DATA)
        cls.requests = [r for sample in (False, True) for r in read_requests(DATA, samples=sample)]

    @classmethod
    def tearDownClass(cls):
        cls.store.close()

    def test_read_only_and_missing_case(self):
        with self.assertRaises(sqlite3.OperationalError):
            self.store.db.execute("CREATE TABLE inspection (id INT)")
        with self.assertRaises(KeyError):
            self.store.retrieve(dict(self.requests[0], case_id="__invalid__"))

    def test_all_creatives(self):
        for ad in scan("ads"):
            actual = self.store.creative(ad["ad_id"], ad["campaign_id"])
            self.assertEqual(actual["media_paths"], ad["media_path"].splitlines())
            for asset in actual["media_paths"]:
                with self.store.media_file(asset).open("rb") as stream:
                    header = stream.read(16)
                self.assertTrue(header.startswith(b"\xff\xd8\xff") or header[4:8] == b"ftyp")
        with self.assertRaises(ValueError):
            self.store.media_file("marketing_requests.csv")

    def test_every_case_against_independent_scans(self):
        scopes = group(scan("case_scopes"), "case_id")
        deliveries = group(scan("delivery_report"), "scope_id")
        limits = group(scan("ad_limits"), "scope_id")
        ads = {a["ad_id"]: a for a in scan("ads")}
        reports = {k: group(scan(table), "delivery_id") for k, table in (
            ("outcome_reports", "outcome_reports"), ("secondary_reports", "secondary_reports"),
            ("ab_tests", "ab_tests"), ("video_segments", "video_segment_metrics"))}
        self.assertTrue(self.requests)
        flags = {s["scope_id"]: s["eligible"] for rows in scopes.values() for s in rows}
        self.assertEqual({r["case_id"] for r in self.requests}, set(scopes) - {None})
        for req in self.requests:
            with self.subTest(case=req["case_id"]):
                b = self.store.retrieve(req, include_peers=True)
                json.dumps(b, allow_nan=False)
                cutoff = req["as_of"]
                self.assertIn(f"`{req['campaign_id']}`", b["brief"]["text"])
                self.assertCountEqual(b["scopes"], scopes[req["case_id"]])
                for peer in (False, True):
                    source = "peer" if peer else "campaign"
                    eligible_scopes = scopes[None if peer else req["case_id"]]
                    expected = [d for s in eligible_scopes for d in deliveries[s["scope_id"]]
                                if d["delivery_date"] <= cutoff
                                and ads[d["ad_id"]]["campaign_id"] == req["campaign_id"]
                                and ads[d["ad_id"]]["ad_source"] == source]
                    found = b["peer_deliveries" if peer else "deliveries"]
                    self.assertCountEqual([d["delivery_id"] for d in found],
                                          [d["delivery_id"] for d in expected])
                    for d in found:
                        for key, index in reports.items():
                            visible = [r for r in index[d["delivery_id"]] if r["reported_on"] <= cutoff]
                            self.assertCountEqual(d[key], visible)
                        if peer:
                            self.assertNotIn("scope_eligible", d)
                            continue
                        self.assertEqual(d["scope_eligible"], flags[d["scope_id"]] == 1)
                        for key, field, name in (("outcome", "event", req["success_event"]),
                                                 ("secondary", "metric", req["secondary_metric"])):
                            candidates = [r for r in d[key + "_reports"] if r[field] == name
                                          and r.get("stage", "outcome") == "outcome"]
                            candidates.sort(key=lambda r: r["reported_on"])
                            self.assertEqual(d[key], candidates[-1] if candidates else None)
                        history = [r for r in limits[d["scope_id"]] if r["ad_id"] == d["ad_id"]
                                   and r["reported_on"] <= cutoff]
                        self.assertCountEqual(d["limit_history"], history)
                        active = [r for r in history if r["effective_on"] <= cutoff]
                        active.sort(key=lambda r: (r["effective_on"], r["reported_on"]))
                        self.assertEqual(d["current_limit"], active[-1] if active else None)

    def test_earlier_cutoff_excludes_later_reports(self):
        req = dict(self.requests[0], as_of="1900-01-01")
        b = self.store.retrieve(req, include_peers=True)
        self.assertEqual(b["deliveries"], [])
        self.assertEqual(b["peer_deliveries"], [])
        self.assertEqual(b["ads"], {})


if __name__ == "__main__":
    unittest.main()
