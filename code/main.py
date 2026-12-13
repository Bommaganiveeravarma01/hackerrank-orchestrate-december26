"""Inspect evidence, plan checks, or compute a provisional rollout from the repository root."""
import argparse
import sys
from collections import Counter
import json
from pathlib import Path

from agent import solve
from decision import decide
from recommendation import display
from vision import MediaIndex
from model import Interpreter
from planning import investigate, load_evidence
from retrieval import EvidenceStore, read_requests


def summarize(bundle):
    r = bundle["request"]
    print(f"{r['case_id']} | {r['campaign_id']} | {bundle['brief']['path']}")
    print(f"As of {r['as_of']} | Budget USD {r['budget_usd']} | {r['objective']}")
    print(r["question"])
    print(f"Count {r['success_event']} | {r['secondary_metric']} "
          f"{r['secondary_operator']} {r['secondary_limit_pct']}%")
    scopes = {s["scope_id"]: s for s in bundle["scopes"]}
    for row in bundle["deliveries"]:
        scope = scopes[row["scope_id"]]
        outcome, secondary = row["outcome"], row["secondary"]
        count = outcome["count"] if outcome and outcome["count"] is not None else "unknown"
        metric = "unavailable"
        if secondary and secondary["numerator"] is not None and secondary["denominator"]:
            metric = f"{secondary['numerator']}/{secondary['denominator']}"
        elif secondary and secondary["settles_on"]:
            metric = "pending until " + secondary["settles_on"]
        print(f"  {row['delivery_id']} | {scope['region']} | {row['ad_id']} | "
              f"scope eligible={row['scope_eligible']} | spent USD {row['spend_usd']} | "
              f"outcomes {count} | secondary {metric}")
    for peer in bundle["peer_deliveries"]:
        print(f"  Peer only | {peer['delivery_id']} | {peer['ad_id']} | {peer['region']}")


def summarize_plan(plan):
    terms = plan["contract"]
    intent = plan["interpretation"]
    evidence = plan["evidence"]
    print(f"{plan['case_id']} | {intent['engine']} | USD {terms['budget_usd']} "
          f"| as of {terms['as_of']} | due {terms['decision_deadline']}")
    print(terms["goal"], "Count", terms["success_event"])
    print("Protect", terms["secondary_metric"], terms["secondary_operator"],
          terms["secondary_limit_pct"] + "%")
    print("Client instruction:", intent["focus"])
    print("Proposed check:", intent["check"])
    if intent["fallback_reason"]:
        print("Model fallback:", intent["fallback_reason"])
    print("Start with:", ", ".join(s["source_id"] for s in plan["start_with"]))
    print("Investigation order:")
    for step in plan["operations"]:
        print(f"  {step['name']} — {step['purpose']}")
    for item in evidence["pending"]:
        timing = "by deadline" if item["by_deadline"] else "after deadline"
        print(f"  {item['report_id']} pending until {item['settles_on']} ({timing})")
    if evidence["unresolved_references"]:
        print("Unresolved IDs:", *evidence["unresolved_references"])


