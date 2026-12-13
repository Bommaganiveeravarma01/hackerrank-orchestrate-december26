"""Reconstruct historical experiment arms from the deliveries actually assigned by the cutoff."""
from fractions import Fraction

from design_evidence import design_evidence
from metrics import cents, measure, pooling_supported, resolve_terms, show, usd


def readout(bundle, deliveries):
    """Use the same authoritative reports as the allocation, restricted to this arm."""
    sid = deliveries[0]["scope_id"]
    scope = next(s for s in bundle["scopes"] if s["scope_id"] == sid)
    result = measure(bundle, resolve_terms(bundle["request"]), scope, deliveries, {})
    metric = result["metric"]
    data = {k: metric[k] for k in ("spend_usd", "qualifying_outcomes", "primary", "secondary",
                                   "unit_contribution_usd", "zero_outcomes") if k in metric}
    data.update(delivery_ids=[x["delivery_id"] for x in deliveries], scope_id=sid,
                ad_variant_id=deliveries[0]["ad_id"], eligible=bool(scope["eligible"]),
                source_ids=result["sources"])
    return data


def arm_record(bundle, group, allowed, creative):
    pieces = [readout(bundle, [d]) for d in group]
    result = {"delivery_ids": [d["delivery_id"] for d in group],
              "ad_variant_ids": list(dict.fromkeys(d["ad_id"] for d in group)),
              "deliveries": pieces, "pooled": False, "result": None}
    if len(group) == 1:
        result["result"] = pieces[0]
    elif allowed and pooling_supported(group) and len({(d["scope_id"],d["ad_id"]) for d in group}) == 1:
        result["pooled"] = True
        result["result"] = readout(bundle, group)
    else:
        result["pooling_note"] = "Keep the deliveries separate until assignment and unique outcomes reconcile."
    first = creative[group[0]["delivery_id"]]
    result["variant"] = {k:first[k] for k in ("body", "cta", "format", "script", "audience_language")}
    playback = first.get("playback", {})
    if playback.get("window_basis") == "delivery_playback":
        result["variant"]["played_windows_ms"] = playback["windows"]
    return result


def primary_score(result):
    if result["primary"]["status"] != "confirmed":
        return None
    count = result["qualifying_outcomes"]
    objective = result["primary"]["name"]
    if objective == "cost_per_outcome":
        return Fraction(cents(result["spend_usd"]), 100*count) if count else None
    if objective == "net_value":
        return Fraction(cents(result["unit_contribution_usd"])*count-cents(result["spend_usd"]), 100)
    return Fraction(count)


def differences(arms):
    """Contrast second minus first. An unobserved or unsafe aggregate has no lift."""
    if len(arms) != 2:
        return {}
    base, other = arms
    a, b = (arms[k]["result"] for k in (base, other))
    if not a or not b:
        return {}
    delta = dict(reference_arm=base, comparison_arm=other, equal_spend=a["spend_usd"] == b["spend_usd"])
    x, y = primary_score(a), primary_score(b)
    if x is not None and y is not None:
        delta["primary_change"] = show(y-x)
        lower = a["primary"]["name"] == "cost_per_outcome"
        delta["better_primary"] = None if x == y else (base if (x < y) == lower else other)
        if x > 0:
            delta["primary_change_pct"] = show(100*(y-x)/x)
    n, m = a["qualifying_outcomes"], b["qualifying_outcomes"]
    if n is not None and m is not None:
        delta["outcome_difference"] = m-n
        if n and delta["equal_spend"]:
            delta["outcome_lift_pct"] = show(Fraction(100*(m-n),n))
            if m:
                delta["reverse_outcome_lift_pct"] = show(Fraction(100*(n-m),m))
    sa, sb = a["secondary"], b["secondary"]
    if sa["status"] == sb["status"] == "confirmed":
        delta["secondary_change_pp"] = show(Fraction(100*sb["numerator"],sb["denominator"])
                                            - Fraction(100*sa["numerator"],sa["denominator"]))
    return delta


def status_text(metric):
    date = metric.get("settles_on")
    if not date:
        return metric["status"]
    when = "by the decision deadline" if metric.get("by_deadline") else "after the decision deadline"
    return f"{metric['status']} until {date}, {when}"


