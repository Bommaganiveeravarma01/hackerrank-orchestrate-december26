"""Assemble and validate a client-facing plan from the completed decision trace."""
from copy import deepcopy
from decimal import Decimal
import json

from creative_advice import creative_recommendations
from diagnostics import diagnostic
from narrative import rationale
from peer_advice import peer_review
from sources import money, name, references

FIELDS = ("case_id", "allocations_json", "unallocated_budget_usd", "decision_metrics_json",
          "creative_recommendations_json", "comparisons_json", "evidence_refs_json", "rationale")


def metrics_for_plan(result):
    """Retain settled history beside any projected, explicitly priced option."""
    metrics=deepcopy(result["decision_metrics"])
    for m,a in zip(metrics,result["alternatives"]):
        m["source_ids"]=list(a["source_ids"])
        m["capacity_usd"]=a["cap_usd"]
        m["blockers"]=list(a["blockers"])
        if m.get("forecast") or result.get("portfolios"):
            m["source_ids"]=list(dict.fromkeys(m["source_ids"]+[result["case_id"]]))
        for t in result.get("portfolios", []):
            for leg in t["placements"]:
                if (a["scope_id"],a["ad_id"]) != (leg["scope_id"],leg["ad_id"]):
                    continue
                m.setdefault("booking_options",[]).append({
                    "status":"projected","selected":t["selected"],"amount_usd":leg["amount_usd"],
                    "qualifying_outcomes":leg["outcomes"],"numerator":leg["numerator"],
                    "denominator":leg["denominator"], "total_outcomes":t["outcomes"],
                    "overall_numerator":t["numerator"],"overall_denominator":t["denominator"],
                    "overall_rate_pct":t["rate_pct"],"passes":t["passes"]})
    return metrics


def validate_plan(plan, request):
    if tuple(plan)!=FIELDS or plan["case_id"]!=request["case_id"]:
        raise ValueError("Wrong output fields or case")
    for k,v in plan.items():
        if k.endswith("_json") and (not isinstance(v,list) or not all(isinstance(x,dict) for x in v)):
            raise ValueError("Expected an array of objects in "+k)
    if not plan["rationale"].strip():
        raise ValueError("Missing rationale")
    money_left=Decimal(str(plan["unallocated_budget_usd"]))
    total=sum((Decimal(str(a["allocation_usd"])) for a in plan["allocations_json"]),money_left)
    if money_left<0 or total!=Decimal(request["budget_usd"]):
        raise ValueError("Allocation and unspent budget do not reconcile")
    refs={e["source_id"] for e in plan["evidence_refs_json"]}
    if len(refs)!=len(plan["evidence_refs_json"]):
        raise ValueError("Duplicate source notes")
    for field in ("decision_metrics_json","creative_recommendations_json","comparisons_json"):
        for item in plan[field]:
            if not set(item.get("source_ids",[])) <= refs:
                raise ValueError("Unreferenced evidence")
    json.dumps(plan,ensure_ascii=False,allow_nan=False)


def recommend(bundle, result):
    r=bundle["request"]
    if result["case_id"]!=r["case_id"] or result["plan"]["contract"]["as_of"]!=r["as_of"]:
        raise ValueError("Decision and request refer to different evidence")
    peer=peer_review(bundle,result)
    diagnosis=diagnostic(bundle,result)
    advice=creative_recommendations(bundle,result)+peer.get("creative",[])
    evidence=references(bundle,result,advice,diagnosis["refs"]+peer.get("refs",[]))
    plan={
        "case_id":r["case_id"],
        "allocations_json":deepcopy(result["allocations"]),
        "unallocated_budget_usd":result["unallocated_budget_usd"],
        "decision_metrics_json":metrics_for_plan(result),
        "creative_recommendations_json":advice,
        "comparisons_json":deepcopy(result["comparisons"]),
        "evidence_refs_json":evidence,
        "rationale":rationale(bundle,result,peer,diagnosis),
    }
    validate_plan(plan,r)
    return plan


def display(plan, request):
    print(f"{plan['case_id']}  |  {name(request['success_event'])}  |  As of {request['as_of']}")
    print(plan["rationale"])
    for c in plan["creative_recommendations_json"]:
        print(f"\n{c['ad_variant_id'] or 'New concept'}  |  {c['element']}")
        print(c["proposed_change"])
        print(c["reference"])
    for t in plan["comparisons_json"]:
        if t["status"]=="analyzed":
            print(f"\n{t['comparison_id']}  |  {', '.join(t['varied'])}")
            print(t["finding"])
        else:
            print(f"\nFuture experiment  |  {' vs '.join(t['arms'])}")
            print(t["decision_rule"])
            if t.get("options"):
                for o in t["options"]:
                    print(o["slot"],money(o["estimated_cost_usd"]),o.get("result_date",""),
                          "feasible" if o["feasible"] else "defer")
    print(f"\nBalance  {money(plan['unallocated_budget_usd'])}  |  {len(plan['evidence_refs_json'])} source records")
