"""Challenge the plan's claims against retrieved evidence and audited media observations.

This pass checks the words and numbers that reach the client. It does not generate
new advice or re-run the retrieval, vision, comparison or allocation policies.
"""
from datetime import date
import re


def require(ok, message):
    if not ok:
        raise ValueError(message)


def compact(text):
    return re.sub(r"\s+", "", text.casefold())


def timestamp(ms):
    whole, frac = divmod(ms, 1000)
    return f"{whole // 60:02}:{whole % 60:02}.{frac:03}".rstrip("0").rstrip(".")


def check_media(item, row, inspected, raw, req, proposal):
    """Trace citations on the final advice back to the actual delivery and edit."""
    ids = set(item["source_ids"])
    ref, edit = item["reference"], item["proposed_change"]
    aid = row["ad_id"]
    require(aid in ids and raw["ad_id"] == aid, "Creative advice crossed ad IDs")
    if row.get("requires_review"):
        condition = row["condition_source"]
        limit = raw.get("current_limit") or {}
        terms = req["question"] if condition == req["case_id"] else limit.get("reason", "")
        require(condition in ids and condition in (req["case_id"], limit.get("limit_id")),
                "Missing active placement sign-off")
        if row.get("approved") is False:
            require(re.search(r"\bhold\b", edit, re.I) and not proposal, "Unapproved creative recommended")
        elif row.get("crop_top_pct"):
            pct = row["crop_top_pct"]
            require(f"top {pct}%" in terms.lower(), "Crop not authorized in placement terms")
            if not proposal:
                require(f"top {pct}%" in edit.lower() and "unchanged" in edit.lower() and
                        row["address"]["text"] in ref, "Crop or excluded address is unsupported")
        else:
            cue = row["requirement"]
            require(cue in ref and cue.lower() in terms.lower(), "Placement cue lost or invented")
            if not proposal and row.get("cta"):
                require(row["cta"] in ref, "Button label changed in placement reference")
        if not proposal and not row.get("crop_top_pct"):
            require(not re.search(r"\bcrop\b|\b(?:change|replace|remove|hide|drop) (?:the )?(?:cta|button|caption)\b",
                                  edit, re.I), "Unapproved edit to cleared creative")
    if proposal:
        require("test" in edit.lower(), "Experiment presented as a live edit")
        if proposal.get("source_line"):
            require(proposal["source_line"] in ref, "Original line lost from test advice")
    elif row.get("approved") and row.get("body"):
        require(compact(row["body"]) in compact(ref), "Changed original copy")
    play = row.get("playback", {})
    frames = [row.get("reference") or {}, *row.get("screen_evidence", {}).values()]
    if not proposal:
        for lo, hi in play.get("windows", []):
            kind = "Served" if play.get("window_basis") == "delivery_playback" else "Measured"
            require(f"{kind} {timestamp(lo)}–{timestamp(hi)}" in ref, "Misstated playback window")
        for frame in row.get("screen_evidence", {}).values() or [frames[0]]:
            if frame.get("ms") is not None:
                require(timestamp(frame["ms"]) in ref, "Missing approved frame time")
    frames.extend(seg.get("example_frame", {}) for seg in play.get("segments", []))
    times = {timestamp(f["ms"]) for f in frames if f.get("ms") is not None}
    for d in inspected:
        if d["delivery_id"] not in ids:
            continue
        other = d.get("playback", {})
        times.update(timestamp(ms) for w in other.get("windows", []) for ms in w)
        times.update(timestamp(seg[key]) for seg in other.get("segments", []) for key in ("start_ms", "end_ms"))
        for card in d.get("cards", []):
            for still in card.get("same_image_as", []):
                if aid in (d["ad_id"], still) and not proposal:
                    phrase = f"Card {card['card']} of {d['ad_id']} matches {still}"
                    require(still in ids and phrase in ref, "Gallery card and matching still disagree")
    require(set(re.findall(r"\b\d+:\d{2}(?:\.\d+)?", ref + " " + edit)) <= times,
            "Unobserved timestamp in creative advice")
    for snippet in re.findall(r"(?:OCR reads|Image text) “([^”]+)”", ref):
        for phrase in snippet.split(" / "):
            require(any(compact(phrase) in compact(" ".join(f.get("ocr", []))) for f in frames),
                    "Image wording not observed")
    reports = {s["segment_report_id"]: s for s in raw.get("video_segments", [])}
    for segment in (proposal or {}).get("segments", []):
        sid = segment["source_id"]
        require(sid in ids and sid in reports, "Wrong segment source for proposed opening")
        s = reports[sid]
        clicks, starts = s["cta_clicks"], s["playbacks_at_start"]
        interval = f"{timestamp(s['segment_start_ms'])}–{timestamp(s['segment_end_ms'])}"
        expected = f"{interval} had {clicks} CTA clicks from {starts} starts ({round(100*clicks/starts,2):g} per 100)"
        require(expected in ref, "Incorrect segment rate or time range")


