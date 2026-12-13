"""Explain selected placements, binding constraints and the next actionable decision."""
from collections import defaultdict
import re

from metrics import cents, usd
from sources import money, name, pct, placement


def join(items):
    items = list(items)
    if len(items) < 2:
        return "".join(items)
    return ", ".join(items[:-1]) + " and " + items[-1]


def threshold(r):
    word = "ceiling" if r["secondary_operator"] == "<=" else "floor"
    return f"{float(r['secondary_limit_pct']):g}% {word}"


def outcome_label(event):
    """Express verbose database event names as units. Keep the original event in the evidence."""
    if "lines_active" in event and "ports_complete" in event:
        return event.split("_")[0]+"-line household with completed transfers"
    if "submitted_review" in event:
        return "submitted review of a passing change"
    if "sandbox_campaign_published" in event:
        return "verified sandbox publication"
    if "workflow_after_install" in event:
        return "verified first workflow after installation"
    label = name(event)
    for originally,short in (("first fulfilled attributed app order","fulfilled first app order"),
                            ("first paid delivered eligible app order","delivered first app order"),
                            ("fulfilled paid featured tiramisu drink order","fulfilled tiramisu drink order"),
                            ("first completed assigned test-mode checkout","completed first test-mode checkout"),
                            ("retained order with featured creme bar","retained order with a featured Creme Bar"),
                            ("unique confirmed","confirmed"),("attended eligible","attended"),
                            ("retained eligible","retained"),("net fulfilled","retained"),
                            ("first completed eligible","first completed"),("first confirmed two-channel cross post","confirmed two-channel post"),
                            ("eligible attributed first app open","eligible first app open"),
                            ("verified eligible","verified"),("verified first published working project","verified first project publication")):
        label=label.replace(originally,short)
    return label


def performance(m, unit="outcome"):
    value = m["primary"]["value"]
    objective = m["primary"]["name"]
    if value is None:
        if m.get("zero_outcomes"):
            return "zero qualifying outcomes"
        return "an unconfirmed result"
    if objective=="net_value":
        return f"{money(value)} net ({money(m['net_per_dollar'])} per dollar spent)"
    if objective=="max_confirmed_outcomes":
        return f"{m['qualifying_outcomes']} qualifying outcomes"
    return f"{money(value)} per {unit}"


def selected_text(r, funded, budget):
    if not budget:
        return "The rollout budget is already committed. Keep the proposed edit for a separate test."
    if not funded:
        return f"Keep the full {money(budget)} unallocated."
    facts = []
    event=outcome_label(r["success_event"])
    unit=re.split(r" (?:from|with|after|of) ",event,1)[0].split()[-1]
    for a,m in funded:
        phrase = f"{money(a['allocated_usd'])} for {a['ad_id']} in {a['region']}"
        if len(funded) > 1:
            phrase += f" ({performance(m, event if not facts else unit)})"
        facts.append(phrase)
    summary = "Book " + join(facts) + "."
    if len(funded)==1:
        a,m = funded[0]
        n,paid = m["qualifying_outcomes"],money(m["spend_usd"])
        total = f"{n} qualifying outcomes on {paid}"
        if r["objective"]=="cost_per_outcome":
            total = f"{n} qualifying outcomes on {paid}, or {money(m['primary']['value'])} per {event}"
        elif r["objective"]=="net_value":
            total += f", generating {performance(m)}"
        summary += f" It recorded {total}."
    rates = [m["secondary"] for _,m in funded]
    if all(s["status"]=="confirmed" for s in rates):
        label = name(r["secondary_metric"])
        label = label[:1].upper()+label[1:]
        values = join(pct(s["value"]) for s in rates)
        verb = "was" if len(rates)==1 else "rates were"
        if len(rates)>1:
            label = label.removesuffix(" rate")
        summary += f" {label} {verb} {values}, meeting the {threshold(r)}."
    return summary