def summarize_decision(result):
    print(f"{result['case_id']} | {result['mode']} | Budget USD {result['budget_usd']:.2f}")
    if "plan" in result:
        planner = result["plan"]["interpretation"]
        print(f"Planner {planner['engine']} | {planner['focus']}")
        if planner.get("fallback_reason"):
            print("Planner fallback", planner["fallback_reason"])
    for alt, metric in zip(result["alternatives"], result["decision_metrics"]):
        if "ineligible scope" in alt["blockers"]:
            continue
        primary, secondary = metric["primary"], metric["secondary"]
        amount = alt["allocated_usd"]
        verdict = f"allocate USD {amount:.2f}" if amount else "hold"
        if alt["blockers"]:
            verdict += " (" + ", ".join(alt["blockers"]) + ")"
        value = primary["value"] if primary["value"] is not None else primary["status"]
        rate = f"{secondary['value']}%" if secondary["value"] is not None else secondary["status"]
        if "bounds" in secondary:
            rate += f" (worst case {secondary['bounds']['worst_case_pct']}%)"
        print(f"  {alt['region']} | {alt['ad_id']} | {primary['name']} {value} | "
              f"{secondary['name']} {rate} (limit {secondary['operator']} {secondary['limit']}%) | {verdict}")
        if "forecast" in metric:
            forecast = metric["forecast"]
            print(f"    Forecast at USD {forecast['price_usd']:.2f}: "
                  f"{forecast['qualifying_outcomes']:g} outcomes", end="")
            net = forecast["net_value_usd"]
            print(f", USD {net:.2f} net" if net is not None else "")
    for row in result.get("creative", {}).get("deliveries", []):
        if row["role"] == "peer":
            continue
        ref = row["reference"] or {}
        seen = " | ".join(ref.get("ocr", []))[:105]
        where = (f' at {ref["ms"]/1000:g}s' if ref.get("ms") is not None
                 else f' card {ref["card"]}' if row["format"] == "gallery" else "")
        desc = row["format"] + where
        playback = row.get("playback", {})
        if playback.get("window_basis") == "delivery_playback":
            start, end = playback["windows"][0]
            desc += f" | played {start/1000:g}–{end/1000:g}s"
        if row["requires_review"]:
            desc += " | " + ("passes creative review" if row["approved"] else ", ".join(row["reasons"]))
        print(f"  {row['delivery_id']} | {row['ad_id']} | {desc} | {seen or row['body'][:85]}")
        for label, frame in row.get("screen_evidence", {}).items():
            print(f"    {label} at {frame['ms']/1000:g}s")
    for edit in result.get("required_edits", []):
        print(f"  Required before launch for {edit['ad_id']} | keep only the top {edit['keep_top_pct']}%")
    for test in result.get("creative", {}).get("comparisons", []):
        print(f"  {test['comparison_id']} | observed changes | {', '.join(test['changes']) or 'none confirmed'}")
    for study in result.get("comparisons", []):
        if study["status"] == "analyzed":
            print(f"  {study['comparison_id']} | {study['finding']}")
        else:
            print(f"  Future test in {study['scope_id']} | {study['arms'][0]}")
            print(f"    B — {study['proposed_change']}")
            if study.get("motivation"):
                print("   ",study["motivation"])
            print("    Keep fixed —", ", ".join(study["held_fixed"]))
            print("   ",study["decision_rule"])
            if study.get("feasibility_note"):
                print("   ",study["feasibility_note"])
    for trial in result.get("portfolios", []):
        if trial["selected"]:
            print(f"  Selected forecast: {trial['outcomes']} outcomes at {trial['rate_pct']}% overall")
    print(f"Unallocated USD {result['unallocated_budget_usd']:.2f}")
    for test in result.get("test_options", []):
        print(f"  Proposed test, {test['slot']} | USD {test['estimated_cost_usd']:.2f} "
              f"| feasible: {test['feasible']}")
    for warning in result["warnings"]:
        print("Review required:", warning)