def check_peer(item, peer_ids, bundle, funded):
    require(len(peer_ids) == 1, "Ambiguous peer inspiration")
    pid = next(iter(peer_ids))
    peer = bundle["peer_ads"][pid]
    ref = item["reference"]
    quote = re.search(r'copy “(.+)”', ref, re.S)
    require(peer["brand"] in ref and pid in ref and quote and quote[1] in peer["ad_copy"],
            "Peer quotation does not match original creative")
    clients = set(item["source_ids"]) & funded
    require(clients and (item["ad_variant_id"] is None or item["ad_variant_id"] in clients),
            "Peer idea lacks an eligible client anchor")
    copy = " ".join(bundle["ads"][a]["ad_copy"] or "" for a in clients)
    for offer in re.findall(r"free delivery|[$£₹]\d+|\d+% off", item["proposed_change"], re.I):
        require(offer.casefold() in copy.casefold(), "Peer incentive imported into client offer")
    if re.search("new still.image", bundle["request"]["question"], re.I):
        require(item["ad_variant_id"] is None, "New concept mislabeled as an existing asset")


def benchmark(bundle, plan, funded):
    req = bundle["request"]
    explicit = re.search(r"\bdelivery_\d+\b", req["question"])
    if not explicit or not re.search(r"benchmark|engagement target", req["question"], re.I):
        return ""
    refs = {r["source_id"] for r in plan["evidence_refs_json"]}
    src = next((d for d in bundle["deliveries"] + bundle["peer_deliveries"]
                if d["delivery_id"] == explicit[0]), None)
    require(src and explicit[0] in refs, "Named benchmark extract missing")
    current = [d for d in bundle["deliveries"] if d["ad_id"] in funded and d is not src
               and d["scope_eligible"] and d["delivery_id"] in refs]
    require(len(current) == 1, "Ambiguous benchmark baseline")
    text = plan["rationale"]
    windows, dims, rates = [], [], []
    scopes = {s["scope_id"]:s for s in bundle["scopes"]}
    for row in (src, current[0]):
        reports = {o["event"]:o for o in sorted(row["outcome_reports"], key=lambda o:o["reported_on"])
                   if o["stage"] == "funnel" and o["reported_on"] <= req["as_of"]}
        records = [o for e,o in reports.items() if e in
                   {"landing_engaged_session", "outbound_click", "engagement_interaction"}]
        require(len(records) == 1, "Ambiguous engagement event")
        metric = records[0]
        definition = metric["measurement_definition"]
        den = row["impressions"]
        if metric["event"] == "landing_engaged_session":
            den = reports["landing_page_session"]["count"]
            require(reports["landing_page_session"]["report_id"] in refs, "Uncited session denominator")
        rate = f"{metric['count'] * 100 / den:.2f}%"
        require(rate in text and metric["report_id"] in refs, "Unsupported engagement rate or missing report")
        rates.append(rate)
        start, end = map(date.fromisoformat, re.findall(r"\d{4}-\d\d-\d\d", definition))
        windows.append((start, end))
        scope = scopes.get(row["scope_id"], row)
        dims.append(tuple(scope.get(k) for k in ("country","region","audience","channel","platform",
                                                "device","os","language","age_band")))
        if row is src:
            source_event, conditions = metric["event"], definition.lower()
    allowed = (source_event == metric["event"] == "outbound_click" and dims[0] == dims[1]
               and not re.search(r"incomplete|partial|pooled", conditions)
               and windows[0][1] - windows[0][0] == windows[1][1] - windows[1][0])
    peer = src["ad_id"] in bundle.get("peer_ads", {})
    if peer:
        allowed = allowed and windows[0] == windows[1]
        require(any(src["ad_id"] in a["source_ids"] for a in plan["creative_recommendations_json"]),
                "Creative advice cites a different peer from the extract")
    claim = re.search(r"can guide|directional benchmark|use .{0,45}as (?:the |a )?target|"
                      r"set (?:the |a )?target (?:to|at)", text, re.I)
    require(allowed == bool(claim), "Benchmark transfer conflicts with audience, event or window")
    require(text.find(rates[0]) <= text.rfind(rates[1]), "Client and reference rates reversed")
    return "matched benchmark" if allowed else "noncomparable benchmark excluded"


