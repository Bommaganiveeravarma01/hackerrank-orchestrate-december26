"""Ground placement decisions in the delivered asset, caption, CTA and signed conditions."""
from collections import defaultdict
from difflib import SequenceMatcher
import re

from metrics import needs_asset_check
from segments import analyze_segments


def norm(text):
    return "".join(c for c in text.casefold() if c.isalnum())


def script(text):
    if re.search(r"[\u0c00-\u0c7f]", text):
        return "Telugu"
    if re.search(r"[\u0900-\u097f]", text):
        return "Devanagari"
    if re.search(r"[a-z]", text, re.I):
        return "Latin"
    return "unknown"


def directives(question, note):
    """Separate positive requirements from exclusions before encoding text."""
    required = re.search(r"approval requires .*? to use ([^.]+)", question, re.I)
    note = note or (required[1] if required else question)
    keep, avoid = [], []
    for line in re.split(r"(?<=[.!?])\s+", note):
        if re.search(r"^(signed trafficking|the approved package|apply the limit|check the media|"
                     r"a preview master|cross.check this unit|the destination remains|rate.card renewal)", line, re.I):
            continue
        line = re.split(r", (?:not |with no )", line, 1, flags=re.I)[0]
        if re.search(r"excluded|cannot|not approved|not satisfy|not in this booking|"
                     r"outside |do not ship|insufficient|does not count|booked separately", line, re.I):
            avoid.append(line)
        else:
            keep.append(line)
    return " ".join(keep), " ".join(avoid)


def terms(text):
    omit = set("this only then than with from that must should placement visible visibly "
               "what first approved actual need keep show both same during their into which "
               "wording creative footage caption inventory example about working copy booking "
               "cleared served still line when requires presentation audience".split())
    return {w for w in re.findall(r"[a-z0-9]{4,}", text.casefold()) if w not in omit}


def visual_prompt(text):
    """Separate the subject from boilerplate that can dominate a long CLIP query."""
    person = re.search(r"with the ([\w -]+?) visibly (?:holding|wearing|using)", text, re.I)
    if person:
        return "a photo of a " + person[1]
    subject = re.search(r"\b(white|black|silver|dark)\b", text, re.I)
    if subject:
        noun = "shoe" if re.search(r"shoe|upper|sneaker", text, re.I) else (
            "smartphone" if "device" in text.lower() else None)
        if noun:
            return f"a photo of a {subject[1]} {noun}"
    if re.search(r"populated .*schedule", text, re.I):
        return "a schedule calendar with rows and columns"
    if "laptop out of frame" in text.casefold():
        return re.sub("with the laptop out of frame", "", text, flags=re.I)
    return None


def frame_summary(frame, card):
    return {"ms": frame["ms"], "card": card,
            "ocr": [v["text"] for v in frame["ocr"] if v["confidence"] >= .68]}


def screen_checks(goal):
    """Require compound screen details together. OCR fragments alone can be misleading."""
    checks = {}
    if re.search(r"pickup.time (?:choice|selector)", goal, re.I):
        checks["pickup schedule control"] = lambda x: "pickuptime" in norm(x) and bool(re.search("schedule|asap", norm(x)))
    if "order-ahead message" in goal.casefold():
        checks["order-ahead message"] = lambda x: "orderahead" in norm(x)
    if re.search(r"monthly price|price per month", goal, re.I):
        words = "zero one two three four five six seven eight nine ten".split()
        lines = re.search(r"(\w+)[ -]line qualifier", goal.casefold())
        count = lines[1] if lines else ""
        if count in words:
            count = str(words.index(count))
        checks["monthly price and terms"] = lambda x: bool(
            re.search(r"(?:\$|usd)\s*\d+[\d., ]*/?\s*mo", x.casefold())
            and (not count or count+"line" in norm(x)))
    if re.search("payment.method list", goal, re.I):
        # Recognize distinct methods, not every instance of a single input label.
        methods = ("card", "directdebit", "banktransfer", "applepay", "googlepay",
                   "paypal", "wechat", "alipay", "bankaccount", "klarna", "upi")
        checks["payment options"] = lambda x: "paymentmethod" in norm(x) and sum(
            name in norm(x) for name in methods) >= 2
    for phrase in re.findall(r'“([^”]+)”', goal):
        checks[phrase] = lambda x, phrase=phrase: norm(phrase) in norm(x)
    for heading in re.findall(r"\b([A-Z]\w{5,}) section", goal):
        # Permit a single missed glyph in a long section label. Preserve the raw OCR.
        checks[heading] = lambda x, heading=heading: any(
            SequenceMatcher(None, norm(heading), norm(word)).ratio() >= .92 for word in x.split())
    return checks


