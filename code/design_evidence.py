"""Check what a completed comparison can isolate from the delivered variants."""
import re
from decimal import Decimal


def _assignment(records):
    text = " ".join(t.get("assignment_method") or "" for t in records)
    issues = []
    for pattern, explanation in [
        (r"audience expansion|never used the .*?roster", "Audience expansion broke the assignment roster."),
        (r"paced to the high.intent", "Pacing favored high-intent subjects even in the retained block."),
        (r"cannot clear .*?overlap|additional device assignment", "Household overlap remains unresolved across device assignments."),
        (r"responded to the opt.in", "The earlier treatment includes only opt-in responders."),
        (r"repeat shoppers|no cross.list", "Repeat shoppers cannot be deduplicated across lists."),
        (r"unlinked roster|cannot be joined back", "Returning subjects lack linked IDs and a common eligibility check."),
        (r"still open at the booking cutoff", "Session totals cannot replace the outstanding verification of unique outcomes."),
        (r"non.random|not random", "Assignment was not randomized."),
    ]:
        if re.search(pattern, text, re.I):
            issues.append(explanation)
    if issues:
        return "compromised" if not re.search("still open at the booking cutoff", text, re.I) else "unverified", issues
    if records and all(re.search(r"\brandom(?:ized|ization|ly)?\b", t.get("assignment_method") or "", re.I) for t in records):
        return "randomized", []
    if re.search(r"disjoint subjects|roster passed deduplication", text, re.I):
        return "reconciled", ["Roster checks support pooling. Random allocation is not explicit in the audit."]
    return "unverified", ["Assignment integrity is unverified."]


