"""Compute auditable performance for each placement. All comparisons use exact ratios."""
import re
from collections import defaultdict
from datetime import date, timedelta
from fractions import Fraction
from math import ceil, floor

from retrieval import latest

PRICE = r"(\d+(?:\.\d{1,2})?)"


def cents(x):
    scaled = Fraction(str(x)) * 100
    if scaled.denominator != 1 or scaled < 0:
        raise ValueError(f"Expected a nonnegative USD amount in whole cents, got {x}")
    return int(scaled)


def show(number):
    """Round only after the decision. Never compare the displayed percentages."""
    return None if number is None else float(round(Fraction(number), 2))


def usd(amount):
    return show(Fraction(amount, 100))


def passes(value, operator, limit):
    if value is None:
        return None
    if operator == "<=":
        return value <= limit
    if operator == ">=":
        return value >= limit
    raise ValueError(f"Unsupported comparison {operator}")


def rate_details(num, den, operator, limit):
    if not den or num is None:
        return {}
    rate = Fraction(100 * num, den)
    ceiling = operator == "<="
    boundary = limit * den / 100
    count_limit = floor(boundary) if ceiling else ceil(boundary)
    remaining = count_limit - num if ceiling else num - count_limit
    stress = num + (1 if ceiling else -1)
    return {
        "numerator": num, "denominator": den,
        "margin_pp": show(limit-rate if ceiling else rate-limit),
        "max_numerator" if ceiling else "min_numerator": count_limit,
        "adverse_events_to_limit": max(0, remaining),
        "one_adverse_event_pct": show(Fraction(100 * stress, den)) if 0 <= stress <= den else None,
        "one_adverse_event_passes": remaining >= 1 if 0 <= stress <= den else None,
    }


def resolve_terms(r):
    """Read extra numerical terms from the request. Ignore later signed revisions."""
    text = r["question"]
    match = re.search(r"at least (\d+) (?:confirmed|qualifying|mature) outcomes", text, re.I)
    minimum = max(1, int(match[1])) if match else 1
    unit = {}
    shared = None
    unresolved = []
    revisions = re.findall(r"shared cap published and effective on (\d{4}-\d\d-\d\d) (?:was|is) \$"+PRICE, text, re.I)
    if re.search(r"\b(?:shared|combined|joint) (?:spend )?cap\b", text, re.I):
        clause = re.search(r"shared cap covers ([^.]+)", text, re.I)
        members = sorted(set(re.findall(r"\bad_\d+\b", clause[1]))) if clause else []
        applicable = [(when, price) for when, price in revisions if when <= r["as_of"]]
        if members and applicable:
            when, price = max(applicable, key=lambda item: item[0])
            shared = {"ads": members, "as_of": when, "cents": cents(price)}
        else:
            unresolved.append("unresolved shared ceiling")
    for when, terms in sorted(re.findall(
            r"contribution terms published and effective on (\d{4}-\d\d-\d\d) are ([^.]+(?:\.\d+[^.]*)*)", text, re.I)):
        if when <= r["as_of"]:
            for amount, aid in re.findall(r"\$"+PRICE+r"(?: per qualifying (?:order|unit))? for (ad_\d+)", terms):
                unit[aid] = cents(amount)
    if re.search("fixed booking options", text, re.I):
        mode = "portfolio"
    elif re.search(r"no partial blocks|full-budget alternatives|one more \$[\d.]+ block", text, re.I):
        mode = "fixed"
    else:
        mode = "divisible"
    return {"minimum": minimum, "shared": shared, "unit_cents": unit,
            "mode": mode, "unresolved": unresolved}


def outcome_report(d, r):
    # A newer operational tally can measure submissions rather than qualified events.
    if re.search(r"signed seven.day reconciliation", r["question"], re.I):
        signed = [x for x in d["outcome_reports"]
                  if re.search(r"signed seven.day reconciliation", x["measurement_definition"] or "", re.I)]
        return latest(signed, stage="outcome", event=r["success_event"])
    return d["outcome"]


def status(report, field, cutoff):
    if not report or report["reported_on"] > cutoff:
        return "unavailable"
    if report["settles_on"] and report["settles_on"] > cutoff:
        return "pending"
    return "confirmed" if report[field] is not None else "unavailable"


def combined_state(states):
    for label in ("unavailable", "pending", "partial_window"):
        if label in states:
            return label
    return "confirmed"


def worst_case(text, denominator, limit):
    """Use a fixed cohort only when the client supplies both an audit and a bound."""
    if not re.search(r"worst.case", text, re.I) or not re.search(r"at most one", text, re.I):
        return None
    fixed = re.search(r"fixed (\d+)[- ]", text, re.I)
    audit = re.search(r"(\d+) misroutes? among the (\d+) adjudicated", text, re.I)
    if not (fixed and audit and int(fixed[1]) == denominator and denominator):
        return None
    existing, reviewed = map(int, audit.groups())
    if not (0 <= existing <= reviewed <= denominator):
        return None
    upper = existing + denominator - reviewed
    return {"numerator_known": existing, "denominator": denominator, "unresolved": denominator-reviewed,
            "best_case_pct": show(Fraction(100*existing, denominator)),
            "worst_case_pct": show(Fraction(100*upper, denominator)),
            "additional_tolerated": max(0, floor(limit*denominator/100)-existing),
            "worst_case_passes": 100*upper <= limit*denominator}


