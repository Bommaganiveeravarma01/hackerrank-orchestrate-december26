"""Turn one request into a grounded investigation plan, never a spend approval."""
import re
from collections import Counter
from datetime import date
from decimal import Decimal
from math import log

from metrics import needs_asset_check, outcome_report
from intent import TOOLS, prompt_for, sentences, words

OBJECTIVES = {
    "cost_per_outcome": "Minimize spend per qualifying outcome in the same settled cohort.",
    "max_confirmed_outcomes": "Maximize qualifying outcomes within the booking terms.",
    "net_value": "Maximize qualifying contribution after costs without double-counting credits.",
}

# These checks supplement model selection. Several can be necessary in the same case.
CUES = {
    "minimum_volume": r"\bat least \d+ (?:confirmed|qualifying|mature)|minimum sample|unproven",
    "shared_cap": r"(shared|combined|joint|aggregate) (?:spend |budget )?(?:cap|ceiling|limit)",
    "forecast": r"project(?:ed|s|ing)? (?:whole|count|outcomes?|orders?)|projected|prorat|fixed booking|partial blocks",
    "sensitivity": r"unresolved|worst.case|tolerat|headroom|stress.test|percentage.point|gap|held fixed|if one|how close|second substitution",
    "pending": r"pending|unresolved|unfinished|settlement|reporting state|blank",
    "audit": r"\baudit|reconcilia|supersede|replaces earlier",
    "pool": r"\bpool|combined (?:historical|cost|rate)|one cost.per|weighted average",
    "efficiency": r"per \$\d+|per dollar of",
    "funnel": r"disagree|funnel|starts that|ranks ads by|install chart|scheduled announcements|raw booking volume",
    "creative": r"actual copy|\bwording|\bCTA\b|artwork|creative edit|framing|opening.shot|visual|keep visible|creative test|actual peer|\bimage\b|\bbutton\b|\bcaption|placement review|sign.off|new still|translation",
    "video": r"timestamp|playbacks|opening shot|video segment|scene|montage",
    "design": r"\bpropose\b|testable|follow.up (?:A/B|test|creative|that)|controlled follow.up|rerun|future test|later test|test this placement later|controlled test|test (?:a|the) |recommend (?:a|one) (?:\S+ )?(?:test|comparison)|comparison if|would you test|switching|test next|different assignment|two.arm|draft creative",
    "feasibility": r"\b(?:per|each) (?:test )?arm\b|price the (?:test|experiment)|test slot|experiment.*(?:fee|minimum)|placement quote",
}


def contract(request):
    """The planner cannot rewrite these values. Preserve decimals as CSV strings."""
    fields = ["campaign_id", "as_of", "decision_deadline", "budget_usd", "objective",
              "success_event", "outcome_value_usd", "incentive_cost_usd",
              "secondary_metric", "secondary_operator", "secondary_limit_pct"]
    result = {k: request[k] for k in fields}
    result["goal"] = OBJECTIVES[request["objective"]]
    if result["secondary_operator"] not in ("<=", ">="):
        raise ValueError("Unknown secondary operator")
    for field in ("budget_usd", "secondary_limit_pct"):
        value = Decimal(result[field])
        if not value.is_finite() or value < 0:
            raise ValueError(f"Invalid {field}")
    if date.fromisoformat(result["as_of"]) > date.fromisoformat(result["decision_deadline"]):
        raise ValueError("Decision deadline precedes the evidence cutoff")
    return result


def requirements(bundle):
    r = bundle["request"]
    text = r["question"]
    checks = {"allocation"}
    if r["objective"] == "net_value":
        checks.add("value")
    reasons = [d["current_limit"]["reason"] or "" for d in bundle["deliveries"] if d["current_limit"]]
    if any(needs_asset_check(r, note) for note in reasons + [""]):
        checks.add("creative")
    for key, pattern in CUES.items():
        if re.search(pattern, text, re.I):
            checks.add(key)
    if any(re.search(r"(?:per|each) arm|test slot|setup (?:fee|charge)", note, re.I)
           for note in reasons):
        checks.add("feasibility")
    if "feasibility" in checks:
        checks.add("design")
    if "video" in checks or "design" in checks:
        checks.add("creative")
    if any(d["ab_tests"] for d in bundle["deliveries"]):
        checks.add("experiment")
        trials = [a for d in bundle["deliveries"] for a in d["ab_tests"]]
        if any(re.search(r"roster|refill|expansion|overlap",a.get("assignment_method") or "",re.I)
               for a in trials) or re.search(r"credit.*(?:single creative edit|translation)",text,re.I):
            checks.add("design")
    if re.search(r"\b(?:delivery_\d+|benchmark|peer|competitor)\b", text, re.I) or bundle["peer_ads"]:
        checks.add("benchmark")
    return checks


