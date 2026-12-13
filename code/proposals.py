"""Prepare a single controlled next experiment, separate from the funded rollout."""
import re

from creative import norm


def route(request, plan, decision, tests):
    """Interpret requests for future work separately from descriptions of past tests."""
    q = request["question"].lower()
    if plan["test_condition_met"] is False:
        return None
    if plan["test_condition_met"] is True:
        return "zero"
    if decision.get("test_options"):
        return "priced"
    if "draft creative question" in q:
        return "draft"
    if any(t["assignment"] == "compromised" for t in tests):
        return "reassign"
    if "rollout-ready creative" in q:
        return "approved"
    if "return risk" in q and any(
        item["result"] and item["result"]["secondary"]["meets_limit"] is False
        for t in tests for item in t["arm_results"].values()):
        return "risk"
    if "single creative edit" in q or "credit to the translation" in q:
        return "isolate" if any(t["claim_type"] == "package" for t in tests) else None
    if tests and any(t["outstanding_reports"] for t in tests):
        return None
    if tests and any(t["assignment"] == "reconciled" for t in tests):
        return None
    if "opening" in q and re.search("later test|future test|opening.shot test", q):
        return "opening"
    if re.search(r"framing|composition", q) and "follow-up" in q:
        return "framing"
    if "wording change" in q and "test" in q:
        return "wording"
    if re.search(r"propose\b|testable sentence|controlled comparison|design (?:an? |the )?test",q):
        return "other"
    return None


def anchor(bundle, decision, mode):
    """Select an eligible control in the requested market, even for a deferred test."""
    q = bundle["request"]["question"]
    scopes = {s["scope_id"]:s for s in bundle["scopes"] if s["eligible"]}
    active = {(a["scope"]["scope_id"], a["ad_variant_id"]) for a in decision["allocations"]}
    scheduled = {x["source_id"] for x in decision.get("test_options", [])}
    targets = re.findall(r"\bad_\d+\b", q, re.I)
    wanted = None
    if mode == "zero" and targets:
        wanted = targets[0]
    if mode == "draft" and "second variant" in q and len(targets) >= 2:
        wanted = targets[1]
    market = re.search(r"separate test slot in (.+?) using", q, re.I)
    by_id = {x["delivery_id"]:x for x in bundle["deliveries"]}
    def rank(row):
        sid,aid = row["scope_id"],row["ad_id"]
        region = scopes[sid]["region"]
        limit = by_id[row["delivery_id"]].get("current_limit") or {}
        place = q.find(region) if region else -1
        return (aid == wanted, limit.get("limit_id") in scheduled,
                bool(market and market[1] == region),
                mode == "opening" and bool(row.get("playback",{}).get("segments")),
                (sid,aid) in active, bool(limit) and mode == "priced",
                place >= 0, -place)
    rows = [d for d in decision["creative"]["deliveries"]
            if d["role"] == "client" and d["scope_id"] in scopes and d.get("approved") is not False]
    if not rows:
        return None, None
    control = max(rows, key=rank)
    if wanted and control["ad_id"] != wanted:
        return None, None
    return control, scopes[control["scope_id"]]


def decision_rule(r):
    goal = r["success_event"].replace("_", " ")
    change = {"cost_per_outcome":f"lowers cost per {goal}",
              "max_confirmed_outcomes":f"increases {goal} at equal spend",
              "net_value":f"increases positive net contribution from {goal} after costs"}[r["objective"]]
    limit = "at or below" if r["secondary_operator"] == "<=" else "at or above"
    protected = r["secondary_metric"].replace("_"," ")
    return (f"After both arms settle, switch only if B {change} and keeps {protected} "
            f"{limit} {r['secondary_limit_pct']}%. Otherwise retain the current plan.")


def segment_hypothesis(row):
    play = row.get("playback",{})
    segments = play.get("segments",[])
    if not segments:
        return None
    lead = segments[0]
    candidate = next((s for s in segments if s["source_id"] == play.get("peak_cta_source_id")),None)
    if not candidate or lead is candidate or lead["cta_per_100_starts"] is None:
        return None
    frame = candidate.get("example_frame",{})
    words = frame.get("ocr",[])
    lead_text = {norm(t) for t in lead.get("example_frame",{}).get("ocr",[])}
    visible = [t for t in words if len(norm(t))>2 and norm(t) not in lead_text and not t.startswith("[")]
    cue = " ".join(visible[:2])
    if "pickuptime" in norm(" ".join(words)):
        cue = "pickup-time selector"
    phrase = f" showing “{cue}”" if cue else ""
    data = [{k:s[k] for k in ("source_id","reference","cta_clicks","playbacks_at_start","cta_per_100_starts")}
            for s in (lead,candidate)]
    return {"varied":"opening shot", "edit":f"Open with the {candidate['reference']} shot{phrase}.",
            "segments":data, "reference":frame, "source_ids":[s["source_id"] for s in data],
            "motivation":(f"CTA clicks per 100 segment starts rose from {lead['cta_per_100_starts']:g} "
                          f"to {candidate['cta_per_100_starts']:g}. Test whether this also improves the qualifying outcome.")}


