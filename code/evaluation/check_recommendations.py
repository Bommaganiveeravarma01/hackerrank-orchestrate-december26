"""Verify that each client plan preserves its trace, evidence boundary and decision terms."""
import argparse
from collections import Counter
import csv
import json
from pathlib import Path
import re
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from retrieval import EvidenceStore, read_requests
from evaluation.check_decisions import audit


def require(ok, message):
    if not ok:
        raise ValueError(message)


def allowed_ids(bundle):
    req=bundle["request"]
    cutoff=req["as_of"]
    valid={req["case_id"],req["campaign_id"]}
    for scope in bundle["scopes"]:
        valid.add(scope["scope_id"])
    for d in bundle["deliveries"]+bundle["peer_deliveries"]:
        if d["delivery_date"]>cutoff:
            continue
        valid.update((d["scope_id"],d["ad_id"],d["delivery_id"]))
        for key,field in (("ab_tests","comparison_id"),("outcome_reports","report_id"),
                          ("secondary_reports","report_id"),("video_segments","segment_report_id"),
                          ("limit_history","limit_id")):
            for rec in d.get(key,[]):
                if rec["reported_on"]<=cutoff and rec.get("effective_on","")<=cutoff:
                    valid.add(rec[field])
    return valid


def verify(bundle, trace, header):
    req=bundle["request"]
    plan=trace["recommendation"]
    require(list(plan)==header and plan["case_id"]==req["case_id"],"Incorrect plan fields")
    for k,v in plan.items():
        if k.endswith("_json"):
            require(isinstance(v,list) and all(isinstance(e,dict) for e in v),"Array of objects required")
    for key in ("allocations","comparisons"):
        require(plan[key+"_json"]==trace[key], "Changed "+key)
    require(plan["unallocated_budget_usd"]==trace["unallocated_budget_usd"],"Changed balance")
    require(plan["rationale"].strip() and not re.search(r"\b(?:None|NaN|undefined%)\b",plan["rationale"]),
            "Incomplete explanation")
    refs=plan["evidence_refs_json"]
    actual={x["source_id"] for x in refs}
    require(len(actual)==len(refs) and all(x["detail"].strip() for x in refs),"Missing or duplicate source note")
    require(actual<=allowed_ids(bundle),"Unknown, future or unrelated source")
    require({req["case_id"],req["campaign_id"]}<=actual,"Missing request or brief")
    items=plan["decision_metrics_json"]
    require(len(items)==len(trace["alternatives"])==len(trace["decision_metrics"]),"Incomplete metric coverage")
    for item,m,a in zip(items,trace["decision_metrics"],trace["alternatives"]):
        require(all(k in item and item[k]==v for k,v in m.items()),"Historical metrics or projections changed")
        require(item["blockers"]==a["blockers"] and set(a["source_ids"])<=set(item["source_ids"])<=actual,
                "Unsupported metric or missing blocker")
        require(item["capacity_usd"]==a["cap_usd"],"Changed placement capacity")
        require(all(x["source_id"] in actual for x in item.get("funnel",[])),"Uncited funnel")
        if a["allocated_usd"]:
            require(not item["blockers"] and a["ad_id"] in plan["rationale"],"Missing or blocked funded ad")
            require(item["secondary"]["meets_limit"] is True,"Unverified secondary")
            if trace["mode"]=="portfolio":
                require(any(o["selected"] and o["passes"] and o["amount_usd"]==a["allocated_usd"]
                            for o in item.get("booking_options", [])),"Missing portfolio forecast")
    suggestions=plan["creative_recommendations_json"]
    for row in suggestions:
        aid=row["ad_variant_id"]
        require(aid is None or aid in bundle["ads"],"Unsupported creative")
        require(all(isinstance(row.get(k),str) and row[k].strip() for k in
                    ("proposed_change","reference","element")),"Incomplete creative advice")
        require(bool(row.get("source_ids")) and set(row["source_ids"])<=actual,"Uncited creative")
    for c in plan["comparisons_json"]:
        require(set(c["source_ids"])<=actual,"Uncited comparison")
    for edit in trace["required_edits"]:
        require(any(x["ad_variant_id"]==edit["ad_id"] and edit["source"] in x["source_ids"]
                    and f"top {edit['keep_top_pct']}%" in x["proposed_change"]
                    for x in suggestions),"Required crop omitted")
    if any(d["requires_review"] for d in trace["creative"]["deliveries"]) and plan["allocations_json"]:
        require(bool(suggestions),"Missing placement advice")
    # IDs in the narrative must refer to a cited source, even for a rejected option.
    ids=set(re.findall(r"\b(?:ad|ad-limit|ab-test|scope|delivery|outcome-report|secondary-report)_\d+\b",plan["rationale"]))
    require(ids<=actual,"Uncited ID in explanation")
    return Counter(cases=1,creative_cases=int(bool(suggestions)),source_notes=len(actual),
                   holds=int(not plan["allocations_json"]),recommendations=len(suggestions))


def main():
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--dataset",type=Path,default=Path(__file__).resolve().parents[2]/"dataset")
    cli.add_argument("--sample",action="store_true")
    args=cli.parse_args()
    with (args.dataset/"output.csv").open(encoding="utf-8-sig",newline="") as f:
        header=next(csv.reader(f))
    requests={r["case_id"]:r for r in read_requests(args.dataset,samples=args.sample)}
    if args.sample:
        with (args.dataset/"sample_output.csv").open(encoding="utf-8-sig",newline="") as f:
            examples={x["case_id"]:x for x in csv.DictReader(f)}
    counts=Counter()
    with EvidenceStore(args.dataset) as store:
        for line in sys.stdin:
            row=json.loads(line)
            cid=row["case_id"]
            try:
                r=requests.pop(cid)
                bundle=store.retrieve(r,include_peers=True)
                counts.update(verify(bundle,row,header))
                errors=audit(r,bundle,row)
                require(not errors,str(errors))
                if args.sample:
                    sample=examples[cid]
                    require(bool(json.loads(sample["creative_recommendations_json"])) ==
                            bool(row["recommendation"]["creative_recommendations_json"]),
                            "Worked creative coverage differs")
            except (ValueError,KeyError,IndexError,TypeError) as exc:
                raise ValueError(f"{cid} — {exc}") from exc
    require(not requests,"Missing request IDs")
    print("Verified structured client plans",dict(counts))


if __name__=="__main__":
    main()