def load_evidence(store, request):
    """Follow client references within the case, and peer references only in this campaign."""
    bundle = store.retrieve(request)
    # Resolve client-specific authority once so planner and solver cite the same record.
    for row in bundle["deliveries"]:
        row["outcome"] = outcome_report(row, request)
    text = request["question"]
    explicit = set(re.findall(r"\bdelivery_\d+\b", text))
    client_ids = {d["delivery_id"] for d in bundle["deliveries"]}
    external = explicit - client_ids
    peers = store.peer_evidence(request)
    ads = {a: store.creative(a, request["campaign_id"]) for a in sorted({p["ad_id"] for p in peers})}
    named = {a for a, row in ads.items() if row["brand"].casefold() in text.casefold()}
    if external:
        peers = [p for p in peers if p["delivery_id"] in external]
    elif named:
        peers = [p for p in peers if p["ad_id"] in named]
    elif not re.search(r"\b(peer|competitor)\b", text, re.I):
        peers = []
    bundle["peer_deliveries"] = peers
    bundle["peer_ads"] = {p["ad_id"]: ads[p["ad_id"]] for p in peers}
    return bundle


def evidence_index(bundle):
    """Group evidence IDs for the next tools, including missing reports and pending dates."""
    r = bundle["request"]
    text = r["question"]
    refs = set(re.findall(r"\b(?:delivery|ad|scope)_\d+\b", text))
    known = set(bundle["ads"]) | set(bundle["peer_ads"])
    known.update(s["scope_id"] for s in bundle["scopes"])
    evidence = {"client": [], "peers": [], "experiments": {}, "pending": [], "missing": []}
    for row in bundle["deliveries"]:
        did = row["delivery_id"]
        known.add(did)
        current = row["current_limit"]
        evidence["client"].append({
            "delivery_id": did, "scope_id": row["scope_id"], "ad_id": row["ad_id"],
            "scope_eligible": row["scope_eligible"],
            "limit_id": current["limit_id"] if current else None,
            "outcome_id": row["outcome"]["report_id"] if row["outcome"] else None,
            "secondary_id": row["secondary"]["report_id"] if row["secondary"] else None,
        })
        for metric, field in (("outcome", "count"), ("secondary", "numerator")):
            report = row[metric]
            source = {"delivery_id": did, "metric": metric}
            if report and report["settles_on"] and report["settles_on"] > r["as_of"]:
                evidence["pending"].append(dict(source, report_id=report["report_id"],
                                                settles_on=report["settles_on"],
                                                by_deadline=report["settles_on"] <= r["decision_deadline"]))
            elif not report or report[field] is None or (metric == "secondary" and not report["denominator"]):
                evidence["missing"].append(source)
        for arm in row["ab_tests"]:
            experiment = evidence["experiments"].setdefault(arm["comparison_id"], {})
            experiment.setdefault(arm["arm_id"], []).append(did)
    for row in bundle["peer_deliveries"]:
        known.update([row["delivery_id"], row["scope_id"]])
        evidence["peers"].append(row["delivery_id"])
    evidence["cited_in_request"] = sorted(refs)
    evidence["unresolved_references"] = sorted(refs - known)
    return evidence


