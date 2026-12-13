"""Validate historical arms, proposed experiments and worked examples from JSONL on stdin."""
import argparse
import csv
import json
import re
import sys
from collections import Counter
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from evaluation.check_arms import audit_arms, require
from planning import load_evidence
from retrieval import EvidenceStore, read_requests


def amount(value):
    return Decimal(str(value))


def verify_option(option, balance, terms):
    price = amount(option["estimated_cost_usd"])
    require(price >= 0 and balance == amount(option["available_for_test_usd"]), "Incorrect test balance")
    require(option["fits_budget"] is (price <= balance), "Incorrect affordability")
    require(amount(option["shortfall_usd"]) == max(price-balance, 0), "Incorrect test shortfall")
    if "media_per_arm_usd" in option:
        floor = amount(option["media_per_arm_usd"])
        fee = amount(option["one_time_fee_usd"])
        require(2*floor+fee == price, "Count both arms and setup once")
        advertised = re.search(r"\$(\d+(?:\.\d+)?)\s*(?:of media )?(?:per arm|for each arm|-per-arm)",terms,re.I)
        require(advertised and amount(advertised[1]) == floor,"Incorrect media floor")
        setup = re.search(r"(?:one.time|setup(?: fee)?(?: is| of)?) \$(\d+(?:\.\d+)?)",terms,re.I)
        require(fee == (amount(setup[1]) if setup else 0), "Incorrect setup fee")
    else:
        total = re.search(re.escape(option["slot"]) + r" costs \$(\d+(?:\.\d+)?) total",terms,re.I)
        require(total and price == amount(total[1]),"Unverified quote")
    inventory = True
    if "available_per_arm" in option:
        inventory = option["available_per_arm"] >= option["required_per_arm"]
        require(option["fits_inventory"] is inventory, "Insufficient test inventory")
    on_time = True
    if "result_deadline" in option:
        on_time = None
        daily = option.get("daily_per_arm")
        if daily and "start_date" in option:
            days, excess = divmod(option["required_per_arm"],daily)
            days += int(excess > 0)
            settled = date.fromisoformat(option["start_date"]) + timedelta(days=days+option["review_days"])
            require(option["delivery_days"] == days and option["result_date"] == settled.isoformat(),
                    "Incorrect delivery or review date")
            on_time = settled <= date.fromisoformat(option["result_deadline"])
        require(option["fits_deadline"] is on_time, "Wrong readout feasibility")
    require(option["feasible"] is bool(price <= balance and inventory and on_time), "Incorrect test feasibility")


