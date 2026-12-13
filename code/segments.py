"""Playback evidence in milliseconds from the original asset, never from the cut."""
from fractions import Fraction
import re


def _timestamp(ms):
    minute, remainder = divmod(ms, 60000)
    second, millis = divmod(remainder, 1000)
    return f"{minute:02d}:{second:02d}.{millis:03d}".rstrip("0").rstrip(".")


def _per_hundred(count, starts):
    if count is None or not starts:
        return None
    return float(round(Fraction(count * 100, starts), 2))


def _playback_context(delivery):
    """Only current clearance and published test metadata can establish clip context."""
    limit = delivery.get("current_limit") or {}
    reason = limit.get("reason") or ""
    sources = []
    if re.search(r"footage that actually played|played portion|served window", reason, re.I):
        sources.append(limit.get("limit_id"))
    for test in delivery.get("ab_tests", []):
        text = " ".join(test.get(k) or "" for k in ("changed_element", "assignment_method", "held_fixed"))
        if re.search(r"(?:delivery|served) playback window", text, re.I):
            sources.append(test.get("comparison_id"))
    duration = re.search(r"\b(?:maximum|at most|no more than)\s+(\d+(?:\.\d{1,3})?)[ -]seconds?\b",
                         reason, re.I)
    cap = int(Fraction(duration[1]) * 1000) if duration else None
    return sorted({s for s in sources if s}), cap


def analyze_segments(delivery):
    """Analyze one cutoff-filtered delivery from EvidenceStore.

    Windows are half-open ranges with observed starts. Ordinary telemetry can
    cover only part of the ad. Infer a served cut only when the handoff or test
    says so and playback counts reconcile across a single contiguous window.
    Engagement can motivate an edit but cannot establish qualifying outcomes.
    """
    by_interval = {}
    for row in delivery.get("video_segments", []):
        if row["delivery_id"] != delivery["delivery_id"]:
            raise ValueError("Segment belongs to a different delivery")
        key = row["segment_start_ms"], row["segment_end_ms"]
        if key[0] < 0 or key[0] >= key[1]:
            raise ValueError("Invalid playback window")
        old = by_interval.get(key)
        if old is None or row["reported_on"] > old["reported_on"]:
            by_interval[key] = row

    windows, segments = [], []
    previous_end, previous_count = None, delivery.get("video_starts")
    continuous = True
    for (start, end), row in sorted(by_interval.items()):
        starts, finishes, clicks = row["playbacks_at_start"], row["playbacks_at_end"], row["cta_clicks"]
        if previous_end is not None and previous_end != start:
            continuous = False
        if previous_count is not None and previous_count != starts:
            continuous = False
        previous_end, previous_count = end, finishes
        if starts:
            if windows and start <= windows[-1][1]:
                windows[-1][1] = max(end, windows[-1][1])
            else:
                windows.append([start, end])
        segments.append({
            "source_id": row["segment_report_id"], "reported_on": row["reported_on"],
            "start_ms": start, "end_ms": end, "reference": f"{_timestamp(start)}–{_timestamp(end)}",
            "playbacks_at_start": starts, "playbacks_at_end": finishes, "cta_clicks": clicks,
            "cta_per_100_starts": _per_hundred(clicks, starts),
            "retention_pct": _per_hundred(finishes, starts),
        })

    context_ids, cap = _playback_context(delivery)
    basis = "measured_segments" if windows else "unavailable"
    duration = None
    if context_ids and len(windows) == 1 and continuous and all(s["playbacks_at_start"] for s in segments):
        basis = "delivery_playback"
        duration = windows[0][1] - windows[0][0]
    result = {
        "delivery_id": delivery["delivery_id"], "windows": windows, "window_basis": basis,
        "context_source_ids": context_ids, "segments": segments, "duration_ms": duration,
        "max_duration_ms": cap,
        "fits_duration": duration <= cap if cap is not None and duration is not None else None,
    }
    # Compare exact ratios. Repeated starts across segments are not distinct viewers.
    rates = [(s, Fraction(100 * s["cta_clicks"], s["playbacks_at_start"])) for s in segments
             if s["cta_per_100_starts"] is not None]
    if rates:
        best, high = max(rates, key=lambda pair: pair[1])
        result["peak_cta_source_id"] = best["source_id"]
        if rates[0][0] is segments[0] and len(rates) > 1:
            result["peak_minus_first_per_100_starts"] = float(round(high - rates[0][1], 2))
    return result