def secondary_metric(rows, r):
    cutoff = r["as_of"]
    op, threshold = r["secondary_operator"], Fraction(r["secondary_limit_pct"])
    states = []
    reports = []
    for d in rows:
        rep = d["secondary"]
        label = status(rep, "numerator", cutoff)
        if label == "confirmed":
            end = date.fromisoformat(d["delivery_date"]) + timedelta(days=rep["window_days"])
            if not rep["denominator"]:
                label = "unavailable"
            elif end > date.fromisoformat(rep["reported_on"]):
                label = "partial_window"
        states.append(label)
        if rep:
            reports.append(rep)
    label = combined_state(states)
    if len({rep["window_days"] for rep in reports}) > 1:
        label = "unavailable"
    den = sum(x["denominator"] for x in reports) if len(reports) == len(rows) else None
    num = sum(x["numerator"] for x in reports) if label in ("confirmed", "partial_window") else None
    rate = Fraction(100*num, den) if num is not None and den else None
    ok = passes(rate, op, threshold) if label == "confirmed" else None
    result = dict(name=r["secondary_metric"], value=show(rate), unit="percent", status=label,
                  operator=op, limit=show(threshold), meets_limit=ok, numerator=num, denominator=den)
    if label == "confirmed":
        result.update(rate_details(num, den, op, threshold))
    elif label == "pending":
        result["settles_on"] = max(rep["settles_on"] for rep in reports if rep["settles_on"])
        result["by_deadline"] = result["settles_on"] <= r["decision_deadline"]
        if len(rows) == 1 and op == "<=":
            bounds = worst_case(r["question"], den, threshold)
            if bounds:
                result["bounds"] = bounds
                result["meets_limit"] = bounds["worst_case_passes"]
    return result


def contribution(r, aid, terms, clearance):
    if aid in terms["unit_cents"]:
        # Contract expressly values these units after offer credits.
        return terms["unit_cents"][aid]
    signed = re.search(r"contribution is \$"+PRICE+r" per qualifying", clearance, re.I)
    price = signed[1] if signed else r["outcome_value_usd"]
    if price in ("", None):
        return None
    return cents(price) - cents(r["incentive_cost_usd"] or 0)


def pooling_supported(rows):
    if len(rows) == 1:
        return True
    arms = [a for d in rows for a in d["ab_tests"]]
    if len(arms) != len(rows) or len({(a["comparison_id"], a["arm_id"]) for a in arms}) != 1:
        return False
    return all(re.search(r"disjoint subjects|passed deduplication|randomized share|mutually exclusive assignment",
                         a["assignment_method"] + " " + (a.get("held_fixed") or ""), re.I)
               and not re.search(r"repeat shoppers|expansion|overlap|replenished", a["assignment_method"], re.I)
               for a in arms)


def needs_asset_check(r, note):
    return bool(re.search(r"placement approval requires|check the address visible|production rule",
                          r["question"], re.I) or re.search(
        r"artwork|trafficking handoff|approved package|footage|photo|image|motion inventory|"
        r"graphic cut|full .*gallery|video clearance|caption.only|pickup card|"
        r"served (?:drinks|cup)|talent window|caption to ask|follow.up only|signed render", note, re.I))


