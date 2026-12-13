"""Account for actual per-request local model calls, not estimated tokenized file sizes."""
from collections import Counter
from records import read_traces
from evaluation.main import digest


def usage_report(traces, predictions):
    media, engines, apple, missing = Counter(), Counter(), Counter(), Counter()
    fallbacks = n = 0
    for trace in read_traces(traces):
        n += 1
        usage = trace["creative"]["usage"]
        media.update(usage)
        info = trace["plan"]["interpretation"]
        engines[info["engine"]] += 1
        fallbacks += int(bool(info["fallback_reason"]))
        u = info["usage"]
        apple["calls"] += u["calls"]
        for key in ("input_tokens", "output_tokens"):
            if u[key] is None:
                missing[key] += 1
            else:
                apple[key] += u[key]
    if not n:
        raise ValueError("Cannot account for an empty run")
    rows = [
        ("Xenova CLIP ViT-B/32, quantized ONNX text encoder", media["text_calls"], media["text_tokens"], 0),
        ("Xenova CLIP ViT-B/32, quantized ONNX image encoder", media["image_calls"], 0, 0),
        ("RapidOCR PP-OCRv4, local ONNX pipeline", media["ocr_calls"], 0, 0),
        ("Apple SystemLanguageModel.default, local planner", apple["calls"], apple["input_tokens"], apple["output_tokens"]),
    ]
    totals = tuple(sum(r[i] for r in rows) for i in range(1,4))
    tokens = totals[1] + totals[2]
    qualifier = "known " if missing else ""
    note = (f"Apple reported no input count for {missing['input_tokens']} calls and no output count for "
            f"{missing['output_tokens']} calls. Apple and overall token figures are lower bounds." if missing else
            "All invoked text encoders and language-model calls have recorded token counts.")
    lines = [
        "# Model usage and cost",
        "",
        f"This run generated {n} predictions. The portable lexical planner handled {engines['lexical']} "
        f"and Apple handled {engines['apple']}. Planner fallbacks numbered {fallbacks}.",
        "",
        "| Local provider and model | Calls | Input tokens | Output tokens | Total tokens | Estimated API cost |",
        "| --- | ---: | ---: | ---: | ---: | ---: |",
    ]
    for name,calls,inputs,outputs in rows+[("Overall",*totals)]:
        lines.append(f"| {name} | {calls:,} | {inputs:,} | {outputs:,} | {inputs+outputs:,} | $0.00 |")
    lines.extend([
        "",
        f"**{tokens:,} {qualifier}tokens in total**, averaging **{tokens/n:.2f} per request**. "
        "Estimated external model charges were **$0.00 total** and **$0.00 per request**. "
        "All inference ran locally. This excludes hardware, electricity and setup costs.",
        "",
        f"Media processing opened {media['assets']} unique asset paths, reused {media['cache_hits']} "
        f"cached observations and encoded {media['frames_encoded']} new images or video frames.",
        "",
        "CLIP text tokens are the lengths of actual tokenizer ID arrays passed to ONNX after truncation. "
        "Repeated queries reuse embeddings. Image encoders return vectors and OCR returns text from pixels. "
        "Neither has a language-token meter. Zero denotes no language tokens for these operations. "
        "One OCR invocation per image counts the full detection, direction and recognition pipeline once. "
        "The lexical planner has no model calls. " + note,
        "",
        "Only this scored inference run is included. Development runs, sample evaluation, tests, model "
        "downloads and optional model comparisons are excluded. Cache hits and planner choice affect usage.",
        "",
        f"Traces SHA-256 {digest(traces)}",
        "",
        f"Predictions SHA-256 {digest(predictions)}",
    ])
    return "\n".join(lines)+"\n"
