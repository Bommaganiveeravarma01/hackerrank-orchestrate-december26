"""Independent replay of every reported alternative from dated source rows.

The evaluator intentionally ignores the retrieval shortcuts for latest outcome,
secondary and limit. Decimal arithmetic and cross-products keep verdicts separate
from the rounding used in the CSV.
"""
from collections import defaultdict
from datetime import date
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_EVEN
import re


def decimal(value):
    return Decimal(str(value))


def display(value):
    if value is None:
        return None
    return float(decimal(value).quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN))


def match(path, value, expected):
    """Keep JSON null, false and numeric zero distinct, including nested checks."""
    if isinstance(expected, dict) and isinstance(value, dict):
        if set(expected) != set(value):
            raise ValueError(f"{path} fields differ {sorted(set(expected) ^ set(value))}")
        for key in expected:
            match(f"{path}.{key}", value[key], expected[key])
    elif isinstance(expected, list) and isinstance(value, list) and len(expected) == len(value):
        for i, item in enumerate(expected):
            match(f"{path}[{i}]", value[i], item)
    elif value != expected or isinstance(value, bool) != isinstance(expected, bool):
        raise ValueError(f"{path} expected {expected!r}, found {value!r}")


def reports(row, req, field, **criteria):
    """Require the specific event series and the current reporting cutoff."""
    for report in row[field]:
        if report["delivery_id"] != row["delivery_id"] or report["reported_on"] > req["as_of"]:
            continue
        if all(report[key] == value for key, value in criteria.items()):
            yield report


def recent(stream):
    return max(stream, key=lambda item: item["reported_on"], default=None)


def authoritative_outcome(row, req):
    stream = reports(row, req, "outcome_reports", stage="outcome", event=req["success_event"])
    if re.search(r"signed seven.day reconciliation", req["question"], re.I):
        stream = (r for r in stream if re.search(r"signed seven.day reconciliation",
                                                r.get("measurement_definition") or "", re.I))
    return recent(stream)


def timing(chosen, req, field):
    if any(r is None for r in chosen):
        return {"status": "unavailable"}
    latest = max(r.get("settles_on") or "" for r in chosen)
    if latest > req["as_of"]:
        return dict(status="pending", settles_on=latest, by_deadline=latest <= req["decision_deadline"])
    if any(r[field] is None for r in chosen):
        return {"status": "unavailable"}
    return {"status": "confirmed"}


def audit_bounds(text, denominator, limit):
    data = re.search(r"(\d+) misroutes? among the (\d+) adjudicated", text, re.I)
    fixed = re.search(r"fixed (\d+)[ -]", text, re.I)
    if not (denominator and fixed and int(fixed[1]) == denominator and data and
            re.search("worst.case", text, re.I) and "at most one" in text.lower()):
        return None
    failures, reviewed = map(int, data.groups())
    if not 0 <= failures <= reviewed <= denominator:
        raise ValueError("Inconsistent adjudicated counts")
    open_count = denominator - reviewed
    maximum = failures + open_count
    return dict(numerator_known=failures, denominator=denominator, unresolved=open_count,
                best_case_pct=display(Decimal(100)*failures/denominator),
                worst_case_pct=display(Decimal(100)*maximum/denominator),
                additional_tolerated=max(0, int(limit*denominator/100)-failures),
                worst_case_passes=limit*denominator >= maximum*100)


def protection(rows, selected, req):
    state = timing(selected, req, "numerator")
    op = req["secondary_operator"]
    if op not in ("<=", ">="):
        raise ValueError("Unknown secondary operator")
    limit = decimal(req["secondary_limit_pct"])
    den = None
    if all(selected):
        den = sum(r["denominator"] for r in selected)
        if len({r["window_days"] for r in selected}) != 1 or not all(r["denominator"] for r in selected):
            state = {"status": "unavailable"}
        elif state["status"] == "confirmed":
            for d, r in zip(rows, selected):
                days = (date.fromisoformat(r["reported_on"]) - date.fromisoformat(d["delivery_date"])).days
                if days < r["window_days"]:
                    state["status"] = "partial_window"
    result = dict(name=req["secondary_metric"], unit="percent", operator=op, limit=display(limit),
                  numerator=None, denominator=den, value=None, meets_limit=None, **state)
    if state["status"] == "pending" and op == "<=" and len(rows) == 1:
        bounds = audit_bounds(req["question"], den, limit)
        if bounds:
            result.update(bounds=bounds, meets_limit=bounds["worst_case_passes"])
    if state["status"] not in ("confirmed", "partial_window"):
        return result
    num = sum(r["numerator"] for r in selected)
    rate = Decimal(100)*num/den
    result.update(numerator=num, value=display(rate))
    if state["status"] == "confirmed":
        step = 1 if op == "<=" else -1
        rounding = ROUND_FLOOR if step == 1 else ROUND_CEILING
        boundary = int((limit*den/100).to_integral_value(rounding=rounding))
        result["max_numerator" if step == 1 else "min_numerator"] = boundary
        stressed = num + step
        possible = 0 <= stressed <= den
        result.update(meets_limit=step*(limit*den-100*num) >= 0, margin_pp=display(step*(limit-rate)),
                      adverse_events_to_limit=max(0, step*(boundary-num)),
                      one_adverse_event_pct=display(Decimal(100)*stressed/den) if possible else None,
                      one_adverse_event_passes=step*(limit*den-100*stressed) >= 0 if possible else None)
    return result


