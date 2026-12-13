"""Convert reviewed media and experiment evidence into instructions for design."""
import re

from segments import _timestamp


def _unique(values):
    return list(dict.fromkeys(v for v in values if v))


def _entry(row, element, change, references, sources):
    ids = [row.get(key) for key in ("ad_id", "delivery_id", "condition_source")]
    return {"ad_variant_id": row.get("ad_id"), "element": element,
            "proposed_change": change, "reference": " · ".join(_unique(references)),
            "source_ids": _unique(ids + sources)}


def _wording(frame):
    """Extract short, relevant text runs, keeping the text recognizer's uncertainty visible."""
    terms = frame.get("matched_text", [])
    lines = frame.get("ocr", [])
    chosen = []
    for index, line in enumerate(lines):
        if not line or len(line) > 60 or line.startswith("["):
            continue
        text = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", line)
        if re.fullmatch(r"[$£€₹]\d+(?:\.\d+)?", line) and any(
                term in terms for term in ("starting", "price", "monthly")):
            # Price includes the nearby unit and quantity qualifier, if readable.
            for unit in lines[index + 1:index + 4]:
                if len(unit) > 14:
                    break
                unit = re.sub(r"(?<=\D)(?=\d)|(?<=\d)(?=\D)", " ", unit)
                text += " " + re.sub(r"^per(?=\w)", "per ", unit)
            chosen.append(text)
            continue
        hits = set(re.findall(r"\w+", text.lower())).intersection(terms)
        if len(hits) < 2 and not (hits and len(terms) >= 3 and " " in text and len(line) < 25):
            continue
        # Continue a broken line only through lowercase sentence fragments.
        for part in lines[index + 1:index + 3]:
            if text.endswith(".") or not re.match(r"[a-z]+\s", part):
                break
            text += " " + part
        if not any(text in previous for previous in chosen):
            chosen.append(text.rstrip(":"))
    return " / ".join(_unique(chosen)[:3])


def _location(row, rows, refs, ids):
    """Point at original frames and gallery positions without shifting the time origin."""
    play = row.get("playback", {})
    for start, end in play.get("windows", []):
        label = "Served" if play.get("window_basis") == "delivery_playback" else "Measured"
        refs.append(f"{label} {_timestamp(start)}–{_timestamp(end)}")
    ids.extend(play.get("context_source_ids", []))
    ids.extend(segment["source_id"] for segment in play.get("segments", []))
    cues = row.get("screen_evidence") or {"Frame": row.get("reference", {})}
    for label, frame in cues.items():
        if frame.get("ms") is not None:
            refs.append(f"{label} at {_timestamp(frame['ms'])}")
    frame = row.get("reference", {})
    inspect_text = row.get("format") == "video" or re.search(
        r"cover|headline|screen|readable|legible", row.get("requirement", ""), re.I)
    wording = _wording(frame) if inspect_text else ""
    if wording:
        refs.append(f"OCR reads “{wording}”")
    if play.get("window_basis") == "delivery_playback":
        for other in rows:
            cut = other.get("playback", {})
            if (other["scope_id"] != row["scope_id"] or other.get("approved") is not False
                    or cut.get("window_basis") != "delivery_playback"):
                continue
            for start, end in cut.get("windows", []):
                refs.append(f"Uncleared {other['ad_id']} played {_timestamp(start)}–{_timestamp(end)}")
            ids.extend([other["ad_id"], other["delivery_id"], other.get("condition_source")])
            ids.extend(segment["source_id"] for segment in cut.get("segments", []))
            ids.extend(cut.get("context_source_ids", []))
    if row.get("cards"):
        refs.append(f"Card 1 of {len(row['cards'])} opens the gallery")
    for gallery in rows:
        for card in gallery.get("cards", []):
            for still in card.get("same_image_as", []):
                if row["ad_id"] in (gallery["ad_id"], still):
                    refs.append(f"Card {card['card']} of {gallery['ad_id']} matches {still}")
                    ids.extend([gallery["ad_id"], gallery["delivery_id"], still])


def _hypothesis(question):
    """Turn a placement brief's secondary question into an untested copy direction."""
    match = re.search(r"\?\s*((?:Would|Should|Does|Could|Can) [^?]+)\?\s*Placement approval",
                      question, re.I)
    if not match:
        return ""
    phrase = re.sub(r"^(would|should|does|could|can)\s+", "", match[1], flags=re.I)
    phrase = re.split(r"\s+(?:help|improve|reduce|avoid)\b", phrase, flags=re.I)[0]
    if phrase.endswith(" lead the ad"):
        phrase = "leading with " + phrase.removesuffix(" lead the ad")
    elif " appear before " in phrase:
        phrase = "showing " + phrase.replace(" appear before ", " before ")
    elif " point to " in phrase:
        phrase = "pointing readers to " + phrase.split(" point to ", 1)[1]
    elif " show " in phrase:
        subject, detail = phrase.split(" show ", 1)
        phrase = f"showing {detail} in {subject}"
    elif phrase.startswith("a "):
        phrase = "adding " + phrase + " only if the offer is confirmed"
    return f" In a separate test, try {phrase.replace(' sku ', ' SKU ')}."


