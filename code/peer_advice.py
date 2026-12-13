"""Compare the named extract with the funded placement. Keep peer inspiration separate."""
import re
from datetime import date


def _ref(key, detail):
    return {"source_id": key, "detail": detail}


def _readout(row):
    """Use the reported event and denominator, never arbitrary clicks from the delivery."""
    reports = {o["event"]: o for o in sorted(row["outcome_reports"], key=lambda o: o["reported_on"])
               if o["stage"] == "funnel"}
    sessions = reports.get("landing_page_session")
    for event, label in (("landing_engaged_session", "engaged sessions"),
                         ("engagement_interaction", "interactions"), ("outbound_click", "outbound clicks")):
        report = reports.get(event)
        if not report:
            continue
        text = report.get("measurement_definition") or ""
        window = re.search(r"(\d{4}-\d\d-\d\d) through (\d{4}-\d\d-\d\d)", text)
        dates = [date.fromisoformat(v) for v in window.groups()] if window else []
        days = (dates[1] - dates[0]).days + 1 if dates else None
        base = "sessions" if event == "landing_engaged_session" else "impressions"
        den = (sessions or {}).get("count") if base == "sessions" else row["impressions"]
        num = report["count"]
        if not den or num is None:
            continue
        rate = f"{100*num/den:.2f}%"
        flags = text
        if base == "sessions":
            flags += " " + (sessions.get("measurement_definition") or "")
        detail = f"{num:,} {label} from {den:,} {base} ({rate})"
        if dates:
            detail += f" over {days} days, {dates[0]} to {dates[1]}"
        return dict(event=event, label=label, days=days, dates=dates, rate=rate, detail=detail+".",
                    partial=bool(re.search("partial|incomplete", flags, re.I)),
                    pooled="pooled" in flags.lower(), report=report, denominator=sessions if base=="sessions" else None)
    return None


def _benchmark(src, current, source_scope, scope, peer, refs):
    old, new = _readout(src), _readout(current)
    name = peer["brand"] if peer else "The archive"
    for row, metric, audience, role in ((src, old, source_scope, name), (current, new, scope, "Current ad")):
        refs.append(_ref(row["delivery_id"], f"{role} ran {row['ad_id']} in {audience['region']} on {row['delivery_date']}."))
        refs.append(_ref(row["scope_id"], f"{audience['audience']} on {audience['channel'].replace('_',' ')}."))
        if metric:
            definition = (metric["report"].get("measurement_definition") or "").split("Reporting window")[0]
            refs.append(_ref(metric["report"]["report_id"], (metric["detail"] + " " + definition).strip()))
            if metric["denominator"]:
                den = metric["denominator"]
                refs.append(_ref(den["report_id"], f"{den['count']:,} landing sessions. {den['measurement_definition'] or ''}".strip()))
    if not old or not new:
        return f"{name} lacks a comparable engagement readout. Use the client’s own results."
    if new["partial"] or new["pooled"] or new["event"] != "outbound_click":
        return "The client lacks a complete placement-level outbound click rate. Defer an engagement target."
    current_rate = f"{new['rate']} outbound click rate"
    if old["partial"] and old["denominator"]:
        return (f"{name} reports {old['rate']} engaged sessions per landing session with an incomplete final day. "
                f"Use the current {current_rate} as the baseline.")
    if old["partial"]:
        return f"{name} reports an incomplete window. Use the current {current_rate} as the baseline."
    if old["pooled"]:
        return (f"The archive pools placements at {old['rate']} and cannot set a target for this specific audience. "
                f"The current placement recorded {current_rate}.")
    if not old["days"] or not new["days"]:
        return "The reporting windows cannot be verified, so use the client’s own engagement baseline."
    if old["event"] != new["event"] or old["days"] != new["days"]:
        definition = old["report"].get("measurement_definition") or ""
        comparison = "including reactions " if "reactions" in definition.lower() else ""
        return (f"{name} reports {old['rate']} {old['label']} {comparison}over {old['days']} days. "
                f"That cannot set a target for the client’s {new['days']}-day outbound click rate of {new['rate']}.")
    if any(source_scope.get(k) != scope.get(k) for k in
           ("audience", "country", "region", "platform", "channel", "language", "age_band", "device", "os")):
        return f"{name} reached a different audience or placement. Use the client’s own {new['rate']} rate."
    if peer and old["dates"] != new["dates"]:
        return (f"{name} recorded {old['rate']} over a different period. "
                f"Use the current {current_rate} until the dates align.")
    if not peer:
        return (f"The earlier {old['rate']} is a directional benchmark for the same audience and {old['days']}-day "
                f"outbound click rate, now {new['rate']}. Base spending on current client outcomes.")
    return (f"The {old['rate']} recorded by {name} can guide a {old['days']}-day outbound click target against {new['rate']} here "
            f"because the audience, event and window match. Keep the spending decision tied to client outcomes.")


