"""Audit integrated decision traces on stdin against the catalog, reports and cached observations."""
import argparse
from collections import Counter, defaultdict
from functools import lru_cache
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from retrieval import EvidenceStore, read_requests
from vision import DEFAULT_HOME, digest


@lru_cache(maxsize=None)
def observations(path):
    key = digest(path)
    cache = DEFAULT_HOME / "observations-v1" / (key + ".json")
    raw = json.loads(cache.read_text(encoding="utf8"))
    return key, {frame["ms"]: frame for frame in raw["frames"]}


def audit(store, request, result):
    def check(ok, message):
        if not ok:
            raise ValueError(f"{request['case_id']}: {message}")

    counts = Counter(cases=1)
    bundle = store.retrieve(request, include_peers=True)
    client = {d["delivery_id"]: d for d in bundle["deliveries"]}
    peers = {d["delivery_id"]: d for d in bundle["peer_deliveries"]}
    funded = {(a["scope"]["scope_id"], a["ad_variant_id"]) for a in result["allocations"]}
    edits = {(e["scope_id"], e["ad_id"]): e for e in result["required_edits"]}
    expected = {did for did, d in client.items() if d["scope_eligible"] or d["ab_tests"]}
    expected.update(result["plan"]["evidence"]["peers"])
    seen = set()
    groups = defaultdict(lambda: defaultdict(set))
    for did, d in client.items():
        for test in d["ab_tests"]:
            groups[test["comparison_id"]][test["arm_id"]].add(did)
    rows = result["creative"]["deliveries"]
    reviewed = False
    for row in rows:
        did, aid, sid = row["delivery_id"], row["ad_id"], row["scope_id"]
        check(did not in seen, "duplicate inspection")
        seen.add(did)
        is_peer = did in peers
        source = peers[did] if is_peer else client[did]
        check((source["ad_id"], source["scope_id"]) == (aid, sid), "crossed delivery IDs")
        check(row["role"] == ("peer" if is_peer else "client"), "incorrect role")
        ad = bundle["peer_ads" if is_peer else "ads"][aid]
        check(row["body"] == (ad["ad_copy"] or "") and row["cta"] == (ad["cta"] or ""), "changed copy or CTA")
        media = [observations(store.media_file(p)) for p in ad["media_paths"]]
        check(row["assets"] == [key for key, frames in media], "media hash or card order")
        counts["inspections"] += 1
        counts[row["format"]] += 1
        if row["requires_review"]:
            reviewed = True
        if (sid, aid) in funded:
            check(not is_peer and source["scope_eligible"], "ineligible placement")
            if row["requires_review"]:
                check(row["approved"] is True and not row["reasons"], "unverified creative funded")
                check(not media or row["reference"], "funded without visual evidence")
                if row.get("crop_top_pct"):
                    check(edits[(sid,aid)]["keep_top_pct"] == row["crop_top_pct"], "crop lost")
                    check(row["address"]["top"] >= row["crop_top_pct"]/100, "address visible after crop")
        play = row.get("playback", {})
        reports = {x["segment_report_id"]: x for x in source["video_segments"]}
        refs = [row["reference"]] if row["reference"] else []
        refs += list(row.get("screen_evidence", {}).values()) + row.get("cards", [])
        for seg in play.get("segments", []):
            original = reports[seg["source_id"]]
            check(original["reported_on"] <= request["as_of"], "future segment")
            for k in ("start_ms", "end_ms", "playbacks_at_start", "playbacks_at_end", "cta_clicks"):
                check(original.get("segment_" + k, original.get(k)) == seg[k], "segment mismatch")
            if "example_frame" in seg:
                ref = seg["example_frame"]
                check(seg["start_ms"] <= ref["ms"] < seg["end_ms"], "frame outside segment")
                refs.append(ref)
        if play.get("window_basis") == "delivery_playback":
            counts["verified_windows"] += 1
            ordered = sorted(reports.values(), key=lambda r:r["segment_start_ms"])
            check(play["windows"] == [[ordered[0]["segment_start_ms"], ordered[-1]["segment_end_ms"]]],
                  "incorrect playback bounds")
            check(all(x["segment_end_ms"] == y["segment_start_ms"] for x,y in zip(ordered, ordered[1:])),
                  "gap in delivered cut")
            for ref in refs:
                check(any(a <= ref["ms"] < b for a,b in play["windows"]), "cited unserved frame")
        for ref in refs:
            check(1 <= ref["card"] <= len(media), "unknown card")
            frame = media[ref["card"]-1][1][ref["ms"]]
            check(ref["ocr"] == [w["text"] for w in frame["ocr"] if w["confidence"] >= .68],
                  "OCR citation does not match observation")
            counts["frame_citations"] += 1
    check(expected <= seen, "uninspected delivery")
    counts["cases_requiring_review"] += int(reviewed)
    tests = {t["comparison_id"]:t for t in result["creative"]["comparisons"]}
    check(set(tests) == {k for k, v in groups.items() if len(v) > 1}, "missing comparison")
    for tid, test in tests.items():
        counts["comparisons"] += 1
        check({k:set(v) for k,v in test["arms"].items()} == groups[tid], "arm membership")
        for key, field in (("caption","ad_copy"), ("cta","cta"), ("media","media_paths")):
            def value(did):
                ad = bundle["ads"][client[did]["ad_id"]]
                if field == "media_paths":
                    return tuple(observations(store.media_file(p))[0] for p in ad[field])
                return ad[field] or ""
            variants = {frozenset(value(did) for did in ids) for ids in groups[tid].values()}
            check((key in test["changes"]) == (len(variants) > 1), "wrong change in " + key)
    return counts


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--sample", action="store_true")
    cli.add_argument("--dataset", type=Path, default=Path(__file__).resolve().parents[2] / "dataset")
    args = cli.parse_args()
    pending = {r["case_id"]: r for r in read_requests(args.dataset, samples=args.sample)}
    totals = Counter()
    with EvidenceStore(args.dataset) as store:
        for line in sys.stdin:
            result = json.loads(line)
            request = pending.pop(result["case_id"])
            totals.update(audit(store, request, result))
    if pending:
        raise ValueError(f"Missing {len(pending)} cases")
    print("Creative evidence checks passed", dict(totals))


if __name__ == "__main__":
    main()
