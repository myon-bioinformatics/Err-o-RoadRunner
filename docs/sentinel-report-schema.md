# Sentinel escalation report (JSON)

Stable schema id: **`sentinel-report/v1`**

The `erroroadrunner run` controller uses `errlib/sentinel.py` to keep a low-cost ring buffer while a command runs, then coordinates triage and squads when investigation is needed.

**Stop / go (inverted logic):** wrapped exit `0` with no timeout, signal, or JUnit failure is a **stop** signal — triage and this JSON are **not** produced. Any other outcome is **go** — the read-only `errlib/triage.py` pipeline runs and an optional JSON document is written.

Process exit codes: see [Sentinel exit codes](#sentinel-exit-codes) (`--exit-mode child` vs `signal`).

A failed process-control operation is recorded separately in optional
`outcome.process_errors` (at most 32 records: phase, operation, exception type,
errno) and adds `process_control_failure` to escalation reasons. A denied group
signal may be followed by a direct-child signal request; neither that request
nor a timeout proves that every descendant exited. A timeout still returns 124,
and an observed child exit remains independent of cleanup errors. Termination
waits are bounded; no successful signal is invented when all requests failed.

`erroroadrunner squad --junit PATH` or `squad --actions-log PATH` explicitly investigates saved evidence with
the same report builder and formats. Its report is marked `mode: "evidence"`;
there is no wrapped command or child exit status. The CLI returns `0` when
analysis completes and `2` for invalid arguments or unverifiable input. Passing
JUnit files remain valid evidence and produce no synthetic failure records or groups.
An Actions log alone is valid evidence even when setup failed before tests could emit JUnit.
The caller may supply both sources; unreadable, empty or truncated Actions logs fail closed.
Log evidence does not invent a child exit code or JUnit records.

## Top-level fields

| Field | Type | Description |
|-------|------|-------------|
| `schema` | string | Always `sentinel-report/v1` for this revision. |
| `mode` | string | `escalated` for a wrapped command failure; `evidence` for an explicit `squad` investigation of saved JUnit. |
| `escalation_reasons` | string[] | Machine tags, e.g. `non_zero_exit`, `timeout`, `signal:SIGTERM`, `junit_failure`, `junit_evidence_invalid` (the validation problem remains in `triage.not_found`). |
| `command` | object | `argv`, shell-safe `reproduce_command`, optional `cwd`. Evidence-only investigation has empty `argv` and `reproduce_command`; no test command was launched. |
| `timing` | object | `elapsed_seconds`, `started_monotonic`. |
| `outcome` | object | `exit_code` (normalized, `124` on timeout), `raw_exit_code`, `timed_out`, `signal` (child), `termination_signal` (sentinel kill), `junit_failure`. Evidence-only reports have null `exit_code` and `raw_exit_code`; JUnit failures remain evidence. |
| `nudges` | object[] | Optional, `run` only: the last 64 🐺 nudges (`n`, `why` 🔥/🤫/⏳/🎤 — 🎤 is taken at the timeout kill —, `scent`, `elapsed_seconds`, `silence_seconds`, `pace_seconds` (for 🤫 the silence threshold: twice the longest output gap so far, at most the pace), `probe` with `processes`, `cpu_seconds`, `states` and `waiting` (up to 4 leaf processes: `pid`, `comm`, `state`, `wchan`, redacted `argv`) from Linux `/proc`, else `{}`). With a probe, `cpu_share` (cores used since the previous nudge) and `verdict` (🌀 spinning: a process running or `cpu_share` ≥ 0.5; 🧊 frozen; 💽 disk wait); after a timeout the 🎤 verdict picks the first `next_investigation_steps` entry. With `--coyote` load traps, `load` and `workers` count the workers running at that nudge and `rocks` the rocks dropped so far. No signal is sent to the child for a nudge. |
| `coyote` | object | Optional, `run --coyote` only (📋 trap record): `traps`, `seed`, `peak` workers per kind, `rocks` (last 32: `at_seconds`, `seconds`), `rock_count`; after a failure `again` (`runs`, `failures`, `ratio`, `attempts` with `scale`, `seed`, `exit_code`, `failed`) and `cliff` (`limit`, `unit`, `fails_at`, `passes_at`, `steps`). |
| `capture` | object | Redacted `stdout_tail` and `stderr_tail` from ring buffers. Empty for an evidence-only investigation. |
| `evidence` | object | Present in evidence mode; `junit_paths` lists the redacted source paths (possibly empty); `actions_log_path` is present when a saved Actions log was supplied. |
| `environment` | object | Diagnostic-process environment names/count only (`variable_names`, `values_redacted`, …); all entries in `values_redacted` are fixed `<redacted>` markers, and no variable values are read by this summary; `scope` identifies the observer at escalation, not the failed process. `wrapped_launch` records only bounded names/count from the exact Popen environment, or null for saved evidence. Child runtime and subsequent environment changes remain unobserved. |
| `triage` | object | `found`, `not_found`, `hints` lists (same semantics as CLI triage lines). |
| `locations` | object[] | Parsed file/line hints from FOUND lines. |
| `next_investigation_steps` | string[] | Suggested follow-ups for humans/agents. |
| `human_summary` | string | Markdown block suitable for logs or `GITHUB_STEP_SUMMARY`. |
| `fix_candidates` | object[] | Optional. Suggested fixes (never executed). See below. |
| `groups` | object | Optional. Aggregated normalized errors. See below. |
| `records` | object[] | Optional. Per-testcase JUnit failure records (merged across `--junit`; `--corpus` is history evidence only). See below. |
| `squads` | object[] | Optional. Parallel squad results (`name`, `status`, `elapsed_ms`, `findings`, …). |
| `hypotheses` | object[] | Optional. Merged hypotheses (`id`, `summary`, `confidence`, `explains`, `source_squads`). |
| `matrix` | object | Optional. Summary of CI matrix coverage across `--junit` artifacts. See below. |
| `top_causes` | object[] | Optional. Up to three dominant failure signatures (`signature`, `count`, `error_type`) from all parsed records. |
| `records_omitted` | number | Optional. Count of JUnit failure records dropped by `--max-records` (default 200). |
| `diagnostic_hooks` | object[] | Present when `--hook` was used; per-hook `command`, `exit_code`, `stdout`, `stderr`. |
| `checkpoint_observation` | object | Optional read-only `errorr-follow-main-observation/1` from `squad --follow-main-audit`; check history, observed elapsed time, gate diagnosis, separate conflict phase and `checkout_scope` (the candidate JUnit's checkout-scope receipt bound to the last check, or null). `provenance_verified` and `rerun_performed` remain false. |
| `pipeline_observation` | object | Optional `errorr-pipeline-observation/1` from `squad --pipeline-receipt`; per-run observed steps and failure boundaries with adjacent sequence IDs, prerequisite IDs, raw/effective exits and elapsed times. With `--pipeline-plan`, `declared_steps` includes explicitly labeled `evidence_missing` entries; `plan_coverage_verified` means all declared boundaries match and have observed terminal statuses, not verified origin or successful completion. Without a plan, coverage is unknown. Provenance remains unverified; no rerun performed. |
| `role_test_observation` | object | Optional `errorr-role-test-observation/1` from `squad --role-test-report` with independently expected `--role-test-scope` and `--role-test-plan-sha256`. `report` retains the received `nagoyaction-role-test-report/1`: producer gate, strict true/false/null verdicts, accepted test IDs, execution status counts, inventory/conformance and statistical results. No predicate, gate or metric is recalculated. Existing redaction applies. `provenance_verified` and `rerun_performed` remain false. |

Older consumers may ignore `fix_candidates`, `groups`, `records`, `squads`, `hypotheses`, `matrix`, `top_causes`, and `records_omitted`; all other v1 fields are unchanged.

Saved repository observations can be supplied with `squad --parent-audit PATH
--repository NAME`. The optional `parent_audit_observation` field uses
`github-repository-observations/1`: the producer's owner, observation timestamp,
repository, raw records, counts and unknown findings. It is a historical
observation, not a current or authenticated CI verdict. Invalid or mismatched
CI/head metadata is unknown; `current_ci_failed` is null and
`provenance_verified` / `rerun_performed` remain false. Existing report redaction
applies to the retained records. Exit `0` means analysis completed, including
reports with unknown findings; it does not prove collection completeness or CI
success. Invalid input returns `2` without producing a report.

## `fix_candidates[]`

| Field | Type | Description |
|-------|------|-------------|
| `id` | string | Stable label in this report, e.g. `F1`. |
| `kind` | string | `python_import`, `import_cascade`, `missing_command`, `permission`, `timeout`, `node_module`, `assertion`, `junit`, `syntax`, `actions_step`, `generic`. |
| `confidence` | string | `high`, `medium`, or `low`. |
| `evidence` | string[] | Matching `triage.found` / `triage.hints` lines. |
| `location` | object | Optional `loc`, `line`. |
| `suggestion` | string | Human-readable next step. |
| `verify_command` | string | Same as `command.reproduce_command` (re-run to verify). |
| `source_squads` | string[] | Optional. Squad names that supported this candidate (e.g. `code`, `history`). |

Built from a static rule table over triage lines. Deduped by `(kind, loc)`, sorted by confidence then evidence count, capped by `--max-fixes` (default 5). When JUnit `records` are present, grouping uses them first so `error_type` reflects real exception types. Squad hypotheses may prepend import-contamination candidates.

## `records[]` (JUnit failures)

| Field | Type | Description |
|-------|------|-------------|
| `error_type` | string | Parsed exception type (e.g. `ModuleNotFoundError`), not `JUnitFailure`. |
| `message` | string | Normalized failure message excerpt. |
| `signature` | string | Stable key with paths/numbers stripped (for merge and corpus). |
| `test_id` | string | Pytest-style `classname::name`. |
| `source_file` | string | Best-effort file from traceback. |
| `line` | number | Optional failing line. |
| `variants` | string[] | Python versions seen across artifacts (e.g. `py3.11` … `py3.15`). |
| `variant_axes` | object | Optional. Distinct matrix axis values seen for this failure (`os`, `python`, `flavor` string lists). |
| `artifact` | string | Representative source artifact label: the XML filename, or a recognized artifact directory when the filename is generic. |
| `language` | string \| null | Optional; from `LANGUAGE_DETECTORS` in `errlib/squad.py` (e.g. `python` for pytest JUnit). |
| `assert_left` | string | Optional. Redacted left-hand pytest assert operand (max 80 chars). |
| `assert_right` | string | Optional. Redacted right-hand operand or `None` / `not None` for `is` asserts. |

Records with the same `test_id` remain grouped for compatibility, with representative
failure fields; `variants` lists all artifact variants. Matrix classification tracks
each `(error_type, normalized signature)` separately within that testcase. Different
failures on different variants do not establish one matrix-invariant failure.

## `matrix` (CI variant summary)

| Field | Type | Description |
|-------|------|-------------|
| `axes` | object | Distinct axis counts in the input JUnit set, e.g. `{"os": 3, "python": 5, "flavor": 1}`. |
| `failing` | number | Distinct matrix cells (parsed from artifact names) that contain at least one merged failure. |
| `total` | number | Number of `--junit` artifacts in this escalation. |

Axis parsing (`parse_matrix_variant` in `errlib/squad.py`) recognizes `test-report-<os>-py<ver>`, `junit-py<ver>`, and `junit-controlled-*` names. Recognized XML filenames take precedence; otherwise the nearest recognized artifact directory supplies the metadata, as in `junit-py3.15/junit.xml`. The latest lane keeps its symbolic `py3.x` label rather than guessing the interpreter version.

## `squads[]` / `hypotheses[]`

See **`docs/sentinel-squads.md`** (Japanese) for squad behaviour, CLI flags, and stdout extensions.

## `groups` (normalized error aggregation)

| Field | Type | Description |
|-------|------|-------------|
| `group_by` | string[] | Keys used for this report, e.g. `["error_type"]`. |
| `sort` | string | `count`, `first_seen`, or `name`. |
| `error_count` | number | Total normalized errors. |
| `buckets` | object[] | One bucket per distinct group key. |

Each **normalized error** (inside `buckets[].errors`) includes:

| Field | Type | Description |
|-------|------|-------------|
| `error_type` | string | e.g. `ModuleNotFoundError`, `ValidationError`, `sqlite3.OperationalError`, `psycopg.Error`, `SQLAlchemyError`, or `generic`. |
| `language` | string | `python`, `node`, `shell`, `actions`, `junit`, or `generic`. |
| `phase` | string | `collect`, `import`, `setup`, `test`, `teardown`, `runtime`, `timeout`. |
| `signature` | string | Normalized message (paths, numbers, ids stripped). |
| `location` | object | Optional `loc`, `line`. |
| `kind` | string | Fix-rule kind aligned with `fix_candidates.kind`. |
| `first_seen` | number | Index in `triage.found` order. |
| `message` | string | Raw message excerpt. |
| `source_line` | string | Primary FOUND line. |

Report grouping uses **stdlib regex rules only** in `erroroadrunner.py`; unknown types become `generic`.

CLI: `--group-by KEY[,KEY]` (`error_type`, `language`, `phase`, `signature`, `location`, `kind`; default `error_type`), `--sort {count,first_seen,name}`.

## Stdout formats (`--format`)

Affects **stdout only** on escalation, explicit evidence investigation, or STOP for `short`. `--report-json` always writes the full schema above.

| Format | Behavior |
|--------|----------|
| `full` | Classic `FOUND:` / `NOT FOUND:` / `HINT:` lines (same as `--print-triage`). |
| `short` | Pytest-style summary: status letter, optional detail (`--tb`), `fix:` line, `G` group lines, `== totals ==`. STOP: `sentinel: STOP exit=0 0.05s`. |
| `porcelain` | Tab-separated, stable columns; header `# sentinel-report/v1 …`; `F`/`H`/`?` rows; `C` fix rows; `# totals`. STOP: empty. |
| `table` | Coverage-style table; when `groups` present, lists group buckets (`Group`, `Count`, `First`). |

| Flag | Purpose |
|------|---------|
| `--tb short\|line\|no` | Detail density for `full`/`short` (default `short`). |
| `-v` / `--verbose` | Include `? NOT FOUND` in `short`. |
| `--max-fixes N` | Cap `fix_candidates` (default 5). |

All stdout lines are redacted and capped at **200** characters.

### Porcelain column order (fixed)

Each row is tab-separated. Fields are never reordered within a row type.

| Row kind | Col 1 | Col 2 | Col 3 | Col 4 | Col 5 | Col 6 | Col 7 | Col 8 |
|----------|-------|-------|-------|-------|-------|-------|-------|-------|
| Header | `# sentinel-report/v1` | `mode` | `reproduce_command` | `exit_code` | — | — | — | — |
| `F` | `F` | `found` | `{triage line}` | — | — | — | — | — |
| `H` | `H` | `hint` | `{triage line}` | — | — | — | — | — |
| `?` | `?` | `not_found` | `{triage line}` | — | — | — | — | — |
| `C` | `C` | `id` | `kind` | `confidence` | `loc` | `line` | `suggestion` | `verify_command` |
| `squad` | `squad` | `name` | `status` | `elapsed_ms` | `findings_count` | — | — | — |
| Totals | `# totals` | `found=N` | `hints=N` | `not_found=N` | `fixes=N` | `elapsed=SECONDS` | — | — |

Row order in the stream: **header** → all **F** rows → all **H** rows → all **?** rows → all **C** rows → all **squad** rows → **totals** (single line).

## Triage line semantics

Inside `triage.found`, `triage.not_found`, and `triage.hints`, strings match the plain report without the `FOUND:` / `NOT FOUND:` / `HINT:` prefixes. Classification rules are identical to the root `triage` CLI (including JUnit aggregation, redaction, and the standard-error HINT floor).

## CLI

```bash
uv run erroroadrunner run --report-json /tmp/sentinel.json --print-triage --format short --group-by error_type,language -- \
  uv run pytest -q tests/test_example.py

uv run erroroadrunner run --timeout 600 --junit reports/junit.xml --summary -- \
  make test
```

| Flag | Purpose |
|------|---------|
| `--ring-bytes N` | Per-stream tail size (default 65536 bytes). |
| `--timeout SECONDS` | Kill wrapped command after limit. |
| `--junit PATH` | Repeatable; failures escalate even if exit code is 0. |
| `--actions-log PATH` | Include Actions log text in triage. |
| `--project-root DIR` | Lock-file detection root. |
| `--report-json PATH` | Write this schema to disk on escalation only. |
| `--summary` | Append `human_summary` to `GITHUB_STEP_SUMMARY` when set. |
| `--hook SHELL` | Repeatable diagnostic command on escalation. |
| `--print-triage` | Emit triage to stdout on escalation (`--format`, default `full`). |
| `--format full\|short\|porcelain\|table` | Stdout style (default `full`). |
| `--tb short\|line\|no` | Traceback/detail for stdout formats. |
| `-v` | Verbose short output (`? NOT FOUND`). |
| `--max-fixes N` | Cap fix candidates. |
| `--max-records N` | Cap `records` in JSON; excess counted in `records_omitted` (default 200). |
| `--group-by KEY[,KEY]` | Group normalized errors in JSON and short/table stdout. |
| `--sort count\|first_seen\|name` | Sort group buckets. |
| `--exit-mode child\|signal` | `child` (default): wrapped exit code. `signal`: `0`=stop, `1`=go. |
| `--go-on-stderr-traceback` | Opt-in **go** when exit is `0` but stderr contains a Python traceback (default: **stop**). |
| `--squads` | Error squads on escalation (`code,history` default; `web` opt-in; `none` to disable). |
| `--squad-timeout` / `--squad-budget` / `--squad-workers` | Squad time limits (seconds) and parallelism (workers). |
| `--facts-json` | `run` only: always write `sentinel-facts/v1` (`schema`, `status` passed/failed/timed_out, flat `facts`; `null` = unknown; with `--require` / `--expect` also `plan`, a `nagoyaction-role-tests/1` declaration for the one test `run`; `-` = stdout) for declared propositions — independent of this report and written on **stop** too. See the README's 📇 section. |
| `--offline` | Skip network (web squad). |
| `--corpus` | JUnit corpus directory for history-squad signature index only (repeatable; defaults to `tests/fixtures/junit_corpus` under project root when present). Does not add corpus XML to `records` (only `--junit` does). |
| `--web-endpoint` | Allowlisted URL prefix for web squad (repeatable). |

With `--exit-mode child` (default), the process exit code is the wrapped command's (or `124` after timeout). Escalation failures never override it. With `--exit-mode signal`, see [Sentinel exit codes](#sentinel-exit-codes).

Squad details: **`docs/sentinel-squads.md`**.

Pytest alignment survey: **`docs/pytest-options-survey.md`**.

## Sentinel exit codes

`erroroadrunner run` uses sentinel monitoring and **inverted control flow** relative to “fail if non-zero”:

| Wrapped outcome | Sentinel signal | Classifier / report |
|-----------------|-----------------|---------------------|
| Exit `0`, no timeout/signal, no JUnit failure, all requested JUnit inputs valid | **stop** | Not run |
| Anything else (non-zero exit, timeout, signal, JUnit failure/error, invalid or missing requested JUnit, wrapper error) | **go** | Full triage + optional JSON |

### `--exit-mode` (how the `run` command exits)

#### `child` (default, CI-safe)

Returns the **wrapped command’s exit code**, with these normalizations:

| Situation | Exit code |
|-----------|-----------|
| Timeout (`--timeout`) | `124` (always; JSON also sets `timed_out: true` and `termination_signal`) |
| Command not found | `127` |
| Command not executable | `126` |

Escalation and reports do not change this code. If escalation code crashes, the wrapped code is still returned. The `sentinel` alias uses the same controller and exit policy.

Invalid or missing requested JUnit is recorded as `junit_evidence_invalid` with its validation problem in `triage.not_found`. This does not invent a test failure or suppress diagnosis of the child's stderr and other evidence.

#### `signal` (agent / orchestrator hook)

Returns a **RoadRunner-specific** code so downstream automation can branch without parsing logs:

| Code | Meaning |
|------|---------|
| `0` | **stop** — wrapped command finished with exit `0` and no go triggers; no investigation ran |
| `1` | **go** — investigation path ran (triage invoked; report/hooks may have been written) |

Wrapper CLI misuse (missing command, bad flags) still returns `2` in both modes.

### Examples

```bash
# CI: preserve pytest/make exit codes
erroroadrunner run -- pytest -q

# Agent: branch on 0 vs 1 from the investigation controller
erroroadrunner run --exit-mode signal --report-json /tmp/report.json -- make test
if [ $? -eq 1 ]; then
  agent-read /tmp/report.json
fi
```

See also `docs/sentinel-report-schema.md` for JSON fields emitted only on **go**.
