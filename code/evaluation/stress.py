"""Confirm that specific validators reject controlled mistakes in copies of real plans."""
import argparse
from collections import Counter
from copy import deepcopy
from decimal import Decimal
from pathlib import Path
import sys

CODE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CODE))
from evaluation import check_evidence, check_metrics, check_objective
from evaluation.check_arms import audit_arms
from evaluation.check_comparisons import check_design
from evaluation.check_decisions import audit
from evaluation.check_recommendations import verify as check_recommendation
from records import checked_header, keyed, read_traces
from retrieval import read_requests


def probe(bundle, trace, header, counts):
    """Check the unchanged control first. Count rejections only from the targeted check."""
    def reject(name, checker, change):
        checker(bundle, trace)
        bad = deepcopy(trace)
        change(bad)
        try:
            checker(bundle, bad)
        except ValueError:
            counts[name] += 1
        else:
            raise AssertionError(f"{trace['case_id']} missed simulated fault — {name}")

    def cost(t):
        m = t["decision_metrics"][0]["primary"]
        m["value"] = (m["value"] or 0) + 1

    def cut_spending(t):
        # Preserve both feasibility and cash reconciliation while forgoing positive yield.
        x = t["allocations"][0]
        x["allocation_usd"] = float(Decimal(str(x["allocation_usd"])) - Decimal(".01"))
        t["unallocated_budget_usd"] = float(Decimal(str(t["unallocated_budget_usd"])) + Decimal(".01"))
        for alt in t["alternatives"]:
            if (alt["scope_id"],alt["ad_id"]) == (x["scope"]["scope_id"],x["ad_variant_id"]):
                alt["allocated_usd"] = x["allocation_usd"]
        if audit(bundle["request"], bundle, t):
            raise AssertionError("The deliberately inferior allocation must still satisfy the budget check")

    reject("Missing retrieved delivery", check_evidence.verify, lambda t:t["plan"]["evidence"]["client"].pop())
    reject("Altered primary value", check_metrics.verify, cost)
    reject("Invented evidence ID", lambda b,t:check_recommendation(b,t,header),
           lambda t:t["recommendation"]["evidence_refs_json"].append(
               {"source_id":"unavailable_record","detail":"Unverified claim"}))
    if trace["mode"] == "divisible" and trace["allocations"] and trace["allocations"][0]["allocation_usd"] > .01:
        reject("Feasible but inferior allocation", check_objective.verify, cut_spending)
    for i, trial in enumerate(trace["comparisons"]):
        if trial["status"] == "analyzed":
            reject("Omitted historical arm", audit_arms, lambda t:t["comparisons"][i]["arms"].pop())
        elif trial["status"] == "proposed":
            reject("Clicks-only test rule", check_design,
                   lambda t:t["comparisons"][i].update(decision_rule="Choose whichever gets more clicks."))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--dataset", type=Path, default=CODE.parent/"dataset")
    p.add_argument("--traces", type=Path, required=True)
    args = p.parse_args()
    archive = check_evidence.Archive(args.dataset)
    header = checked_header(args.dataset)
    requests = {r["case_id"]:r for r in read_requests(args.dataset)}
    runs = keyed(read_traces(args.traces), requests, "trace")
    counts = Counter()
    for cid,r in requests.items():
        probe(archive.reconstruct(r), runs[cid], header, counts)
    for name, count in counts.items():
        print(f"{count} rejected — {name}")
    print(f"Rejected all {sum(counts.values())} injected faults in {len(runs)} scored cases.")


if __name__ == "__main__":
    main()