def fixed_plan(r, result, rows):
    chosen = next(((a,m) for a,m in rows if a["allocated_usd"]),None)
    parts = []
    if chosen:
        a,m = chosen
        parts.append(f"Reserve the {money(a['allocated_usd'])} block for {a['ad_id']} in {a['region']}.")
    else:
        parts.append(f"Leave {money(result['budget_usd'])} unallocated. Neither reservation covers its cost.")
    for a,m in rows:
        f = m.get("forecast")
        if f:
            line = f"{a['ad_id']} projects {f['qualifying_outcomes']:g} qualifying outcomes"
            if f["net_value_usd"] is not None:
                line += f" and {money(f['net_value_usd'])} net at {money(m['unit_contribution_usd'])} per outcome"
            line += f" on {money(f['price_usd'])}."
            parts.append(line)
        elif m["secondary"]["meets_limit"] is False:
            parts.append(f"{a['ad_id']} misses the {threshold(r)} at {pct(m['secondary']['value'])}.")
    passed = [pct(m['secondary']['value']) for _,m in rows if m.get("forecast") and m['secondary']['value'] is not None]
    if passed:
        parts.append(f"Historical {name(r['secondary_metric']).removesuffix(' rate')} rates of {join(passed)} meet the {threshold(r)}.")
    if not chosen:
        parts.append("Reopen only with lower prices or higher signed contribution that makes the whole booking profitable.")
    elif result["unallocated_budget_usd"]:
        parts.append(f"Keep {money(result['unallocated_budget_usd'])} unspent because partial blocks are unavailable.")
    return " ".join(parts)


def portfolio_plan(r, result):
    trials=result["portfolios"]
    picked=next((x for x in trials if x["selected"]),None)
    if not picked:
        return "Hold the budget until a full booking clears the forecast limits."
    lines=[]
    locations={a["scope_id"]:a["region"] for a in result["alternatives"]}
    for leg in picked["placements"]:
        lines.append(f"{money(leg['amount_usd'])} on {leg['ad_id']} in {locations[leg['scope_id']]} for {leg['outcomes']} orders "
                     f"({leg['numerator']}/{leg['denominator']} projected uninstalls)")
    parts=["Book "+join(lines)+".",
           f"Forecast {picked['outcomes']} qualifying orders with {picked['numerator']}/{picked['denominator']} "
           f"uninstalls ({pct(picked['rate_pct'])}), within the {threshold(r)} overall."]
    cap=re.search(r"(\d+(?:\.\d+)?)% [\w -]+cap in every funded market",r["question"],re.I)
    if cap:
        for other in trials:
            if other["outcomes"]<=picked["outcomes"] or other["passes"]:
                continue
            adverse=[x for x in other["placements"] if 100*x["numerator"]>float(cap[1])*x["denominator"]]
            if adverse:
                x=adverse[0]
                parts.append(f"The {other['outcomes']}-order option fails the {cap[1]}% local limit on {x['ad_id']} "
                             f"({x['numerator']}/{x['denominator']}).")
                break
    elif len(trials)>1:
        parts.append("Apply the account-wide limit to combined installs. The overlapping bundle cannot be added.")
    if result["unallocated_budget_usd"]:
        parts.append(f"Keep {money(result['unallocated_budget_usd'])} unspent under the fixed booking terms.")
    return " ".join(parts)


def pending_explanation(r, rows):
    by_region={}
    for a,m in rows:
        if a["allocated_usd"] or "no spend room" in a["blockers"]:
            continue
        for k in ("primary","secondary"):
            item=m[k]
            if item["status"]=="pending":
                old=by_region.get(a["region"])
                if not old or old[2]["settles_on"] > item["settles_on"]:
                    by_region[a["region"]]=(a,m,item,k)
    messages=[]
    for a,m,item,k in by_region.values():
        label="qualifying count" if k=="primary" else name(item["name"])
        due=item["settles_on"]
        timing="after" if due > r["decision_deadline"] else "by"
        text=f"The {label} report for {a['ad_id']} in {a['region']} is due {due}, {timing} the {r['decision_deadline']} deadline."
        if k=="secondary" and m["primary"]["value"] is not None and r["objective"]=="cost_per_outcome":
            text += f" Its historical cost is {money(m['primary']['value'])} per outcome."
        if timing=="by":
            lower=next((m2 for a2,m2 in rows if a2["allocated_usd"] and a2["scope_id"]==a["scope_id"]
                        and r["objective"]=="cost_per_outcome" and m["primary"]["value"] is not None
                        and m2["primary"]["value"] < m["primary"]["value"]),None)
            if lower:
                text += " Even with clearance it would cost more than the selected option."
            else:
                text += f" Reconsider if the result clears the {threshold(r)} and qualifies for funding."
        messages.append(text)
    return " ".join(messages[:2])


