"""Evaluate an entire agent run from saved evidence, with one verdict per request."""
import argparse
from collections import Counter
import csv
from hashlib import sha256
import json
from pathlib import Path
import re
import sys

CODE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CODE))
from evaluation import check_claims, check_decisions, check_evidence, check_metrics, check_objective
from evaluation import check_creative, check_recommendations
from evaluation.check_arms import audit_arms, require
from evaluation.check_comparisons import check_design, worked_fields
from recommendation import recommend
from records import checked_header, compact, keyed, read_predictions, read_traces
from retrieval import EvidenceStore, read_requests
from sources import money

CHECK_ERRORS = (ValueError, KeyError, TypeError, IndexError, AttributeError, ArithmeticError,
                OSError, StopIteration, AssertionError)


def clean(value):
    text = " ".join(str(value).split()).replace("|", " / ")
    return text.replace("<=", "≤").replace(">=", "≥").replace("<", "&lt;")


def inspect_evidence(store, bundle, t):
    n = check_evidence.verify(bundle, t)
    counts = check_creative.audit(store, bundle["request"], t)
    steps = t["plan"]["evidence"]
    pending = len(steps["pending"])
    peers = len(steps["peers"])
    example = next((a for a in t["alternatives"] if a["allocated_usd"]), None)
    anchors = [d for d in steps["client"] if example is None or
               (d["ad_id"], d["scope_id"]) == (example["ad_id"], example["scope_id"])]
    link = next((d for d in anchors if d["scope_eligible"]), anchors[0])
    records = [link[k] for k in ("delivery_id", "outcome_id", "secondary_id", "limit_id") if link[k]]
    r = bundle["request"]
    info = f"{r['campaign_id']} by {r['as_of']}. Deliveries included {n} client and {peers} peer. Pending reports — {pending}."
    refs = ", ".join(records)
    return f"{info} Creative inspections — {counts['inspections']}. Example chain {refs}."


def inspect_reasoning(bundle, t):
    arithmetic = check_metrics.verify(bundle, t)
    audit_arms(bundle, t)
    costs = check_design(bundle, t)
    claims = check_claims.verify(bundle, t)
    notes = [arithmetic, claims]
    for edit in t["required_edits"]:
        notes.append(f"Verified mandatory top {edit['keep_top_pct']}% crop for {edit['ad_id']}.")
    for c in t["comparisons"]:
        if c["status"] == "analyzed":
            notes.append(f"{c['comparison_id']} checked by arm, {c['claim_type']} claim after "
                         f"{c['assignment']} assignment.")
        elif costs["priced"]:
            action = "feasible" if c["feasible"] else "defer"
            notes.append(f"Test {money(c['estimated_cost_usd'])} vs {money(c['available_for_test_usd'])} "
                         f"remaining, {action} after price, volume and timing checks.")
        else:
            notes.append("Compared the switch rule with both client metrics.")
    return " ".join(notes)


def inspect_decision(bundle, t):
    r = bundle["request"]
    errors = check_decisions.audit(r, bundle, t)
    require(not errors, ", ".join(errors))
    require(not t["warnings"], "Unresolved terms require review")
    optimal = check_objective.verify(bundle, t)
    spend = []
    for alt, m in zip(t["alternatives"], t["decision_metrics"]):
        if not alt["allocated_usd"]:
            continue
        rate = m["secondary"]
        shown = rate.get("bounds", {}).get("worst_case_pct", rate["value"])
        primary = m["primary"]
        label = primary["name"]
        value = primary["value"]
        if label == "net_value":
            payoff = f"{money(value)} historical net"
        elif label == "cost_per_outcome":
            payoff = f"{money(value)} per qualifying outcome"
        else:
            payoff = f"{value:g} qualifying outcomes"
        projected = m.get("forecast")
        if projected:
            net = projected["net_value_usd"]
            forecast = f"{money(net)} net" if net is not None else f"{projected['qualifying_outcomes']:g} outcomes"
            payoff += f", projected {forecast}"
        qualifier = "worst-case " if "bounds" in rate else ""
        spend.append(f"{money(alt['allocated_usd'])} to {alt['ad_id']} in {alt['region']} ({alt['scope_id']}). "
                     f"Checked {payoff} and {qualifier}{r['secondary_metric'].replace('_',' ')} "
                     f"{shown:g}% {r['secondary_operator']} {r['secondary_limit_pct']}%")
    if not spend:
        excluded = sorted({v for a in t["alternatives"] if "ineligible scope" not in a["blockers"]
                           for v in a["blockers"]})
        spend.append("Hold all funds due to " + " and ".join(excluded or ["lack of a positive return"]))
        for m in t["decision_metrics"]:
            loss = (m.get("forecast") or {}).get("net_value_usd")
            if loss is not None:
                spend.append(f"{m['ad_variant_id']} projects {money(loss)} net")
    return (". ".join(spend) + f". {money(t['unallocated_budget_usd'])} left. {optimal}.")


def inspect_final(bundle, t, header, prediction=None, worked=None):
    check_recommendations.verify(bundle, t, header)
    plan = t["recommendation"]
    if prediction is not None:
        require(compact(plan) == compact(prediction), "CSV prediction differs from trace")
    # Check actual dollar amounts in the prose, including fully held budgets.
    amounts = [a["allocation_usd"] for a in t["allocations"]] + [t["unallocated_budget_usd"]]
    for value in amounts:
        if value:
            pattern = re.escape(money(value)) + r"(?!\d|[.,]\d)"
            require(re.search(pattern, plan["rationale"]), "A rollout amount is absent from the explanation")
    # Integrity check supplements the independent numerical, source and claim checks.
    require(compact(plan) == compact(recommend(bundle, t)), "Final wording or evidence changed after generation")
    if worked is not None:
        pairs = check_decisions.check_worked(t, worked)
        worked_fields(t, json.loads(worked["comparisons_json"]))
        require(bool(json.loads(worked["creative_recommendations_json"])) ==
                bool(plan["creative_recommendations_json"]), "Worked creative coverage differs")
        return f"{pairs} worked metric pairs, spend, balance and comparison coverage matched."
    return ""