def run_planner(args):
    stats = Counter()
    index = None
    if args.decide and not args.numeric_only:
        try:
            index = MediaIndex()
        except ImportError as exc:
            raise RuntimeError("Activate the media environment and install code/requirements.txt. "
                               "See code/README.md for setup. Use --numeric-only for step 3.") from exc
    with EvidenceStore(args.dataset) as store, Interpreter(args.engine) as model:
        for request in read_requests(args.dataset, samples=args.sample):
            if args.case and request["case_id"] != args.case:
                continue
            if index is not None:
                output = solve(store, index, model, request)
                plan = output["plan"]
            else:
                bundle = load_evidence(store, request)
                plan = investigate(bundle, model)
                output = plan
                if args.decide:
                    output = decide(bundle, plan)
                    output["plan"] = plan
            selection = plan["interpretation"]
            stats[selection["engine"]] += 1
            if selection["fallback_reason"]:
                stats["fallbacks"] += 1
            if args.decide:
                stats["funded"] += bool(output["allocations"])
                stats["creative"] += any("creative clearance required" in a["blockers"]
                                         for a in output["alternatives"])
                stats["warnings"] += bool(output["warnings"])
            if args.json:
                selected = output["recommendation"] if args.recommend else output
                print(json.dumps(selected, ensure_ascii=False, allow_nan=False), flush=True)
            elif args.case:
                if args.recommend:
                    display(output["recommendation"], request)
                elif args.decide:
                    summarize_decision(output)
                else:
                    summarize_plan(plan)
            if args.case:
                return
    if args.case:
        raise ValueError("Unknown case in this split. Check the case ID and --sample flag.")
    if index is not None:
        print("Media", index.stats, file=sys.stderr)
    if args.decide:
        print(f"Funded {stats['funded']} cases, {stats['creative']} need creative review, "
              f"{stats['warnings']} have unresolved terms.", file=sys.stderr)
    print(f"Interpreted {stats['apple'] + stats['lexical']} requests "
          f"({stats['apple']} on device, {stats['lexical']} lexical, "
          f"{stats['fallbacks']} fallbacks).", file=sys.stderr)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, default=Path(__file__).resolve().parents[1] / "dataset")
    parser.add_argument("--sample", action="store_true", help="Read the sample requests")
    parser.add_argument("--peers", action="store_true", help="Include separate peer context")
    parser.add_argument("--json", action="store_true", help="Print all retrieved records")
    parser.add_argument("--numeric-only", action="store_true",
                        help="Run --decide without media review and hold asset-dependent spend")
    stage = parser.add_mutually_exclusive_group()
    stage.add_argument("--decide", action="store_true", help="Inspect creatives, calculate metrics and allocate budget")
    stage.add_argument("--recommend", action="store_true",
                       help="Present a client-ready decision or its eight structured fields with --json")
    stage.add_argument("--plan", action="store_true", help="Interpret the request and prioritize checks")
    parser.add_argument("--engine", choices=("auto", "apple", "lexical"), default="auto",
                        help="Use the on-device model or the portable lexical baseline")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--case", help="Inspect a single case ID")
    group.add_argument("--check", action="store_true", help="Read the whole selected split")
    args = parser.parse_args()
    if args.numeric_only and not args.decide:
        parser.error("--numeric-only requires --decide")
    if args.recommend:
        args.decide = True
    if args.plan or args.decide:
        if args.peers:
            parser.error("Planning automatically selects relevant peer evidence. Omit --peers.")
        try:
            return run_planner(args)
        except (RuntimeError, ValueError) as error:
            parser.error(str(error))
    total = deliveries = 0
    campaigns, media = set(), set()
    with EvidenceStore(args.dataset) as store:
        for request in read_requests(args.dataset, samples=args.sample):
            if args.case and request["case_id"] != args.case:
                continue
            bundle = store.retrieve(request, include_peers=args.peers)
            if args.case:
                if args.json:
                    print(json.dumps(bundle, ensure_ascii=False, indent=2, allow_nan=False))
                else:
                    summarize(bundle)
                return
            total += 1
            campaigns.add(request["campaign_id"])
            deliveries += len(bundle["deliveries"])
            for ad in [*bundle["ads"].values(), *bundle["peer_ads"].values()]:
                for path in ad["media_paths"]:
                    if path not in media:
                        with store.media_file(path).open("rb") as asset:
                            if not asset.read(16):
                                raise ValueError(f"Empty media file: {path}")
                        media.add(path)
    if args.case:
        parser.error("Unknown case in this split. Check the case ID and --sample flag.")
    print(f"Read {total} requests, {len(campaigns)} campaigns, "
          f"{deliveries} client deliveries, {len(media)} distinct media files.")


if __name__ == "__main__":
    main()
