# Campaign decisions from local evidence

The agent reads the client request, retrieves dated reports and local media, compares eligible placements, and prepares a rollout. It can reserve a permitted creative edit or propose an experiment. The evaluator checks each stage and the written CSV. Nothing in this project uploads results.

## Reproduce the scored run

Extract the contents of the code archive into a folder called `code` next to the supplied `dataset` folder. The solution files sit directly at the root of the ZIP. These commands run from the parent of `code` and `dataset`. The tested environment uses Python 3.11 and CPU inference.

```sh
python3.11 -m venv .ad-media/venv
. .ad-media/venv/bin/activate
python -m pip install -r code/requirements.txt
python -B code/vision.py --fetch
```

Once the environment is ready, this single command regenerates the CSV, traces and reports.

```sh
python -B code/run.py --dataset dataset --engine lexical --output output.csv
```

The same command works with an extracted folder of a different name if you adjust the path to `run.py`. Use `--reports PATH` to put a comparison run in a separate directory. Each successful run replaces the selected generated outputs. The input dataset is read-only. A failed case prevents the batch from publishing a new CSV.

### Files from the same run

| File | Contents |
| --- | --- |
| `output.csv` | One UTF-8 record per scored request, using the exact template header and compact JSON arrays |
| `code/evaluation/scored_traces.jsonl` | Per-request retrieval fingerprints, selected sources, plan, media observations, calculations, comparisons, recommendation and usage |
| `code/evaluation/evaluation.md` | One verdict and supporting checks per scored request, plus trace and prediction hashes |
| `code/evaluation/usage_report.md` | Calls, token counts and estimated charges for the run that wrote the CSV |

The public entry point is `agent.solve(store, media, model, request)`. The batch runner shares an evidence store, interpreter and local media index across requests. The scoreable answer is the returned `recommendation`. The CSV writer serializes those fields directly. The solver never opens the worked answers. The scoring run uses the portable text planner with local CLIP and RapidOCR. Change the planner to `--engine auto` for optional Apple inference. The planner selects investigation priorities and influences which text and frames are cited. Explicit client terms, dated performance and placement checks control spending. Numeric scoring and the final writing stage use rules.

The default scored run uses no paid service or API key. Model downloads require network access at setup. For the original uncached reference run the model directory was prepared with `--fetch` and no observation cache. An existing cache reduces model calls. To reproduce cold accounting, set `AD_MEDIA_HOME` to a fresh directory before fetching the weights and running the agent. Keep it set through the evaluation. Media decoding, inference libraries and operating systems can change borderline frame selections. Apple model availability and replies vary. The portable planner is the default for the scored batch so it can also run on machines without Apple Intelligence.

## Evaluate and challenge the agent

Run the following in the same activated environment after generating the CSV. The first command independently evaluates the saved run and writes a separate report. The second command injects controlled errors into in-memory copies. Neither changes the CSV.

```sh
python -B code/evaluation/main.py --dataset dataset --traces code/evaluation/scored_traces.jsonl --predictions output.csv --report .ad-media/recheck.md
python -B code/evaluation/stress.py --dataset dataset --traces code/evaluation/scored_traces.jsonl
python -B code/main.py --decide --sample --check --engine lexical --json > .ad-media/worked.jsonl
python -B code/evaluation/main.py --dataset dataset --sample --traces .ad-media/worked.jsonl --report .ad-media/worked.md
python -B -m unittest discover -s code/tests
```

- `check_evidence.py` independently scans each SQLite table, reconstructs the dated rows and correct brief, and compares their hashes with the retrieved bundle and selected report IDs. The evaluator verifies the available evidence again from the original inputs.
- `check_metrics.py` recomputes results at each ad and scope using decimal arithmetic. It checks settlement status, signed terms, missing values, available capacity, forecasts and thresholds. `check_creative.py` reopens local media and checks the inspected frames and copy. `check_claims.py` tests the supporting quotes, windows and benchmark eligibility.
- `check_arms.py` and `check_comparisons.py` verify comparison assignment, pooled results, constraints on attribution, switch rules and proposed-test costs or timing. `check_decisions.py` reconciles the budget. `check_objective.py` independently checks optimality using an upper bound on attainable returns under the observed yields, or full enumeration of quoted choices. It shares the free-text terms parser and uses the creative approvals checked above.
- `check_recommendations.py` checks the fields, IDs and consistency of the plan. The overall evaluator also compares the actual serialized CSV with the trace and replays the written recommendation as an integrity check. Missing or duplicate cases fail the batch. The sample mode additionally checks the published examples.
- `stress.py` simulates missing records, incorrect metrics, fabricated citations, incomplete trials, click-only test criteria and a lower-yield allocation that still balances. Passing these checks does not establish the accuracy of unseen answers or guarantee real-world results.