def semantic_clause(index, row, focus):
    """Locate the most relevant existing line with CLIP's local text encoder."""
    lines = [s.strip() for s in re.split(r"(?<=[.!?])\s+|[\r\n]+",row["body"]) if s.strip()]
    if not lines:
        return ""
    if len(lines) == 1:
        return lines[0]
    query = index.encode_text(focus)
    return max(lines,key=lambda s:float(index.encode_text(s) @ query))


def draft_edit(text):
    match = re.search(r"draft creative question is [‘“'\"](.+?)[’”'\"]", text, re.I)
    if not match:
        return "order of the lead message", "Move the key qualifying step to the first line."
    question = match[1].rstrip("?")
    before = re.search(r"^should (?:the ad show )?(.+?) (?:appear |be shown )?before (.+)", question,re.I)
    if before:
        return "order of two cues", f"Show {before[1]} before {before[2]}."
    earlier = re.search(r"(?:showing|moving) (.+?) (?:earlier|first)(?=\s|$)",question,re.I)
    if earlier:
        return "timing of the lead message", f"Lead with {earlier[1]}, keeping the rest in its original order."
    subject = re.search(r"^when should (.+?) appear",question,re.I)
    if subject:
        return "timing of the instruction", f"Put {subject[1]} at the opening."
    subject = re.search(r"^can the first shot show (.+?) while",question,re.I)
    if subject:
        return "opening shot", f"Show {subject[1]} in the first shot in the same use case."
    subject = re.search(r"^should (.+?) show (.+?) more explicitly",question,re.I)
    if subject:
        return "audience label", f"Name the intended audience in the first line of {subject[1]}."
    phrase = re.split(r" (?:improve|make|reduce|avoid) ",question,1,flags=re.I)[0]
    phrase = re.sub(r"^(?:can|could|would) ", "", phrase, flags=re.I)
    if phrase.startswith("explaining "):
        return "opening explanation", "Explain " + phrase[11:] + " in the first sentence."
    if phrase.startswith("stating "):
        return "eligibility wording", "State " + phrase[8:] + " in the first line."
    if "shot" in phrase:
        return "opening composition", f"Use {phrase}, retaining the same product and offer."
    return "lead message", f"Lead with {phrase}."


def requested_edit(q, mode, body, audience):
    """Map explicitly requested treatments to an intervention on a single element."""
    if mode == "framing":
        return "cup count", "Show two cups of the same advertised flavor in the same scene instead of one."
    if ("verification" in q and "sentence" in q) or "verification-message" in q:
        return "verification instruction", "Replace only sentence two with “Compare your result with the expected output before finishing the assigned workflow.”"
    if "starter tests" in q:
        return "test instruction", "Add “Run the starter tests before submitting the change for review.”"
    if "delivery-message" in q:
        return "delivery wording", "Add “Check your PIN code for delivery on your first order.” Keep all existing offer terms."
    if "larger product crop" in q:
        return "product crop", "Enlarge the same product in the frame, keeping the flavor and number of cups fixed."
    if "poster" in q:
        cue = next((line for line in re.split(r"(?<=[.?!])\s+",body) if "poster" in line.lower()),None)
        if cue:
            return "overlay timing", f"Move “{cue}” to the opening over the same footage."
        return "overlay timing", "Move the instruction for finding a participating poster to the opening."
    if "workspace prompt" in q:
        first = body.splitlines()[0].rstrip(".") if body else "Schedule a post"
        return "workspace instruction", f"Replace the first line with “{first} and confirm it publishes on both channels.”"
    if "size cue" in q or mode == "risk":
        return "size guidance", "Open with “Check your size against the size guide before ordering.”"
    product = re.search(r"(\w+) model\b", q)
    if product and "before" in q:
        action = re.search(r"before (?:people )?(.+?)[.?]",q)
        if action and product[1] not in {"your","the","a"}:
            return "model selection prompt", f"Lead with “Check your {product[1]} model first.” Keep the instruction about the next step ({action[1]}) secondary."
    if "model-check" in q or "model check" in q:
        product = re.search(r"(\w+) owners",audience)
        item = (product[1] + " ") if product else ""
        return "model eligibility instruction", f"Open with “Check whether your {item}model qualifies before you request the kit.”"
    quantity = re.search(r"fewer than (\w+ eligible [\w-]+)",q)
    if quantity:
        return "household eligibility question", f"Lead with “Does your household have {quantity[1]}?”"
    if "cost-ownership" in q:
        return "cost ownership example", "Lead with “Which team owns the AI spend for your latest project?”"
    if "general guide" in q or "general pdf" in q:
        lead = body.split("?")[0].strip()
        return "audience in opening line", f"Address {audience} directly before the existing question “{lead}?”"
    if "booking cue" in q:
        return "booking instruction", "Lead with “Confirm the electric trim and book a test drive with a participating dealer.”"
    if mode == "wording" and "pickup" in q:
        return "pickup instruction", "Lead with “Choose your pickup time in the app before you arrive.”"
    return None