def _placement(row, rows, funded, question):
    ids, refs = [], []
    cue = row["requirement"].strip()
    _location(row, rows, refs, ids)
    crop = row.get("crop_top_pct")
    address = row.get("address")
    if address:
        refs.append(f"Storefront reads “{address['text']}” at {address['top']:.1%} of image height")
    if row.get("approved") is False:
        change = ("Hold this image. The visible address conflicts with the requested location. "
                  "Require approved local artwork before any release.")
        return _entry(row, "storefront address", change, refs, ids)
    if crop:
        change = (f"Display only the top {crop:g}% of the original height to exclude the other "
                  "store address. Keep the caption and CTA unchanged.")
        element = "placement crop"
    else:
        element = f"{row['format']} placement"
        if not funded:
            change = "Hold this placement. Preserve the approved details for a later cleared run."
        elif row.get("cards"):
            change = "Keep the complete gallery in order, including the cover and all detail cards."
        elif row["format"] == "text":
            change = "Keep the approved wording and CTA without attaching media."
        elif re.search(r"new still|new image", question, re.I):
            change = "Use the approved still. Preserve the same framing and product detail in any new still."
        elif "shorter version" in question.lower():
            change = "Keep both approved visual cues together in any shorter cut."
        elif cue and cue[0].islower() and "." not in cue:
            change = f"Retain the {cue}."
        else:
            change = "Keep the approved creative and copy as served."
        refs.append(cue)
        if funded:
            change += _hypothesis(question)
    if row.get("body"):
        refs.append(f"“{' '.join(row['body'].split())}”")
    if row.get("cta"):
        refs.append(f"CTA “{row['cta']}”")
    return _entry(row, element, change, refs, ids)


def _experiment(test, rows):
    ad_id = test.get("ad_variant_id")
    ids = list(test.get("source_ids", []))
    matches = [r for r in rows if r["ad_id"] == ad_id and
               r.get("scope_id") == test.get("scope_id")]
    row = next((r for r in matches if r["delivery_id"] in ids),
               matches[0] if matches else {"ad_id": ad_id})
    change = test["proposed_change"]
    if not change.lower().startswith("test "):
        change = "For a future test only, " + change[0].lower() + change[1:]
    refs = []
    for segment in test.get("segments", []):
        refs.append(f"{segment['reference']} had {segment['cta_clicks']} CTA clicks from "
                    f"{segment['playbacks_at_start']} starts ({segment['cta_per_100_starts']:g} per 100)")
        ids.append(segment["source_id"])
    if test.get("source_line"):
        refs.append(f"Original line “{test['source_line']}”")
    if test.get("placement_condition"):
        refs.append(test["placement_condition"])
    frame = test.get("reference", {})
    if frame.get("ms") is not None:
        refs.append(f"Source frame at {_timestamp(frame['ms'])}")
    elif frame.get("ocr"):
        refs.append("Image text “" + (_wording(frame) or " ".join(frame["ocr"][:2])) + "”")
    if not refs and row.get("body"):
        refs.append(row["body"])
    return _entry(row, ", ".join(test["varied"]), change, refs, ids)


def creative_recommendations(bundle, result):
    """Keep current placement constraints separate from unapproved research ideas."""
    question = bundle["request"]["question"]
    if bundle.get("peer_deliveries") or re.search(r"benchmark|engagement target", question, re.I):
        return []
    rows = [d for d in result["creative"]["deliveries"] if d.get("role", "client") == "client"]
    active = {(a["scope"]["scope_id"], a["ad_variant_id"]) for a in result["allocations"]
              if a["allocation_usd"] > 0}
    advice, seen = [], set()
    for row in rows:
        key = row["scope_id"], row["ad_id"]
        if not row.get("requires_review") or key in seen or (active and key not in active):
            continue
        if not row.get("approved") and "visible address conflicts with market" not in row.get("reasons", []):
            continue
        advice.append(_placement(row, rows, key in active, question))
        seen.add(key)
    for test in result.get("comparisons", []):
        if test["status"] == "proposed" and test.get("proposed_change"):
            advice.append(_experiment(test, rows))
    return advice