def check_numbers(trial):
    """Read amounts back out of the finding. The arm auditor checks the underlying records."""
    finding = trial["finding"]
    # A compromised split can have multiple unpooled readouts in a single arm.
    expected = []
    for arm in trial["arms"]:
        data = trial["arm_results"][arm]
        expected.extend([data["result"]] if data["result"] else data["deliveries"])
    observed = re.findall(r"had \$([\d.]+) spent, (?:(\d+) qualifying outcomes|primary (\w+))", finding)
    require(len(observed) == len(expected), "Incomplete arm findings")
    for (paid, count, status), result in zip(observed, expected):
        require(float(paid) == result["spend_usd"], "Wrong observed arm spend")
        if count:
            require(int(count) == result["qualifying_outcomes"], "Wrong arm qualifying count")
        else:
            require(status == result["primary"]["status"], "Unsettled arm presented as complete")
    rates = re.findall(r"(\d+)/(\d+) \(([\d.]+)%\) (passes|fails)", finding)
    confirmed = [x["secondary"] for x in expected if x["secondary"]["status"] == "confirmed"]
    require(len(rates) == len(confirmed), "Missing or invented secondary result")
    for (n, d, rate, verdict), metric in zip(rates, confirmed):
        require((int(n), int(d), float(rate), verdict == "passes") ==
                (metric["numerator"], metric["denominator"], metric["value"], metric["meets_limit"]),
                "Misreported protected rate or clearance")
    delta = trial["differences"]
    winner = delta.get("better_primary")
    for arm in re.findall(r"(\w+) has the better observed primary result", finding):
        require(arm == winner, "Narrative contradicts arm ranking")
    for pct, other in re.findall(r"([\d.]+)% more qualifying outcomes than (\w+)", finding):
        require(delta["equal_spend"] and other != winner and other in trial["arms"],
                "Invalid lift comparison")
        a, b = (trial["arm_results"][arm]["result"]["qualifying_outcomes"] for arm in (winner, other))
        require(b and abs(float(pct) - 100*(a-b)/b) <= .005001, "Wrong relative outcome lift")
    for points in re.findall(r"protected rate differs by ([+-]?[\d.]+) percentage", finding):
        direction = 1 if winner == delta["comparison_arm"] else -1
        require(float(points) == direction*delta["secondary_change_pp"], "Wrong percentage-point difference")


