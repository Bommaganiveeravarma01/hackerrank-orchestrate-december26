"""Read-only evidence tools. Preserve original IDs, dates, nulls and units."""
import csv
import re
import sqlite3
from collections import defaultdict
from datetime import date
from pathlib import Path

TABLES = ("case_scopes", "delivery_report", "ads", "ad_limits",
          "outcome_reports", "secondary_reports", "ab_tests", "video_segment_metrics")


def read_requests(dataset, *, samples=False):
    """Keep CSV strings exact. Money can be parsed as Decimal by the planner."""
    name = "sample_marketing_requests.csv" if samples else "marketing_requests.csv"
    seen = set()
    with (Path(dataset) / name).open(encoding="utf-8-sig", newline="") as stream:
        for row in csv.DictReader(stream):
            if not row["case_id"] or row["case_id"] in seen:
                raise ValueError(f"Missing or duplicate case ID in {name}: {row['case_id']}")
            seen.add(row["case_id"])
            date.fromisoformat(row["as_of"])
            yield row


def latest(rows, **match):
    """One report per series, never a sum of successive snapshots."""
    matching = (row for row in rows if all(row[k] == v for k, v in match.items()))
    return max(matching, key=lambda r: r["reported_on"], default=None)


def current_limit(history, cutoff):
    """A published clearance may apply only to a future booking window."""
    active = (r for r in history if r["reported_on"] <= cutoff and r["effective_on"] <= cutoff)
    return max(active, key=lambda r: (r["effective_on"], r["reported_on"]), default=None)