def review(store, bundle, t, header, prediction=None, worked=None):
    """Report each stage independently so one rejection cannot hide other errors."""
    result = dict(case_id=bundle["request"]["case_id"], verdict="PASS")
    for stage, check in (
        ("evidence", lambda: inspect_evidence(store, bundle, t)),
        ("reasoning", lambda: inspect_reasoning(bundle, t)),
        ("decision", lambda: inspect_decision(bundle, t)),
        ("output", lambda: inspect_final(bundle, t, header, prediction, worked))):
        try:
            result[stage] = check()
        except CHECK_ERRORS as err:
            result[stage] = "FAIL — " + clean(str(err) or type(err).__name__)[:380]
            result["verdict"] = "FAIL"
    return result


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def report_text(results, traces, predictions, sample):
    passed = sum(row["verdict"] == "PASS" for row in results)
    split = "worked examples" if sample else "scored requests"
    lines = [
        "# Campaign agent evaluation",
        "",
        f"**{passed} of {len(results)} {split} passed the automated checks.** "
        f"{len(results)-passed} failed. Each row is a separate verdict.",
        "",
        "## Interpretation",
        "",
        "1. Rebuild the dated evidence from read-only SQLite scans, the request and the campaign brief. "
        "Compare its digest and selected record IDs against the trace. Reopen local assets and verify hashes, "
        "card order, timestamps and OCR citations against the cached observations.",
        "2. Recompute primary results, secondary limits, pending states and costs. Check historical arm assignment, "
        "varying elements, creative citations, benchmark comparability, proposed controls, switch rules and quotes.",
        "3. Check eligibility, caps, unspent dollars and objectives. Divisible spend uses constant historical yields "
        "up to cleared capacity. Compare its objective with an independent bound. Compare complete bookings "
        "and fixed portfolios with the admissible alternatives, including holding cash.",
        "4. Validate the eight output fields and supporting IDs. Replay the final wording as a consistency check. "
        + ("Read the generated CSV back and compare every field with the corresponding trace."
           if predictions else "This evaluation used the structured plans in the traces only."),
        "",
        "A pass applies to these checks. The verifier shares the booking-term parser and relies on the "
        "agent’s media observations. It cannot prove that an unseen interpretation of the brief is correct, "
        "that OCR or frame sampling found every detail, or that future returns match past performance. "
        + ("The sample comparison additionally checks published results." if sample else
           "The scored set has no answer key. This pass rate is not an accuracy estimate."),
        "",
        f"Trace SHA-256 {chr(96)}{digest(traces)}{chr(96)}.",
    ]
    if predictions:
        lines.extend(["", f"CSV SHA-256 {chr(96)}{digest(predictions)}{chr(96)}."])
    lines += ["", "## Verdicts", "",
              "| Case | Verdict | Evidence and sample source chain | Reasoning and comparisons | Spending and objective |",
              "| --- | --- | --- | --- | --- |"]
    for row in results:
        cells = [row["case_id"], row["verdict"], row["evidence"], row["reasoning"],
                 (row["decision"]+" "+row["output"]).strip()]
        lines.append("| " + " | ".join(map(clean, cells)) + " |")
    return "\n".join(lines)+"\n"


def evaluate(dataset, traces, *, predictions=None, report=None, sample=False):
    header = checked_header(dataset)
    requests = {r["case_id"]:r for r in read_requests(dataset, samples=sample)}
    require(bool(requests), "Empty request file")
    runs = keyed(read_traces(traces), requests, "trace")
    csv_rows = keyed(read_predictions(predictions, header), requests, "prediction") if predictions else {}
    samples = {}
    if sample:
        with (dataset/"sample_output.csv").open(encoding="utf-8-sig",newline="") as f:
            samples = keyed(csv.DictReader(f), requests, "example")
    archive = check_evidence.Archive(dataset)
    results = []
    with EvidenceStore(dataset) as store:
        for cid, req in requests.items():
            b = archive.reconstruct(req)
            results.append(review(store, b, runs[cid], header, csv_rows.get(cid), samples.get(cid)))
    if report:
        if report.resolve().is_relative_to(dataset.resolve()) or report.resolve() in {traces.resolve(),
                    predictions.resolve() if predictions else None}:
            raise ValueError("Choose a report path outside the inputs")
        report.parent.mkdir(parents=True, exist_ok=True)
        report.write_text(report_text(results, traces, predictions, sample), encoding="utf-8")
    return results


def summarize(results):
    print("Evaluation", dict(Counter(r["verdict"] for r in results)))
    failures = [r for r in results if r["verdict"] != "PASS"]
    for r in failures[:8]:
        print(r["case_id"], *(f"{k} — {v}" for k,v in r.items() if v.startswith("FAIL —")))
    return len(failures)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--dataset", type=Path, default=CODE.parent/"dataset")
    p.add_argument("--traces", type=Path, required=True)
    p.add_argument("--predictions", type=Path)
    p.add_argument("--report", type=Path)
    p.add_argument("--sample", action="store_true")
    args = p.parse_args()
    results = evaluate(**vars(args))
    if summarize(results):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