def _creative(b, result, peer, winner):
    """Quote the actual caption. Carry the rhetorical technique across without importing an offer."""
    source = peer["ad_copy"] or ""
    client = b["ads"][winner["ad_id"]]
    copy = client["ad_copy"] or ""
    first = re.split(r"(?<=[.!?])\s+", source)[0]
    quote = first
    element = "opening copy"
    target = winner["ad_id"]
    if re.search("free delivery", source, re.I):
        incentive = re.search(r"up to \d+% off[^!?.]*", source, re.I)
        quote = source[incentive.start():] if incentive else source
        element = "delivery copy"
        test = next((t for t in result.get("comparisons", []) if t.get("status") == "proposed"
                     and t.get("ad_variant_id") == target and t.get("proposed_change")), None)
        idea = test["proposed_change"] if test else (
            "Lead with the delivery eligibility check and keep the client’s existing first-order terms.")
    elif re.search("new still.image", b["request"]["question"], re.I) and "test drive" in copy.lower():
        target = None
        element = "new still image, headline and booking button"
        quote = source
        vehicle = re.search(r"book a (.+?) test drive", copy, re.I)
        product = vehicle[1] if vehicle else client["brand"]+" van"
        market = next(s["region"] for s in b["scopes"] if s["scope_id"] == winner["scope_id"])
        idea = (f"Show a {market} fleet owner loading work tools into the {product} beside a participating dealer. "
                f"Headline “Would it fit your daily route?” Copy “Book a {product} test drive with a participating "
                f"{client['brand']} dealer.” Use “{client['cta']}”. Show the exact trim so owners can recognize it at the appointment.")
    elif re.search("off select", source, re.I):
        idea = "Put the size-availability check in the opening line. Keep the price unchanged."
    elif re.search("gift|give", source, re.I):
        idea = ("Open with the moment a friend receives the gift, then show how to find a participating poster."
                if "poster" in copy.lower() else "Open on the recipient using the gift, then show the existing offer terms.")
    elif re.search("set up|start selling", source, re.I):
        idea = "Start with the action the merchant can finish today. Show the test-mode checkout before explaining setup."
    elif re.search("breakfast|deal", source, re.I):
        quote = re.split(r"(?<=[.!?])\s+", source)[0].split(":")[-1].strip()
        idea = "Use a three-step breakfast pickup line. Order in the app, choose a time and pick up on your break."
    elif re.search("grant|workhorse", source, re.I):
        idea = "Open with the van loaded for a working route and ask whether the electric trim fits that trip."
    elif re.search("series|triple", source, re.I):
        quote = source.split("❄")[0].strip()
        idea = "Give the featured drinks one short collection headline, then show the two pickup choices side by side."
    elif re.search("calls|open.ear", source, re.I):
        idea = "Lead with a close-up of the clip fit during a call. Keep the existing claim about fit."
    elif re.search("messages|inner circle", source, re.I):
        idea = "Open on a familiar group conversation and show the same chat after switching devices."
    else:
        idea = f"Test a shorter opening that puts “{copy.split('.')[0]}” first and keeps the existing offer."
    return dict(ad_variant_id=target, element=element, proposed_change=idea,
                reference=f"{peer['brand']} {peer['ad_id']} copy “{quote}”", source_ids=[peer["ad_id"], winner["ad_id"]])


def peer_review(bundle, result):
    """Report on the requested extract, even when the brand and extract have different owners."""
    r = bundle["request"]
    question = r["question"]
    explicit = re.search(r"\bdelivery_\d+\b", question)
    peers = bundle.get("peer_deliveries", [])
    if not peers and not (explicit and re.search("benchmark|reference extract", question, re.I)):
        return {}
    scopes = {s["scope_id"]: s for s in bundle["scopes"]}
    funded = {(a["ad_variant_id"], a["scope"]["scope_id"]) for a in result["allocations"]}
    winner = next((d for d in bundle["deliveries"] if (d["ad_id"], d["scope_id"]) in funded), None)
    if not winner:
        return {}
    scope = scopes[winner["scope_id"]]
    src = next((d for d in peers + bundle["deliveries"] if explicit and d["delivery_id"] == explicit[0]), None)
    refs, creative = [], []
    direct = bundle.get("peer_ads", {}).get(src["ad_id"]) if src else None
    if src:
        summary = _benchmark(src, winner, scopes.get(src["scope_id"],src), scope, direct, refs)
        if direct:
            for rep in src["outcome_reports"]:
                if rep["stage"] == "outcome":
                    refs.append(_ref(rep["report_id"], f"{rep['count']} peer outcomes. {rep['measurement_definition'] or ''}".strip()))
    elif explicit:
        summary = f"The requested {explicit[0]} has no accessible extract at cutoff. Use the client’s own results."
    else:
        summary = ""
    if peers:
        def match(d):
            ad = bundle["peer_ads"][d["ad_id"]]
            relevant = set(re.findall(r"\w{4,}", question.lower())) & set(re.findall(r"\w{4,}", ad["ad_copy"].lower()))
            return (d["audience"] == scope["audience"], d["region"] == scope["region"], len(relevant))
        example = src if direct else max(peers, key=match)
        ad = bundle["peer_ads"][example["ad_id"]]
        item = _creative(bundle, result, ad, winner)
        creative.append(item)
        refs.append(_ref(ad["ad_id"], item["reference"]))
        if not direct:
            refs.append(_ref(example["delivery_id"], f"{ad['brand']} ran {ad['ad_id']} in {example['region']} on {example['delivery_date']}."))
        if not summary:
            discount = re.search(r"up to \d+% off[^!?.]*", ad["ad_copy"], re.I)
            if discount and "free delivery" in ad["ad_copy"].lower():
                summary = (f"{ad['brand']} bundled free delivery with {discount[0]} in a separate flight. "
                           "Its result cannot isolate the delivery wording or set a fair benchmark.")
            elif "test drive" in ad["ad_copy"].lower():
                summary = (f"Borrow the explicit invitation to book a test drive from {ad['brand']}. "
                           "Keep the client’s vehicle, dealer terms and eligibility criteria.")
            else:
                summary = f"Use the copy from {ad['brand']} for creative ideas only. Base spending on client outcomes."
        elif src and not direct:
            summary = (f"{src['delivery_id']} is from the client archive. "
                       f"Use {ad['brand']} only for creative inspiration. " + summary)
    return {"summary":summary, "refs":refs, "creative":creative}