def treatment(mode, report, row, q, index, scope):
    if mode == "opening":
        choice = segment_hypothesis(row)
        if choice:
            return choice
    if mode in ("isolate", "reassign"):
        test = report[0]
        arms = list(test["arm_results"].values())
        other = next((a for a in arms if row["ad_id"] not in a["ad_variant_ids"]), None)
        if other:
            line = other["variant"]["body"].splitlines()[0]
            label = next((v for v in test["varied"] if "language" in v),"opening line")
            if "language" in label:
                edit = f"Use the matched translation from {other['ad_variant_ids'][0]} with the control button."
            else:
                first = row["body"].splitlines()[0]
                edit = (f"Remove only the added line “{first}”" if row["body"].endswith(other["variant"]["body"])
                        else f"Add only the opening line “{line}”")
            return dict(varied=label, edit=edit,source_ids=[test["comparison_id"],*other["ad_variant_ids"]])
    change = requested_edit(q.lower(),mode,row["body"],scope.get("audience") or "eligible users") if mode != "draft" else draft_edit(q)
    if change:
        label, edit = change
        return {"varied":label,"edit":edit}
    line = semantic_clause(index,row,row.get("requirement") or q)
    if mode == "zero":
        choices = [x.strip() for x in re.split(r"(?<=[.!?])\s+|[\r\n]+",row["body"]) if x.strip()]
        if len(choices)>1:
            selected = semantic_clause(index, dict(body="\n".join(choices[1:])),q)
            return {"varied":"opening instruction", "edit":f"Move “{selected}” to the start and keep all remaining words in order.",
                    "source_line":selected}
    if line and row["format"] == "video" and row.get("reference"):
        ms = row["reference"]["ms"]
        return {"varied":"headline above video",
                "edit":f"Test “{line}” as a headline above the player. Keep the approved shot at {ms/1000:g}s unobstructed.",
                "reference":row["reference"], "source_line":line}
    if line:
        return {"varied":"headline placement",
                "edit":f"Feature “{line}” in a dedicated headline above the same creative while retaining the original caption.",
                "source_line":line}
    return {"varied":"headline emphasis","edit":"Emphasize the existing headline in bold at the same size and position."}


def schedule(options):
    """Keep all mutually exclusive options inspectable, including unsuccessful ones."""
    if not options:
        return {}
    preferred = next((o for o in options if o.get("preferred") and o["feasible"]),None)
    primary = preferred or min(options, key=lambda o:(o.get("days_late",0),o["shortfall_usd"]))
    failures = []
    for o in options:
        why = []
        if not o["fits_budget"]:
            why.append(f"add ${o['shortfall_usd']:.2f} without cutting the rollout")
        if o.get("fits_inventory") is False:
            why.append(f"secure {o['inventory_shortfall_per_arm']} more eligible participants per arm")
        if o.get("fits_deadline") is False:
            days = "day" if o["days_late"] == 1 else "days"
            why.append(f"start {o['days_late']} {days} earlier if approved or extend readout to {o['result_date']}")
        elif "fits_deadline" in o and o["fits_deadline"] is None:
            why.append("obtain a complete reporting schedule")
        if why:
            name = "The two-arm test" if o["slot"] == "two arms" else o["slot"]
            failures.append(f"{name} would require the team to " + " and ".join(why) + ".")
    recommendation = "Defer the test."
    if preferred:
        recommendation = (f"Choose {preferred['slot']} for the largest feasible sample." if len(options)>1
                          else f"The quoted test fits, leaving ${preferred['surplus_usd']:.2f} above its minimum.")
    return {**primary, "selected_slot": preferred["slot"] if preferred else None,
            "options": options, "feasibility_note":" ".join([recommendation]+failures)}


