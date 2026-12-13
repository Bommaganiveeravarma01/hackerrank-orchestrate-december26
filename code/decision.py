"""Use the interpreter's request contract and the supporting records to size a rollout."""
from fractions import Fraction

from experiment_costs import test_options
from metrics import candidates, cents, resolve_terms, show, usd
from optimizer import divisible, fixed, portfolio, within_caps


def pooled_history(funded):
    """Use ratios of totals, preserving per-market checks for actual allocation."""
    if not funded or any(c["metric"]["secondary"]["status"] != "confirmed" for c in funded):
        return None
    count = sum(c["quantity"] for c in funded)
    paid = sum(c["paid"] for c in funded)
    num = sum(c["metric"]["secondary"]["numerator"] for c in funded)
    den = sum(c["metric"]["secondary"]["denominator"] for c in funded)
    return {"historical_spend_usd": usd(paid), "qualifying_outcomes": count,
            "pooled_cost_per_outcome_usd": usd(Fraction(paid, count)),
            "mean_of_costs_usd": usd(sum(Fraction(c["paid"], c["quantity"]) for c in funded)/len(funded)),
            "numerator": num, "denominator": den, "pooled_secondary_pct": show(Fraction(100*num, den))}


def decide(bundle, plan, creative_reviews=None):
    r = bundle["request"]
    if (plan["case_id"] != r["case_id"]
            or any(plan["contract"].get(k) != v for k, v in r.items() if k not in ("question", "case_id"))):
        raise ValueError("Plan does not match the evidence request")
    terms = resolve_terms(r)
    budget = cents(r["budget_usd"])
    shared = terms["shared"]
    scope_caps = {s["scope_id"]: cents(s["max_spend_usd"]) if s["max_spend_usd"] is not None else budget
                  for s in bundle["scopes"] if s["eligible"]}
    rows = candidates(bundle, terms, creative_reviews or {})
    rows.sort(key=lambda c: (-c["score"], c["key"]))
    warnings = list(terms["unresolved"])
    if plan["evidence"]["unresolved_references"]:
        warnings.append("unresolved reference in request")
    if shared and not set(shared["ads"]).issubset(bundle["ads"]):
        warnings.append("shared ceiling references an unknown ad")
    chosen, forecasts = {}, []
    if not warnings:
        if terms["mode"] == "fixed":
            chosen = fixed(rows, budget, terms)
        elif terms["mode"] == "portfolio":
            try:
                chosen, forecasts = portfolio(rows, r, budget, scope_caps, shared)
            except ValueError as exc:
                warnings.append(str(exc))
        else:
            supported = [c for c in rows if not c["blocked"]]
            chosen = divisible(supported, budget, scope_caps, shared)
    allowed = [c for c in rows if not c["blocked"]]
    if not within_caps(chosen, allowed, budget, scope_caps, shared):
        raise ValueError("Invalid rollout")
    leftover = budget-sum(chosen.values())
    allocations, details = [], []
    for c in rows:
        sid, aid = c["key"]
        amount = chosen.get(c["key"], 0)
        if amount:
            allocations.append({"ad_variant_id": aid, "scope": {"scope_id": sid},
                                "allocation_usd": usd(amount)})
        details.append(dict(scope_id=sid, region=c["region"], ad_id=aid, source_ids=c["sources"],
                            blockers=c["blocked"], cap_usd=usd(c["cap"]),
                            allocated_usd=usd(amount)))
    result = dict(case_id=r["case_id"], mode=terms["mode"], budget_usd=usd(budget),
                  allocations=allocations, unallocated_budget_usd=usd(leftover),
                  decision_metrics=[c["metric"] for c in rows], alternatives=details,
                  minimum_confirmed_outcomes=terms["minimum"], warnings=warnings)
    if shared:
        result["shared_cap"] = dict(ads=shared["ads"], effective_on=shared["as_of"],
                                    max_spend_usd=usd(shared["cents"]))
    operations = {step["name"] for step in plan["operations"]}
    funded = [c for c in rows if c["key"] in chosen]
    if "pool" in operations and len(funded) > 1:
        result["funded_cohort_history"] = pooled_history(funded)
    if "feasibility" in operations:
        result["test_options"] = test_options(bundle, leftover)
    if forecasts:
        for trial in forecasts:
            trial["selected"] = trial["passes"] and chosen == {
                (p["scope_id"], p["ad_id"]): cents(p["amount_usd"]) for p in trial["placements"]}
        result["portfolios"] = forecasts
    return result