def excluded_text(r, rows, scopes):
    """A seemingly better archived result may belong to a different device or roster."""
    q=r["question"]
    if not re.search(r"historic (?:area|delivery)|archive|overseas|approval sheet|city name alone|which .*audience is actually bookable",q,re.I):
        return ""
    old=[(a,m) for a,m in rows if "ineligible scope" in a["blockers"] and m["qualifying_outcomes"] is not None]
    if not old:
        return ""
    def rank(pair):
        a,m=pair
        n=m["qualifying_outcomes"]
        return (bool(re.search(r"\b"+str(n)+r"\b",q)), a['region'] in q, n)
    a,m=max(old,key=rank)
    s=scopes[a["scope_id"]]
    source = next((i for i in a["source_ids"] if i.startswith("delivery_")),a["scope_id"])
    return (f"{source} recorded {m['qualifying_outcomes']} for {a['ad_id']} in {a['region']} on {placement(s)}. "
            f"Exclude it because {a['scope_id']} is outside this booking.")


def spending_room(r, result, active, eligible, scopes):
    by_scope=defaultdict(int)
    for a,m in active:
        by_scope[a["scope_id"]]+=cents(a["allocated_usd"])
    q=r["question"]
    shared=result.get("shared_cap")
    left=result["unallocated_budget_usd"]
    parts=[]
    limited=[a for a,m in active if a["cap_usd"]==a["allocated_usd"] and
             a["cap_usd"]<(scopes[a["scope_id"]]["max_spend_usd"] or result["budget_usd"])]
    if limited and not shared and len(active)>1:
        first=limited[0]
        parts.append(f"{first['ad_id']} reaches its {money(first['cap_usd'])} limit in {first['region']}.")
    if shared:
        used=sum(cents(a["allocated_usd"]) for a,m in active if a["ad_id"] in shared["ads"])
        parts.append(f"The shared ceiling effective {shared['effective_on']} is {money(shared['max_spend_usd'])} "
                     f"across {join(shared['ads'])}, with {money(usd(used))} committed.")
    if not result["budget_usd"] or not active:
        return " ".join(parts)
    if left:
        parts.append(f"Leave {money(left)} unallocated.")
        if result.get("test_options"):
            return " ".join(parts)
        capped=all(s["max_spend_usd"] is not None and by_scope[s["scope_id"]]>=cents(s["max_spend_usd"])
                   for s in scopes.values() if s["eligible"])
        if shared and used==cents(shared["max_spend_usd"]):
            parts.append("The shared ceiling must rise before any further booking.")
        elif capped:
            parts.append("All eligible markets have reached their limits.")
        elif any("pending" in blocker for a,m in eligible for blocker in a["blockers"]):
            parts.append("Further spend needs settled evidence or additional cleared capacity.")
        elif any(m.get("zero_outcomes") for a,m in eligible):
            parts.append("Only a new qualifying result or more capacity on a proven placement can support additional spend.")
        elif not shared:
            parts.append("Additional spend requires more approved capacity.")
    if re.search(r"another dollar|another \$|still have room|more money|room remains|remaining room|additional room",q,re.I):
        for a,m in active:
            cap=scopes[a["scope_id"]]["max_spend_usd"]
            if cap is None:
                continue
            slack=cents(cap)-by_scope[a["scope_id"]]
            if slack>0 and a["cap_usd"]>a["allocated_usd"]:
                slack=min(slack,cents(a["cap_usd"])-cents(a["allocated_usd"]))
                parts.append(f"{a['ad_id']} in {a['region']} could take another {money(usd(slack))} within current caps.")
                break
    return " ".join(parts)


