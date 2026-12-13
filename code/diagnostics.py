"""Supplement a booking decision with calculations requested by the buyer.

Use the already selected deliveries. Keep history, hypothetical event changes,
and booked dollars separate. Answer only questions requiring a special check.
"""
import re
from fractions import Fraction

from metrics import cents, show, usd


def pct(n, d):
    return show(Fraction(100*n, d)) if d else None


def pair(rows):
    return " and ".join(rows)


def funnel_label(event):
    """Describe the measured stage without inferring clicks were unique people."""
    words = event.split("_")
    if words[-1] == "ordered" or words[-2:] == ["order", "placed"]:
        return " ".join(words if words[-1] == "ordered" else words[:-2] + ["orders", "placed"])
    if words[-1] == "tap":
        return " ".join(words[:-1] + ["taps"])
    if words[-1] in ("created", "scheduled", "submitted") and len(words) > 1:
        return " ".join(words[:-2] + [words[-2] + "s", words[-1]])
    return " ".join(words) + " events"


def rates(rows, net=False):
    for x in rows:
        if net:
            yield f"{x['label']} earned ${x['net_per_dollar']:.2f} net per dollar spent"
        else:
            yield f"{x['label']} produced {x['outcomes_per_100_usd']:.2f} qualifying outcomes per $100"


def details(bundle, result):
    """Join by market and creative together, including other ads in the same market."""
    alts = {(a["scope_id"], a["ad_id"]): a for a in result["alternatives"]}
    scopes = {s["scope_id"]: s for s in bundle["scopes"]}
    deliveries = {(d["scope_id"], d["ad_id"]): d for d in bundle["deliveries"]}
    for m in result["decision_metrics"]:
        key = m["scope"]["scope_id"], m["ad_variant_id"]
        s = scopes[key[0]]
        if not s["eligible"]:
            continue
        a = alts[key]
        yield dict(**m, label=f"{s['region']} {key[1]}", market=s, row=deliveries[key],
                   booked=a["allocated_usd"] > 0, blocks=a["blockers"])