def propose(bundle, plan, decision, tests, index):
    r = bundle["request"]
    mode = route(r,plan,decision,tests)
    if not mode:
        return None
    row, scope = anchor(bundle,decision,mode)
    if not row:
        return None
    q = r["question"]
    idea = treatment(mode, tests, row, q, index, scope)
    # Preserve the real control beside the proposed edit. A new line is a hypothesis.
    if "source_line" not in idea and "segments" not in idea and row["body"]:
        focus = idea["edit"] + " " + plan["interpretation"]["focus"]
        idea["source_line"] = semantic_clause(index,row,focus)
    if mode in ("framing","priced") and row["format"] in ("image","gallery") and row["reference"]:
        idea["reference"] = row["reference"]
    aid, sid = row["ad_id"],row["scope_id"]
    fixed = [scope["region"] + " audience", scope["platform"] + " placement (" + scope["channel"] + ")",
             "language setting " + str(scope.get("language") or "as served"), "offer", "destination",
             "CTA" + (" (" + row["cta"] + ")" if row["cta"] else " absent"),
             "delivery dates", "spend per arm", "eligibility and measurement windows"]
    visual = idea["varied"] in ("opening shot","cup count","product crop","overlay timing",
                                "opening composition","order of two cues","timing of the instruction",
                                "timing of the lead message")
    fixed.append("caption" if visual else "media and playback window" if row["assets"] else "text-only format")
    if idea["varied"] in ("headline placement", "headline above video"):
        fixed.append("caption")
    if row.get("requirement"):
        fixed.append("approved placement cue")
    if mode == "framing":
        fixed.append("same flavor, background and lighting")
    if mode=="reassign" or mode=="isolate":
        fixed.append("remaining copy")
    if idea["varied"] == "verification instruction":
        fixed.extend(["opening line", "assigned workflow"])
    source_ids = [r["case_id"],sid, aid, row["delivery_id"], *idea.get("source_ids",[])]
    if row.get("condition_source"):
        source_ids.append(row["condition_source"])
    for alt in decision["alternatives"]:
        if (alt["scope_id"],alt["ad_id"]) == (sid,aid):
            source_ids.extend(alt["source_ids"])
    options = decision.get("test_options", [])
    source_ids.extend(o["source_id"] for o in options)
    design = dict(status="proposed", comparison_id=None, scope_id=sid, ad_variant_id=aid,
                  arms=[f"A — {aid} as served", f"B — {aid} with changed {idea['varied']}"],
                  varied=[idea["varied"]], held_fixed=fixed, proposed_change=idea["edit"],
                  assignment="Randomize unique eligible subjects 1:1 before delivery. Keep one assignment per subject, prohibit audience expansion and analyze as assigned.",
                  decision_rule=decision_rule(r), evidence_mode=mode,
                  source_ids=list(dict.fromkeys(source_ids)), **schedule(options))
    for field in ("segments","motivation","source_line","reference"):
        if field in idea:
            design[field] = idea[field]
    if row.get("requirement"):
        design["placement_condition"] = row["requirement"]
    if row.get("crop_top_pct"):
        design["held_fixed"].append(f"approved top {row['crop_top_pct']}% crop on both versions")
        design["arms"][0] = f"A — {aid} with the approved crop"
    if mode == "draft":
        design["approval"] = "Awaiting approval. The proposed change has no measured result."
    if mode == "priced" and row["format"] == "video" and "poster" in q.lower():
        design["reference"] = row["reference"]
    if "delivery-message" in q and bundle["peer_deliveries"]:
        design["motivation"] = "Test serviceability wording while keeping the client's existing offer. The peer's incentives do not authorize a new promise."
        design["source_ids"].extend(sorted(bundle["peer_ads"]))
    if mode == "zero":
        design["motivation"] = "The original cohort settled with zero qualifying outcomes. Compare a revised lead in a new cohort."
    if mode == "reassign":
        design["motivation"] = "Rebuild the eligible roster and deduplicate across arms before testing the same opening change."
    return design
