"""Independent reconstruction from raw, read-only scans. No retrieval or prediction calls."""
from collections import defaultdict
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3


def require(ok, message):
    if not ok:
        raise ValueError(message)


def scan(root, table, key):
    index = defaultdict(list)
    uri = (root / (table + ".sqlite")).as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.row_factory = sqlite3.Row
        for r in db.execute(f"SELECT * FROM {table} ORDER BY rowid"):
            index[r[key]].append(dict(r))
    return index


class Archive:
    """Use independent table scans, including rows omitted by the agent's query."""

    def __init__(self, dataset):
        root = Path(dataset).resolve()
        self.scopes = scan(root, "case_scopes", "case_id")
        self.delivery = scan(root, "delivery_report", "scope_id")
        self.limits = scan(root, "ad_limits", "scope_id")
        self.ads = {}
        for aid, rows in scan(root, "ads", "ad_id").items():
            ad, = rows
            ad["media_paths"] = [p.strip() for p in ad.pop("media_path").splitlines() if p.strip()]
            self.ads[aid] = ad
        self.side = {alias: scan(root, table, "delivery_id") for alias, table in (
            ("ab_tests", "ab_tests"), ("video_segments", "video_segment_metrics"),
            ("outcome_reports", "outcome_reports"), ("secondary_reports", "secondary_reports"))}
        self.briefs = {}
        for path in (root/"campaign_briefs").glob("*.md"):
            body = path.read_text(encoding="utf-8")
            tag, = [line for line in body.splitlines() if "**Campaign ID**" in line]
            campaign = tag.split(chr(96))[1]
            require(campaign not in self.briefs, "Duplicate campaign brief")
            self.briefs[campaign] = {"path": str(path.relative_to(root)), "text": body}

    def reconstruct(self, req):
        cid, campaign, day = req["case_id"], req["campaign_id"], req["as_of"]
        scopes = sorted(self.scopes[cid], key=lambda x: x["scope_id"])
        require(scopes and campaign in self.briefs, "No scope or campaign brief")
        data = dict(request=req, brief=self.briefs[campaign], scopes=scopes, ads={}, peer_ads={},
                    deliveries=[], peer_deliveries=[])
        for peer in (False, True):
            source = "peer" if peer else "campaign"
            prefix = "peer_" if peer else ""
            for scope in self.scopes[None] if peer else scopes:
                sid = scope["scope_id"]
                for raw in self.delivery[sid]:
                    if raw["delivery_date"] > day:
                        continue
                    ad = self.ads[raw["ad_id"]]
                    if peer and ad["campaign_id"] != campaign:
                        continue
                    require(ad["ad_source"] == source and ad["campaign_id"] == campaign,
                            "Ad belongs to a different campaign or role")
                    row = raw.copy()
                    for field, table in self.side.items():
                        matched = table[row["delivery_id"]]
                        row[field] = sorted((r for r in matched if r["reported_on"] <= day),
                                            key=lambda r:r["reported_on"])
                    if not peer:
                        self.client_values(req, row, scope)
                    else:
                        row.update({k: scope[k] for k in ("region", "country", "audience", "platform",
                                                         "device", "channel", "os", "language", "age_band")})
                    data[prefix+"deliveries"].append(row)
            data[prefix+"deliveries"].sort(key=lambda r:r["delivery_id"])
            if peer:
                data["peer_deliveries"] = self.selected_peers(data)
            data[prefix+"ads"] = {d["ad_id"]: self.ads[d["ad_id"]] for d in data[prefix+"deliveries"]}
        return data

    def client_values(self, req, row, scope):
        day = req["as_of"]
        row["scope_eligible"] = bool(scope["eligible"])
        row["limit_history"] = sorted((r for r in self.limits[scope["scope_id"]]
            if r["ad_id"] == row["ad_id"] and r["reported_on"] <= day),
            key=lambda r: (r["reported_on"],r["limit_id"]))
        active = [r for r in row["limit_history"] if r["effective_on"] <= day]
        row["current_limit"] = max(active, key=lambda r:(r["effective_on"],r["reported_on"]), default=None)
        primary = [r for r in row["outcome_reports"]
                   if r["stage"] == "outcome" and r["event"] == req["success_event"]]
        # In a signed reconciliation the ordinary operational count can measure a different event.
        signed = "signed seven day reconciliation"
        if signed in req["question"].lower().replace("-", " "):
            primary = [r for r in primary
                       if signed in (r["measurement_definition"] or "").lower().replace("-", " ")]
        secondary = [r for r in row["secondary_reports"] if r["metric"] == req["secondary_metric"]]
        row["outcome"] = primary[-1] if primary else None
        row["secondary"] = secondary[-1] if secondary else None

    def selected_peers(self, data):
        text = data["request"]["question"].casefold()
        ids = set(re.findall(r"\bdelivery_\d+\b", text)) - {d["delivery_id"] for d in data["deliveries"]}
        peers = data["peer_deliveries"]
        if ids:
            return [d for d in peers if d["delivery_id"] in ids]
        named = [d for d in peers if self.ads[d["ad_id"]]["brand"].casefold() in text]
        if named:
            return named
        return peers if re.search(r"\b(?:competitor|peer)\b", text) else []