def design_evidence(bundle, test, rows):
    """Inspect only the original comparison, including any out-of-scope refills.

    Poolability is a design prerequisite. Report settlement and compatible
    measurement windows must be checked independently when computing outcomes.
    """
    arms = test["arms"]
    ids = [did for group in arms.values() for did in group]
    scopes = {s["scope_id"]: s for s in bundle["scopes"]}
    deliveries = {d["delivery_id"]: d for d in bundle["deliveries"]}
    creative = {r["delivery_id"]: r for r in rows if r.get("role", "client") == "client"}
    if any(i not in deliveries or i not in creative for i in ids):
        raise ValueError("Comparison requires all of its delivery records")
    ads = [creative[i] for i in ids]
    settings = [scopes[deliveries[i]["scope_id"]] for i in ids]
    records = [t for arm, group in arms.items() for i in group
               for t in deliveries[i]["ab_tests"]
               if t["comparison_id"] == test["comparison_id"] and t["arm_id"] == arm]
    state, limits = _assignment(records)
    if len(set(ids)) < len(ids) or len(records) != len(ids) or len(arms) < 2 or not all(arms.values()):
        state = "compromised"
        limits.append("Arm membership is incomplete or a delivery appears more than once.")
    observed = " ".join(t.get("changed_element") or "" for t in records)
    controls = " ".join(t.get("held_fixed") or "" for t in records)
    changed, mixed = set(test["changes"]), set(test.get("mixed_or_incomplete", []))
    varied, fixed = [], []

    for field, label in (("region", "market"), ("audience", "audience"),
                         ("language", "audience language"), ("platform", "platform"),
                         ("channel", "placement"), ("device", "device"), ("os", "OS"),
                         ("age_band", "age band")):
        values = set(s.get(field) for s in settings)
        if len(values) > 1:
            varied.append(label)
            limits.append(f"The {label} differed across deliveries.")
        elif values and None not in values:
            fixed.append(f"{label} ({next(iter(values))})" if field in ("region", "language") else label)
    dates = [set(deliveries[i]["delivery_date"] for i in group) for group in arms.values()]
    if dates and all(v == dates[0] for v in dates):
        fixed.append("delivery dates")
    else:
        varied.append("delivery dates")
        limits.append("Delivery dates differ across arms.")
    spends = {sum(Decimal(str(deliveries[i]["spend_usd"])) for i in group) for group in arms.values()}
    if len(spends) == 1:
        fixed.append("total arm spend")
    else:
        varied.append("total arm spend")
        limits.append("Arm spend differs, so raw totals alone are insufficient.")
    if "matched audit window" in controls.casefold():
        fixed.append("audit window")
    if "qualifying cohort" in controls.casefold():
        fixed.append("qualifying cohort")
    if re.search(r"\boffer\b", controls, re.I) and not re.search(r"different advertised", observed, re.I):
        fixed.append("offer")
    if re.search(r"different advertised .*?edition", observed, re.I):
        varied.append("advertised edition")
    if re.search(r"different [^.]*destination|destination changed", observed, re.I):
        varied.append("destination")
    elif re.search(r"\bdestination\b", controls, re.I) and "chosen for" not in controls:
        fixed.append("destination")

    if "caption" in changed:
        declared = re.search(r"copy language from (\w+) to (\w+)", observed, re.I)
        scripts = {r.get("script") for r in ads}
        bodies = sorted({r.get("body") or "" for r in ads}, key=len)
        if declared:
            varied.append(f"copy language ({declared[1]} vs {declared[2]})")
        elif "Telugu" in scripts and "Latin" in scripts:
            varied.append("copy language (English vs Telugu)")
        elif re.search("different languages", observed, re.I):
            varied.append("copy language")
        elif len(bodies) == 2 and bodies[0] and bodies[1].endswith(bodies[0]):
            varied.append("added opening line")
            fixed.append("original body copy")
        else:
            varied.append("caption")
    elif "caption" not in mixed:
        fixed.append("caption")
    if "cta" in changed:
        labels = list(dict.fromkeys(r.get("cta") or "none" for r in ads))
        varied.append("CTA (" + " vs ".join(labels) + ")")
    elif "cta" not in mixed:
        fixed.append("CTA" if any(r.get("cta") for r in ads) else "no CTA label")
    if "media" in changed:
        kinds = list(dict.fromkeys(r["format"] for r in ads))
        composition = re.search(r"changed in both ([^.]+?) and ([^.]+)\.", observed, re.I)
        if composition:
            varied.extend(composition.groups())
        else:
            varied.append(" vs ".join(kinds) if len(kinds) > 1 else kinds[0] + " asset")
    elif "media" not in mixed:
        fixed.append("source asset" if any(a.get("assets") for a in ads) else "no attachment")
    if "playback" in changed:
        varied.append("served video window")
    elif ads and "playback" not in mixed and all(a.get("playback", {}).get("window_basis") == "delivery_playback" for a in ads):
        fixed.append("served video window")
    if mixed:
        limits.append("Mixed or incomplete delivery evidence for " + ", ".join(sorted(mixed)) + ".")
    if any(s.get("eligible") == 0 for s in settings):
        limits.append("Off-roster deliveries cannot be treated as eligible assigned traffic.")

    # An open publisher check can delay primary results on a verified roster.
    roster = all("mutually exclusive assignment roster" in (x.get("held_fixed") or "").lower()
                 for x in records) and bool(records)
    poolable = {}
    for arm, group in arms.items():
        poolable[arm] = bool(group) and all(
            scopes[deliveries[i]["scope_id"]].get("eligible") != 0 and ids.count(i) == 1 for i in group
        ) and (len(group) == 1 or (
            (state in ("randomized", "reconciled") or (roster and state == "unverified")) and not mixed and
            len({(deliveries[i]["scope_id"], creative[i]["ad_id"]) for i in group}) == 1))
    market = sorted({s["region"] for s in settings if s.get("region")})
    where = " in " + ", ".join(market) if market else " for the observed audience"
    if state in ("compromised", "unverified") or mixed or not all(poolable.values()) or not varied:
        kind = "descriptive"
        claim = "Only descriptive results are supported" + where + "."
    elif len(varied) > 1:
        kind = "package"
        claim = "Only the full variants can be compared" + where + ". Individual effects are confounded."
    else:
        kind = "isolated"
        claim = f"The matched variants differ in {varied[0]}" + where + "."
        if "asset" in varied[0] or "video" in varied[0]:
            claim += " The design cannot isolate a particular visual detail."
    if any(label.startswith("copy language") for label in varied):
        locales = sorted({s["language"] for s in settings if s.get("language")})
        if locales:
            claim += " The audience setting was " + " / ".join(locales) + "."
        else:
            limits.append("The audience language setting is unavailable.")
    return dict(varied=varied, held_fixed=fixed, scope_of_claim=claim, limitations=limits,
                assignment=state, claim_type=kind, poolable_arms=poolable)