def investigate(bundle, model):
    request = bundle["request"]
    terms = contract(request)
    required = requirements(bundle)
    evidence = evidence_index(bundle)
    eligible = {d["delivery_id"] for d in bundle["deliveries"] if d["scope_eligible"]}
    if any(item["delivery_id"] in eligible for item in evidence["pending"] + evidence["missing"]):
        required.add("pending")
    # Do not turn an unknown outcome into a zero in a conditional test request.
    condition = re.search(r"(ad_\d+) only if .*?settled count of zero", request["question"], re.I)
    test_allowed = True
    if condition:
        targets = [d["outcome"] for d in bundle["deliveries"]
                   if d["scope_eligible"] and d["ad_id"] == condition[1]]
        test_allowed = bool(targets) and all(x and x["count"] == 0 and
                         (not x["settles_on"] or x["settles_on"] <= request["as_of"]) for x in targets)
        if not test_allowed:
            required.discard("design")
            required.add("pending")
    job = prompt_for(request, required, allow_design=test_allowed)
    selection = model.interpret(job)
    priority = selection["analysis"]
    order = [priority] + [key for key in TOOLS if key in required and key != priority]
    return {
        "case_id": request["case_id"], "contract": terms,
        "request_clauses": sentences(request["question"]),
        "interpretation": selection,
        "test_condition_met": test_allowed if condition else None,
        "start_with": prioritize_sources(bundle, selection),
        "operations": [{"name": key, "purpose": TOOLS[key]} for key in order],
        "evidence": evidence,
    }


def prioritize_sources(bundle, intent):
    """Find starting records for the model's question, without hiding any evidence."""

    docs = {}

    def add(key, kind, *parts):
        if key:
            tokens = words(" ".join(str(v) for v in parts if v is not None))
            if key in docs:
                tokens.update(docs[key][1])
            docs[key] = (kind, tokens)

    scopes = {s["scope_id"]: s for s in bundle["scopes"]}
    for d in bundle["deliveries"] + bundle["peer_deliveries"]:
        is_peer = d["ad_id"] in bundle["peer_ads"]
        ad = (bundle["peer_ads"] if is_peer else bundle["ads"])[d["ad_id"]]
        scope = scopes.get(d["scope_id"], d)
        medium = "text" if not ad["media_paths"] else " ".join(
            "video" if p.lower().endswith(".mp4") else "image" for p in ad["media_paths"])
        context = (scope["region"], scope["audience"], ad["brand"], medium)
        add(d["delivery_id"], "benchmark" if is_peer else "allocation", *context,
            "impressions clicks interactions spend", scope["channel"])
        add(d["ad_id"], "creative", ad["brand"], medium, ad["ad_copy"], ad["cta"])
        if is_peer:
            continue
        limit = d["current_limit"]
        if limit:
            add(limit["limit_id"], "limit", *context, limit["reason"])
        for arm in d["ab_tests"]:
            add(arm["comparison_id"], "experiment", *context, arm["held_fixed"], arm["changed_element"])
        for seg in d["video_segments"]:
            add(seg["segment_report_id"], "video", *context, "segment playbacks CTA timestamp")
        for name in ("outcome", "secondary"):
            report = d[name]
            if report:
                state = "pending" if report["settles_on"] and report["settles_on"] > bundle["request"]["as_of"] else name
                label = (report.get("event") or report.get("metric")).replace("_", " ")
                add(report["report_id"], state, *context, label, report.get("measurement_definition"))
        for report in d["outcome_reports"]:
            if report["stage"] == "funnel":
                add(report["report_id"], "funnel", *context, report["event"].replace("_", " "))

    preferred = {
        "pending": {"pending"}, "sensitivity": {"secondary"}, "feasibility": {"limit"},
        "audit": {"outcome", "secondary"}, "value": {"limit", "outcome"},
        "forecast": {"limit", "outcome"}, "minimum_volume": {"outcome"},
        "pool": {"outcome"}, "efficiency": {"outcome"}, "shared_cap": {"limit"},
        "design": {"creative", "limit"}, "video": {"video", "creative"},
    }.get(intent["analysis"], {intent["analysis"]})
    # Use the generated question for retrieval only. It never becomes a source.
    query = words(intent["focus"] + " " + intent["check"])
    freq = Counter(t for _, tokens in docs.values() for t in tokens)
    mentioned = set(re.findall(r"\b\w+_\d+\b", intent["focus"]))
    if intent["analysis"] == "benchmark":
        mentioned.update(re.findall(r"\bdelivery_\d+\b", bundle["request"]["question"]))

    def rank(key):
        kind, tokens = docs[key]
        overlap = sum(log((1 + len(docs)) / freq[t]) for t in sorted(tokens & query))
        return (key in mentioned, kind in preferred, overlap)
    return [{"source_id": k, "kind": docs[k][0]}
            for k in sorted(docs, key=rank, reverse=True)[:5]
            if rank(k) > (False, False, 0)]