def blocked_text(r, result, eligible, scopes, special):
    parts=[]
    q=r["question"].lower()
    closed=[(a,m) for a,m in eligible if "no spend room" in a["blockers"]]
    if closed:
        active_ids={a["ad_variant_id"] for a in result["allocations"]}
        a,m=max(closed,key=lambda x:(x[0]["ad_id"] in active_ids,
                                     x[1]["secondary"]["meets_limit"] is True))
        if scopes[a["scope_id"]]["max_spend_usd"]==0:
            parts.append(f"{a['region']} has no remaining placement capacity.")
        elif m["primary"]["status"]=="confirmed":
            parts.append(f"{a['ad_id']} in {a['region']} has a zero cap despite {performance(m)}. "
                         "Request renewed local clearance before moving spend there.")
    failed=[(a,m) for a,m in eligible if "secondary limit failed" in a["blockers"] and "no spend room" not in a["blockers"]]
    if failed and not special and (len(eligible)<=3 or not result["allocations"] or
            re.search("limit|ceiling|disqualif|miss|cheaper|fail|stronger|cancel",q)):

        for a,m in failed[:1 if result["allocations"] else 2]:
            parts.append(f"{a['ad_id']} in {a['region']} misses the {threshold(r)} at {pct(m['secondary']['value'])}.")
    incomplete=next(((a,m) for a,m in eligible if "secondary unavailable" in a["blockers"] and
                     "no spend room" not in a["blockers"]),None)
    if incomplete and not special:
        a,m=incomplete
        parts.append(f"Wait for a usable {name(r['secondary_metric'])} report on {a['ad_id']} before funding it.")
    empty=[a["ad_id"] for a,m in eligible if m.get("zero_outcomes")]
    if empty:
        parts.append(f"{join(empty)} recorded zero qualifying outcomes, so cost per outcome is undefined.")
    if result["plan"]["test_condition_met"] is False:
        parts.append("Wait for a confirmed zero before proposing the follow-up.")
    if result["minimum_confirmed_outcomes"]>1:
        parts.append(f"Require {result['minimum_confirmed_outcomes']} confirmed outcomes per option.")
    pending_relevant = re.search(r"pending|unfinished|arrive|tomorrow|settle|reporting state", q)
    if not special and (pending_relevant or len(eligible)<=3 or not result["allocations"]):
        parts.append(pending_explanation(r,eligible))
    return " ".join(p for p in parts if p)


def creative_text(r, result, funded, eligible):
    parts=[]
    entries=result["creative"]["deliveries"]
    crop=result.get("required_edits",[])
    if crop:
        parts.append(f"Before launch keep only the top {crop[0]['keep_top_pct']}% of the image and preserve the copy and button.")
    reviewed=[d for d in entries if d["requires_review"]]
    if reviewed and not crop:
        losers=[d for d in reviewed if d["approved"] is False]
        if any("visible address conflicts with market" in d["reasons"] for d in losers) and not funded:
            parts.append("The storefront shows a different address. Require a signed local image or a permitted crop that removes it.")
        elif not funded and losers:
            parts.append(f"{losers[0]['ad_id']} misses the placement requirements. Reconsider only when both creative and performance checks pass.")
        elif losers:
            row=losers[0]
            reason=next(iter(row["reasons"]),"")
            if reason=="another creative matches the placement more closely":
                cleared=next((x for x in reviewed if x["approved"] is True),None)
                cue=cleared["requirement"].strip() if cleared else ""
                if cue and cue[0].islower() and "." not in cue:
                    parts.append(f"Preserve the {cue} required for this placement.")
                elif cleared and (cleared.get("reference") or {}).get("ms") is not None:
                    parts.append(f"Keep the approved shot at {cleared['reference']['ms']/1000:g}s in {cleared['ad_id']}.")
                else:
                    parts.append(f"The placement review favors the selected version over {row['ad_id']}.")
            else:
                parts.append(f"Exclude {row['ad_id']} from this placement ({reason}).")
    if re.search(r"actual copy|wording on the live ads",r["question"],re.I):
        for a,_ in funded:
            row=next(x for x in entries if x["ad_id"]==a["ad_id"] and x["scope_id"]==a["scope_id"])
            parts.append(f"{a['region']} uses “{row['body'].strip()}”")
    return " ".join(parts)