def measure(bundle, terms, scope, rows, creative_reviews):
    """One opportunity per scope/ad pair, including rejected alternatives for audit."""
    r = bundle["request"]
    aid, sid = rows[0]["ad_id"], scope["scope_id"]
    budget = cents(r["budget_usd"])
    limit = rows[0]["current_limit"] or {}
    reason = limit.get("reason") or ""
    caps = [budget] + [cents(x["max_spend_usd"]) for x in (scope, limit) if x.get("max_spend_usd") is not None]
    paid = sum(cents(d["spend_usd"]) for d in rows)
    reports = [outcome_report(d, r) for d in rows]
    state = combined_state([status(o, "count", r["as_of"]) for o in reports])
    n = sum(o["count"] for o in reports) if state == "confirmed" else None
    sec = secondary_metric(rows, r)
    obj = r["objective"]
    sources = [sid, aid] + [d["delivery_id"] for d in rows]
    sources.extend(o["report_id"] for o in reports if o)
    sources.extend(d["secondary"]["report_id"] for d in rows if d["secondary"])
    if limit:
        sources.append(limit["limit_id"])
    blocked = []
    if not scope["eligible"]:
        blocked.append("ineligible scope")
    if not pooling_supported(rows):
        blocked.append("incompatible cohorts")
        n, state = None, "unavailable"
        sec = dict(name=sec["name"], unit="percent", value=None, status="unavailable",
                   operator=sec["operator"], limit=sec["limit"], meets_limit=None,
                   numerator=None, denominator=None)
    if not paid:
        blocked.append("no observed spend")
    if state != "confirmed":
        blocked.append(f"outcome {state}")
    elif n < terms["minimum"]:
        blocked.append("no qualifying outcomes" if not n else "below minimum count")
    if sec["meets_limit"] is not True:
        blocked.append("secondary limit failed" if sec["meets_limit"] is False
                       else "secondary " + sec["status"])
    if re.search(r"require zero live.mode misroutes", r["question"], re.I):
        for d in rows:
            check = latest(d["secondary_reports"], metric="live_mode_misrouting_rate")
            if check:
                sources.append(check["report_id"])
            if (status(check, "numerator", r["as_of"]) != "confirmed"
                    or check["numerator"] != 0 or not check["denominator"]):
                blocked.append("separate zero-misroute rule not cleared")
    review = creative_reviews.get((sid, aid))
    if review is False:
        blocked.append("creative disallowed")
    elif scope["eligible"] and review is not True and needs_asset_check(r, reason):
        blocked.append("creative clearance required")

    historical = None
    unit = "USD"
    value = None
    if obj == "net_value":
        value = contribution(r, aid, terms, reason)
        if value is None:
            blocked.append("missing unit contribution")
        elif n is not None:
            historical = n*value - paid
    elif obj == "cost_per_outcome":
        historical = Fraction(paid, n) if n else None
    elif obj == "max_confirmed_outcomes":
        historical, unit = n, "count"
    else:
        raise ValueError(f"Unknown objective {obj}")
    efficiency = Fraction(n, paid) if n and paid else Fraction(0)
    if value is not None and historical is not None and paid:
        efficiency = Fraction(historical, paid)
        if efficiency <= 0:
            blocked.append("nonpositive net contribution")
    capacity = limit.get("remaining_capacity")
    if capacity is not None and n and paid:
        caps.append(floor(Fraction(capacity*paid, n)))
    if min(caps) == 0:
        blocked.append("no spend room")
    primary = dict(name=obj, unit=unit, value=usd(historical) if unit == "USD" and historical is not None else historical,
                   status=state if state != "confirmed" or historical is not None else "unavailable")
    if state == "pending":
        primary["settles_on"] = max(o["settles_on"] for o in reports if o["settles_on"])
        primary["by_deadline"] = primary["settles_on"] <= r["decision_deadline"]
    if "bounds" in sec or aid in terms["unit_cents"]:
        sources.append(r["case_id"])
    if len(rows) > 1:
        sources.extend(sorted({a["comparison_id"] for d in rows for a in d["ab_tests"]}))
    metric = dict(ad_variant_id=aid, scope={"scope_id": sid}, spend_usd=usd(paid),
                  qualifying_outcomes=n, primary=primary, secondary=sec)
    if state == "confirmed" and n == 0 and obj == "cost_per_outcome":
        metric["zero_outcomes"] = True
    if len(rows) > 1:
        metric["delivery_ids"] = [d["delivery_id"] for d in rows]
        metric["pooling_supported"] = pooling_supported(rows)
    if value is not None:
        metric["unit_contribution_usd"] = usd(value)
        if historical is not None and paid:
            metric["net_per_dollar"] = show(Fraction(historical, paid))
    if paid and n is not None:
        metric["outcomes_per_100_usd"] = show(Fraction(n*10000, paid))
    if len(rows) == 1 and n is not None:
        # Funnel events have different meanings. Keep each conversion denominator explicit.
        funnel = {}
        for report in rows[0]["outcome_reports"]:
            if report["stage"] == "funnel":
                event = report["event"]
                if event not in funnel or report["reported_on"] > funnel[event]["reported_on"]:
                    funnel[event] = report
        metric["funnel"] = []
        for event, report in funnel.items():
            count = report["count"]
            if count and status(report, "count", r["as_of"]) == "confirmed":
                metric["funnel"].append(dict(event=event, count=count, source_id=report["report_id"],
                                             outcomes_per_100=show(Fraction(100*n, count))))
    return dict(key=(sid, aid), metric=metric, sources=sources, blocked=blocked, cap=min(caps),
                score=efficiency, paid=paid, value=value, quantity=n, limit=limit, region=scope["region"])


def candidates(bundle, terms, creative_reviews):
    groups = defaultdict(list)
    scopes = {s["scope_id"]: s for s in bundle["scopes"]}
    for row in bundle["deliveries"]:
        groups[row["scope_id"], row["ad_id"]].append(row)
    return [measure(bundle, terms, scopes[sid], rows, creative_reviews)
            for (sid, aid), rows in groups.items()]
