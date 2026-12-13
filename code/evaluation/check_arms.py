"""Rebuild historical results from raw reports, independent of the agent's calculators."""
import re
from collections import defaultdict
from datetime import date, timedelta
from fractions import Fraction as F


def require(ok, message):
    if not ok:
        raise ValueError(message)


def expect(record, **fields):
    for key, wanted in fields.items():
        require(key in record and record[key] == wanted and
                isinstance(record[key], bool) == isinstance(wanted, bool),
                f"{key}: expected {wanted!r}, got {record.get(key)!r}")


def rounded(x):
    return None if x is None else float(round(x, 2))


def report(row, request, secondary):
    matches = [r for r in row["secondary_reports" if secondary else "outcome_reports"]
               if r["delivery_id"] == row["delivery_id"] and r["reported_on"] <= request["as_of"]
               and (r["metric"] == request["secondary_metric"] if secondary else
                    r["event"] == request["success_event"] and r["stage"] == "outcome")]
    require(matches, f"No matching historical report for {row['delivery_id']}")
    return max(matches, key=lambda r: r["reported_on"])


def state(metric, reports, req, key):
    due = max((r["settles_on"] or "" for r in reports), default="")
    if due > req["as_of"]:
        expect(metric, status="pending", settles_on=due, by_deadline=due <= req["decision_deadline"])
        return "pending"
    return "confirmed" if all(r[key] is not None for r in reports) else "unavailable"


def check_readout(req, rows, item):
    first = rows[0]
    ids = [d["delivery_id"] for d in rows]
    aid, sid = first["ad_id"], first["scope_id"]
    paid = sum(F(str(d["spend_usd"])) for d in rows)
    outcomes = [report(d, req, False) for d in rows]
    secondary = [report(d, req, True) for d in rows]
    p, s = item["primary"], item["secondary"]
    ps = state(p, outcomes, req, "count")
    ss = state(s, secondary, req, "numerator")
    n = sum(x["count"] for x in outcomes) if ps == "confirmed" else None
    expect(item, ad_variant_id=aid, scope_id=sid, eligible=bool(first["scope_eligible"]),
           spend_usd=rounded(paid), qualifying_outcomes=n, delivery_ids=ids)
    objective = req["objective"]
    score = n
    if objective == "cost_per_outcome":
        score = paid/n if n else None
    elif objective == "net_value":
        unit = F(str(req["outcome_value_usd"])) - F(str(req["incentive_cost_usd"] or 0))
        expect(item, unit_contribution_usd=rounded(unit))
        score = n*unit-paid if n is not None else None
    if ps == "confirmed" and score is None:
        ps = "unavailable"
    expect(p, name=objective, value=rounded(score), status=ps,
           unit="count" if objective == "max_confirmed_outcomes" else "USD")
    op, limit = req["secondary_operator"], F(str(req["secondary_limit_pct"]))
    if len({r["window_days"] for r in secondary}) > 1 or not all(r["denominator"] for r in secondary):
        ss = "unavailable"
    elif ss == "confirmed" and any(
            date.fromisoformat(d["delivery_date"])+timedelta(days=r["window_days"]) >
            date.fromisoformat(r["reported_on"]) for d, r in zip(rows, secondary)):
        ss = "partial_window"
    den = sum(x["denominator"] for x in secondary)
    num = sum(x["numerator"] for x in secondary) if ss in ("confirmed", "partial_window") else None
    rate = F(num*100, den) if num is not None else None
    verdict = None
    bounds = None
    if ss == "confirmed":
        verdict = rate <= limit if op == "<=" else rate >= limit
    elif ss == "pending" and re.search(r"worst.case", req["question"], re.I):
        audit = re.search(r"(\d+) misroutes? among the (\d+) adjudicated", req["question"], re.I)
        cohort = re.search(r"fixed (\d+)[- ]", req["question"], re.I)
        if audit and cohort and int(cohort[1]) == den and "at most one" in req["question"].lower():
            known, reviewed = map(int, audit.groups())
            high = F((known+den-reviewed)*100, den)
            verdict = high <= limit
            bounds = dict(numerator_known=known, denominator=den, unresolved=den-reviewed,
                          best_case_pct=rounded(F(known*100, den)), worst_case_pct=rounded(high),
                          additional_tolerated=max(0, int(limit*den/100)-known), worst_case_passes=verdict)
    expect(s, name=req["secondary_metric"], status=ss, numerator=num, denominator=den,
           value=rounded(rate), unit="percent", operator=op, limit=rounded(limit), meets_limit=verdict)
    require(s.get("bounds") == bounds, "Unsupported pending bounds")
    refs = set(ids + [aid, sid] + [x["report_id"] for x in outcomes+secondary])
    if first.get("current_limit"):
        refs.add(first["current_limit"]["limit_id"])
    if bounds:
        refs.add(req["case_id"])
    if len(rows) > 1:
        refs.update(a["comparison_id"] for d in rows for a in d["ab_tests"])
    require(set(item["source_ids"]) == refs, "Wrong arm report or evidence ID")
    return paid, n, score, rate if ss == "confirmed" else None


