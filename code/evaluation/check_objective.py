"""Audit exact allocation optimality without importing the rollout solver.

Assume constant historical yield within the approved range. For cost per
outcome, compare outcomes delivered by the available budget, allowing holds.
Use the shared brief parser, historical eligibility checks and creative verdicts.
All prices, capacity limits, returns and optimality bounds are checked in cents.
"""
import re
from collections import defaultdict
from fractions import Fraction

from metrics import cents, resolve_terms


def _require(ok, why):
    if not ok:
        raise ValueError(why)


def _bound(scores, caps, budget, scopes, group, ceiling):
    """An independent upper bound by pricing the single shared constraint.

    Charge lambda per shared cent, then refund lambda times the full ceiling.
    With this constraint relaxed, taking positive marginal returns in descending
    order is exact under nested scope and budget constraints. The bound is
    piecewise linear, bending only where two scores cross or one hits zero.
    A feasible allocation attaining any such bound proves optimality.
    """
    ordinary = {v for (_, ad), v in scores.items() if ad not in group} | {0}
    prices = {v-w for (_, ad), v in scores.items() if ad in group for w in ordinary if v > w}
    def upper(price):
        adjusted = [(v-price if key[1] in group else v, key) for key, v in scores.items()]
        remaining = scopes.copy()
        balance, bound = budget, ceiling * price
        for rate, key in sorted(adjusted, reverse=True):
            if rate <= 0 or balance == 0:
                break
            take = min(balance, remaining[key[0]], caps[key])
            bound += take * rate
            remaining[key[0]] -= take
            balance -= take
        return bound
    return min(upper(x) for x in prices | {0})


def _portfolios(request, trace, regions, feasible, chosen):
    """Reconstruct the quoted options, including overlap, before checking the trials."""
    text = request["question"]
    def identify(ad, region):
        keys = [k for k, name in regions.items() if (k[1], name) == (ad, region.strip())]
        _require(len(keys) == 1, "Ambiguous portfolio market")
        return keys[0]

    singles = re.findall(r"\$([\d.]+) on (ad_\d+) in (.+?) for (\d+) qualifying \w+ "
                         r"from (\d+) installs with (\d+) expected uninstall", text, re.I)
    legs = re.findall(r"\$([\d.]+) on ([\w ’-]+?) (ad_\d+) for (\d+)", text, re.I)
    risks = {name: (int(n), int(d)) for n, d, name in re.findall(
        r"(\d+)(?: uninstalls?)? from (\d+) ([\w ’-]+?) installs", text, re.I)}
    options = [{identify(ad, name): (cents(p), int(count), int(n), int(d))}
               for p, ad, name, count, d, n in singles]
    if legs:
        package = {identify(ad, name): (cents(p), int(count), *risks[name])
                   for p, name, ad, count in legs if name in risks}
        _require(len(package) == len(legs), "Incomplete package terms")
        options.append(package)
    _require(0 < len(options) <= 12 and ("bundle" not in text.lower() or legs),
             "Cannot certify booking options")
    local = re.search(r"([\d.]+)% [\w -]+cap in every funded market", text, re.I)
    candidates = [{}]
    for opt in options:
        candidates += [{**c, **opt} for c in candidates if c.keys().isdisjoint(opt)]

    def signature(lines):
        return tuple(sorted(lines.items()))
    trials = {}
    for trial in trace["portfolios"]:
        rows = trial["placements"]
        lines = {(x["scope_id"], x["ad_id"]): (cents(x["amount_usd"]), x["outcomes"],
                                               x["numerator"], x["denominator"]) for x in rows}
        _require(len(lines) == len(rows) and signature(lines) not in trials, "Duplicate portfolio")
        trials[signature(lines)] = trial
    rewards = {(): (0, 0)}
    for lines in candidates[1:]:
        spend = {k: v[0] for k, v in lines.items()}
        if not feasible(spend):
            continue
        outcome, n, d = (sum(v[i] for v in lines.values()) for i in (1, 2, 3))
        _require(all(0 <= v[2] <= v[3] and v[3] > 0 for v in lines.values()), "Invalid projected counts")
        rate = Fraction(100*n, d)
        limit = Fraction(request["secondary_limit_pct"])
        ok = rate <= limit if request["secondary_operator"] == "<=" else rate >= limit
        if local:
            for market in {k[0] for k in lines}:
                gap = sum(100*v[2]-Fraction(local[1])*v[3] for k,v in lines.items() if k[0] == market)
                ok = ok and gap <= 0
        t = trials.pop(signature(lines), None)
        _require(t and (t["outcomes"], t["numerator"], t["denominator"], t["passes"], t["selected"]) ==
                 (outcome, n, d, ok, ok and spend == chosen) and t["rate_pct"] == float(round(rate, 2)),
                 "Missing or inconsistent portfolio forecast")
        if ok:
            rewards[signature(spend)] = (outcome, -sum(spend.values()))
    _require(not trials, "Unsupported portfolio forecast")
    _require(rewards.get(signature(chosen)) == max(rewards.values()), "Suboptimal or invalid portfolio")
    return f"{len(rewards)-1} admissible portfolios, best projected count {max(rewards.values())[0]}"


