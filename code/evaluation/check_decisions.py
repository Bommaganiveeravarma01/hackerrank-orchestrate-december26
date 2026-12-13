"""Audit provisional JSONL decisions from stdin. Only this checker reads worked answers."""
import argparse
import csv
import json
import sys
from collections import Counter
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from retrieval import EvidenceStore, read_requests


def key(row):
    return row["scope"]["scope_id"], row["ad_variant_id"]


def amounts(rows):
    result = {key(x): Decimal(str(x["allocation_usd"])) for x in rows}
    if len(result) != len(rows):
        raise ValueError("Duplicate allocation")
    return result


def audit(request, evidence, result):
    errors = []
    placements = amounts(result["allocations"])
    balance = Decimal(str(result["unallocated_budget_usd"]))
    if balance < 0 or balance + sum(placements.values()) != Decimal(request["budget_usd"]):
        errors.append("budget mismatch")
    scopes = {s["scope_id"]: s for s in evidence["scopes"]}
    decisions = {key(m): m for m in result["decision_metrics"]}
    spent = Counter()
    for (sid, aid), amount in placements.items():
        if amount <= 0 or amount != amount.quantize(Decimal(".01")):
            errors.append("invalid amount")
        spent[sid] += amount
        scope = scopes.get(sid)
        if not scope or not scope["eligible"]:
            errors.append("invalid scope")
            continue
        if scope["max_spend_usd"] is not None and spent[sid] > Decimal(str(scope["max_spend_usd"])):
            errors.append("scope overspent")
        rows = [d for d in evidence["deliveries"] if (d["scope_id"], d["ad_id"]) == (sid, aid)]
        if not rows:
            errors.append("unverified placement")
            continue
        active = [l for l in rows[0]["limit_history"] if l["reported_on"] <= request["as_of"]
                  and l["effective_on"] <= request["as_of"]]
        if active:
            limit = max(active, key=lambda l: (l["effective_on"], l["reported_on"]))
            cap = limit["max_spend_usd"]
            if (cap is not None and amount > Decimal(str(cap))) or limit["remaining_capacity"] == 0:
                errors.append("ad overspent")
        metric = decisions[sid, aid]
        if not metric["qualifying_outcomes"] or metric["primary"]["status"] != "confirmed":
            errors.append("unconfirmed primary")
        sec = metric["secondary"]
        if sec["name"] != request["secondary_metric"] or sec["meets_limit"] is not True:
            errors.append("secondary unverified")
        if sec.get("bounds"):
            n = sec["bounds"]["numerator_known"] + sec["bounds"]["unresolved"]
            den = sec["denominator"]
        else:
            reports = [d["secondary"] for d in rows]
            if not all(x and x["numerator"] is not None and x["denominator"] for x in reports):
                errors.append("missing secondary counts")
                continue
            n, den = sum(x["numerator"] for x in reports), sum(x["denominator"] for x in reports)
        permitted = Decimal(request["secondary_limit_pct"]) * den
        if (100*n > permitted if request["secondary_operator"] == "<=" else 100*n < permitted):
            errors.append("secondary breached")
    if result.get("shared_cap"):
        cap = result["shared_cap"]
        if sum(v for (_, aid), v in placements.items() if aid in cap["ads"]) > Decimal(str(cap["max_spend_usd"])):
            errors.append("shared cap overspent")
    return errors


def check_worked(result, example):
    expected = amounts(json.loads(example["allocations_json"]))
    if (amounts(result["allocations"]) != expected or
            Decimal(str(result["unallocated_budget_usd"])) != Decimal(example["unallocated_budget_usd"])):
        raise ValueError("Allocation or remainder differed from worked example")
    actual = {key(x): x for x in result["decision_metrics"]}
    expected_metrics = json.loads(example["decision_metrics_json"])
    for metric in expected_metrics:
        candidate = actual[key(metric)]
        for field in ("primary", "secondary"):
            for name, value in metric[field].items():
                if candidate[field].get(name) != value:
                    raise ValueError(f"Mismatch on {key(metric)}, {field}.{name}")
    return len(expected_metrics)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, default=Path(__file__).resolve().parents[2] / "dataset")
    parser.add_argument("--sample", action="store_true")
    args = parser.parse_args()
    requests = {r["case_id"]: r for r in read_requests(args.dataset, samples=args.sample)}
    if args.sample:
        with (args.dataset / "sample_output.csv").open(encoding="utf-8-sig", newline="") as f:
            worked = {r["case_id"]: r for r in csv.DictReader(f)}
    total = matched = 0
    with EvidenceStore(args.dataset) as store:
        for line in sys.stdin:
            result = json.loads(line)
            case = result["case_id"]
            if case not in requests:
                raise ValueError(f"Unknown or repeated case {case}")
            r = requests.pop(case)
            errors = audit(r, store.retrieve(r), result)
            if errors:
                raise ValueError(f"{case}: {errors}")
            if args.sample:
                try:
                    matched += check_worked(result, worked[case])
                except (KeyError, ValueError) as exc:
                    raise ValueError(f"{case}: {exc}") from exc
            total += 1
    if requests:
        raise ValueError(f"Missing {len(requests)} requests")
    print(f"Checked {total} budgets, funded scopes, reported caps and protected rates.")
    if args.sample:
        print(f"Matched {total} worked allocations and remainders, plus {matched} primary/secondary metric pairs.")


if __name__ == "__main__":
    main()
