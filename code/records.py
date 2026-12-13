"""UTF-8, one-record-per-line JSON traces and challenge CSV serialization."""
from decimal import Decimal, InvalidOperation
import csv
import json

from recommendation import FIELDS

csv.field_size_limit(16 * 1024 * 1024)


def compact(x):
    return json.dumps(x, allow_nan=False, ensure_ascii=False, separators=(",", ":"))


def unique_fields(pairs):
    out = {}
    for k, v in pairs:
        if k in out:
            raise ValueError(f"Repeated JSON field {k!r}")
        out[k] = v
    return out


def invalid_number(token):
    raise ValueError("Invalid JSON number " + token)


def decode(text):
    return json.loads(text, object_pairs_hook=unique_fields, parse_constant=invalid_number)


def checked_header(dataset):
    with (dataset / "output.csv").open(encoding="utf-8-sig", newline="") as f:
        header = next(csv.reader(f))
    if tuple(header) != FIELDS:
        raise ValueError("Input CSV header differs from the agent contract")
    return header


def read_traces(path):
    with path.open(encoding="utf-8") as stream:
        for n, line in enumerate(stream, 1):
            item = decode(line)
            if not isinstance(item, dict) or not isinstance(item.get("case_id"), str):
                raise ValueError(f"Missing trace ID at line {n}")
            yield item


def write_predictions(traces, output, header):
    """Render exactly what the agent returned. Never infer or amend a prediction here."""
    with output.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=header, lineterminator="\n")
        writer.writeheader()
        for t in read_traces(traces):
            row = t["recommendation"]
            if list(row) != header or row["case_id"] != t["case_id"]:
                raise ValueError("Invalid recommendation contract")
            writer.writerow({k:compact(v) if k.endswith("_json") else v for k,v in row.items()})


def read_predictions(path, header):
    payload = path.read_bytes()
    if b"\r" in payload or not payload.endswith(b"\n"):
        raise ValueError("Expected LF line endings")
    with path.open(encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f, strict=True)
        if reader.fieldnames != header:
            raise ValueError("Incorrect CSV header or column order")
        number = 1
        for number, row in enumerate(reader, 2):
            if reader.line_num != number or None in row or None in row.values():
                raise ValueError(f"Malformed or multiline CSV record {number}")
            for key, val in row.items():
                if key.endswith("_json"):
                    row[key] = decode(val)
                    if not isinstance(row[key],list) or not all(isinstance(x,dict) for x in row[key]):
                        raise ValueError(f"{key} must be an array of objects")
            try:
                left = Decimal(row["unallocated_budget_usd"])
            except InvalidOperation as error:
                raise ValueError("Invalid unspent budget") from error
            if not left.is_finite() or left < 0 or left != left.quantize(Decimal(".01")):
                raise ValueError("Invalid unspent budget")
            row["unallocated_budget_usd"] = float(left)
            yield row
        if number != payload.count(b"\n"):
            raise ValueError("Extra lines in CSV")


def keyed(records, requests, kind):
    found = {}
    for item in records:
        cid = item["case_id"]
        if cid not in requests or cid in found:
            raise ValueError(f"Unexpected or repeated {kind} ID {cid}")
        found[cid] = item
    missing = requests.keys() - found.keys()
    if missing:
        raise ValueError(f"Missing {len(missing)} {kind} records, including {min(missing)}")
    return found