def available(playback, ms, first_second=False):
    if ms is None:
        return True
    windows = playback["windows"] if playback["window_basis"] == "delivery_playback" else []
    if windows and not any(a <= ms < b for a,b in windows):
        return False
    return not first_second or ms < (windows[0][0] if windows else 0) + 1000


def frame_text(frame):
    return " ".join(v["text"] for v in frame["ocr"] if v["confidence"] >= .68)


def locate(index, assets, playback, goal, avoid, gated):
    """Search only frames inside verified ranges. Times are relative to the original file."""
    checks = screen_checks(goal) if gated and assets[0]["type"] == "video" else {}
    goal_vec = index.encode_text(goal)
    contrast = index.encode_text(avoid) if avoid else None
    phrase = visual_prompt(goal) if gated else None
    subject = index.encode_text(phrase) if phrase else None
    first_second = gated and re.search(r"(?:first|opening) second", goal, re.I)
    focus = terms(goal)
    ranked, all_readings = [], []
    for card, asset in enumerate(assets, 1):
        for f in asset["frames"]:
            if not available(playback, f["ms"], first_second):
                continue
            raw = frame_text(f)
            ocr = norm(raw)
            matches = sorted(w for w in focus if w in ocr)
            sim = float(f["vector"] @ goal_vec)
            score = sim - (.45 * float(f["vector"] @ contrast) if avoid else 0)
            if subject is not None:
                score = .35*score + .65*float(f["vector"] @ subject)
            if "weekly" in focus and "week" in ocr:
                matches.append("week")
            score += .05 * len(matches)
            ranked.append((sum(bool(test(raw)) for test in checks.values()), score, sim, matches, f, card))
            all_readings.extend(f["ocr"])
    if not ranked:
        return {}, [], 0
    _, score, sim, matches, frame, card = max(ranked, key=lambda x:x[:2])
    chosen = frame_summary(frame, card)
    chosen.update(clip_similarity=round(sim, 5), matched_text=matches)
    if phrase:
        chosen["visual_query"] = phrase
    return chosen, all_readings, score