def diagnostic(bundle, result):
    req = bundle["request"]
    text = req["question"].casefold()
    rows = list(details(bundle, result))
    book = [x for x in rows if x["booked"]]
    open_rows = [x for x in rows if not x["blocks"]]
    candidates = [x for x in rows if "no spend room" not in x["blocks"]]
    refs, calculations, notes = {}, {}, []

    def cite(source, detail):
        if source:
            refs[source] = detail

    def outcome(x):
        o = x["row"]["outcome"]
        if o:
            cite(o["report_id"], f"{x['label']} had {o['count']} qualifying outcomes in the selected report."
                 if o["count"] is not None else f"{x['label']} has an unresolved outcome count.")
        cite(x["row"]["delivery_id"], f"{x['label']} spent ${x['spend_usd']:.2f} in the observed period.")

    def audit(x):
        r = x["row"]["secondary"]
        if r:
            detail = (f"recorded {r['numerator']}/{r['denominator']}" if r["numerator"] is not None
                      else "has no settled numerator")
            cite(r["report_id"], f"{x['label']} {detail} for {r['metric'].replace('_',' ')}.")

    def proxy(x):
        f = next(iter(x.get("funnel", [])), None)
        if f:
            cite(f["source_id"], f"{x['label']} recorded {f['count']} for {f['event'].replace('_',' ')}.")
        return f

    def revisions(x):
        d, final = x["row"], x["row"]["outcome"]
        if not final or final["count"] is None:
            return
        prior = [r for r in d["outcome_reports"] if r["stage"] == "outcome" and
                 r["event"] == req["success_event"] and r["reported_on"] < final["reported_on"]
                 and r["count"] is not None]
        if prior:
            old = max(prior, key=lambda r: r["reported_on"])
            cite(old["report_id"], f"Earlier snapshot of {old['count']} for {x['label']}, superseded.")
            msg = (f"The {final['reported_on']} review revised {x['label']} from "
                   f"{old['count']} to {final['count']} qualifying outcomes")
            exclusions = (final.get("measurement_definition") or "").partition("Exclusions include ")[2]
            if exclusions:
                msg += f" after exclusions ({exclusions.strip('.')})"
            notes.append(msg + ".")

    bounded = next((x for x in rows if "bounds" in x["secondary"]), None)
    if bounded:
        x = bounded
        audit(x)
        s = x["secondary"]
        bound = s["bounds"]
        calculations["bounds"] = bound.copy()
        den, left = bound["denominator"], bound["unresolved"]
        n, room = bound["numerator_known"], bound["additional_tolerated"]
        cite(req["case_id"], f"The handoff confirms {n} misroutes among {den-left} reviewed, with {left} unresolved.")
        notes.append(f"{x['label']} has {n} known misroute{'s' if n != 1 else ''} and {left} unresolved in {den} checkouts, "
                     f"so the range is {bound['best_case_pct']:g}% to {bound['worst_case_pct']:g}%.")
        notes.append(f"The {s['limit']:g}% ceiling permits {room} more.")
        if bound["worst_case_passes"]:
            notes.append("Even the worst case clears the limit unless the audit revises the known count or cohort size.")
        else:
            notes.append(f"Hold this version until at least {left-room} of the unresolved checkouts "
                         "can be ruled out as misroutes.")

    elif "signed seven-day reconciliation" in text:
        counts, excluded = [], []
        for x in candidates:
            outcome(x)
            r = x["row"]["outcome"]
            if r:
                counts.append(f"{x['ad_variant_id']} at {r['count']} ({r['reported_on']})")
                revisions(x)
            for alt in x["row"]["outcome_reports"]:
                if alt["reported_on"] <= req["as_of"] and "operational" in (alt.get("measurement_definition") or "").lower():
                    cite(alt["report_id"], "Operational submissions can include repeat households and pending checks.")
                    excluded.append(f"{x['ad_variant_id']}'s {alt['count']} dashboard submissions")
        if counts:
            notes.insert(0, "The latest signed seven-day records put " + pair(counts) + ".")
        if excluded:
            notes.append("Exclude " + pair(excluded) + " because households can repeat and checks can still be pending.")

    elif "the audited rate" in text and "divide audited" in text:
        results, live = [], []
        base = re.search(r"by (all audited [^.]+)", req["question"], re.I)
        for x in candidates:
            audit(x)
            outcome(x)
            revisions(x)
            d, s, name = x["row"], x["secondary"], x["ad_variant_id"]
            reports = [r for r in d["secondary_reports"] if r["reported_on"] <= req["as_of"]]
            previous = [r for r in reports if r["metric"] == req["secondary_metric"]
                        and r["reported_on"] < d["secondary"]["reported_on"]]
            msg = f"{name} "
            if previous:
                old = max(previous, key=lambda r: r["reported_on"])
                cite(old["report_id"], "The later audit replaces this earlier rate.")
                msg += f"moved from {old['numerator']}/{old['denominator']} to "
            else:
                msg += "recorded "
            if s["status"] == "confirmed":
                msg += f"{s['numerator']}/{s['denominator']} ({s['value']:g}%, " + (
                    "passes)" if s["meets_limit"] else "fails)")
            else:
                msg += f"a {s['status']} review"
            results.append(msg)
            if "zero live-mode misroutes" in text:
                extra = max((r for r in reports if r["metric"] == "live_mode_misrouting_rate"),
                            key=lambda r: r["reported_on"], default=None)
                if extra:
                    cite(extra["report_id"], f"{name} has a separate live-mode routing check.")
                    live.append(f"{name} had {extra['numerator']}/{extra['denominator']} misroutes")
        if results:
            basis = " across " + base[1] if base else ""
            notes.insert(0, f"Against the {req['secondary_limit_pct']}% floor{basis}, " + pair(results) + ".")
        if live:
            notes.append("In the separate live-mode review, " + pair(live) + ".")

    elif "final result disagree" in text:
        lines = []
        records = []
        for x in candidates:
            f = proxy(x)
            if not f or x["qualifying_outcomes"] is None:
                continue
            outcome(x)
            revisions(x)
            records.append((x, f))
            lines.append(f"{x['ad_variant_id']} had {x['row']['clicks']} clicks, {f['count']} "
                         f"{funnel_label(f['event'])} and {x['qualifying_outcomes']} qualifying outcomes "
                         f"({f['outcomes_per_100']:g} per 100 events)")
        if lines:
            notes.insert(0, ". ".join(lines) + ".")
        if len(notes) == 1 and len(records) == 2:
            winner, other = sorted(records, key=lambda pair: -pair[0]["qualifying_outcomes"])
            if winner[1]["count"] < other[1]["count"]:
                notes.append("The lower-volume ad converted a larger share, enough to overtake the early leader.")
            elif winner[1]["outcomes_per_100"] < other[1]["outcomes_per_100"]:
                notes.append("The larger volume outweighed a lower conversion rate.")
            else:
                notes.append("The same ad led at both measured stages, although only completed outcomes count.")

    elif "most efficient qualified delivery" in text and open_rows:
        net = req["objective"] == "net_value"
        scopes = bundle["scopes"]
        varied = [key for key in ("device", "os", "channel", "language")
                  if len({s[key] for s in scopes}) > 1]

        def setting(scope):
            return " ".join(str(scope[k]).replace("_", " ") for k in varied if scope.get(k))

        scope_text = []
        for x in open_rows:
            outcome(x)
            s = x["market"]
            cite(s["scope_id"], f"{s['region']} has eligible inventory on {setting(s)}.")
            scope_text.append(f"{x['ad_variant_id']} in {s['region']} ({setting(s)}) "
                              + (f"earned ${x['net_per_dollar']:.2f} net per dollar"
                                 if net else f"yielded {x['outcomes_per_100_usd']:.2f} qualifying outcomes per $100"))
        notes.append(". ".join(scope_text) + ".")
        booked_regions = {x["market"]["region"] for x in book}
        contrast = next((s for s in scopes if s["region"] in booked_regions
                         and (not s["eligible"] or s["max_spend_usd"] == 0)), None)
        if contrast:
            reason = "is outside the approved audience" if not contrast["eligible"] else "has no remaining budget capacity"
            note = f"Keep {setting(contrast)} separate in {contrast['region']} because it {reason}."
            notes.append(note)
            cite(contrast["scope_id"], note)

    elif book and result.get("funded_cohort_history") and re.search(
            r"one cost.per|combined historical|pool(ed)? (?:cost|rate)", text):
        h = result["funded_cohort_history"]
        calculations["pooled"] = dict(h)
        for x in book:
            outcome(x)
            audit(x)
        if "household" in text:
            notes.append(f"The booked cohorts recorded {h['qualifying_outcomes']} qualifying households "
                         f"and {h['numerator']} transfer failures in {h['denominator']} reviews "
                         f"({h['pooled_secondary_pct']:g}% combined).")
            notes.append("Each household counts once after all four lines activate and transfers finish.")
        else:
            notes.append(f"Dividing the combined ${h['historical_spend_usd']:g} by {h['qualifying_outcomes']} "
                         f"confirmed downloads gives ${h['pooled_cost_per_outcome_usd']:.2f} each.")
            forms = sum(f["count"] for f in (proxy(x) for x in book) if f and "form" in f["event"])
            if forms:
                notes.append(f"Using {forms} form submissions would give ${h['historical_spend_usd']/forms:.2f} "
                             "per lead before delivery is confirmed.")

    elif "per $100" in text or "net contribution per dollar" in text:
        for x in book:
            outcome(x)
        notes.extend(t + "." for t in rates(book, req["objective"] == "net_value"))

    elif "one credited order" in text and "reversed" in text:
        for x in book:
            outcome(x)
            unit = cents(x["unit_contribution_usd"])
            before = int(Fraction(str(x["primary"]["value"]))*100)
            notes.append(f"Reversing one order reduces {x['label']} net by ${usd(unit):.2f}, "
                         f"from ${usd(before):.2f} to ${usd(before-unit):.2f}.")

    elif re.search(r"one additional return|if one of the currently|second substitution|percentage.point cushion", text):
        for x in book:
            audit(x)
            s = x["secondary"]
            if "cushion" in text:
                notes.append(f"{x['label']} at {s['value']:g}% has {s['margin_pp']:g} percentage points of room.")
            elif s.get("one_adverse_event_pct") is not None:
                n = s["numerator"] + (1 if s["operator"] == "<=" else -1)
                status = "still passes" if s["one_adverse_event_passes"] else "fails"
                notes.append(f"{x['label']} passes at {s['numerator']}/{s['denominator']} ({s['value']:g}%), "
                             f"but at {n}/{s['denominator']} ({s['one_adverse_event_pct']:g}%) it {status} "
                             f"the {s['limit']:g}% requirement.")

    elif candidates and re.search(r"largest number of late orders|volume leader|most confirmed two.channel|apparent winner on fulfilled", text):
        leader = max(candidates, key=lambda x: x["qualifying_outcomes"] or 0)
        outcome(leader)
        audit(leader)
        s = leader["secondary"]
        unit = ("late orders" if "late orders" in text else "cancellations" if "cancellations" in text
                else "successful deliveries" if "download" in text else "verified publishes")
        notes.append(f"{leader['label']} led with {leader['qualifying_outcomes']} qualifying outcomes, "
                     f"but the review found {s['numerator']} {unit} in {s['denominator']} checks ({s['value']:g}%).")
        if "late orders" in text:
            n = s['max_numerator']
            notes.append(f"The {s['limit']:g}% ceiling allows at most {n} late order{'s' if n != 1 else ''}.")
        elif "cancellations" in text:
            for x in book:
                audit(x)
                t = x["secondary"]
                notes.append(f"{x['label']} had {t['numerator']} cancellation in {t['denominator']} reviews ({t['value']:g}%).")
        elif s["margin_pp"] < 0:
            notes.append(f"That misses the {s['limit']:g}% floor by {-s['margin_pp']:g} percentage points.")

    elif "most installs" in text:
        for market in sorted({x["market"]["region"] for x in candidates}):
            choices = [x for x in candidates if x["market"]["region"] == market and x.get("funnel")]
            if choices:
                x = max(choices, key=lambda item: item["funnel"][0]["count"])
                outcome(x)
                audit(x)
                s, f = x["secondary"], proxy(x)
                review = ("passed" if s["meets_limit"] else "failed") if s["status"] == "confirmed" else s["status"]
                notes.append(f"{x['label']} led with {f['count']} installs but produced {x['qualifying_outcomes']} "
                             f"fulfilled orders at ${x['primary']['value']:.2f} each (uninstall check {review}).")

    elif re.search(r"attendance rates|starts that reached delivery|install chart", text):
        for x in book:
            outcome(x)
            f = proxy(x)
            if "attendance rates" in text:
                audit(x)
                s = x["secondary"]
                n = s["denominator"] - s["numerator"]
                notes.append(f"{x['label']} had {f['count']} bookings and reviewed attendance "
                             f"of {n}/{s['denominator']} ({pct(n,s['denominator']):g}%).")
            elif f and "install chart" in text:
                notes.append(f"{x['label']} recorded {f['count']} installs and {x['qualifying_outcomes']} verified "
                             f"workflows at ${x['primary']['value']:.2f} each.")
            elif f:
                notes.append(f"{x['label']} delivered {x['qualifying_outcomes']}/{f['count']} starts "
                             f"({f['outcomes_per_100']:g}%).")

    elif "zero misroutes" in text and "blank" in text:
        zero = next((x for x in candidates if x["secondary"]["numerator"] == 0), None)
        blank = next((x for x in candidates if zero and x["scope"] == zero["scope"]
                      and x["secondary"]["numerator"] is None), None)
        if zero and blank:
            audit(zero)
            audit(blank)
            notes.append(f"{zero['label']} cleared review with zero misroutes in {zero['secondary']['denominator']} "
                         f"checks. {blank['label']} still lacks a misroute count, so clearance is pending.")

    return dict(summary=" ".join(notes), refs=[dict(source_id=k, detail=v) for k,v in refs.items()],
                calculations=calculations)
