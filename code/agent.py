"""Public single-request API shared by the CLI, batch runner and evaluator."""
from hashlib import sha256
import json

from creative import assess
from planning import investigate, load_evidence
from recommendation import recommend


def receipt(bundle):
    """Record the inputs the agent actually saw without copying tables into the trace."""
    encoded = json.dumps(bundle, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                         allow_nan=False).encode("utf-8")
    return {
        "brief": bundle["brief"]["path"],
        "brief_sha256": sha256(bundle["brief"]["text"].encode("utf-8")).hexdigest(),
        "bundle_sha256": sha256(encoded).hexdigest(),
        "scopes": [s["scope_id"] for s in bundle["scopes"]],
        "cutoff": bundle["request"]["as_of"],
    }


def solve(store, media, model, request):
    """Run the complete agent. Return the prediction together with its audit trail."""
    bundle = load_evidence(store, request)
    sources = receipt(bundle)
    plan = investigate(bundle, model)
    result = assess(store, media, bundle, plan)
    result["plan"] = plan
    result["retrieval"] = sources
    result["recommendation"] = recommend(bundle, result)
    return result
