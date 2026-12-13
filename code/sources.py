"""Build a claim-level source index from this request's read-only, cutoff-filtered bundle."""


def name(key):
    tokens = {"ai":"AI", "ios":"iOS", "us":"US", "pdf":"PDF", "iv":"IV", "qr":"QR",
              "jbl":"JBL", "e":"E", "api":"API","pin":"PIN", "url":"URL", "app":"app",
              "air":"Air", "monarch":"Monarch", "soundgear":"Soundgear", "fold8":"Fold8",
              "kangoo":"Kangoo", "apple":"Apple"}
    label = " ".join(tokens.get(w,w) for w in key.split("_"))
    for phrase in ("seven day","no show","trade in","two channel","first attempt","live mode",
                   "test mode","stock related","first order","first session","in store","post publish"):
        label = label.replace(phrase, phrase.replace(" ","-"))
    return label.replace("Kangoo E tech","Kangoo E-Tech")


def money(value):
    return ("-" if value < 0 else "") + "$" + f"{abs(value):,.2f}".removesuffix(".00")


def pct(value):
    return f"{value:g}%"


def placement(scope):
    channel = name(scope["channel"])
    platform = scope["platform"]
    if channel.lower().startswith(platform.lower()):
        channel = channel[len(platform):].strip()
    return " ".join([platform, channel, f"({scope['os']})"]).replace("  "," ")


def available_sources(bundle):
    """Only IDs of records actually available on the decision date can be cited."""
    r = bundle["request"]
    ids = {r["case_id"],r["campaign_id"]}
    ids.update(s["scope_id"] for s in bundle["scopes"])
    for d in bundle["deliveries"]+bundle["peer_deliveries"]:
        if d["delivery_date"] > r["as_of"]:
            raise ValueError("Delivery outside the request cutoff")
        ids.update((d["scope_id"],d["ad_id"],d["delivery_id"]))
        for table, field in (("outcome_reports","report_id"),("secondary_reports","report_id"),
                             ("ab_tests","comparison_id"),("video_segments","segment_report_id"),
                             ("limit_history","limit_id")):
            for item in d.get(table,[]):
                if item["reported_on"] <= r["as_of"] and item.get("effective_on","") <= r["as_of"]:
                    ids.add(item[field])
    return ids


def describe_report(report, stage, date, owner):
    noun = name(report.get("event") or report.get("metric"))
    pending = report.get("settles_on") and report["settles_on"] > date
    if pending:
        text = f"{noun} pending until {report['settles_on']}"
    elif stage == "secondary":
        num, den = report["numerator"],report["denominator"]
        text = (f"{noun} {num}/{den} over {report['window_days']} days"
                if num is not None and den else f"{noun} unavailable")
    elif report["count"] is not None:
        text = f"{report['count']} recorded for {noun}"
    else:
        text = f"{noun} unavailable"
    return f"{owner} had {text} in the {report['reported_on']} report."


def references(bundle, result, advice, extras):
    """Preserve source IDs, avoid repeating a claim for shared placement caps."""
    r = bundle["request"]
    known = available_sources(bundle)
    refs = {}

    def add(key, text):
        if key not in known:
            raise ValueError(f"{r['case_id']} cites an unavailable source {key}")
        text = " ".join(text.split())
        if not text:
            raise ValueError(f"Empty source note for {key}")
        if key not in refs:
            refs[key] = text
        elif text not in refs[key]:
            refs[key] += " " + text

    add(r["case_id"], f"Budget {money(result['budget_usd'])} as of {r['as_of']}. "
        f"{name(r['secondary_metric'])} {r['secondary_operator']} {r['secondary_limit_pct']}% by {r['decision_deadline']}.")
    add(r["campaign_id"], f"Campaign brief for {name(r['success_event'])}. The current request sets the booking terms.")
    scopes = {s["scope_id"]:s for s in bundle["scopes"]}
    for sid, s in scopes.items():
        cap = s["max_spend_usd"]
        terms = "eligible" if s["eligible"] else "outside the approved audience or placement"
        if s["eligible"] and cap is not None:
            terms += f", capped at {money(cap)}"
        add(sid, f"{s['region']} on {placement(s)} is {terms}.")
    needed = set()
    for a, m in zip(result["alternatives"],result["decision_metrics"]):
        needed.update(a["source_ids"])
        needed.update(f["source_id"] for f in m.get("funnel",[]))
    for obj in advice + result["comparisons"]:
        needed.update(obj.get("source_ids",[]))
    for item in extras:
        needed.add(item["source_id"])
    for d in bundle["deliveries"] + bundle["peer_deliveries"]:
        did, aid, sid = d["delivery_id"],d["ad_id"],d["scope_id"]
        peer = sid not in scopes
        if peer and did not in needed and aid not in needed:
            continue
        scope = d if peer else scopes[sid]
        if peer:
            add(sid,f"{scope['region']} reference audience for {aid}.")
        owner = f"{aid} in {scope['region']} ({did})"
        add(did, f"{aid} in {sid} on {d['delivery_date']} spent {money(d['spend_usd'])} "
            f"for {d['impressions']:,} impressions and {d['clicks']:,} clicks.")
        if aid not in refs:
            ad = bundle["peer_ads" if peer else "ads"][aid]
            kind = "Peer" if peer else "Client"
            cta = ad.get("cta")
            attach = len(ad["media_paths"])
            label = "text only" if not attach else f"{attach} attached file" + ("s" if attach>1 else "")
            add(aid,f"{kind} creative for {ad['brand']} with {label}" + (f" and “{cta}”." if cta else "."))
        for table, stage in (("outcome_reports","outcome"),("secondary_reports","secondary")):
            for origin in d[table]:
                if origin["report_id"] in needed:
                    add(origin["report_id"],describe_report(origin,stage,r["as_of"],owner))
        for lim in d.get("limit_history",[]):
            if lim["limit_id"] not in needed:
                continue
            parts = [f"{aid} in {sid}, effective {lim['effective_on']}"]
            if lim["max_spend_usd"] is not None:
                parts.append("ceiling "+money(lim["max_spend_usd"]))
            if lim["remaining_capacity"] is not None:
                parts.append(f"{lim['remaining_capacity']} units of capacity left")
            if lim["reason"]:
                parts.append(lim["reason"].split(". ")[0].rstrip("."))
            add(lim["limit_id"], ". ".join(parts)+".")
        for segment in d["video_segments"]:
            if segment["segment_report_id"] in needed:
                add(segment["segment_report_id"],f"{owner} at {segment['segment_start_ms']/1000:g}–"
                    f"{segment['segment_end_ms']/1000:g}s had {segment['cta_clicks']} CTA clicks "
                    f"and {segment['playbacks_at_start']} starts in that segment.")
    for item in result["comparisons"]:
        if item["status"]=="analyzed":
            desc = ", ".join(item["varied"]) or "recorded variants"
            add(item["comparison_id"], f"Compared {desc}. {item['scope_of_claim']}")
    for suggestion in advice:
        key = suggestion.get("ad_variant_id")
        reference = suggestion.get("reference")
        if key and reference and isinstance(reference,str):
            add(key,reference)
    for item in extras:
        add(item["source_id"], item["detail"])
    missing = needed - refs.keys()
    if missing:
        raise ValueError(f"{r['case_id']} has uncited evidence {missing}")
    return [dict(source_id=key,detail=value) for key,value in refs.items()]