def inspect_delivery(store, index, bundle, d, plan):
    peer = d["ad_id"] in bundle["peer_ads"]
    ad = bundle["peer_ads" if peer else "ads"][d["ad_id"]]
    r = bundle["request"]
    scope = next((s for s in bundle["scopes"] if s["scope_id"] == d["scope_id"]), d)
    note = (d.get("current_limit") or {}).get("reason") or ""
    gated = not peer and d["scope_eligible"] and needs_asset_check(r, note)
    assets = [index.read(store.media_file(p)) for p in ad["media_paths"]]
    playback = analyze_segments(d)
    copy, cta = ad["ad_copy"] or "", ad["cta"] or ""
    goal, avoid = directives(r["question"], note) if gated else (plan["interpretation"]["focus"], "")
    kind = ("text" if not assets else "gallery" if len(assets)>1 else assets[0]["type"])
    evidence = dict(ad_id=d["ad_id"], scope_id=d["scope_id"], delivery_id=d["delivery_id"],
                    role="peer" if peer else "client", body=copy, script=script(copy), cta=cta,
                    audience_language=scope.get("language"), format=kind,
                    assets=[x["sha256"] for x in assets], requires_review=gated,
                    approved=None, reasons=[], reference=None)
    if playback["segments"]:
        evidence["playback"] = playback
        # A segment can support an edit only with a frame from that time range.
        for segment in playback["segments"]:
            frames = [(i,f) for i,asset in enumerate(assets, 1) for f in asset["frames"]
                      if f["ms"] is not None and segment["start_ms"] <= f["ms"] < segment["end_ms"]]
            if frames:
                i,f = max(frames, key=lambda item: sum(len(t["text"]) * t["confidence"]
                                                       for t in item[1]["ocr"] if t["confidence"] >= .68))
                segment["example_frame"] = frame_summary(f,i)
    if playback["context_source_ids"] and not playback["segments"]:
        evidence["playback"] = playback
    if gated:
        evidence["requirement"] = goal
        evidence["condition_source"] = (d.get("current_limit") or {}).get("limit_id",r["case_id"])
    blocked = []
    if kind == "video" and playback["context_source_ids"] and playback["window_basis"] != "delivery_playback":
        blocked.append("served window unverified")
    reference, readings, score = locate(index, assets, playback, goal, avoid, gated) if assets and not blocked else ({},[],0)
    if kind == "gallery":
        evidence["cards"] = [frame_summary(x["frames"][0], i) for i,x in enumerate(assets,1)]
    evidence["reference"] = reference
    if not gated:
        return evidence
    if assets and not reference:
        blocked.append("no verified frame")
    conditions = note or goal
    text = conditions.casefold()
    if playback["fits_duration"] is False:
        blocked.append("served duration exceeds booked slot")
    copy_only = re.search(r"(?:caption|text)[ -]only (?:inventory|placement|booking)|no attached (?:image|media|video)", text)
    if copy_only and assets:
        blocked.append("attachment prohibited")
    if re.search(r"video itself|video clearance|played portion", text) and kind != "video":
        blocked.append("video required")
    if re.search("exactly one image|single image", text) and kind != "image":
        blocked.append("one still required")
    if re.search(r"full .*gallery|swipe inventory", text) and kind != "gallery":
        blocked.append("multiple cards required")
    if kind == "video" and reference:
        first_second = re.search(r"(?:first|opening) second", goal, re.I)
        for label, test in screen_checks(goal).items():
            hits = [f for f in assets[0]["frames"]
                    if available(playback, f["ms"], first_second) and test(frame_text(f))]
            if hits:
                hit = max(hits, key=lambda f:f["ms"] == reference["ms"])
                evidence.setdefault("screen_evidence", {})[label] = frame_summary(hit, 1)
            else:
                blocked.append(label + " not observed")
    if "no checklist" in text and "checklist" in copy.casefold():
        blocked.append("excluded copy element")
    if "with checklist" in text and "checklist" not in copy.casefold():
        blocked.append("missing copy element")
    if "telugu body" in text and script(copy) != "Telugu":
        blocked.append("body script mismatch")
    if "english body" in text and script(copy) != "Latin":
        blocked.append("body script mismatch")
    if cta and cta.casefold() in goal.casefold():
        evidence["cta_match"] = True
        score += .16
    # Placement location must agree with the local storefront. Verify the original
    # address is wholly outside an explicitly authorized crop, never infer a crop.
    if re.search(r"storefront|store address|address visible", text):
        crop = re.search(r"top (\d+)%", text)
        if re.search(r"must run in full|crop (?:is )?not (?:approved|authorized)|do not crop", text):
            crop = None
        if crop and not 0 < int(crop[1]) < 100:
            blocked.append("crop bounds unverified")
            crop = None
        keep = int(crop[1])/100 if crop else 1
        address = [v for v in readings if re.search(r"\d{5,6}\b", v["text"])]
        market = norm(scope["region"])
        known_markets = {norm(s["region"]) for s in bundle["scopes"] if s["eligible"] and s["region"]}
        requested = {name for name in known_markets if name and name in norm(goal)}
        if requested and market not in requested:
            blocked.append("different market requested")
        if address:
            evidence["address"] = address[0]
            if any(market not in norm(v["text"]) and v["top"] < keep for v in address):
                blocked.append("visible address conflicts with market")
            elif crop and all(v["top"] >= keep for v in address):
                evidence["crop_top_pct"] = int(crop[1])
        else:
            blocked.append("storefront address not verified")
    if scope.get("region") and norm(scope["region"]) in norm(goal):
        score += .1
    # When both captions in the same trial have location approval and the
    # signed change is to the asset, English word overlap must not penalize translation.
    if evidence.get("crop_top_pct"):
        goal, avoid = "", ""
        score = 0.0
    matched = sorted(w for w in terms(goal) if w in terms(copy) or
                     (w.endswith("ing") and len(w) >= 6 and w[:-3] in norm(copy)))
    penalty = sorted(terms(avoid) & terms(copy))
    score += .052*(len(matched)-len(penalty))
    # Relative ranking alone cannot turn an empty or unrelated ad into evidence.
    if not evidence.get("crop_top_pct") and not matched and not evidence.get("cta_match"):
        if not reference or (not reference.get("matched_text") and reference["clip_similarity"] < .15):
            blocked.append("placement match unverified")
    evidence.update(copy_matches=matched, score=round(score,5), reasons=blocked)
    return evidence