def describe(result):
    n = result["qualifying_outcomes"]
    p, sec = result["primary"],result["secondary"]
    count = f"{n} qualifying outcomes" if n is not None else f"primary {status_text(p)}"
    value = f"${result['spend_usd']:.2f} spent, {count}"
    if p["name"] == "cost_per_outcome":
        if p["value"] is not None:
            value += f" at ${p['value']:.2f} each"
        elif n == 0:
            value += " with undefined cost per outcome"
    if p["name"] == "net_value" and p["value"] is not None:
        value += f", ${p['value']:.2f} net"
    name = sec["name"].replace("_"," ")
    if sec["status"] == "confirmed":
        check = "passes" if sec["meets_limit"] else "fails"
        return (f"{value}. {name.capitalize()} {sec['numerator']}/{sec['denominator']} "
                f"({sec['value']:g}%) {check} {sec['operator']} {sec['limit']:g}%.")
    if "bounds" in sec:
        bounds = sec["bounds"]
        verdict = "passes" if bounds["worst_case_passes"] else "fails"
        return (f"{value}. {name.capitalize()} is {status_text(sec)}. "
                f"The {bounds['best_case_pct']:g}–{bounds['worst_case_pct']:g}% range "
                f"{verdict} the worst-case check against {sec['limit']:g}%. "
                f"The cohort can tolerate {bounds['additional_tolerated']} more adverse events.")
    return f"{value}. {name.capitalize()} is {status_text(sec)}. Clearance remains unverified."


def describe_delta(contrast):
    label = contrast.get("better_primary")
    if not label:
        return ""
    first, second = contrast["reference_arm"], contrast["comparison_arm"]
    other = first if label == second else second
    message = f"{label} has the better observed primary result."
    lift = contrast.get("outcome_lift_pct" if label == second else "reverse_outcome_lift_pct")
    if lift is not None and lift > 0:
        message += f" At equal spend it delivered {lift:g}% more qualifying outcomes than {other}."
    if "secondary_change_pp" in contrast:
        pp = contrast["secondary_change_pp"] * (1 if label==second else -1)
        unit = "point" if abs(pp) == 1 else "points"
        message += f" Its protected rate differs by {pp:+g} percentage {unit}."
    return message


def analyze(bundle, decision, test):
    records = {d["delivery_id"]:d for d in bundle["deliveries"]}
    rows = decision["creative"]["deliveries"]
    ads = {x["delivery_id"]: x for x in rows}
    design = design_evidence(bundle, test, rows)
    arms = {}
    notes = []
    sources = [test["comparison_id"]]
    pending = False
    for arm in sorted(test["arms"]):
        group = [records[did] for did in test["arms"][arm]]
        for d in group:
            if not any(t["comparison_id"] == test["comparison_id"] and t["arm_id"] == arm and
                       t["reported_on"] <= bundle["request"]["as_of"] for t in d["ab_tests"]):
                raise ValueError("Unpublished or mismatched comparison arm")
        entry = arm_record(bundle,group,design["poolable_arms"][arm],ads)
        arms[arm] = entry
        for detail in entry["deliveries"]:
            sources.extend(detail["source_ids"])
            pending |= any(detail[k]["status"] != "confirmed" for k in ("primary","secondary"))
        label = f"{arm} ({', '.join(entry['ad_variant_ids'])})"
        if entry["result"]:
            if entry["pooled"]:
                label += " pooled across " + ", ".join(entry["delivery_ids"])
            notes.append(f"{label} had " + describe(entry["result"]))
        else:
            notes.append(f"{label} cannot be pooled.")
            for detail in entry["deliveries"]:
                notes.append(f"{detail['delivery_ids'][0]} had " + describe(detail))
    contrast = differences(arms)
    notes.extend([describe_delta(contrast), design["scope_of_claim"], *design["limitations"]])
    if pending:
        notes.append("Recheck outstanding reports before treating the comparison as settled.")
    if design["claim_type"] == "isolated":
        notes.append("Repeat under the same audience and placement conditions before extending this finding elsewhere.")
    relevant = {(records[i]["scope_id"], records[i]["ad_id"]) for entry in arms.values()
                for i in entry["delivery_ids"]}
    funded = []
    for alt in decision["alternatives"]:
        if (alt["scope_id"],alt["ad_id"]) not in relevant:
            continue
        if alt["allocated_usd"]:
            funded.append(f"${alt['allocated_usd']:.2f} to {alt['ad_id']} in {alt['region']}")
        elif alt["blockers"] and "ineligible scope" not in alt["blockers"]:
            notes.append(f"Hold {alt['ad_id']} in {alt['region']} ({', '.join(alt['blockers'])}).")
    notes.append("Allocate " + " and ".join(funded) + "." if funded else "No tested placement receives spend today.")
    return dict(status="analyzed", comparison_id=test["comparison_id"], arms=list(arms),
                arm_results=arms, differences=contrast, outstanding_reports=pending,
                source_ids=list(dict.fromkeys(sources)), finding=" ".join(x for x in notes if x), **design)


def compare(bundle, plan, decision, index):
    """Run after approval and allocation. A proposal cannot spend or release money."""
    from proposals import propose
    actual = [analyze(bundle, decision, t) for t in decision["creative"]["comparisons"]]
    upcoming = propose(bundle, plan, decision, actual, index)
    return actual + ([upcoming] if upcoming else [])