def check_design(bundle, result):
    r = bundle["request"]
    proposed = [t for t in result["comparisons"] if t["status"]=="proposed"]
    require(len(proposed)<=1, "Conflicting proposals")
    approved = {d["delivery_id"]:d for d in result["creative"]["deliveries"] if d["role"]=="client"}
    q = r["question"]
    terms = {r["case_id"]:q}
    for d in bundle["deliveries"]:
        if d["scope_eligible"] and d["current_limit"]:
            lim=d["current_limit"]
            terms[lim["limit_id"]]=lim["reason"] or ""
    quoted = any(re.search(r"\$[\d.]+(?: of media)?(?:-per-arm| (?:per|for each) arm| total, needs)", t, re.I)
                 for t in terms.values())
    if quoted or re.search(r"draft creative question|propose one follow.up A/B|opening of a later test|"
                           r"wording change if we test|future test|testable sentence",q,re.I):
        require(bool(proposed), "Missing requested experiment")
    target = re.search(r"(ad_\d+) only if .*?settled count of zero",q,re.I)
    if target:
        reports = [d["outcome"] for d in bundle["deliveries"] if d["scope_eligible"] and d["ad_id"] == target[1]]
        clear = bool(reports) and all(o and o["count"]==0 and (o["settles_on"] or "") <= r["as_of"] for o in reports)
        require(bool(proposed) == clear,"Test conditional on a settled zero")
        if clear:
            require(proposed[0]["ad_variant_id"] == target[1],"Wrong cohort for follow-up")
    if not proposed:
        return Counter()
    t = proposed[0]
    require(t["comparison_id"] is None, "Proposed test has an invented ID")
    require(len(set(t["arms"])) == 2 and len(t["varied"]) == 1, "Test must have two arms and one change")
    require(t["proposed_change"].strip() and "random" in t["assignment"].lower(), "Incomplete design")
    require(all(isinstance(x,str) and x.strip() for k in ("held_fixed","varied","arms") for x in t[k]),
            "Invalid design fields")
    controls = " ".join(t["held_fixed"]).lower()
    require(all(x in controls for x in ("placement","audience","offer","spend","cta")), "Missing controls")
    scope = next((s for s in bundle["scopes"] if s["scope_id"] == t["scope_id"] and s["eligible"]),None)
    require(scope and scope["region"] in " ".join(t["held_fixed"]),"Wrong test market")
    candidates=[d for d in approved.values() if d["scope_id"]==t["scope_id"] and d["ad_id"]==t["ad_variant_id"]]
    require(candidates and all(d["approved"] is True or not d["requires_review"] for d in candidates),
            "Control lacks placement clearance")
    if "source_line" in t:
        require(t["source_line"] in candidates[0]["body"],"Invented caption line")
    if t.get("reference"):
        ref = t["reference"]
        frames = [d["reference"] for d in candidates]
        frames += [s.get("example_frame") for d in candidates for s in d.get("playback",{}).get("segments",[])]
        require(ref in frames, "Unsupported timestamp")
    if "segments" in t:
        segments = {s["source_id"]:s for d in candidates for s in d.get("playback",{}).get("segments",[])}
        for s in t["segments"]:
            original = segments.get(s["source_id"])
            require(original and all(original.get(k)==v for k,v in s.items()), "Segment evidence mismatch")
            require(s["cta_per_100_starts"] == round(s["cta_clicks"]*100/s["playbacks_at_start"],2),
                    "Wrong segment denominator")
    rule = t["decision_rule"]
    direction = "at or below" if r["secondary_operator"]=="<=" else "at or above"
    goal = {"cost_per_outcome":"lowers cost", "net_value":"positive net contribution",
            "max_confirmed_outcomes":"increases"}[r["objective"]]
    require(all(x in rule for x in (goal,r["secondary_metric"].replace("_"," "),direction,
                                    r["secondary_limit_pct"]+"%","both arms settle")),"Invalid switch rule")
    result_budget = sum((amount(a["allocation_usd"]) for a in result["allocations"]), Decimal(0))
    balance = amount(r["budget_usd"]) - result_budget
    require(balance==amount(result["unallocated_budget_usd"]), "Test charged to rollout")
    require(bool(t.get("options")) == quoted, "Quote coverage mismatch")
    if quoted:
        options = t["options"]
        for o in options:
            require(o["source_id"] in terms, "Unknown test quote")
            verify_option(o, balance, terms[o["source_id"]])
        feasible = [o for o in options if o["feasible"]]
        preferred = max(feasible,key=lambda x:(x.get("required_per_arm",0),-x["estimated_cost_usd"]),default=None)
        require(t["selected_slot"]==(preferred["slot"] if preferred else None),"Incorrect choice of test")
        require(any(all(t.get(k)==v for k,v in o.items()) for o in options),"Headline quote mismatch")
    return Counter(proposals=1, priced=int(quoted), feasible=int(bool(t.get("feasible"))),
                   deferred=int(quoted and not t["feasible"]))


def worked_fields(result, expected):
    def key(x):
        return x["status"],x["comparison_id"]
    found = {key(t):t for t in result["comparisons"]}
    require(set(found)=={key(t) for t in expected},"Worked comparison coverage differs")
    for t in expected:
        actual=found[key(t)]
        if t["status"]=="analyzed":
            require(set(t["arms"])==set(actual["arms"]),"Worked arm mismatch")
        for k in ("estimated_cost_usd","available_for_test_usd","fits_budget","fits_deadline"):
            if k in t:
                require(actual[k]==t[k],"Worked experiment field mismatch")


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--sample",action="store_true")
    cli.add_argument("--dataset",type=Path,default=Path(__file__).resolve().parents[2]/"dataset")
    args=cli.parse_args()
    requests={r["case_id"]:r for r in read_requests(args.dataset,samples=args.sample)}
    if args.sample:
        with (args.dataset/"sample_output.csv").open(encoding="utf-8-sig",newline="") as stream:
            examples={r["case_id"]:json.loads(r["comparisons_json"]) for r in csv.DictReader(stream)}
    total=Counter()
    with EvidenceStore(args.dataset) as store:
        for line in sys.stdin:
            result=json.loads(line)
            cid=result["case_id"]
            try:
                bundle=load_evidence(store,requests.pop(cid))
                audit_arms(bundle,result)
                total.update(check_design(bundle,result))
                if args.sample:
                    worked_fields(result,examples[cid])
            except (KeyError, ValueError, TypeError) as error:
                raise ValueError(f"{cid} — {error}") from error
            total["requests"] += 1
            total["analyzed"] += sum(t["status"]=="analyzed" for t in result["comparisons"])
    require(not requests,"Missing cases")
    print("Comparison checks passed",dict(total))


if __name__=="__main__":
    main()