## Inspect an individual decision

Use the prepared environment if it already exists.

```sh
.ad-media/venv/bin/python -B code/main.py --recommend --sample --case case_32
.ad-media/venv/bin/python -B code/main.py --recommend --case case_394
.ad-media/venv/bin/python -B code/main.py --decide --sample --case case_01 --json
```

The initial setup downloads Python packages and the pinned [quantized CLIP model](https://huggingface.co/Xenova/clip-vit-base-patch32/tree/6b7c523703ae26e39be4b03774966f8571c7f523). Each CLIP file is verified by SHA-256. RapidOCR supplies its own models. The local decision pipeline sends no campaign files to a model service. No API key is needed. Keep the virtual environment, models and cached observations outside code.zip. Set `AD_MEDIA_HOME` to use an alternative local cache. Set `AD_DATASET` for tests with an external dataset. For CLI commands pass `--dataset PATH` when needed.

`--engine auto` probes the Apple planner and automatically switches to the lexical planner on unsupported machines or a failed start. `--engine apple` requires successful model startup. Declined or invalid individual replies fall back to a validated lexical plan, with a reason in the trace. `--engine lexical` skips the language model. All three use CLIP and OCR during media review. A missing model or dependency stops that review with a setup error. Use `--decide --numeric-only` for an explicit baseline that leaves media-dependent spend on hold.

## Retrieve campaign evidence

This first stage reads the brief, placements, reports and creative catalog for a request. It requires Python 3.9 or newer and uses only the standard library. Run from the repository root.

## Try a sample

```sh
python3 code/main.py --sample --case case_01
python3 code/main.py --sample --case case_01 --json
```

The short view shows each delivery and the latest available counts. The JSON view includes original IDs, both arms of published comparisons, the ad copy, ordered media paths, video segment metrics, scope caps and published revisions. Use `--peers` to add an independent list of peer records. Omit `--sample` for a scored request. Use `--dataset PATH` if the input folder lives elsewhere.

## How to trace a decision

1. Look up the brief by `campaign_id`. The request supplies the current budget and cutoff.
2. Find the scopes belonging to this `case_id`, then find the deliveries for each scope. An excluded market can still explain why an attractive result cannot be booked.
3. Match reports by `delivery_id`. A report can only inform this decision when its publication date is on or before `as_of`. The latest matching outcome and secondary report are easy to access alongside their histories. A missing report is null. A pending report may specify a future settlement date with no count. A measured zero remains zero.
4. Inspect `current_limit` for the latest effective clearance. Multiple deliveries with the same ad and scope share one limit. Never add repeated copies of that limit. Scope eligibility alone does not authorize spending.
5. Look up the ad by `ad_id`. A text-only creative has an empty media list. For carousels, retain the order of all images. A peer can suggest a test, but cannot receive the client's budget.

## Check the data

```sh
python3 code/main.py --check --peers
python3 code/main.py --check --sample --peers
python3 -B -m unittest discover -s code/tests -v
```

The tests compare retrieved records against separate full-table scans for both splits. They check media headers and report dates without loading worked answers. Without a stage flag the CLI prints retrieved evidence only.

## Python tools

```python
from retrieval import EvidenceStore, read_requests

with EvidenceStore("dataset") as store:
    for request in read_requests("dataset", samples=True):
        evidence = store.retrieve(request)
        print(request["case_id"], len(evidence["deliveries"]))
```

Run the snippet with `code/` on the Python import path. Use `store.peer_evidence(request, delivery_id)` for a particular peer extract and `store.media_file(relative_path)` to open a catalog asset from the media directory.

## Interpret the client's request

Run these commands in the repository root.

```sh
python3 -B code/main.py --plan --sample --case case_01
python3 -B code/main.py --plan --case case_36 --json
```

The default planner uses Apple's on-device SystemLanguageModel on an Apple silicon Mac with macOS 27, the matching Swift command line tools and an available local model. The Swift adapter compiles into a temporary directory. It uses no API key. Each request starts a fresh session. For a portable Python-only comparison, add `--engine lexical`. This alternative ranks operations by vocabulary overlap and inverse document frequency. It does not call a language model.

The JSON plan separates five concerns.

- `contract` preserves the budget, dates, objective, success event and protected metric exactly as supplied.
- `interpretation` contains an exact client sentence, the priority analysis and a proposed question. The generated question guides retrieval only. It is never evidence. The model chooses from a constrained menu. Its output can vary across OS and model versions.
- `operations` puts the selected analysis first and retains required checks from the request and available evidence.
- `start_with` ranks up to five records for the chosen question. Always use the full evidence bundle for a decision.
- `evidence` lists client and peer IDs separately and groups experimental arms, pending dates, missing metrics and unresolved references. The latest published record can require further review when the question specifies a different authority or measurement window.

The planner cannot authorize spend. If the model declines a request or supplies an invalid selection, the plan retains a reason and uses the lexical method for that request. A model startup failure is reported explicitly. Usage records distinguish skipped calls from failed attempts where token counts are unknown. The on-device API has no per-call charge.

### Compare the investigation with worked examples

```sh
python3 -B code/main.py --sample --check --plan --json | python3 -B code/evaluation/check_planning.py
```

This runs the 37 sample cases with the model. Add `--engine lexical` to the first command for the baseline. Only the separate checker opens the worked answers. It verifies exact client terms, quote provenance and coverage of four kinds of analysis. An extra inspection can be useful even if no edit is ultimately recommended. This check cannot establish whether the final allocation, metrics or creative conclusions are correct.

## Check media and placement approval

- `vision.py` reads the local assets, samples videos roughly every half second for the first 12 seconds and every second thereafter, and caches image embeddings and OCR with coordinates by content hash. Text queries are encoded using CLIP. Cached observations contain no request answers. Usage counters distinguish fresh model calls from cache hits.
- `segments.py` keeps times relative to the original media file. A signed handoff or test record and continuous playback evidence are required to infer a served window. Intervals include their start and exclude their end. Segment engagement can motivate an edit. The primary outcome still determines budget performance.
- `creative.py` checks the placement conditions, visible details, ordered cards, script, caption and button. In `creative.deliveries`, inspect `reference`, `screen_evidence`, `playback`, `reasons` and the source ID. `required_edits` records a permitted crop that must be applied before spending. An ordinary delivery with no placement restriction has a null creative approval and `requires_review=false`.
- The rank combines text-image cosine similarity, a contrast for excluded concepts, OCR and copy overlap, and specific script, geometry, duration and format checks. The score is relative. The 0.005 tie margin and 0.15 weak visual match floor are heuristics. Fast cuts, text recognition errors, translated copy and unfamiliar wording may need manual review. An unverified required cut or an inconclusive match blocks funding. Audio is not analyzed.
- `creative.comparisons` checks both arms for observed differences in body copy, CTA, media content and verified cuts. Multiple changes prevent attributing a result to one edit. This part describes what changed. Causal claims also need assignment, held-fixed conditions and the outcome data.

## Compute a provisional rollout

Activate the media environment before running the commands below. The CLI shows allocations, the evidence for each creative and reasons for exclusions.

```sh
python3 -B code/main.py --decide --sample --case case_01
python3 -B code/main.py --decide --case case_36 --json
```

The JSON includes the investigation plan, allocations, remaining budget, metrics, source IDs, exclusions and applicable test or booking forecasts. The integrated trace also includes a `recommendation` object with the eight fields of the challenge contract.

### How the engine decides

1. `metrics.py` matches the client's qualifying event and secondary metric, preserves pending values, and uses exact ratios for eligibility before rounding for display. A zero outcome count makes cost per outcome undefined. A reported zero for the protected event is valid when its denominator is positive.
2. `decision.py` treats each ad and scope as one opportunity. It applies current caps, eligibility, maturity, minimum counts and any required creative review. A missing scope cap leaves the request budget in force. A zero cap closes the scope. The optional `creative_reviews` input maps a pair of scope and ad IDs to an evidence-backed approval or rejection. Requests that depend on unverified assets stay on hold.
3. `optimizer.py` uses integer cents. For divisible spending, the expected yield per dollar is assumed constant up to the supported caps. The solver maximizes projected outcomes or positive net contribution. It can move money between placements to honor shared limits. For whole quotes, it compares only affordable complete alternatives. Fixed bundles use their stated forecasts and overlap restrictions.
4. `experiment_costs.py` checks the price of both arms plus any setup charge against the remaining budget. It checks sample size and settlement dates when quoted. A proposed test does not reduce the unallocated rollout balance.

Special terms in free text are interpreted for the supplied booking, threshold, audit and pricing formats. Unfamiliar wording may require additional review. A forecast remains an estimate, and an affordable placement still needs any required creative clearance.

### Check the numbers

```sh
python3 -B code/main.py --decide --sample --check --engine lexical --json | python3 -B code/evaluation/check_decisions.py --sample
python3 -B code/main.py --decide --check --engine lexical --json | python3 -B code/evaluation/check_decisions.py
python3 -B -m unittest discover -s code/tests -v
```

The sample checker compares placement amounts, unallocated balances and the published primary and secondary metric fields by ID, independent of row order. The scored check validates coverage, budget reconciliation, recorded spending limits and protected rates. These checks cannot establish the optimal answers to the unlabelled requests. The tests also compare the flow solver with exhaustive enumeration on small synthetic budgets.

### Audit integrated traces

```sh
. .ad-media/venv/bin/activate
python -B code/main.py --decide --check --engine lexical --json > .ad-media/run.jsonl
python -B code/evaluation/check_decisions.py < .ad-media/run.jsonl
python -B code/evaluation/check_creative.py < .ad-media/run.jsonl
python -B code/evaluation/check_comparisons.py < .ad-media/run.jsonl
python -B code/evaluation/check_recommendations.py < .ad-media/run.jsonl
python -B -m unittest discover -s code/tests -v
```

For worked examples, add `--sample` to the agent and all four checker commands. The creative checker independently reopens the catalog and hashes the local assets. It checks card order, citation timestamps, OCR excerpts against cached observations, comparison membership, crop requirements and funding decisions. It cannot prove that CLIP or OCR understood every frame. Real-media integration tests require the installed dependencies and models. Without them those tests are skipped.

## Compare the delivered ads and plan the next test

An integrated `--decide` trace now includes `comparisons`. Use the same environment as for media inspection. The numeric baseline deliberately skips this stage.

```sh
.ad-media/venv/bin/python -B code/main.py --decide --sample --case case_32
.ad-media/venv/bin/python -B code/main.py --decide --case case_433
.ad-media/venv/bin/python -B code/main.py --decide --case case_459 --json
```

- For completed tests, `comparisons.py` rebuilds the recorded arms. Each arm shows delivery IDs, a breakdown, report IDs, spend, qualifying outcomes, its primary result and the counts behind the secondary metric. Read `differences` as the second arm minus the first in sorted arm ID order. Relative changes name their baseline. Count lift uses equal spend. No formal significance test is implied.
- `design_evidence.py` checks overlap, assignment, language settings, copy, CTA, media, delivery windows, destinations and other controls. Look for `claim_type`, `scope_of_claim` and `limitations`. A single observed change still needs credible assignment and mature evidence. Compare the entire package if more than one feature changed. Separate incompatible deliveries and wait for unverified results.
- `proposals.py` defines two future versions, one change, fixed conditions, assignment and a rule for switching. A source line is a quotation from the base ad. The proposed change is new. Local CLIP text embeddings select relevant control text where several lines are available. A video suggestion can also cite the measured opening and a later segment. Clicks help choose the hypothesis. Qualifying outcomes and the protected rate determine whether to adopt it.
- `experiment_costs.py` prices the test after rollout. For a choice of slots, inspect every entry under `options`. A null `selected_slot` defers the test even if one slot would fit the budget alone. Dates written as a month and day use the cutoff year. An omitted date does not establish an on-time readout.

### Run comparison checks

```sh
. .ad-media/venv/bin/activate
python -B code/main.py --decide --check --sample --engine lexical --json > .ad-media/examples.jsonl
python -B code/evaluation/check_comparisons.py --sample < .ad-media/examples.jsonl
python -B code/main.py --decide --check --engine lexical --json > .ad-media/run.jsonl
python -B code/evaluation/check_comparisons.py < .ad-media/run.jsonl
```

The checker independently reconstructs arm arithmetic and membership from the retrieved reports. It checks control eligibility, source excerpts, proposed decision rules, costs, and timing. For worked examples it also checks comparison coverage, recorded arm IDs and available price fields. Human review is still appropriate for copy quality, unseen assignment language and visual interpretation. The output remains a development trace.

## Read a client recommendation

```sh
. .ad-media/venv/bin/activate
python -B code/main.py --recommend --case case_470
python -B code/main.py --recommend --case case_638 --json
python -B code/main.py --recommend --check --engine lexical --json > .ad-media/plans.jsonl
```

The short view reports the allocation, the constraint that matters, any edits or tests and the balance. With `--json`, each line holds one plan. The five fields ending in `_json` contain arrays of objects. Leave them as arrays until writing the CSV. Only the full `--decide --json` trace contains the inputs required by the development checkers.

- `recommendation.py` assembles the eight fields from the same trace. It preserves each allocation and checks the total in decimal dollars. A proposed experiment is separate from approved spend.
- `narrative.py` and `diagnostics.py` turn verified quantities into a written explanation. Read past performance and booking forecasts separately. A projected loss may explain why a whole reservation was declined.
- `creative_advice.py` connects an edit to its ad, frame, card or text and identifies mandatory crops. `peer_advice.py` separates earlier client results and competitor references. A peer can inform a benchmark or an idea without qualifying for rollout.
- `sources.py` links the plan to request, placement, report, creative and comparison IDs available by the cutoff. `evaluation/check_recommendations.py` independently checks the field order, cited IDs, metric and budget preservation, crop instructions and coverage. It uses the provided CSV header and reads worked answers only in sample mode.

Interpretation can use the local Apple model. CLIP and OCR support creative review on either planner. The writing stage formats verified facts using rules. These checks cannot certify every sentence, subjective creative judgment or unseen answer.