def check_trial(trial, narrative):
    """Reject causal conclusions that exceed the tested treatment or assignment."""
    text = " ".join((trial["finding"], trial["scope_of_claim"], narrative))
    mixed = len(trial["varied"]) > 1
    uncertain = trial["assignment"] != "randomized"
    if trial["assignment"] in ("compromised", "unverified"):
        require(trial["claim_type"] == "descriptive" and "descriptive" in trial["finding"].lower(),
                "Assignment uncertainty omitted")
    elif mixed:
        require(trial["claim_type"] == "package" and
                re.search(r"confounded|full variants|cannot isolate", trial["finding"], re.I),
                "Bundled treatment credited to one edit")
    if mixed or uncertain or trial["outstanding_reports"] or "visual detail" in trial["scope_of_claim"]:
        for sentence in re.split(r"(?<=[.!?])\s+", text):
            if re.search(r"\b(?:cannot|not|no evidence|doesn't|whether|unable to|without)\b", sentence, re.I):
                continue
            require(not re.search(r"\b(?:caused|causes|drove|proved|proves|responsible for|resulted in|"
                                  r"attributable to|credited to|led to|causal (?:effect|lift))\b", sentence, re.I),
                    "Unsupported causal attribution")
            if mixed or trial["claim_type"] == "descriptive":
                require(not re.search(r"\b(?:isolated|isolates|due to|solely)\b", sentence, re.I),
                        "Single-element claim exceeds the test design")
    check_numbers(trial)


def verify(bundle, trace):
    """Return a short audit note or reject inconsistent final advice and findings."""
    try:
        plan = trace["recommendation"]
        funded = {a["ad_variant_id"] for a in plan["allocations_json"]}
        inspected = trace["creative"]["deliveries"]
        raw = {d["delivery_id"]:d for d in bundle["deliveries"]}
        advice = plan["creative_recommendations_json"]
        trials = plan["comparisons_json"]
        proposed = [t for t in trials if t["status"] == "proposed"]
        if len(proposed) == len(trials):
            require(not re.search(r"\b(?:caused|drove|proved|resulted in|led to)\b", plan["rationale"], re.I),
                    "Causal claim without a completed comparison")
        for d in inspected:
            if d.get("requires_review") and d["ad_id"] in funded:
                require(any(a["ad_variant_id"] == d["ad_id"] and
                            d["condition_source"] in a["source_ids"] for a in advice),
                        "Funded creative lacks a placement reference")
        peers = 0
        for item in advice:
            ids = set(item["source_ids"])
            peer_ids = ids & set(bundle.get("peer_ads", {}))
            if peer_ids:
                check_peer(item, peer_ids, bundle, funded)
                peers += 1
                continue
            owners = [r for r in inspected if r["ad_id"] == item["ad_variant_id"] and r["delivery_id"] in ids]
            require(len(owners) == 1, "Creative advice must identify one inspected client delivery")
            owner = owners[0]
            proposal = next((p for p in proposed if p["ad_variant_id"] == owner["ad_id"]
                             and p["proposed_change"].casefold() in item["proposed_change"].casefold()), None)
            check_media(item, owner, inspected, raw[owner["delivery_id"]], bundle["request"], proposal)
        for trial in trials:
            if trial["status"] == "analyzed":
                check_trial(trial, plan["rationale"])
            else:
                require(any(a["ad_variant_id"] == trial["ad_variant_id"] and
                            trial["proposed_change"].casefold() in a["proposed_change"].casefold() for a in advice),
                        "Creative change differs from proposed test")
        if re.search(r"idea from the peer", bundle["request"]["question"], re.I):
            require(peers == 1, "Missing peer creative citation")
        transfer = benchmark(bundle, plan, funded)
        counts = [(len(advice)-peers, "creative reference"), (peers, "peer idea"),
                  (len(trials)-len(proposed), "historical comparison"), (len(proposed), "proposed test")]
        notes = [f"{n} {noun}" + ("s" if n != 1 else "") for n, noun in counts if n]
        if transfer:
            notes.append(transfer)
        return "Checked " + ", ".join(notes) + "." if notes else "No creative edit, benchmark or experiment claimed."
    except (KeyError, TypeError, IndexError, AttributeError, ArithmeticError) as exc:
        raise ValueError(f"Malformed claim evidence ({exc})") from exc
