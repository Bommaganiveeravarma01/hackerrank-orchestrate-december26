"""Read the JSONL sample plans on stdin. This checks task coverage, not final decisions."""
import argparse
import csv
import json
import sys
from collections import Counter
from pathlib import Path


def rows(path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        return {row["case_id"]: row for row in csv.DictReader(f)}


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--dataset", type=Path, default=Path(__file__).resolve().parents[2] / "dataset")
    args = cli.parse_args()
    questions = rows(args.dataset / "sample_marketing_requests.csv")
    examples = rows(args.dataset / "sample_output.csv")
    seen = set()
    engines = Counter()
    hits, misses, extra = Counter(), Counter(), Counter()
    for line in sys.stdin:
        plan = json.loads(line)
        cid = plan["case_id"]
        if cid in seen or cid not in questions:
            raise ValueError(f"Duplicate or unexpected sample case {cid}")
        seen.add(cid)
        request = questions[cid]
        selection = plan["interpretation"]
        engines[selection["engine"]] += 1
        if not selection["focus"] or selection["focus"] not in request["question"]:
            raise ValueError(f"Invalid focus for {cid}")
        for field in request.keys() - {"case_id", "question"}:
            if request[field] != plan["contract"][field]:
                raise ValueError(f"Changed {field} in {cid}")
        comparisons = json.loads(examples[cid]["comparisons_json"])
        needs = {
            "experiment": any(c["status"] == "analyzed" for c in comparisons),
            "design": any(c["status"] == "proposed" for c in comparisons),
            "feasibility": any("estimated_cost_usd" in c for c in comparisons),
            "creative": bool(json.loads(examples[cid]["creative_recommendations_json"])),
        }
        operations = {op["name"] for op in plan["operations"]}
        for key, needed in needs.items():
            if needed:
                (hits if key in operations else misses)[key] += 1
            elif key in operations:
                extra[key] += 1
    if seen != set(questions):
        raise ValueError(f"Missing {len(set(questions) - seen)} samples")
    print(f"Verified {len(seen)} request contracts and quotes. Engines: {dict(engines)}")
    for key in ("experiment", "design", "feasibility", "creative"):
        print(f"{key}: {hits[key]} of {hits[key] + misses[key]} covered, {extra[key]} additional checks")
    if misses:
        sys.exit("Review missed analyses.")


if __name__ == "__main__":
    main()