def check_delta(c, valid, objective):
    if len(valid) != 2:
        expect(c, differences={})
        return
    left, right = sorted(valid)
    (a, n, x, s), (b, m, y, t) = valid[left], valid[right]
    values = dict(reference_arm=left, comparison_arm=right, equal_spend=a == b)
    if x is not None and y is not None:
        values["primary_change"] = rounded(y-x)
        sign = (-1 if objective == "cost_per_outcome" else 1) * (y-x)
        values["better_primary"] = right if sign > 0 else left if sign < 0 else None
        if x > 0:
            values["primary_change_pct"] = rounded(100*(y-x)/F(x))
    if m is not None and n is not None:
        values["outcome_difference"] = m-n
        if a == b and n:
            values["outcome_lift_pct"] = rounded(F(100*(m-n), n))
            if m:
                values["reverse_outcome_lift_pct"] = rounded(F(100*(n-m), m))
    if s is not None and t is not None:
        values["secondary_change_pp"] = rounded(t-s)
    expect(c, differences=values)


def check_trial(bundle, c, groups):
    req = bundle["request"]
    expect(c, arms=sorted(groups))
    require(set(c["arm_results"]) == set(groups), "Incorrect comparison arms")
    records = [ab for group in groups.values() for _, ab in group]
    audit = " ".join(x["assignment_method"] for x in records).lower()
    unsafe = re.search("refill delivery|overlap|expansion|unlinked roster|repeat shoppers|non.random|not random", audit)
    pending = "still open at the booking cutoff" in audit
    randomized = all(re.search(r"\brandom(?:ized|ization|ly)?\b", rec["assignment_method"], re.I)
                     for rec in records)
    assignment = ("compromised" if unsafe else "unverified" if pending else
                  "randomized" if randomized else "reconciled"
                  if re.search("disjoint subjects|passed deduplication", audit) else "unverified")
    expect(c, assignment=assignment)
    refs = {c["comparison_id"]}
    valid = {}
    outstanding = False
    variants = []
    for arm, pairs in groups.items():
        rows = [d for d, _ in pairs]
        ids = [d["delivery_id"] for d in rows]
        ad_ids = list(dict.fromkeys(d["ad_id"] for d in rows))
        record = c["arm_results"][arm]
        verified = all("mutually exclusive assignment roster" in (a.get("held_fixed") or "").lower() for a in records)
        combine = assignment in ("randomized", "reconciled") or (assignment == "unverified" and verified)
        pool = len(rows) > 1 and combine and len(ad_ids) == 1 and (
            len({d["scope_id"] for d in rows}) == 1 and all(d["scope_eligible"] for d in rows))
        require(c["poolable_arms"][arm] is (pool or (len(rows) == 1 and bool(rows[0]["scope_eligible"]))),
                "Wrong assignment clearance")
        expect(record, delivery_ids=ids, ad_variant_ids=ad_ids, pooled=pool)
        require(len(record["deliveries"]) == len(rows), "Incorrect number of delivery results")
        for d, part in zip(rows, record["deliveries"]):
            check_readout(req, [d], part)
            refs.update(part["source_ids"])
            outstanding |= any(part[k]["status"] != "confirmed" for k in ("primary", "secondary"))
        if pool or len(rows) == 1:
            valid[arm] = check_readout(req, rows, record["result"])
        else:
            expect(record, result=None)
        ad = bundle["ads"][ad_ids[0]]
        expect(record["variant"], body=ad["ad_copy"] or "", cta=ad["cta"] or "")
        variants.append((ad["ad_copy"], ad["cta"], tuple(ad["media_paths"]),
                         record["variant"].get("played_windows_ms")))
    expect(c, outstanding_reports=outstanding)
    require(set(c["source_ids"]) == refs, "Comparison evidence mismatch")
    check_delta(c, valid, req["objective"])
    count = sum(any(v != col[0] for v in col) for col in zip(*variants))
    mixed = count > 1 or any("changed in both" in ab["changed_element"].lower() for ab in records)
    if assignment in ("compromised", "unverified"):
        expect(c, claim_type="descriptive")
    elif mixed or len(c["varied"]) > 1:
        expect(c, claim_type="package")
        require(len(c["varied"]) > 1, "Missing a changed element")
    require(c["scope_of_claim"] in c["finding"] and all(a in c["finding"] for a in groups),
            "Finding lacks the comparison's limits or arm names")


def audit_arms(bundle, result):
    """Reject missing, invented, misassigned or miscalculated historical tests."""
    cutoff = bundle["request"]["as_of"]
    expected = defaultdict(lambda: defaultdict(list))
    for d in bundle["deliveries"]:
        for ab in d["ab_tests"]:
            if ab["reported_on"] <= cutoff and d["delivery_date"] <= cutoff:
                require(ab["delivery_id"] == d["delivery_id"], "Wrong assignment link")
                expected[ab["comparison_id"]][ab["arm_id"]].append((d, ab))
    try:
        for c in result["comparisons"]:
            if c["status"] == "proposed":
                continue
            require(c["status"] == "analyzed" and c["comparison_id"] in expected,
                    "Unknown or duplicate historical comparison")
            check_trial(bundle, c, expected.pop(c["comparison_id"]))
        require(not expected, "Missing historical comparison")
    except (KeyError, TypeError, IndexError, ArithmeticError, AttributeError) as error:
        raise ValueError(f"Malformed comparison: {error}") from error
