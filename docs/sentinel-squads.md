# Sentinel error squads

On the **go** path of `erroroadrunner run` (escalation on failure), JUnit failures are broken down into machine-readable **records**, and parallel **squads** gather extra clues. No network is used by default.

For saved CI evidence, the same controller is available without a wrapped
command:

```bash
erroroadrunner squad --junit reports/junit.xml --offline \
  --format short --report-json reports/investigation.json
```

At least one saved input is required: repeat `--junit` for matrix variants, or supply `--actions-log PATH` alone or alongside JUnit. This allows setup failures before test execution to reach the same read-only investigation and handoff. The Actions log must be readable, nonempty and within the existing text reader limit; no synthetic JUnit is produced.
The report is printed by default; `--report-json` and `--summary` also work.
This command returns `0` after completed analysis, even for failing tests, and
`2` for invalid arguments or unverifiable JUnit input. The report uses
`mode: "evidence"` and empty command fields. It does not rerun the failed test.
The `run` command keeps its original child/signal exit policy.

## Checkpoint evidence

`erroroadrunner squad --follow-main-audit PATH --offline --report-json REPORT`
accepts the existing parent follow-main/1 audit alone or with JUnit/Actions
logs. The optional checkpoint observation distinguishes failed checks,
unobserved check outcomes, and failures before or after a check. It preserves
the observed check commit/tree IDs, exit codes and elapsed times; conflict phase
is separate. Missing history is unknown, not a successful test. When a saved
candidate JUnit carries NagoyAction's `checkout_scope` receipt
(`nagoyaction-checkout-scope-report/1` in system-out), it is bound to the last
recorded check: its scope commit, run and attempt must match, and a receipt for
another commit or a superseded check is rejected. A failed check is then split
into a candidate test failure, `dependency_scope_mismatch` or
`dependency_observation_missing`; ordinary main JUnit carries no receipt and
leaves `checkout_scope` null. It does not verify the receipt's origin or
authorize a retry, cache reuse, or publication. No new executor or workflow is
involved.

## Pipeline boundary evidence

`erroroadrunner squad --pipeline-receipt PATH --offline --report-json REPORT`
accepts the NagoyAction collect JSONL emitted by merged #130, alone or with
other saved evidence. It pairs start and terminal records per run ID and
keeps failed, blocked, completed, dry-run and outcome-unobserved steps
distinct. For a failed or unobserved boundary it retains the previous/next
observed sequence and the declared prerequisite sequence IDs, without
treating adjacency as dependency. A timeout has a wrapper exit, not an
invented child exit. Multiple attempts are never folded into one success.
Missing start, duplicate sequence, inconsistent outcome or truncated input
fails closed. A start with no terminal record is an unknown outcome.
This is bounded read-only observation, not verification of run provenance,
plan completeness, side effects or permission to restore/retry. No raw
command arguments are projected. The input file may not be a report destination.
Structured evidence is decoded as strict UTF-8 without terminal-control
filtering before identity matching. JSONL records are separated by LF (CRLF
is accepted); Unicode separators inside a JSON string remain data. Invalid
UTF-8 is rejected, so altered bytes cannot silently become matching commands.

