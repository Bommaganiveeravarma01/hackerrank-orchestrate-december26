"""Generate the scored CSV, per-case trace, independent evaluation and usage from one run."""
import argparse
from pathlib import Path
import os
import tempfile

from agent import solve
from evaluation.main import evaluate, summarize
from evaluation.usage import usage_report
from model import Interpreter
from records import checked_header, compact, write_predictions
from retrieval import EvidenceStore, read_requests
from vision import MediaIndex

HERE = Path(__file__).resolve().parent


def publish(src, dest):
    """Replace one generated file only after its complete contents have been written."""
    dest.parent.mkdir(exist_ok=True, parents=True)
    with tempfile.NamedTemporaryFile(dir=dest.parent, delete=False) as tmp:
        tmp.write(src.read_bytes())
    os.replace(tmp.name, dest)


def run(dataset, output, reports, engine):
    dataset, output, reports = (Path(p).resolve() for p in (dataset, output, reports))
    if output.is_relative_to(dataset) or reports.is_relative_to(dataset) or output.suffix.lower() != ".csv":
        raise ValueError("Keep generated CSV and evaluation files outside the supplied dataset")
    header = checked_header(dataset)
    with tempfile.TemporaryDirectory(prefix="campaign-run-") as temp:
        work = Path(temp)
        traces = work/"scored_traces.jsonl"
        csv_path = work/"output.csv"
        report = work/"evaluation.md"
        usage = work/"usage_report.md"
        index = MediaIndex()
        with EvidenceStore(dataset) as store, Interpreter(engine) as model, traces.open(
                "w", encoding="utf-8", newline="\n") as stream:
            for i, request in enumerate(read_requests(dataset), 1):
                t = solve(store, index, model, request)
                stream.write(compact(t)+"\n")
                if i % 50 == 0:
                    print(f"Processed {i} requests", flush=True)
        write_predictions(traces, csv_path, header)
        results = evaluate(dataset, traces, predictions=csv_path, report=report)
        if summarize(results):
            for file in (report, traces):
                publish(file, reports/"failed-run"/file.name)
            raise ValueError("Evaluation failed. Inspect the failed-run folder before regenerating.")
        usage.write_text(usage_report(traces, csv_path), encoding="utf-8")
        for file in (traces, report, usage):
            publish(file, reports/file.name)
        publish(csv_path, output)
        print(f"Wrote {len(results)} rows to {output} and evaluation files to {reports}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, default=HERE.parent/"dataset")
    parser.add_argument("--output", type=Path, default=Path("output.csv"))
    parser.add_argument("--reports", type=Path, default=HERE/"evaluation")
    parser.add_argument("--engine", choices=("lexical","auto","apple"), default="lexical")
    run(**vars(parser.parse_args()))


if __name__ == "__main__":
    main()