def _economics(request, rows, metric, terms, ad):
    """Check the historical inputs and current contract behind each exact score."""
    paid = sum(cents(d["spend_usd"]) for d in rows)
    _require(cents(metric["spend_usd"]) == paid, "Historical spend mismatch")
    cutoff = request["as_of"]
    active = [x for x in rows[0]["limit_history"] if max(x["effective_on"], x["reported_on"]) <= cutoff]
    limit = max(active, key=lambda x: (x["effective_on"], x["reported_on"]), default={})
    quantity = metric["qualifying_outcomes"]
    if quantity is not None:
        total = 0
        for d in rows:
            report = d["outcome"]
            if "signed seven-day reconciliation" in request["question"].lower():
                signed = [x for x in d["outcome_reports"] if x["event"] == request["success_event"]
                          and x["stage"] == "outcome" and x["reported_on"] <= cutoff and
                          "signed seven-day reconciliation" in (x["measurement_definition"] or "").lower()]
                report = max(signed, key=lambda x: x["reported_on"], default=None)
            _require(report and report["count"] is not None and report["reported_on"] <= cutoff
                     and (report["settles_on"] or cutoff) <= cutoff, "Unsupported qualifying outcomes")
            total += report["count"]
        _require(total == quantity, "Qualifying outcome mismatch")
    unit = None
    if request["objective"] == "net_value":
        signed = re.search(r"contribution is \$([\d.]+) per qualifying", limit.get("reason") or "", re.I)
        value = signed[1] if signed else request["outcome_value_usd"]
        if ad in terms["unit_cents"]:
            unit = terms["unit_cents"][ad]
        elif value not in (None, ""):
            unit = cents(value) - cents(request["incentive_cost_usd"] or 0)
        if unit is not None:
            _require(Fraction(str(metric["unit_contribution_usd"]))*100 == unit, "Wrong contribution")
    return paid, quantity, unit, limit