Add `--pipeline-plan PATH` with the corresponding NagoyAction `show --json`
output to match each raw receipt identity, command, needs and timeout against
the declared plan. A missing tail is `evidence_missing`, unlike a started
boundary without a terminal (`outcome_unobserved`) or an explicitly skipped
step. Interior gaps and contradictions remain rejected. Plan coverage means
structural completeness only; it is not proof of origin or execution success.
`errlib.squad.project_pipeline_run` accepts a plan-matched run and explicit
ONTO Graph/conformance and ascii_artist make_figure callables: dependency
edges are declared needs, while timeout-wide blocking remains an annotation.
The existing CI and follow-main candidate checks share the explicit
`ci_test_runner.py pytest --prepare-providers` entry, staging the same pinned
sparse provider checkouts only for the full suite and recording their actual
commits; no second scheduler or renderer is added. After the suite, `ci_test_runner.py
role-report` stages the same pins and hands the suite's own `run --facts-json`
observation, which carries the propositions declared on the `run` step, to
NagoyAction `role-report --report` on stdin (the report file and the one 🎭 log line are NagoyAction's);
conditions stay with PythDRagoras and the gate with NagoyAction. For local cross-repository
tests, set `PIPELINE_PROVIDER_ROOT` to a directory containing the five clean
checkouts listed in `tests/test_collect_integration.py`.

The existing CI job retains a separate `collect-evidence-py*` artifact for
the controlled regression only (14 days). It contains the original TOML,
producer show JSON and append-only JSONL, observed process exits, the
pipeline observation section, ONTO/figure projections and HTML fragments.
The intentionally incomplete first-line receipt is separately named
`receipt-prefix.jsonl`; it is not a producer failure or a replacement for
the original. The manifest records file sizes/SHA-256, provider commits and
GitHub context and is written only after the regression assertions pass.
Partial artifacts without that manifest are not passing evidence. The
manifest does not authenticate production runs. Never archive arbitrary
production command arguments through this test-only path. JUnit retains its
existing separate artifact contract. For a local run,
`PIPELINE_EVIDENCE_DIR` optionally names a new directory to retain the
same controlled evidence.

## Evaluated role-test handoff

`erroroadrunner squad --role-test-report PATH --role-test-scope SCOPE
--role-test-plan-sha256 SHA256 --offline --report-json REPORT` receives the
existing `nagoyaction-role-test-report/1` emitted by
`nagoyalib.role_tests.role_test_report`. Supply the expected attempt scope and
definition SHA-256 from the calling CI's declaration, independently of the
received report. All three options are required together. A different attempt
or definition is rejected before a report or summary is written.

The optional `role_test_observation` section contains the received producer
report in `report`. PythDRagoras owns scalar comparisons, ONTO execution
conformance, SakAnalytics statistics and NagoyAction the required/optional
gate. Err-o-RoadRunner checks the receiving contract and retains those results
without evaluating conditions, aggregating propositions or recalculating rates.
The existing output redaction still applies; input bytes remain unchanged.

Keep `evaluations.condition_result`, eligible `evaluations.verdict`,
`propositions`, `roles`, `status_counts` and `gate` distinct. A false required
proposition can produce `gate: failed` with every execution passed. A failed
or timed-out required execution can produce the same gate with an unknown
verdict. An optional false, unknown or failed check can coexist with
`gate: passed`; the receiver does not replace the producer's decision.
`accepted_test_ids` is the producer's final evidence eligibility list, after
duplicate/prerequisite handling. Status counts describe observed rows before
ID reconciliation, not unique tests. For individual timeout/block reasons,
supply the original execution receipts separately; the aggregated role report
does not establish a per-test execution history.

The receiver rejects non-Boolean truth values, duplicate JSON object keys,
duplicate/unknown evaluation identities, missing declared evaluations,
verdicts inconsistent with accepted IDs and nonfinite JSON values.
Scope/hash equality establishes matching declarations, not authenticity:
`provenance_verified` and `rerun_performed` remain false. A successfully
received report returns CLI exit 0 even when its producer gate is failed or
incomplete; invalid input returns 2. The gate remains available in the JSON
for the caller's declared routing policy.

The existing collect regression also passes reports from actual ONTO,
PythDRagoras, SakAnalytics and NagoyAction code through this receiver. Its
controlled observations are explicit fixtures, not production measurements.
The `role-handoff` subdirectory of the existing evidence artifact retains the
producer reports, received projections and provider commit identities.

## Purpose

- Keep per-testcase failures (`error_type`, message, `signature`, `test_id`, `source_file` / line from the traceback), and merge multiple JUnit files (e.g. `py3.11` … `py3.15`) as **variants**.
- Keep `--group-by error_type` from collapsing into `JUnitFailure` (records take priority over the older triage-line normalization).
- Put hypotheses from code, history, and (optionally) the web into `hypotheses` and `fix_candidates.source_squads`.

## CLI

| Flag | Default | Description |
|--------|------|------|
| `--squads` | `code,history` | Comma-separated `web,code,history`, `all`, or `none` |
| `--squad-timeout` | `10` | Limit per squad (seconds) |
| `--squad-budget` | `30` | Overall wall-clock budget (seconds) |
| `--squad-workers` | `3` | Number of `ThreadPoolExecutor` workers |
| `--offline` | off | Skip the web squad (no network) |
| `--corpus` | Auto if the repository has `tests/fixtures/junit_corpus` | JUnit corpus directory (repeatable). **Used only for the history squad's signature index** (not included in the current failure `records`) |
| `--web-endpoint` | GitHub Search API | URL prefix allowlist for the web squad (repeatable) |
| `--project-root` | `.` | Root for the code squad and contamination checks |

The **web squad** runs only when `--squads` includes `web` and `--offline` is not set.

## Squad return value

Each squad never lets an exception escape and returns this shape:

```json
{
  "name": "code",
  "status": "ok",
  "elapsed_ms": 120,
  "findings": [],
  "hypotheses": []
}
```

`status` is `ok` / `timeout` / `error` / `skipped`. The process exit code is not changed.

### code

- Locate the test file from `test_id` and read a few lines around the failing line.
- List imports with `ast` and put unresolved ones in `unresolved_imports`.
- Detect `sys.path.insert` / `sys.modules` changes in `tests` / `conftest`.

### history

- `skipped` when there is no `.git`.
- `git log -n20` and `git blame -L` (porcelain) per failing file.
- Match the first and last appearance of the same `signature` in the `--corpus` XML, and may add a **flaky** marker based on pass/fail of sibling variants.

### web

- Build a search query from `error_type`, the normalized message, and the guessed framework, and always output `queries[]`.
- Only `https://api.github.com/search/issues` by default. Results are `{title, url, score}`, at most 5. Paths and tokens are stripped with `errlib.junit_redact.redact_text`.

## Hypothesis merging

- Identical `summary` values across squads are combined, with `source_squads` unioned.
- `merge_squad_hypotheses` runs **HYPOTHESIS_RULES** over `records` in addition to the `hypotheses` returned by squads, and merges results by the same `summary` key (parallel agents only append rules to the end of the list).
- **import-path contamination** (H1): `rule_import_cascade` — when there are several `ModuleNotFoundError` / `AttributeError` for short module names that exist in the repository, list the test IDs in `explains` as a root-cause candidate.
- **stale installed metadata or env override**: `rule_stale_package_metadata` — when parametrized cases of the same test function split `assert_left` into several values and the name or message mentions version / metadata / pyproject.
- **matrix-invariant failure** (M line): `rule_matrix_invariance` — classify as `invariant` (repository content or logic suspected) when every matrix cell has the same failure, `os-specific` when only some OSes fail, and `python-specific` when only some Pythons fail. Matrix hypotheses appear in the report even with `--squads none`.

## Extension points (`errlib/squad.py`)

Parallel agents **append functions to the end of the existing lists**. Do not insert at the front or replace existing entries (where order matters, see the table).

| List | Caller | Signature | Return value | Order |
|--------|------------|------------|--------|------|
| `EXCEPTION_PARSERS` | `_exception_type` | `(message: str, blob: str, first_line: str) -> str \| None` | Exception type name, `None` if undetermined | The first parser to succeed wins. `Unknown` if all return `None`. |
| `RECORD_FIELD_PARSERS` | `parse_junit_failure_records` | `(message: str, blob: str, first_line: str) -> dict \| None` | Optional fields merged into the record (e.g. overriding `error_type`, `expected_exception`). `None` if undetermined | Each parser's dict is applied with `update` in order. An `error_type` key takes priority over `_exception_type` when building. |
| `TRACEBACK_LOCATION_PARSERS` | `_traceback_location` | `(blob: str) -> (file, line) \| None` | Tuple of file path and line number, `None` if undetermined | The first result with a non-empty file path wins. `source_file` is empty if none match. |
| `VARIANT_PARSERS` | `variant_from_artifact` | `(path: str) -> str \| None` | Variant name (e.g. `py3.12`, `windows:38186460415`), `None` if undetermined | The first non-`None` result wins. `unknown` if all are `None`. |
| `VARIANT_AXES_PARSERS` | `parse_junit_failure_records` / `merge_failure_records` | `(artifact: str) -> dict[str, str] \| None` | Partial dict of matrix axes `os` / `python` / `flavor` (same shape as S3's `variant_axes`) | The first non-`None` result goes into `variant_axes` / `matrix_cells`. Axes are unioned when merging. |
| `LANGUAGE_DETECTORS` | `parse_junit_failure_records` (when building records) | `(record: Mapping[str, Any]) -> str \| None` | e.g. `python`, `None` if undetermined | The first non-`None` language is set on `records[].language`. `language` is `null` if all are `None`. |
| `HYPOTHESIS_RULES` | `merge_squad_hypotheses` (and `build_cascade_hypotheses`) | `(records, project_root, squad_names) -> list[dict]` | List of hypothesis dicts (`summary`, `confidence`, `explains`, optional `id`) | Each rule's output is merged in order. Identical `summary` values union `source_squads` and concatenate `explains`. |
| `FIX_RULES` | `enrich_fix_candidates` | `(summary, kind, suggestion, verify_command \| None)` rows | A fix candidate put first for the first hypothesis with that `summary` (`verify_command` `None` keeps the first existing candidate's) | Rows are applied in order; a row whose `summary` no hypothesis has changes nothing (import cascade, Dart import, editable reinstall, platform-specific). |

For `AssertionError`, `parse_junit_failure_records` uses `extract_assert_operands` to add `assert_left` / `assert_right` (paths redacted, up to 80 characters) right after `signature`. `summarize_top_causes` returns up to 3 top signatures for large JUnit runs (`top_causes` in the report JSON). Hypothesis `id`s (`H1` …) are assigned all at once by `merge_squad_hypotheses` after merging.

`records[]` carries `language` from JUnit parsing (by default only Python JUnit is detected, as `python`). `records_to_normalized_errors` prefers the record's `language` and falls back to the older guess only when it is missing.

## Report JSON

Optional fields in `docs/sentinel-report-schema.md`:

- `records[]` — merged failure records (with `variants`)
- `squads[]` — the squad results above
- `hypotheses[]` — `{id, summary, confidence, explains, source_squads}`

## Standard output

- **short**: lines such as `S code ok 120ms 4 findings`, `H1 import-path contamination (explains 9/19)`, `M fails on all 7 variants (os: 3/3, python: 5/5)`.
- **porcelain**: `squad` lines — columns are `squad`, name, `status`, elapsed ms, findings count (tab-separated).
- **table**: a column per squad name to the right of the group table (each `status` on the TOTAL row).

The investigation implementation is in `errlib/squad.py` (standard library only). `erroroadrunner.py` calls it on the `run` failure path or for an explicit `squad` investigation; `errlib/sentinel.py` owns command monitoring only.


## Recovery JUnit (CI intake ticket)

When the original producer cannot emit JUnit, the vendored parent `vendor/ci_setup_junit.py`
can encode an observed failing CI job or evidence-collection failure in a separate
JUnit document. Use a `ci.recovery.*` suite, `--error-type CIJobError` for a confirmed
failed job, or `--error-type EvidenceMissing` for failed evidence collection. Supply
only observed outcomes via `SETUP_OUTCOMES`; do not invent product-test results.
The default `SetupError` remains the setup-step category. Recovery reports never
satisfy the original expected-report contract and do not prove that tests ran.