class EvidenceStore:
    """Use one store for a batch. No access to sample answers or predictions."""

    def __init__(self, dataset):
        self.root = Path(dataset).resolve(strict=True)
        self.briefs = {}
        for path in sorted((self.root / "campaign_briefs").glob("*.md")):
            body = path.read_text(encoding="utf-8")
            match = re.search(r"Campaign ID\*\*\s*`([^`]+)`", body)
            if not match or match[1] in self.briefs:
                raise ValueError(f"Missing or duplicate campaign ID in {path.name}")
            self.briefs[match[1]] = {"path": str(path.relative_to(self.root)), "text": body}

        self.db = sqlite3.connect(":memory:", uri=True)
        self.db.row_factory = sqlite3.Row
        try:
            for table in TABLES:
                uri = (self.root / (table + ".sqlite")).as_uri() + "?mode=ro"
                self.db.execute(f"ATTACH DATABASE ? AS db_{table}", (uri,))
            self.db.execute("PRAGMA query_only=ON")
        except Exception:
            self.db.close()
            raise

    def __enter__(self):
        return self

    def close(self):
        self.db.close()

    def __exit__(self, *args):
        self.close()

    def _rows(self, sql, params=()):
        return [dict(row) for row in self.db.execute(sql, params)]

    def get_brief(self, campaign_id):
        return self.briefs[campaign_id].copy()

    def creative(self, ad_id, campaign_id):
        """Resolve every frame of a carousel in catalog order, including text-only ads."""
        rows = self._rows("SELECT * FROM ads WHERE ad_id=? AND campaign_id=?",
                          (ad_id, campaign_id))
        if not rows:
            raise KeyError(f"Unknown ad {ad_id} for {campaign_id}")
        ad = rows[0]
        paths = ad.pop("media_path").splitlines()
        ad["media_paths"] = [p.strip() for p in paths if p.strip()]
        return ad

    def media_file(self, relative_path):
        """Only resolve existing assets inside the dataset media directory."""
        path = (self.root / relative_path).resolve(strict=True)
        if not path.is_relative_to(self.root / "media") or not path.is_file():
            raise ValueError(f"Invalid media path: {relative_path}")
        return path

    def _reports(self, table, ids, cutoff):
        # Read each table separately. Joining several one-to-many tables together
        # would repeat spend, outcomes and A/B arms for every matching row.
        groups = defaultdict(list)
        if ids:
            marks = ",".join("?" for _ in ids)
            sql = (f"SELECT * FROM {table} WHERE delivery_id IN ({marks}) "
                   "AND reported_on <= ? ORDER BY delivery_id, reported_on, rowid")
            for row in self._rows(sql, [*ids, cutoff]):
                groups[row["delivery_id"]].append(row)
        return groups

    def _performance(self, request, deliveries, *, peer=False):
        cutoff = request["as_of"]
        ids = [d["delivery_id"] for d in deliveries]
        outcomes = self._reports("outcome_reports", ids, cutoff)
        secondary = self._reports("secondary_reports", ids, cutoff)
        tests = self._reports("ab_tests", ids, cutoff)
        segments = self._reports("video_segment_metrics", ids, cutoff)
        for item in deliveries:
            key = item["delivery_id"]
            item.update(outcome_reports=outcomes[key], secondary_reports=secondary[key],
                        ab_tests=tests[key], video_segments=segments[key])
            if not peer:
                # Keep pending snapshots intact. Do not substitute a funnel event,
                # a different secondary metric or a previously confirmed count.
                item["outcome"] = latest(outcomes[key], stage="outcome",
                                         event=request["success_event"])
                item["secondary"] = latest(secondary[key], metric=request["secondary_metric"])
        return deliveries

    def peer_evidence(self, request, delivery_id=None):
        """Campaign-linked peer evidence is for comparison only. Never pool it."""
        sql = """SELECT d.*, s.country, s.region, s.audience, s.platform, s.channel,
                        s.device, s.os, s.language, s.age_band
                 FROM delivery_report d JOIN ads a USING(ad_id)
                 JOIN case_scopes s USING(scope_id)
                 WHERE a.campaign_id=? AND a.ad_source='peer'
                   AND s.case_id IS NULL AND d.delivery_date<=?"""
        params = [request["campaign_id"], request["as_of"]]
        if delivery_id is not None:
            sql += " AND d.delivery_id=?"
            params.append(delivery_id)
        rows = self._rows(sql + " ORDER BY d.delivery_id", params)
        return self._performance(request, rows, peer=True)

    def retrieve(self, request, *, include_peers=False):
        """Return a JSON-ready bundle for one request, with optional peer context."""
        campaign = request["campaign_id"]
        cutoff = date.fromisoformat(request["as_of"]).isoformat()
        case_id = request["case_id"]
        scopes = self._rows("SELECT * FROM case_scopes WHERE case_id=? ORDER BY scope_id",
                            (case_id,))
        if not scopes:
            raise KeyError(f"No scopes for {case_id}")
        # Use case_id for budget evidence. campaign_id alone mixes unrelated requests.
        deliveries = self._rows("""
            SELECT d.* FROM delivery_report d JOIN case_scopes s USING(scope_id)
            WHERE s.case_id=? AND d.delivery_date<=? ORDER BY d.delivery_id
        """, (case_id, cutoff))
        limits = defaultdict(list)
        for limit in self._rows("""
            SELECT l.* FROM ad_limits l JOIN case_scopes s USING(scope_id)
            WHERE s.case_id=? AND l.reported_on<=? ORDER BY l.reported_on, l.limit_id
        """, (case_id, cutoff)):
            limits[limit["scope_id"], limit["ad_id"]].append(limit)

        by_scope = {s["scope_id"]: s for s in scopes}
        ads = {}
        # A cap belongs to the whole (scope_id, ad_id) pair, even if several
        # deliveries carry that same limit_id. It must only be spent once.
        for item in self._performance(request, deliveries):
            aid, sid = item["ad_id"], item["scope_id"]
            if aid not in ads:
                ads[aid] = self.creative(aid, campaign)
            if ads[aid]["ad_source"] != "campaign":
                raise ValueError(f"Unexpected peer in client scope {sid}")
            item["scope_eligible"] = by_scope[sid]["eligible"] == 1
            item["limit_history"] = limits[sid, aid]
            item["current_limit"] = current_limit(limits[sid, aid], cutoff)

        peers = self.peer_evidence(request) if include_peers else []
        peer_ads = {aid: self.creative(aid, campaign)
                    for aid in sorted({r["ad_id"] for r in peers})}
        return {"request": dict(request), "brief": self.get_brief(campaign),
                "scopes": scopes, "ads": ads, "deliveries": deliveries,
                "peer_deliveries": peers, "peer_ads": peer_ads}