def signed_terms(req):
    """Ad-specific terms explicitly net of credits outrank the generic unit value."""
    prices = {}
    for line in re.split(r"(?<=[.?!])\s+", req["question"]):
        if "contribution terms" not in line.lower():
            continue
        day = re.search(r"effective on (\d{4}-\d{2}-\d{2})", line)
        if day and day[1] <= req["as_of"]:
            for amount, ad in re.findall(r"\$([\d.]+) (?:per qualifying \w+ )?for (ad_\w+)", line):
                ad = ad.rstrip(".")
                if ad not in prices or day[1] >= prices[ad][0]:
                    prices[ad] = day[1], decimal(amount)
    return {ad: item[1] for ad, item in prices.items()}


def unit_value(req, ad, terms, limit):
    if ad in terms:
        return terms[ad]
    quote = re.search(r"contribution is \$([\d.]+) per qualifying", limit.get("reason") or "", re.I)
    value = quote[1] if quote else req["outcome_value_usd"]
    if value not in (None, ""):
        return decimal(value) - decimal(req["incentive_cost_usd"] or 0)
    return None


def allowed_group(rows, req, sources):
    """A shared ad ID alone cannot justify adding independent deliveries."""
    if len(rows) == 1:
        return True
    assignments = [a for row in rows for a in reports(row, req, "ab_tests")]
    sources.update(a["comparison_id"] for a in assignments)
    if len(assignments) != len(rows) or len({(a["comparison_id"], a["arm_id"]) for a in assignments}) != 1:
        return False
    for a in assignments:
        roster = (a["assignment_method"] + " " + (a.get("held_fixed") or "")).lower()
        if re.search(r"overlap|repeat shoppers|refill|expansion|unlinked", roster):
            return False
        if not re.search(r"mutually exclusive|disjoint subjects|deduplication|randomized share", roster):
            return False
    return True


def funnel(row, req, count):
    events = defaultdict(list)
    for entry in reports(row, req, "outcome_reports", stage="funnel"):
        events[entry["event"]].append(entry)
    data = []
    for event, history in events.items():
        final = recent(history)
        if final["count"] and timing([final], req, "count")["status"] == "confirmed":
            data.append(dict(event=event, count=final["count"], source_id=final["report_id"],
                             outcomes_per_100=display(Decimal(100)*count/final["count"])))
    return data