def verify(bundle, trace):
    req, brief = bundle["request"], bundle["brief"]
    r, plan = trace["retrieval"], trace["plan"]
    require(req["case_id"] == trace["case_id"] == plan["case_id"], "Mismatched request identity")
    require(all(plan["contract"].get(k) == v for k,v in req.items() if k not in ("question", "case_id")),
            "Changed request terms")
    focus = plan["interpretation"]["focus"]
    require(focus and focus in req["question"], "Planner focus not in request")
    require(r["brief"] == brief["path"] and
            r["brief_sha256"] == sha256(brief["text"].encode()).hexdigest(), "Brief path or hash mismatch")
    require(r["scopes"] == [s["scope_id"] for s in bundle["scopes"]] and r["cutoff"] == req["as_of"],
            "Changed cutoff or case scopes")
    full = json.dumps(bundle, separators=(",",":"), sort_keys=True, ensure_ascii=False, allow_nan=False)
    require(sha256(full.encode()).hexdigest() == r["bundle_sha256"],
            "Retrieved records differ from independent dated table scans")
    e = plan["evidence"]
    require(not e["unresolved_references"], "Unresolved request reference")
    require(e["peers"] == [p["delivery_id"] for p in bundle["peer_deliveries"]], "Peer evidence mismatch")
    clients, arms, pending, missing = [], {}, [], []
    for d in bundle["deliveries"]:
        did = d["delivery_id"]
        entry = {k:d[k] for k in ("delivery_id","scope_id","scope_eligible","ad_id")}
        entry["limit_id"] = (d["current_limit"] or {}).get("limit_id")
        for field, count in (("outcome","count"), ("secondary","numerator")):
            report = d[field] or {}
            entry[field+"_id"] = report.get("report_id")
            date = report.get("settles_on")
            step = dict(delivery_id=did, metric=field)
            if date and date > req["as_of"]:
                pending.append(dict(step, report_id=report["report_id"], settles_on=date,
                                    by_deadline=date<=req["decision_deadline"]))
            elif report.get(count) is None or (field=="secondary" and not report["denominator"]):
                missing.append(step)
        clients.append(entry)
        for test in d["ab_tests"]:
            arms.setdefault(test["comparison_id"],{}).setdefault(test["arm_id"],[]).append(did)
    require(e["client"] == clients, "Delivery, report selection or effective cap mismatch")
    require(e["experiments"] == arms, "Assignment changed or arm missing")
    require(e["pending"] == pending and e["missing"] == missing, "Pending, missing or settlement state changed")
    from evaluation.check_recommendations import allowed_ids
    known = allowed_ids(bundle)
    require(all(start["source_id"] in known for start in plan["start_with"]), "Unsupported retrieval priority")
    require(set(e["cited_in_request"]) <= known, "Reference outside dated evidence")
    return len(clients)