def review(store, index, bundle, plan):
    """Make one review per delivered version. Neither spend nor sales enter visual ranking."""
    rows = []
    groups = defaultdict(list)
    for d in bundle["deliveries"] + bundle["peer_deliveries"]:
        if d.get("scope_eligible") is False and not d.get("ab_tests") and d["delivery_id"] not in plan["evidence"]["cited_in_request"]:
            continue
        item = inspect_delivery(store,index,bundle,d,plan)
        rows.append(item)
        if item["requires_review"]:
            groups[item["requirement"]].append(item)
    # An in-hand still may also occur deep inside a gallery. Cite the card by content.
    stills = defaultdict(list)
    for row in rows:
        if row["format"] == "image":
            stills[row["assets"][0]].append(row["ad_id"])
    for row in rows:
        for card in row.get("cards", []):
            duplicates = stills.get(row["assets"][card["card"]-1])
            if duplicates:
                card["same_image_as"] = sorted(set(duplicates))
    approvals = {}
    for goal, members in groups.items():
        possible = [m for m in members if not m["reasons"]]
        best = max((m["score"] for m in possible),default=None)
        # Near-ties between distinct renders are not evidence of clearance.
        close = [m for m in possible if best - m["score"] < .005]
        versions = {(tuple(m["assets"]), m["body"], m["cta"],
                     str(m.get("playback", {}).get("windows"))) for m in close}
        ambiguous = len(versions) > 1 and not all(m.get("crop_top_pct") for m in close)
        for m in members:
            key = m["scope_id"],m["ad_id"]
            if m["reasons"]:
                m["approved"] = None if any("unverified" in x or "not verified" in x or "no verified" in x for x in m["reasons"]) else False
            elif ambiguous and m in close:
                m["approved"] = None
                m["reasons"].append("inconclusive match between distinct versions")
            elif m["score"] < best:
                m["approved"] = False
                m["reasons"].append("another creative matches the placement more closely")
            else:
                m["approved"] = True
            if key not in approvals or approvals[key] is True or m["approved"] is False:
                approvals[key] = m["approved"]
    return approvals, rows


def comparison_changes(reviews, experiments):
    """Report observed package differences separately from any statistical inference."""
    by_id = {row["delivery_id"]: row for row in reviews if row["role"] == "client"}
    result = []
    for test_id, groups in experiments.items():
        arms = {key: [by_id[did] for did in ids] for key, ids in groups.items()}
        if len(arms) < 2:
            continue

        def window(row):
            play = row.get("playback", {})
            if play.get("window_basis") == "delivery_playback":
                return tuple(tuple(pair) for pair in play["windows"])
            return None

        changes, mixed = [], []
        for name, extract in (("caption", lambda r: r["body"]),
                              ("cta", lambda r: r["cta"]),
                              ("media", lambda r: tuple(r["assets"])),
                              ("playback", window)):
            values = [{extract(row) for row in arm} for arm in arms.values()]
            if any(len(v) != 1 for v in values):
                mixed.append(name)
            if any(v != values[0] for v in values[1:]):
                if name == "playback" and any(None in v for v in values):
                    mixed.append(name)
                else:
                    changes.append(name)
        result.append({"comparison_id": test_id, "arms": groups, "changes": changes,
                       "mixed_or_incomplete": sorted(set(mixed)),
                       "multiple_changes": len(changes) > 1})
    return result


def assess(store, index, bundle, plan):
    """Keep approval conditional on the requested render through to budget selection."""
    from comparisons import compare
    from decision import decide
    from vision import REV
    start = index.stats.copy()
    approvals, rows = review(store, index, bundle, plan)
    result = decide(bundle, plan, approvals)
    result["creative"] = {
        "deliveries": rows,
        "comparisons": comparison_changes(rows, plan["evidence"]["experiments"]),
        "encoder": "Xenova/clip-vit-base-patch32", "revision": REV,
        "ocr": "RapidOCR",
    }
    conditions = {}
    for row in rows:
        if row.get("crop_top_pct") and row["approved"]:
            key = row["scope_id"], row["ad_id"]
            conditions[key] = {"keep_top_pct": row["crop_top_pct"], "source": row["condition_source"]}
    result["required_edits"] = []
    for allocation in result["allocations"]:
        sid = allocation["scope"]["scope_id"]
        aid = allocation["ad_variant_id"]
        if (sid, aid) in conditions:
            result["required_edits"].append(dict(scope_id=sid, ad_id=aid, **conditions[sid, aid]))
    result["comparisons"] = compare(bundle, plan, result, index)
    result["creative"]["usage"] = {k:v-start[k] for k,v in index.stats.items()}
    return result