def _verify(bundle, trace):
    request = bundle["request"]
    budget = cents(request["budget_usd"])
    terms = resolve_terms(request)
    mode = terms["mode"]
    _require(mode == trace["mode"] and not terms["unresolved"], "Unresolved booking terms")
    shared = terms["shared"]
    group, ceiling = (set(shared["ads"]), shared["cents"]) if shared else (set(), budget)
    expected = (dict(ads=shared["ads"], max_spend_usd=ceiling/100, effective_on=shared["as_of"])
                if shared else None)
    _require(expected == trace.get("shared_cap"), "Shared cap disagrees with request")
    scopes = {s["scope_id"]: budget if s["max_spend_usd"] is None else cents(s["max_spend_usd"])
              for s in bundle["scopes"] if s["eligible"]}
    regions = {s["scope_id"]: s["region"] for s in bundle["scopes"]}
    evidence = defaultdict(list)
    for d in bundle["deliveries"]:
        evidence[d["scope_id"], d["ad_id"]].append(d)
    def placement(row):
        return row["scope"]["scope_id"], row["ad_variant_id"]
    metrics = {placement(m): m for m in trace["decision_metrics"]}
    choices = {(x["scope_id"], x["ad_id"]): x for x in trace["alternatives"]}
    _require(evidence.keys() == choices.keys() == metrics.keys()
             and len(choices) == len(trace["alternatives"]) == len(trace["decision_metrics"]),
             "Missing or duplicated alternative")
    chosen = {placement(x): cents(x["allocation_usd"]) for x in trace["allocations"]}
    _require(len(chosen) == len(trace["allocations"]) and
             sum(chosen.values()) + cents(trace["unallocated_budget_usd"]) == budget, "Budget mismatch")
    rejected = {(x["scope_id"], x["ad_id"]) for x in trace.get("creative", {}).get("deliveries", [])
                if x["approved"] is False and x["role"] == "client"}
    scores, caps, quotes = {}, {}, {}
    for key, rows in evidence.items():
        sid, ad = key
        a, m = choices[key], metrics[key]
        paid, qty, unit, limit = _economics(request, rows, m, terms, ad)
        cap = min(budget, scopes.get(sid, budget))
        quote = limit.get("max_spend_usd")
        if quote is not None:
            cap = min(cap, cents(quote))
        if qty and paid and limit.get("remaining_capacity") is not None:
            cap = min(cap, limit["remaining_capacity"]*paid // qty)
        if sid in scopes:
            _require(cents(a["cap_usd"]) == cap, "Incorrect spend or fulfillment cap")
        if ad in group:
            cap = min(cap, ceiling)
        price = cents(quote) if quote is not None else budget if ad in terms["unit_cents"] else 0
        eligible = (sid in scopes and key not in rejected and cap > 0 and paid > 0 and qty
                    and qty >= terms["minimum"] and m["primary"]["status"] == "confirmed"
                    and m["secondary"]["meets_limit"] is True and
                    (request["objective"] != "net_value" or (unit is not None and unit*qty > paid))
                    and (mode != "fixed" or 0 < price <= cap))
        if eligible:
            yield_rate = Fraction(qty, paid)
            if mode == "fixed":
                projected = price * yield_rate
                if quote is not None:
                    projected = int(projected)
                reward = projected if unit is None else projected*unit-price
                forecast = m["forecast"]
                _require(cents(forecast["price_usd"]) == price and
                         forecast["qualifying_outcomes"] == float(round(projected, 2)) and
                         (unit is None or forecast["net_value_usd"] == float(round(Fraction(reward, 100), 2))),
                         "Incorrect whole-booking forecast")
                eligible = reward > 0
                if eligible:
                    quotes[key] = (reward, -price)
            if eligible:
                scores[key] = yield_rate if unit is None else yield_rate*unit-1
                caps[key] = cap
        _require(bool(eligible) == (not a["blockers"]), f"Unexplained eligibility for {key}")

    def feasible(spend):
        return (sum(spend.values()) <= budget and all(0 < x <= caps.get(k, 0) for k, x in spend.items())
                and all(sum(v for k,v in spend.items() if k[0] == sid) <= c for sid,c in scopes.items())
                and sum(v for k,v in spend.items() if k[1] in group) <= ceiling)
    _require(feasible(chosen), "Ineligible spend or cap violation")
    if mode == "portfolio":
        summary = _portfolios(request, trace, {k:regions[k[0]] for k in evidence}, feasible, chosen)
    elif mode == "fixed":
        best = max(quotes.values(), default=(0, 0))
        key = next(iter(chosen), None)
        _require((not chosen and not quotes) or
                 (len(chosen) == 1 and quotes.get(key) == best and chosen[key] == -best[1]),
                 "Suboptimal or partial fixed booking")
        summary = f"Whole bookings with positive return — {len(quotes)}. Compared with holding cash"
    else:
        value = sum(scores[k]*x for k, x in chosen.items())
        bound = _bound(scores, caps, budget, scopes, group, ceiling)
        _require(value == bound, f"Suboptimal allocation, objective gap {float(bound-value):.6g}")
        summary = f"Eligible placements — {len(scores)}. Reached the exact upper bound at historical yields"
    _require(all(cents(a["allocated_usd"]) == chosen.get(k, 0) for k,a in choices.items()),
             "Trace spending differs from allocation")
    return summary


def verify(bundle, trace):
    """Raise ValueError on a mismatch. Historical and creative checks run separately."""
    try:
        return _verify(bundle, trace)
    except (KeyError, TypeError, ArithmeticError) as exc:
        raise ValueError(f"Incomplete objective evidence ({exc})") from exc