def reconstruct(req, scope, rows, terms, minimum):
    """Return the full metric record, exact source set, numerical blockers and cap."""
    sid, aid = scope["scope_id"], rows[0]["ad_id"]
    obj = req["objective"]
    observed = sum(decimal(r["spend_usd"]) for r in rows)
    ids = [r["delivery_id"] for r in rows]
    sources = {sid, aid, *ids}
    qualified = [authoritative_outcome(r, req) for r in rows]
    checked = [recent(reports(r, req, "secondary_reports", metric=req["secondary_metric"])) for r in rows]
    sources.update(x["report_id"] for x in qualified + checked if x)
    snapshots = [x for x in rows[0]["limit_history"]
                 if x["effective_on"] <= req["as_of"] and x["reported_on"] <= req["as_of"]]
    limit = max(snapshots, key=lambda x: (x["effective_on"], x["reported_on"]), default={})
    if limit:
        sources.add(limit["limit_id"])
    reasons = set()
    if not scope["eligible"]:
        reasons.add("ineligible scope")
    if not observed:
        reasons.add("no observed spend")
    pool = allowed_group(rows, req, sources)
    if not pool:
        reasons.add("incompatible cohorts")
        qualified, checked = [None]*len(rows), [None]*len(rows)
    secondary = protection(rows, checked, req)
    if "bounds" in secondary or aid in terms:
        sources.add(req["case_id"])
    if secondary["meets_limit"] is not True:
        reasons.add("secondary limit failed" if secondary["meets_limit"] is False else
                    "secondary " + secondary["status"])
    if re.search(r"require zero live.mode misroutes", req["question"], re.I):
        for d in rows:
            check = recent(reports(d, req, "secondary_reports", metric="live_mode_misrouting_rate"))
            if check:
                sources.add(check["report_id"])
            if (timing([check], req, "numerator")["status"] != "confirmed"
                    or not check["denominator"] or check["numerator"] != 0):
                reasons.add("separate zero-misroute rule not cleared")
    state = timing(qualified, req, "count")
    count = None
    if state["status"] == "confirmed":
        count = sum(x["count"] for x in qualified)
        if count < minimum:
            reasons.add("below minimum count" if count else "no qualifying outcomes")
    else:
        reasons.add("outcome " + state["status"])
    data = dict(ad_variant_id=aid, scope={"scope_id": sid}, spend_usd=display(observed),
                qualifying_outcomes=count, secondary=secondary)
    if len(rows) > 1:
        data.update(delivery_ids=ids, pooling_supported=pool)
    elif count is not None:
        data["funnel"] = funnel(rows[0], req, count)
    if count is not None and observed:
        data["outcomes_per_100_usd"] = display(count*100/observed)
    value = price = None
    if obj == "net_value":
        price = unit_value(req, aid, terms, limit)
        if price is None:
            reasons.add("missing unit contribution")
        else:
            data["unit_contribution_usd"] = display(price)
            if count is not None:
                value = price*count-observed
                if observed:
                    data["net_per_dollar"] = display(value/observed)
                    if value <= 0:
                        reasons.add("nonpositive net contribution")
    elif obj == "max_confirmed_outcomes":
        value = count
    elif obj == "cost_per_outcome":
        if count:
            value = observed/count
        elif count == 0:
            data["zero_outcomes"] = True
    else:
        raise ValueError("Unknown primary objective")
    if value is None and state["status"] == "confirmed":
        state["status"] = "unavailable"
    data["primary"] = dict(name=obj, unit="count" if obj == "max_confirmed_outcomes" else "USD",
                           value=display(value), **state)
    budget = decimal(req["budget_usd"])
    caps = [budget] + [decimal(c["max_spend_usd"]) for c in (scope, limit)
                       if c.get("max_spend_usd") is not None]
    if count and observed and limit.get("remaining_capacity") is not None:
        caps.append((decimal(limit["remaining_capacity"])*observed/count).quantize(
            Decimal("0.01"), rounding=ROUND_FLOOR))
    cap = min(caps)
    if cap == 0:
        reasons.add("no spend room")
    if re.search(r"no partial blocks|full-budget alternatives|one more \$[\d.]+ block", req["question"], re.I
                 ) and not reasons.difference({"nonpositive net contribution"}):
        quote = limit.get("max_spend_usd")
        amount = decimal(quote) if quote is not None else budget if aid in terms else None
        if not amount or amount > cap:
            reasons.add("missing or unaffordable whole quote")
        else:
            projected = count*amount/observed
            if re.search(r"round(?:ing)? (?:the projected count )?down", req["question"], re.I):
                projected = projected.to_integral_value(rounding=ROUND_FLOOR)
            net = projected*price-amount if price is not None else None
            data["forecast"] = dict(status="projected", price_usd=display(amount),
                                    qualifying_outcomes=display(projected), net_value_usd=display(net))
            if not reasons and (net if net is not None else projected) <= 0:
                reasons.add("nonpositive forecast")
    return data, sources, reasons, display(cap)


def verify(bundle, trace):
    """Reject incorrect evidence or math even for a placement receiving no spend."""
    try:
        req = bundle["request"]
        match("case_id", trace["case_id"], req["case_id"])
        match("budget_usd", trace["budget_usd"], float(req["budget_usd"]))
        minimum_match = re.search(r"at least (\d+) (?:confirmed|mature|qualifying) outcomes", req["question"], re.I)
        minimum = max(1, int(minimum_match[1])) if minimum_match else 1
        match("minimum_confirmed_outcomes", trace["minimum_confirmed_outcomes"], minimum)
        terms = signed_terms(req)
        groups = defaultdict(list)
        scopes = {s["scope_id"]: s for s in bundle["scopes"]}
        for row in bundle["deliveries"]:
            if row["delivery_date"] <= req["as_of"]:
                groups[row["scope_id"], row["ad_id"]].append(row)
        metrics = {(x["scope"]["scope_id"], x["ad_variant_id"]): x for x in trace["decision_metrics"]}
        options = {(x["scope_id"], x["ad_id"]): x for x in trace["alternatives"]}
        for field, by_key in (("decision_metrics", metrics), ("alternatives", options)):
            if len(trace[field]) != len(groups) or set(by_key) != set(groups):
                raise ValueError(f"{field} must include each scope and ad exactly once")
        pending = 0
        for key, rows in groups.items():
            sid, aid = key
            path = f"{sid}/{aid}"
            expected, refs, blockers, cap = reconstruct(req, scopes[sid], rows, terms, minimum)
            match(path, metrics[key], expected)
            alt = options[key]
            match(path + " sources", sorted(alt["source_ids"]), sorted(refs))
            match(path + " maximum spend", alt["cap_usd"], cap)
            match(path + " market", alt["region"], scopes[sid]["region"])
            numerical = [x for x in alt["blockers"] if x not in ("creative disallowed", "creative clearance required")]
            match(path + " blockers", sorted(numerical), sorted(blockers))
            if alt["allocated_usd"] and blockers:
                raise ValueError(f"{path} funded despite {sorted(blockers)}")
            pending += sum(expected[k]["status"] == "pending" for k in ("primary", "secondary"))
        return (f"Rebuilt {len(groups)} primary and secondary metric pair{'s' if len(groups)!=1 else ''} from dated reports. "
                f"Checked unrounded limits. Pending metrics — {pending}.")
    except (KeyError, TypeError, AttributeError, IndexError, ArithmeticError) as exc:
        raise ValueError(f"Malformed metric evidence or trace ({exc})") from exc