def comparison_text(result):
    parts=[]
    for c in result["comparisons"]:
        if c["status"]=="analyzed":
            if c["claim_type"]=="package":
                parts.append(f"Changes to {join(c['varied'])} prevent attributing the result to one edit.")
            elif c["claim_type"]=="descriptive":
                parts.append(c["limitations"][0] if c["limitations"] else c["scope_of_claim"])
            elif c["outstanding_reports"]:
                parts.append("The comparison remains provisional until all reviews settle.")
            else:
                variation=join(c["varied"])
                if variation=="added opening line":
                    parts.append("The comparison isolates the added opening line within the tested audience.")
                elif variation:
                    parts.append(c["scope_of_claim"])
            if c["assignment"]=="reconciled":
                parts.append("The roster supports pooling, but random assignment is unverified.")
        elif "estimated_cost_usd" in c:
            parts.append(f"The separate test costs {money(c['estimated_cost_usd'])} against "
                         f"{money(c['available_for_test_usd'])} remaining. {c['feasibility_note']}")
        elif c.get("evidence_mode")=="draft":
            parts.append("The draft test awaits approval and has no observed results to justify changing this split.")
        elif c.get("evidence_mode")=="opening":
            parts.append(c["motivation"])
        elif c.get("evidence_mode")=="framing":
            parts.append("Test the cup count with the flavor held fixed.")
        elif c.get("evidence_mode") in ("other","wording"):
            parts.append(f"Test {c['varied'][0]} separately on {c['ad_variant_id']}.")
    return " ".join(parts)


def rationale(bundle, result, peer, diagnostic):
    r=bundle["request"]
    scopes={s["scope_id"]:s for s in bundle["scopes"]}
    rows=list(zip(result["alternatives"],result["decision_metrics"]))
    active=[(a,m) for a,m in rows if a["allocated_usd"]]
    eligible=[(a,m) for a,m in rows if "ineligible scope" not in a["blockers"]]
    if result["warnings"]:
        return "Hold spending until the missing authorization is resolved. " + ". ".join(result["warnings"])+"."
    if result["mode"]=="fixed":
        return fixed_plan(r,result,eligible)
    if result["mode"]=="portfolio":
        return portfolio_plan(r,result)
    extra=diagnostic["summary"]
    parts=[selected_text(r,active,result["budget_usd"])]
    if active and len(active)==1 and not extra and not result["comparisons"] and not peer:
        a,m=active[0]
        other=next(((b,n) for b,n in eligible if not b["allocated_usd"] and not b["blockers"]
                    and b["scope_id"]==a["scope_id"]), None)
        if other and r["objective"]=="cost_per_outcome":
            b,n=other
            parts.append(f"{b['ad_id']} also clears the limit but costs {money(n['primary']['value'])} per outcome.")
        elif other and r["objective"]=="net_value":
            b,n=other
            parts.append(f"{b['ad_id']} produced {money(n['net_per_dollar'])} net per dollar spent.")
    if len(active)>1 and "delivery-level" in r["question"] and len({a['ad_id'] for a,m in active})<len(active):
        parts.append("Keep the markets separate because the same ad produced different local costs.")
    if re.search(r"which .*audience is actually bookable|city name alone|which .* delivery",r["question"],re.I) and not extra:
        for a,m in active:
            s=scopes[a["scope_id"]]
            if any(o["region"]==a["region"] and not o["eligible"] for o in scopes.values()):
                parts.append(f"In {s['region']} use {s['scope_id']} on {placement(s)} for {s['audience']}.")
    if not extra and not peer:
        parts.append(excluded_text(r,rows,scopes))
    if result["budget_usd"]:
        parts.append(blocked_text(r,result,eligible,scopes,extra))
    parts.extend([extra, peer.get("summary",""), creative_text(r,result,active,eligible),
                  spending_room(r,result,active,eligible,scopes), comparison_text(result)])
    if not active and result["budget_usd"] and not any("creative disallowed" in a["blockers"] for a,m in eligible):
        if all("secondary limit failed" in a["blockers"] for a,m in eligible):
            parts.append(f"Revisit on a new settled cohort meeting the {threshold(r)} and all required audits.")
    narrative=" ".join(part.strip() for part in parts if part.strip())
    return (narrative.replace("in West Coast", "on the West Coast")
            .replace("in Northeast", "in the Northeast").replace("in Midwest", "in the Midwest")
            .replace("in United States", "in the United States"))
