<p align="center">
  <img src="https://myon-bioinformatics.github.io/Err-o-RoadRunner/icon.png" alt="Err-o-RoadRunner app icon (a roadrunner with a warning sign)" width="160">
</p>

# Err-o-RoadRunner

🌐 [GitHub Pages](https://myon-bioinformatics.github.io/Err-o-RoadRunner/) · 🏠 [Portfolio](https://myon-bioinformatics.github.io/)

[Performance evidence](#reuse-combined-actions-step-collection)

Err-o-RoadRunner is a tool that does nothing in normal times. It starts working only after an error has happened. The name combines "Error" and "Road Runner".

Researching the cause of a Python, Node, Go or TypeScript failure, or a GitHub Actions CI failure, currently takes a lot of time. Most error messages are well known, and a web search often turns up hints. This project automates that first investigation **without depending on an AI agent**. It lists what it found and what it did not find on stdout, as a plain report.

<p align="center">
  <img src="docs/assets/repository-concept-v0.png" alt="Err-o-RoadRunner concept diagram: the flow from an error through triage and the stdout report to the next action, with supported inputs and design principles" width="900">
</p>

*The diagram shows the core `triage` flow; `erroroadrunner.py` now controls command monitoring with `sentinel` and escalation to triage and squads. The “single module triage.py” label reflects the diagram’s original scope.*

*Icon and concept artwork were generated with Microsoft 365 Copilot.*

## Concept overview

![Err-o-RoadRunner concept: failure logs are matched against known patterns, then reported as FOUND, NOT FOUND and HINT with examples and tests as evidence](docs/images/repository-concept.png)

The supplied diagram summarizes the failure-triggered, read-only triage flow. Matching is best effort: hints are not verified root causes, and the tool does not repair code or run a resident monitor. See the current CLI and supported inputs below.

### Challenges, responsibilities and intended outcomes

![Err-o-RoadRunner concept: investigate CI failures through detection, known-pattern matching and FOUND, NOT FOUND or HINT reports](docs/images/repository-concept-v2.png)

This complementary supplied panel shows the challenges, roles and intended outcomes alongside the flow above. Detection relies on failure information passed by the caller or wrapper, not background monitoring. Investigation time savings are a design goal, not a measured guarantee. The `run` command provides light capture for an explicitly wrapped command and escalates on failure; the two supplied panels are not a complete inventory of that wrapper’s behavior.

## What it does

- It is woken up when a test, script or CI job fails, from a runner or a wrapper (or when **`sentinel`** detects a failure while lightly monitoring a command).
- It reads the information related to the failure, such as stderr, the exit code, JUnit XML and logs.
- It extracts what it can locally, for example:
  - the exception type, the message and the first and last stack frames
  - the related file and line
  - the Python, Node and gh versions, the lock files and the environment variables (names only)
  - any known patterns found
- It writes a report to stdout, one line per item, using these labels:
  - `FOUND: ...`
  - `NOT FOUND: ...`
  - `HINT: ...`
- It can optionally attach web search keywords for the error message (no network calls by default).

## Design principles (draft)

1. **Light until escalation:** `erroroadrunner run` uses `sentinel` to capture an explicitly wrapped command in small ring buffers. Successful commands return without loading triage or squads; failure triggers investigation.
2. **Python standard library only:** `erroroadrunner.py` is the integrated entry point and controls the failure path. Supporting modules (`errlib/sentinel.py`, `errlib/triage.py`, `errlib/squad.py`, and shared helpers) live in the `errlib/` package.
3. **Node is optional:** Node stack parsing is regex-based on log text; no Node runtime is required for triage.
4. **Read-only:** it never changes code or settings, and it never posts or sends anything.
5. **Separates facts from guesses:** it shows `FOUND` and `NOT FOUND` explicitly, and labels inferences as `HINT`.
6. **Independent of AI agents:** the report can be read by humans and by agents alike, and the tool works on its own.
7. **Not tied to GitHub Actions:** it is meant to be called from local runners and wrappers, and Actions is not required.

## Status

**Current slice:** read-only triage for Python tracebacks, Node stacks, Go panics and compiler errors, TypeScript compiler diagnostics, JUnit XML (pytest including rewritten `assert` / `DID NOT RAISE` / `import file mismatch`, Playwright reporter blocks, Flutter test descriptions), `flutter test --machine` JSON lines (`--test-events`), and downloaded GitHub Actions job logs (`--actions-log`). The shared `tests/fixtures/corpus.jsonl` ledger records both JUnit and other results; `scripts/usage_graph.py` derives JUnit classification from committed goldens using `errlib.error_input.report_richness()` and exports diagnostic events. The corpus tests verify actual triage output against those goldens. No separate classification file is maintained. The 5 partial cases are Flutter JUnit files whose `<error>` only says "Test failed. See exception logs above."; the exception itself is in the runner log (`--log`) or `--test-events`. Go and TypeScript detection is best effort and reported as `HINT`. Summarize a downloaded CI artifact zip (or directory / single XML or JSON) in place with `digest` (JUnit counts and failing cases, receipt JSON fields, extension counts for everything else). Wrap commands with **`run`** for light capture and automatic escalation plus JSON for agents (`docs/sentinel-report-schema.md`).

## Fleet footprint

The current checkout's corpus and the recorded adoption evidence are the sources for fleet statistics. Run `python3 -S scripts/usage_graph.py from-checkout` to print the derived footprint, or add `--out`, `--events`, or `--view` with explicit output paths to export JSON, JSONL, or Markdown. The record shape is [`docs/errorr-footprint.md`](docs/errorr-footprint.md). Derived snapshots are not committed; adoption evidence is point-in-time and is not a live usage counter.

For **case-level provenance** from the current checkout (no API or CCCC copy), use:
```bash
python3 -S scripts/usage_graph.py case-graph > failures.json
python3 -S scripts/usage_graph.py case-graph \
  --case gh_identity_38137922161_junit-py3.10_0 --format markdown --revision "$(git rev-parse HEAD)"
```
Use `--repository OWNER/NAME` for a smaller JSON graph. The Markdown view links
the original Actions run, the redacted JUnit XML and saved triage output.
See [case graph semantics](docs/errorr-footprint.md#case-level-provenance). See the [rendered case example](docs/errorr-footprint.md#rendered-case-example).

## CLI usage

Install the distribution as **`err-o-roadrunner`** (PyPI-style package name). The console command is **`erroroadrunner`**:

```bash
uv sync
```

After installing, run:

```bash
uv run erroroadrunner triage --exit-code "$?" --stderr /path/to/stderr.txt --junit reports/junit.xml
```

### Version string policy

`--version`, `erroroadrunner.__version__`, and `errlib.triage.__version__` resolve in this order:

1. **`pyproject.toml` next to `erroroadrunner.py`** when the file is readable UTF-8, parses as TOML with stdlib `tomllib`, `[project]` name matches `err-o-roadrunner` under [PEP 503](https://peps.python.org/pep-0503/) normalization, and `version` is a non-empty string after stripping.
2. **Installed distribution metadata** for `err-o-roadrunner` (for example after `pip install`).
3. **`unknown`** when neither source is usable.

Importing `erroroadrunner` or `errlib.triage` never crashes on version lookup; if the version is `unknown`, `--version` prints `err-o-roadrunner unknown` (exit code 0) and all other CLI behaviour is unchanged.

Or directly from a checkout:

```bash
python3 erroroadrunner.py --exit-code 1 --log failure.log --project-root .
```

### Entry point

Use `erroroadrunner.py` from a checkout, `python -m erroroadrunner`, or the
installed `erroroadrunner` command. The console command maps to
`erroroadrunner:main`; all three reach the same controller.

| Command | Responsibility |
| --- | --- |
| `erroroadrunner run -- COMMAND ...` | Monitor a command with sentinel, then invoke triage and the selected squads on failure. Preserve the child exit code by default. |
| `erroroadrunner triage ...` / `erroroadrunner diagnose ...` | Parse an existing error, stderr/log file, JUnit report, or test-event stream. |
| `erroroadrunner squad --junit PATH ...` | Investigate saved JUnit evidence with the selected squads, without rerunning the failed command. |
| `erroroadrunner squad --role-test-report PATH --role-test-scope SCOPE --role-test-plan-sha256 SHA256 ...` | Receive NagoyAction's evaluated propositions, execution status counts and gate for the expected attempt/definition. See [role-test handoff](docs/sentinel-squads.md#evaluated-role-test-handoff). |
| `erroroadrunner digest PATH ...` | Summarize downloaded artifacts and report failed or unverifiable inputs. |
| `erroroadrunner guide TEXT` | 🧭 Say what to do about a word, a pasted line or a log, from the error guide. |

Arguments without a subcommand still enter triage, so existing pasted-error
and `--stderr` calls keep working. `run` is the sole command-monitoring entry.

The package includes all supporting modules. For a standalone single-file
entry, build `ErroRR.py` as described below. Shared workflows can obtain the
package or generated bundle once and call this entry; consumers do not need
local copies of the parsers or a separate dispatch layer.

### Paste an error directly

Pass ordinary error words directly without quotes. The text is analyzed by the
same parser as `--stderr`:

```bash
python3 erroroadrunner.py ModuleNotFoundError: No module named example
python3 erroroadrunner.py 'Traceback (most recent call last):
  File "app.py", line 1, in <module>
    raise ValueError("bad input")
ValueError: bad input'
```

For multiline text or shell-sensitive characters, run `python3 erroroadrunner.py --paste`,
paste the error, then press Ctrl-D on Unix/macOS or Ctrl-Z then Enter on Windows.
For direct arguments, the shell processes characters such as `|`, `>`, `$`, `*`,
parentheses and quotes first; use `--paste` to preserve them.
Use `--` before a message starting with `-`. Direct text and `--stderr` cannot
be combined; `--log` and `--junit` can still supply additional evidence.
Command arguments can appear in shell history and process listings, so use
`--stderr -` and standard input for sensitive error text.

### Artifact digest (CI zip / directory)

Bound summary of a downloaded Actions artifact without extracting it:

```bash
python3 -S erroroadrunner.py digest artifacts.zip
python3 -S erroroadrunner.py digest junit-dir/ results.xml --limit 5 --width 300
python3 -S erroroadrunner.py digest evidence.zip --json route-audit.json --keys stage,failed_step
```

Per JUnit XML: one observed-counts line and one `FAIL class::name: message` line per failure/error record (`--limit` records, `--width` characters), including namespaced cases and suite-level collection errors. Parent suite totals are not added or substituted for the actual elements: retained failure excerpts may preserve the original declared totals. Matching receipt JSON (`route-audit.json`, `*receipt*.json` by default) prints only `--keys` fields. Other members are counted by extension (`--list` names them). Oversize members, malformed XML/JSON, non-JUnit XML, and unsafe XML (DTD or entity declarations, via Ironmate's bounded reader) are reported without aborting the whole run. These unverifiable inputs are counted separately from failing JUnit records and cause exit code `2`.

| Digest exit code | Meaning |
|------------------|---------|
| `0` | No failing testcase |
| `1` | At least one failing testcase |
| `2` | Input error or unverifiable input (missing path, bad zip, malformed/unsafe XML or JSON, or oversized member) |

### Repeated successful work: explicit boundary observations

An ordinary sentinel run log, testcase time or process resource sample cannot
identify identical function inputs. A producer can opt in at a known operation
boundary using `errlib.vital_monitor.WorkObservation` for one attempt. It
records only completed calls, deduplicating *the supplied complete identity*
within that attempt. A run-local secret and keyed input digests stay in RAM;
only aggregate metrics and optional **existing** source commit / execution
identity file SHA are exported. Never use a user input as the operation name.
The following is a synthetic example, not automatic tracing:

```python
from errlib.vital_monitor import WorkObservation
from pathlib import Path
import json

work = WorkObservation()  # one observer per attempt
work.record("markdown.classify", b"exact complete public example identity", 100_000)
work.record("markdown.classify", b"exact complete public example identity", 90_000)
with Path("work-receipt.json").open("x", encoding="utf-8") as report:
    json.dump(work.receipt(), report, allow_nan=False)
```

Use measured elapsed nanoseconds **exclusive of any other observed child
spans**. A single nonoverlapping selected boundary may use its ordinary
inclusive duration (no other observed child). The observer does not sample or
inspect locals; the caller supplies exact identity bytes incorporating all
relevant inputs, options and context, or `None` if that identity is unknown.
For a deliberate repeated check, pass `expected_repeat=True` to classify its
observed repeat separately. Counts use completion order; the elapsed sums are
not wall-clock critical-path time or proven savings. The `complete` flag
covers only the calls the producer actually recorded; empty/unknown/capped
observations remain incomplete. Memory is bounded by the identity/operation
limits, and new over-capacity calls are counted without stopping the run.

`erroroadrunner digest work-receipt.json` reports the operation's observed call
count, known distinct inputs, repeated calls and cumulative elapsed time,
separating declared expected repeats from review candidates. The existing
artifact digest also accepts the receipt inside an archive. A valid advisory
never causes a CI failure just for repetitions or elapsed time; malformed
receipts remain unverifiable input. Repetition does not prove identical outputs,
purity, safety of caching, or unnecessary work. Keep the existing execution
receipt separately; the optional SHA refers to it and is not revalidated here.

### Shared browser-evidence failure aggregation

`digest` also reads BrowserTestKit `btk-evidence-gif/2` receipts named
`browser.json` (or selected with `--json GLOB`). It aggregates failed shots across
consumer directories/archives alongside JUnit failures, prints the source, shot,
URL, redacted errors and recorded consumer commit, and checks summary counts
against individual shot statuses. Exit codes are 0 for no reported failures,
1 for failures, and 2 for malformed/inconsistent input. Generic JSON fields remain
informational. This does not verify GIF pixels, build provenance, freshness or
required repository coverage; supply all expected current-attempt inputs.

```bash
python -S /path/to/pinned/Err-o-RoadRunner/erroroadrunner.py digest artifacts/*/browser.json
```

Consumers keep build/server startup and BrowserTestKit plans locally. Use the
`run --exit-mode child --report-json ... -- COMMAND ...` around each
recorder to preserve command/timeout failures, including failures before a receipt
can be written. Keep its original exit status in the parent batch: digesting only
available receipts cannot detect a missing attempt. Sentinel writes JSON only on
escalation; absence of its report alone is not evidence of success. Use separate
per-consumer, per-attempt output paths and preserve available logs on failure.

Distribute this support through the existing Err-o-RoadRunner package/console
entrypoint or an explicitly pinned checkout, without copying parsers into the
parent or BrowserTestKit. No new runtime dependency is needed. For feedback,
reduce real failures to redacted fixture inputs and expected reports in this
repository's tests; keep app selectors and startup logic in their owner.

| Flag | Purpose |
|------|---------|
| `--exit-code N` | Exit code from the failed command |
| `--stderr PATH` | Stderr capture file (`-` for stdin) |
| `--log PATH` | Log file (same safety rules as stderr) |
| `--actions-log PATH` | Downloaded GitHub Actions job log (`gh run view --log`) |
| `--junit PATH` | JUnit XML file (repeatable) |
| `--test-events PATH` | JSON lines from `flutter test --machine` / `dart test --reporter json` (repeatable); carries the exception block that the Flutter JUnit XML drops |
| `--project-root DIR` | Directory checked for lock files (default: `.`) |

### Exit codes

| Code | Meaning |
|------|---------|
| `0` | Triage finished and the report was printed |
| `2` | Invalid CLI usage (also used by `digest` for input errors) |

The default triage mode always exits `0` after printing a report. The `digest` subcommand exits `1` when JUnit reports failure/error records and `2` when any digest input cannot be verified. Input problems take precedence when both conditions occur.

Triage does not re-raise the original failure; it always aims to print a report instead of crashing.

### Run a command with sentinel (stop on exit 0, go otherwise)

Logic is **inverted** from “treat non-zero as failure”:

- **stop:** wrapped command exits `0` with no timeout, signal, or JUnit failure, and any explicitly requested JUnit inputs validate — the controller returns immediately. The classifier and JSON report **do not run** (minimal normal-path cost).
- **go:** anything else (non-zero exit, timeout, signal, JUnit failure/error, wrapper error) — full triage runs and an optional JSON report is emitted.

By default (`--exit-mode child`), the process exit code is still the **wrapped command’s** code (CI-safe; timeout → `124`, not found → `127`, not executable → `126`). For agents, `--exit-mode signal` uses RoadRunner codes: `0` = stop (no investigation), `1` = go (investigation ran). Exit `0` with only a traceback on stderr stays **stop** unless you pass **`--go-on-stderr-traceback`**. See [Sentinel exit codes](docs/sentinel-report-schema.md#sentinel-exit-codes).

Explicit `--junit` inputs use the same complete-input validation as `squad`, including strict UTF-8 and bounded Ironmate XML parsing. An unreadable or invalid input yields **go** in signal mode; child mode still preserves the wrapped process result. The report records `junit_evidence_invalid` and the validation problem under `triage.not_found`, while keeping diagnosis of the child's stderr and other available evidence. An earlier observed failure does not skip validation of later inputs.

```bash
uv run erroroadrunner run --report-json /tmp/sentinel.json --print-triage --summary -- \
  uv run pytest -q tests/test_triage.py
```

#### 🐺 Nudges: chasing the runner for status

While the command runs, a coyote-like chaser asks its process group for status at error-related moments (`--nudge SECONDS`, default `60`, `0` = off; the same declaration as cli_args' shared `add_nudge_arguments`). Each nudge is one stderr line. By default the "pressure" is how often it asks; `--coyote TRAPS` adds real traps (below).

| Moment | Icon | What happens |
| --- | --- | --- |
| Error sign in the output (traceback, `…Error:`, `FAILED`, `panic:`, `npm ERR!`, `::error`) | 🔥 | Nudge at once and close in: the pace halves (down to 1/4). |
| Silence out of the command's own rhythm 🥁 | 🤫 | Nudge when the silence is twice the longest gap between outputs so far (at most one pace; one pace while it has not spoken yet). That silence becomes the new longest gap, so the wait doubles each time — a handful of nudges per run — and from one pace on it nudges each pace until output resumes. |
| `--timeout` within one pace | ⏳ | One last nudge before the kill. |
| `--timeout` reached | 🎤 | Last words: the runner's answer at the very moment of the kill. |
| Healthy output | 🏃 | The runner pulls ahead: the pace relaxes back toward `--nudge`. |

```text
🐺 #3 🔥 ValueError ⏱️ 0.5s 🤫 0.0s 🎯 0.2s 🧠 0.0s (+0.0) 👥 1 💤 🧊 👉 python3 hrtimer_nanosleep
🐺 #7 🎤 ⏱️ 600.0s 🤫 412.3s 🎯 60s 🧠 3.1s (+0.0) 👥 2 💤💤 🧊 👉 python3 futex_do_wait
```

⏱️ elapsed · 🤫 silence · 🎯 pace (for 🤫: the silence that was waited for) · 🧠 CPU seconds of the group (+ since the last nudge) · 👥 processes with their run states (🏃 running, 💤 sleeping, 💽 disk wait, 🧟 zombie, ⏸️ stopped; Linux `/proc`, empty elsewhere). The runner **answers** every nudge: 🌀 spinning (a process is running, or half a core or more was used since the last look), 🧊 frozen (waiting, not working) or 💽 stuck on disk, then 👉 who it waits on — the group's leaf processes and the kernel function each sleeps in (`hrtimer_nanosleep` a sleep, `futex_do_wait` a lock, `unix_stream_read_generic` / `tcp_recvmsg` a peer, `pipe_read` a pipe, `do_wait` a child).

On **go**, the report keeps the nudges under `nudges` and counts them in `human_summary`. After a timeout, the 🎤 answer becomes a `🎤 Last words` line and the first next step: 🧊 a higher timeout will not help (find what it waits on), 🌀 raise the timeout or profile, 💽 check the storage. From Python: `Coyote(pace).chase(...)`, `nudge_line(...)`, `errlib.sentinel.probe_process_group(pgid)`.

#### 🐺🧰 Coyote traps: shake out load- and timing-sensitive failures

`--coyote TRAPS` (default off) is a comma list of `KIND:N`; a bare `N` means `cpu:N`.

| Trap | What it does |
| --- | --- |
| 🧰 `cpu:N` 🏋️ · `mem:N` 🐘 · `io:N` 💾 | Load workers: CPU busy loops, 64 MiB each, 1 MiB write+fsync loops. Each 🔥/🤫 nudge adds one of every kind up to `N` (all at once with `--nudge 0`). They run outside the child's process group, stop with the command, and exit by themselves if Err-o-RoadRunner goes away. |
| 📂 `nofile:N` · 📦 `as:MiB` | Soft open-file / address-space limits on the child (never above the hard limit). |
| 🪨 `rock:SECONDS` | Falling rocks: the child's process group is paused (`SIGSTOP`/`SIGCONT`) for random spans up to `SECONDS`, at random moments, to provoke timing-dependent failures. |
| 🎲 `seed:N` | Seed for the rocks and reruns. Without it a random seed is chosen and recorded, so `seed:N` replays the same falls. |
| 🔁 `again:K` | After a failing run, rerun quietly `K` times with the load scaled from 1/K up to the full traps and the seed moved on by one each time. Reports how often it fails. |
| 🏜 `cliff:K` | After a failing run, bisect the `nofile` limit (or `as` when only that is set) over at most `K` quiet runs, starting from the trap value or the current soft open-file limit. Reports the largest failing and smallest passing value. |

```text
🔁 2/4 🏋️×0.50 🎲 9 💥 1
🏜 📂 64 💥 1
```

📋 On **go**, the report's `coyote` field records the traps, seed, peak workers, rocks (`at_seconds`, `seconds`), `again` (ratio and every attempt) and `cliff` (every step and the boundary); `human_summary` adds one `🐺 Traps:` line. Reruns happen only after a failure and never change the exit code.

```bash
erroroadrunner run --coyote cpu:2,io:1,rock:0.05,again:5,cliff:8 -- pytest -q tests/test_flaky.py
```

From Python: `parse_coyote(spec)`, `Coyote(pace, traps=...)`, `coyote_chase(argv, traps, seed=...)`.

#### 📇 Facts: one run as an observation for declared propositions

`--facts-json PATH` always writes (stop **and** go) what was observed, as `status` (`passed` / `failed` / `timed_out`) plus flat `facts`. `--require NAME=COL OP VALUE` (gates) and `--expect …` (reported only) declare propositions over those facts on the command line; the document then carries them as a NagoyAction role-test `plan`, so no plan file is needed. `--facts-json -` writes the document to stdout and sends the command's stdout to stderr, so it can be piped straight into `nagoyaction role-report - --observation run=-`. Err-o-RoadRunner only hands the evidence over: the consumer declares its conditions, [PythDRagoras](https://github.com/myon-bioinformatics/PythDRagoras) evaluates them (`True` / `False` / unknown), and `status` + `facts` are two of the three fields of a NagoyAction role-evidence observation (the caller adds its test `id`).

| Fact | Meaning (`null` = unknown, never "no") |
| --- | --- |
| `go` · `exit_code` · `timed_out` · `signal` · `elapsed_seconds` | The outcome of the run. |
| 🧊 `hung` | `true`: the 🎤 last words at the timeout said 🧊 (waiting, not working). `false`: it ended by itself, or was 🌀/💽 at the kill. `null`: timed out without an answer (`--nudge 0`, no `/proc`). |
| 🎤 `verdict` · `waiting_on` · `waiting_commands` | The last words: 🌀/🧊/💽, the kernel functions slept in, the leaf process names. |
| 🥁 `longest_silence_seconds` · `nudges` · `error_signs` | The longest gap without output, the 🐺 nudge count, the error signs smelled. |
| 🔁 `again_failure_ratio` | With `--coyote again:K`: how often the reruns failed. |

```bash
erroroadrunner run --timeout 600 --facts-json - \
  --require 'not_hung=hung == false' --expect 'lock_free=waiting_on disjoint ["futex_do_wait"]' -- pytest -q \
  | nagoyaction role-report - --observation run=- --scope "$SCOPE" \
      --onto-source onto.py --pyth-source pythlib/conditions.py --saka-source sakalib/metrics.py
```

This repository's own CI runs its suite this way and then gates it: `ci.yml` declares the propositions on the `run` step (`finishes`, `not_hung`, optional `keeps_talking`), and `scripts/ci_test_runner.py role-report` pipes the kept observation into NagoyAction's `role-report --report` with the pinned providers; NagoyAction writes the report and the log line (artifact `sentinel-py*`: facts with their plan, role report and, on go, the sentinel report). The full suite runs as two lanes on separate runners, `heavy` (`HEAVY_LANE` in `scripts/ci_test_runner.py`) and `rest` (everything else); each Python × lane is wrapped and gated on its own and keeps its own `junit-py<ver>-<lane>` and `sentinel-py<ver>-<lane>` artifacts. A targeted selection runs as the `rest` lane only.

```text
🎭 ✅ passed · 🏁 passed 1 · finishes ✅ · not_hung ✅ · keeps_talking ✅
```

From Python: `sentinel_facts(state, outcome, go=..., coyote=...)`, `sentinel_plan(require, expect)`, `parse_proposition(text)`.

See **`docs/sentinel-report-schema.md`** for the stable `sentinel-report/v1` JSON fields (written only on **go**), including optional `fix_candidates`, `groups`, `records`, `squads`, `hypotheses`, and stdout `--format` / `--tb` / `--group-by` options. Parallel **error squads** (`--squads`, default `code,history`) are documented in **`docs/sentinel-squads.md`** (Japanese). Pytest option alignment is documented in **`docs/pytest-options-survey.md`** (Japanese).

**Example (Python failure, trimmed JSON)**

Command:

```bash
python3 erroroadrunner.py run --report-json /tmp/sentinel.json --print-triage -- \
  python3 -c "raise RuntimeError('demo failure')"
```

Fragment of `/tmp/sentinel.json`:

```json
{
  "schema": "sentinel-report/v1",
  "mode": "escalated",
  "escalation_reasons": ["non_zero_exit"],
  "command": {
    "reproduce_command": "python3 -c 'raise RuntimeError('\"'\"'demo failure'\"'\"')'"
  },
  "capture": {
    "stderr_tail": "RuntimeError: demo failure\n"
  },
  "triage": {
    "found": [
      "exit code: 1",
      "python exception type: RuntimeError",
      "python exception message: demo failure"
    ],
    "hints": [
      "web search keywords: RuntimeError demo failure"
    ]
  },
  "next_investigation_steps": [
    "Reproduce locally with the same Python version and lock files.",
    "Use HINT web search keywords before deeper code archaeology."
  ]
}
```

### Inspect saved GitHub CI observations

The repository-scoped `parent-audit/1` reader belongs here rather than in
BlueProbe's HTML/DOM observers. The parent's audit remains the producer;
no network fetch, current CI verdict, or retry is implied by this historical input.

```bash
olnm erroroadrunner squad --parent-audit audit.json --repository Err-o-RoadRunner --offline --squads none --report-json diagnosis.json
```

The `parent_audit_observation` section preserves observed records, counts and
unknown findings, including incomplete or mismatched head evidence. Existing
report redaction applies. Exit `0` means the diagnostic report was generated,
even when it contains unknown findings; it does not establish complete
collection or successful CI. Invalid input returns `2`.

### Investigate saved evidence with squads

Use `squad` when CI has already produced JUnit files. It reads the supplied
evidence and runs the selected investigations without executing the failed
command again:

```bash
uv run erroroadrunner squad --junit reports/junit.xml --offline \
  --project-root . --format short --report-json reports/investigation.json
```

Repeat `--junit` for matrix variants. `code,history` are enabled by default;
`--squads all --offline` also records the web squad as skipped. The same grouping,
report formats, record limits, and squad budgets used by `run` are available.

The command prints its report by default and returns `0` when analysis finishes,
even when the supplied JUnit contains failures. Invalid CLI arguments, missing
or unreadable files, malformed XML, and non-JUnit XML return `2`. This is an
analysis result, not a replacement for the original test exit status. JSON uses
`mode: "evidence"` and empty command fields because no test command was launched.

### 🧭 What to do about a failure (guide)

`errlib/guide.py` keeps a small knowledge graph of failure kinds on Python's
exception hierarchy (📦 a missing package and 🪞 a shadowing folder are both
`ModuleNotFoundError` / `ImportError`, so their steps come with the parents').
`build` adds what the failure corpus really saw (how often, which repositories,
a run to open) and a lexical index (ONTO's `knowledgegraph.vector_index`), so a
word, a Japanese phrase or a pasted line finds its kind with no model:

```bash
uv run erroroadrunner guide build --corpus tests/fixtures/junit_corpus --out error-guide.json
uv run erroroadrunner guide "No module named 'yaml'" --guide error-guide.json
uv run erroroadrunner guide ImportError          # 🔽 the narrower kinds the corpus has seen
uv run erroroadrunner guide - < failure.log      # --json for the hits
```

| | |
| --- | --- |
| 🎯 | the text shows a kind's signal; what it captured fills the steps (`uv add PyYAML`) |
| 🔤 | the words are near a kind's (index score from 0.15) |
| 🔽 | a broad kind lists the narrower ones the corpus has seen, most seen first |
| 🧾 | the corpus's cases: count, repositories, newest runs with the failing line |

A test that asserts on an error's text stays in the class it raised
(`AssertionError`). `explain(text, guide)` and `markdown(hits)` read only the
JSON guide, so a page running Python (Pyodide) answers from a stored guide.
`errlib/knowledgegraph.py` and `errlib/graph_algorithms.py` (cycle samples) are
ONTO's modules, and `errlib/relation_mermaid.py` (the usage diagram) is DRAgoWing's, copied flat so `errlib/` ships whole.

## Real report examples

These samples were captured by running the real CLI on real failures (see `tests/fixtures/readme/` and `tests/test_goldens.py`). Paths appear as `<repo>`; runtime version lines match the machine that recorded them.

### 1. Python ModuleNotFoundError

*FOUND names the missing module; HINT suggests search terms.*

**Command**

```bash
python3 erroroadrunner.py --exit-code 1 --stderr tests/fixtures/readme/inputs/python_module_not_found.stderr --project-root tests/fixtures/readme/empty_root
```

**Input (trimmed)**

```text
Traceback (most recent call last):
  File "<string>", line 1, in <module>
ModuleNotFoundError: No module named 'totally_missing_pkg_xyz'
```

**Report (stdout)**

```text
FOUND: exit code: 1
FOUND: python exception type: ModuleNotFoundError
FOUND: python exception message: No module named 'totally_missing_pkg_xyz'
FOUND: python traceback frame (first): <string>:1 in <module>
FOUND: python traceback frame (last): <string>:1 in <module>
FOUND: python traceback frame count: 1
FOUND: python version: 3.12.3 (cpython)
FOUND: node version: v22.14.0
FOUND: gh version: gh version 2.102.0 (2026-09-30)
FOUND: environment variable count: 38
FOUND: environment variable names: AGENT_TRANSCRIPTS, CARGO_HOME, CURSOR_AGENT, CURSOR_AGENT_SOCKET, CURSOR_CONVERSATION_ID, CURSOR_REQUEST_ID, CURSOR_RIPGREP_PATH, CURSOR_SPAWN_CWD_HOP, CURSOR_WORKLOAD_CGROUP, DISPLAY, EXEC_DAEMON_STARTUP_TRACEPARENT, FORCE_COLOR, GH_TELEMETRY, GIT_DISCOVERY_ACROSS_FILESYSTEM, GIT_LFS_SKIP_SMUDGE, HOME, LANG, LC_ALL, NO_COLOR, NVM_BIN, NVM_CD_FLAGS, NVM_DIR, NVM_INC, OLDPWD, PATH, PS1, PWD, RUSTUP_HOME, RUST_VERSION, SHELL, SHLVL, TERM, USER, VNC_DPI, VNC_RESOLUTION, _, _ZO_DOCTOR, __CURSOR_SANDBOX_ENV_RESTORE
NOT FOUND: lock files in project root
HINT: web search keywords: ModuleNotFoundError No module named 'totally_missing_pkg_xyz'
```

### 2. Python ImportError

*FOUND captures ImportError and the import stack frame.*

**Command**

```bash
python3 erroroadrunner.py --exit-code 1 --stderr tests/fixtures/readme/inputs/python_import_error.stderr --project-root tests/fixtures/readme/empty_root
```

**Input (trimmed)**

```text
Traceback (most recent call last):
  File "<repo>/tests/fixtures/readme/inputs/_import_err_helper.py", line 1, in <module>
    from json import ThisNameDoesNotExist
ImportError: cannot import name 'ThisNameDoesNotExist' from 'json' (/usr/lib/python3.12/json/__init__.py)
```

**Report (stdout)**

```text
FOUND: exit code: 1
FOUND: python exception type: ImportError
FOUND: python exception message: cannot import name 'ThisNameDoesNotExist' from 'json' (/usr/lib/python3.12/json/__init__.py)
FOUND: python traceback frame (first): <repo>/tests/fixtures/readme/inputs/_import_err_helper.py:1 in <module>
FOUND: python traceback frame (last): <repo>/tests/fixtures/readme/inputs/_import_err_helper.py:1 in <module>
FOUND: python traceback frame count: 1
FOUND: python version: 3.12.3 (cpython)
FOUND: node version: v22.14.0
FOUND: gh version: gh version 2.102.0 (2026-09-30)
FOUND: environment variable count: 38
FOUND: environment variable names: AGENT_TRANSCRIPTS, CARGO_HOME, CURSOR_AGENT, CURSOR_AGENT_SOCKET, CURSOR_CONVERSATION_ID, CURSOR_REQUEST_ID, CURSOR_RIPGREP_PATH, CURSOR_SPAWN_CWD_HOP, CURSOR_WORKLOAD_CGROUP, DISPLAY, EXEC_DAEMON_STARTUP_TRACEPARENT, FORCE_COLOR, GH_TELEMETRY, GIT_DISCOVERY_ACROSS_FILESYSTEM, GIT_LFS_SKIP_SMUDGE, HOME, LANG, LC_ALL, NO_COLOR, NVM_BIN, NVM_CD_FLAGS, NVM_DIR, NVM_INC, OLDPWD, PATH, PS1, PWD, RUSTUP_HOME, RUST_VERSION, SHELL, SHLVL, TERM, USER, VNC_DPI, VNC_RESOLUTION, _, _ZO_DOCTOR, __CURSOR_SANDBOX_ENV_RESTORE
NOT FOUND: lock files in project root
HINT: web search keywords: ImportError cannot import name 'ThisNameDoesNotExist' from 'json' (/usr/lib/python3.12/json/__init__.py)
```

### 3. Python chained exceptions

*FOUND reports both blocks; primary vs chained labels separate causes.*

**Command**

```bash
python3 erroroadrunner.py --exit-code 1 --stderr tests/fixtures/readme/inputs/python_chained.stderr --project-root tests/fixtures/readme/empty_root
```

**Input (trimmed)**

```text
Traceback (most recent call last):
  File "<repo>/tests/fixtures/readme/inputs/chained.py", line 2, in <module>
    1 / 0
    ~~^~~
ZeroDivisionError: division by zero

The above exception was the direct cause of the following exception:

...
```

**Report (stdout)**

```text
FOUND: exit code: 1
FOUND: python chained traceback blocks: 2
FOUND: python exception type (primary): ZeroDivisionError
FOUND: python exception message (primary): division by zero
FOUND: python traceback frame (first) (primary): <repo>/tests/fixtures/readme/inputs/chained.py:2 in <module>
FOUND: python traceback frame (last) (primary): <repo>/tests/fixtures/readme/inputs/chained.py:2 in <module>
FOUND: python traceback frame count (primary): 1
FOUND: python exception type (chained-1): ValueError
FOUND: python exception message (chained-1): while handling
FOUND: python traceback frame (first) (chained-1): <repo>/tests/fixtures/readme/inputs/chained.py:4 in <module>
FOUND: python traceback frame (last) (chained-1): <repo>/tests/fixtures/readme/inputs/chained.py:4 in <module>
FOUND: python traceback frame count (chained-1): 1
FOUND: python version: 3.12.3 (cpython)
FOUND: node version: v22.14.0
FOUND: gh version: gh version 2.102.0 (2026-09-30)
FOUND: environment variable count: 38
FOUND: environment variable names: AGENT_TRANSCRIPTS, CARGO_HOME, CURSOR_AGENT, CURSOR_AGENT_SOCKET, CURSOR_CONVERSATION_ID, CURSOR_REQUEST_ID, CURSOR_RIPGREP_PATH, CURSOR_SPAWN_CWD_HOP, CURSOR_WORKLOAD_CGROUP, DISPLAY, EXEC_DAEMON_STARTUP_TRACEPARENT, FORCE_COLOR, GH_TELEMETRY, GIT_DISCOVERY_ACROSS_FILESYSTEM, GIT_LFS_SKIP_SMUDGE, HOME, LANG, LC_ALL, NO_COLOR, NVM_BIN, NVM_CD_FLAGS, NVM_DIR, NVM_INC, OLDPWD, PATH, PS1, PWD, RUSTUP_HOME, RUST_VERSION, SHELL, SHLVL, TERM, USER, VNC_DPI, VNC_RESOLUTION, _, _ZO_DOCTOR, __CURSOR_SANDBOX_ENV_RESTORE
NOT FOUND: lock files in project root
HINT: web search keywords: ValueError while handling
```

### 4. Python SyntaxError

*FOUND reports SyntaxError even without a full traceback header.*

**Command**

```bash
python3 erroroadrunner.py --exit-code 1 --stderr tests/fixtures/readme/inputs/python_syntax_error.stderr --project-root tests/fixtures/readme/empty_root
```

**Input (trimmed)**

```text
  File "<repo>/tests/fixtures/readme/inputs/bad_syntax.py", line 1
    print('unclosed
          ^
SyntaxError: unterminated string literal (detected at line 1)
```

**Report (stdout)**

```text
FOUND: exit code: 1
FOUND: python exception type: SyntaxError
FOUND: python exception message: unterminated string literal (detected at line 1)
FOUND: python version: 3.12.3 (cpython)
FOUND: node version: v22.14.0
FOUND: gh version: gh version 2.102.0 (2026-09-30)
FOUND: environment variable count: 38
FOUND: environment variable names: AGENT_TRANSCRIPTS, CARGO_HOME, CURSOR_AGENT, CURSOR_AGENT_SOCKET, CURSOR_CONVERSATION_ID, CURSOR_REQUEST_ID, CURSOR_RIPGREP_PATH, CURSOR_SPAWN_CWD_HOP, CURSOR_WORKLOAD_CGROUP, DISPLAY, EXEC_DAEMON_STARTUP_TRACEPARENT, FORCE_COLOR, GH_TELEMETRY, GIT_DISCOVERY_ACROSS_FILESYSTEM, GIT_LFS_SKIP_SMUDGE, HOME, LANG, LC_ALL, NO_COLOR, NVM_BIN, NVM_CD_FLAGS, NVM_DIR, NVM_INC, OLDPWD, PATH, PS1, PWD, RUSTUP_HOME, RUST_VERSION, SHELL, SHLVL, TERM, USER, VNC_DPI, VNC_RESOLUTION, _, _ZO_DOCTOR, __CURSOR_SANDBOX_ENV_RESTORE
NOT FOUND: lock files in project root
HINT: web search keywords: SyntaxError unterminated string literal (detected at line 1)
```

### 5. Log line after traceback (INFO)

*HINT records INFO as a trailing colon line, not the exception type.*

**Command**

```bash
python3 erroroadrunner.py --exit-code 1 --log tests/fixtures/readme/inputs/python_with_info_trailing.log --project-root tests/fixtures/readme/empty_root
```

**Input (trimmed)**

```text
Traceback (most recent call last):
  File "<string>", line 1, in <module>
KeyError: 'missing'
INFO: retrying in 5s
```

**Report (stdout)**

```text
FOUND: exit code: 1
FOUND: python exception type: KeyError
FOUND: python exception message: 'missing'
FOUND: python traceback frame (first): <string>:1 in <module>
FOUND: python traceback frame (last): <string>:1 in <module>
FOUND: python traceback frame count: 1
FOUND: python version: 3.12.3 (cpython)
FOUND: node version: v22.14.0
FOUND: gh version: gh version 2.102.0 (2026-09-30)
FOUND: environment variable count: 38
FOUND: environment variable names: AGENT_TRANSCRIPTS, CARGO_HOME, CURSOR_AGENT, CURSOR_AGENT_SOCKET, CURSOR_CONVERSATION_ID, CURSOR_REQUEST_ID, CURSOR_RIPGREP_PATH, CURSOR_SPAWN_CWD_HOP, CURSOR_WORKLOAD_CGROUP, DISPLAY, EXEC_DAEMON_STARTUP_TRACEPARENT, FORCE_COLOR, GH_TELEMETRY, GIT_DISCOVERY_ACROSS_FILESYSTEM, GIT_LFS_SKIP_SMUDGE, HOME, LANG, LC_ALL, NO_COLOR, NVM_BIN, NVM_CD_FLAGS, NVM_DIR, NVM_INC, OLDPWD, PATH, PS1, PWD, RUSTUP_HOME, RUST_VERSION, SHELL, SHLVL, TERM, USER, VNC_DPI, VNC_RESOLUTION, _, _ZO_DOCTOR, __CURSOR_SANDBOX_ENV_RESTORE
NOT FOUND: lock files in project root
HINT: trailing colon line: INFO: retrying in 5s
HINT: web search keywords: KeyError 'missing'
```

### 6. pytest assertion (JUnit XML)

*FOUND pulls failure text from JUnit without re-running pytest.*

**Command**

```bash
python3 erroroadrunner.py --exit-code 1 --junit tests/fixtures/readme/inputs/pytest_assertion.junit.xml --project-root tests/fixtures/readme/empty_root
```

**Input (trimmed)**

```text
<?xml version="1.0" encoding="utf-8"?><testsuites name="pytest tests"><testsuite name="pytest" errors="0" failures="0" skipped="0" tests="0" time="0.009" timestamp="2026-10-11T13:44:37.956493+00:00" hostname="cursor" /></testsuites>
```

**Report (stdout)**

```text
FOUND: exit code: 1
FOUND: python version: 3.12.3 (cpython)
FOUND: node version: v22.14.0
FOUND: gh version: gh version 2.102.0 (2026-09-30)
FOUND: environment variable count: 38
FOUND: environment variable names: AGENT_TRANSCRIPTS, CARGO_HOME, CURSOR_AGENT, CURSOR_AGENT_SOCKET, CURSOR_CONVERSATION_ID, CURSOR_REQUEST_ID, CURSOR_RIPGREP_PATH, CURSOR_SPAWN_CWD_HOP, CURSOR_WORKLOAD_CGROUP, DISPLAY, EXEC_DAEMON_STARTUP_TRACEPARENT, FORCE_COLOR, GH_TELEMETRY, GIT_DISCOVERY_ACROSS_FILESYSTEM, GIT_LFS_SKIP_SMUDGE, HOME, LANG, LC_ALL, NO_COLOR, NVM_BIN, NVM_CD_FLAGS, NVM_DIR, NVM_INC, OLDPWD, PATH, PS1, PWD, RUSTUP_HOME, RUST_VERSION, SHELL, SHLVL, TERM, USER, VNC_DPI, VNC_RESOLUTION, _, _ZO_DOCTOR, __CURSOR_SANDBOX_ENV_RESTORE
NOT FOUND: junit failures (<repo>/tests/fixtures/readme/inputs/pytest_assertion.junit.xml)
NOT FOUND: junit errors (<repo>/tests/fixtures/readme/inputs/pytest_assertion.junit.xml)
NOT FOUND: junit skipped (<repo>/tests/fixtures/readme/inputs/pytest_assertion.junit.xml)
NOT FOUND: lock files in project root
```

### 7. Hostile OSC sequences stripped

*Report output contains no escape bytes; exception facts still FOUND.*

**Command**

```bash
python3 erroroadrunner.py --exit-code 1 --stderr tests/fixtures/readme/inputs/hostile_osc.stderr --project-root tests/fixtures/readme/empty_root
```

**Input (trimmed)**

```text
<OSC-8-bytes>Traceback (most recent call last):
  File "<string>", line 1, in <module>
RuntimeError: hostile demo
```

**Report (stdout)**

```text
FOUND: exit code: 1
FOUND: python exception type: RuntimeError
FOUND: python exception message: hostile demo
FOUND: python traceback frame (first): <string>:1 in <module>
FOUND: python traceback frame (last): <string>:1 in <module>
FOUND: python traceback frame count: 1
FOUND: python version: 3.12.3 (cpython)
FOUND: node version: v22.14.0
FOUND: gh version: gh version 2.102.0 (2026-09-30)
FOUND: environment variable count: 38
FOUND: environment variable names: AGENT_TRANSCRIPTS, CARGO_HOME, CURSOR_AGENT, CURSOR_AGENT_SOCKET, CURSOR_CONVERSATION_ID, CURSOR_REQUEST_ID, CURSOR_RIPGREP_PATH, CURSOR_SPAWN_CWD_HOP, CURSOR_WORKLOAD_CGROUP, DISPLAY, EXEC_DAEMON_STARTUP_TRACEPARENT, FORCE_COLOR, GH_TELEMETRY, GIT_DISCOVERY_ACROSS_FILESYSTEM, GIT_LFS_SKIP_SMUDGE, HOME, LANG, LC_ALL, NO_COLOR, NVM_BIN, NVM_CD_FLAGS, NVM_DIR, NVM_INC, OLDPWD, PATH, PS1, PWD, RUSTUP_HOME, RUST_VERSION, SHELL, SHLVL, TERM, USER, VNC_DPI, VNC_RESOLUTION, _, _ZO_DOCTOR, __CURSOR_SANDBOX_ENV_RESTORE
NOT FOUND: lock files in project root
HINT: web search keywords: RuntimeError hostile demo
```

### 8. Node Module Not Found

*FOUND captures Node headline and stack frames from real node output.*

**Command**

```bash
python3 erroroadrunner.py --exit-code 1 --log tests/fixtures/readme/inputs/node_module_not_found.stderr --project-root tests/fixtures/readme/empty_root
```

**Input (trimmed)**

```text
Error [ERR_MODULE_NOT_FOUND]: Cannot find package 'missing-xyz-module-123' imported from <repo>/[eval]
    at Object.getPackageJSONURL (node:internal/modules/package_json_reader:268:9)
    at packageResolve (node:internal/modules/esm/resolve:768:81)
    at moduleResolve (node:internal/modules/esm/resolve:854:18)
    at defaultResolve (node:internal/modules/esm/resolve:984:11)
    at ModuleLoader.defaultResolve (node:internal/modules/esm/loader:685:12)
    at #cachedDefaultResolve (node:internal/modules/esm/loader:634:25)
    at ModuleLoader.resolve (node:internal/modules/esm/loader:617:38)
...
```

**Report (stdout)**

```text
FOUND: exit code: 1
FOUND: node error code: ERR_MODULE_NOT_FOUND
FOUND: node stack frame (first): node:internal/modules/package_json_reader:268 in Object.getPackageJSONURL
FOUND: node stack frame (last): node:diagnostics_channel:344 in TracingChannel.tracePromise
FOUND: node stack frame count: 10
FOUND: python version: 3.12.3 (cpython)
FOUND: node version: v22.14.0
FOUND: gh version: gh version 2.102.0 (2026-09-30)
FOUND: environment variable count: 38
FOUND: environment variable names: AGENT_TRANSCRIPTS, CARGO_HOME, CURSOR_AGENT, CURSOR_AGENT_SOCKET, CURSOR_CONVERSATION_ID, CURSOR_REQUEST_ID, CURSOR_RIPGREP_PATH, CURSOR_SPAWN_CWD_HOP, CURSOR_WORKLOAD_CGROUP, DISPLAY, EXEC_DAEMON_STARTUP_TRACEPARENT, FORCE_COLOR, GH_TELEMETRY, GIT_DISCOVERY_ACROSS_FILESYSTEM, GIT_LFS_SKIP_SMUDGE, HOME, LANG, LC_ALL, NO_COLOR, NVM_BIN, NVM_CD_FLAGS, NVM_DIR, NVM_INC, OLDPWD, PATH, PS1, PWD, RUSTUP_HOME, RUST_VERSION, SHELL, SHLVL, TERM, USER, VNC_DPI, VNC_RESOLUTION, _, _ZO_DOCTOR, __CURSOR_SANDBOX_ENV_RESTORE
NOT FOUND: node error headline
NOT FOUND: lock files in project root
HINT: web search keywords: ERR_MODULE_NOT_FOUND
```

More captured scenarios (JUnit mix, hostile symlink refusal, additional Node errors) live under `tests/fixtures/readme/` and are checked by `tests/test_goldens.py`.

## Development

Requires Python 3.12 or later.

With uv (the lockfile is `uv.lock`, and CI runs the same commands; CI provisions Python with `astral-sh/setup-uv`, not `actions/setup-python`):

```bash
uv sync --locked
uv run pytest -q tests
```

Tests are grouped with pytest markers: `success`, `failure`, and `adversarial`.

### CI setup evidence

The vendor gate and each Python × lane test job write and upload their setup JUnit
before the mutation checks or pytest. The `setup-identity` artifact collects
setup separately from the normal `failure-identity` test reports; a failed
setup step never becomes a passing or fabricated test result. If the vendor
gate blocks the test matrix, only the vendor report is expected for setup.
A runner cancellation, timeout, or failure before the reporting script can
run may still leave a missing report.

### Component boundaries

| Module | Responsibility |
| --- | --- |
| `erroroadrunner.py` | CLI dispatch, error-triggered control flow, triage/squad coordination, report assembly and output. This is the installed console entry. |
| `errlib/sentinel.py` | Command execution and streaming capture, bounded ring buffers, timeout/signal handling, stop/go detection, and the read-only process-group probe used by 🐺 nudges. |
| `errlib/triage.py` | Evidence parsing and classification, the plain report, and artifact digest. |
| `errlib/vital_monitor.py` | Numeric vital signs and explicit attempt-local repeated-work observations (aggregate advisories, no watcher). |
| `errlib/squad.py` | JUnit failure records, code/history/web investigations, and hypothesis merging. |
| `errlib/` | Also houses shared error-input, Actions-log, redaction, and version helpers, and the 🧭 error guide (with ONTO's knowledge graph). |

The controller uses sentinel for monitoring and loads triage and squads only
when needed. Both `run` escalation and explicit `squad` investigation use the
same report assembly; the standalone bundle uses this controller too.

The packaged distribution includes these components. A genuinely standalone
single file is produced by `scripts/build_standalone.py` (`ErroRR.py`); the
checkout modules alone are not a self-contained single-file distribution.

### Build a standalone Python file

From a complete source checkout, build the standalone file using Python 3.12+:

```bash
python scripts/build_standalone.py dist/ErroRR.py
python dist/ErroRR.py triage ModuleNotFoundError: No module named example
python dist/ErroRR.py run -- python -c "raise RuntimeError('demo')"
python dist/ErroRR.py --paste
```

Copy the generated `dist/ErroRR.py` to another directory or machine and
run it with Python 3.12+ (✅ 3.12 confirmed by SHA comparison / 🧪 built and tested on the newest 3.x / ⭐ recommended: the newest 3.x). It embeds the project-owned stdlib modules at build time;
no network or pip installation is needed. The generator is the maintained source
of the bundled file. The bundle installs an internal import hook while executing
and refuses to run if one of its backend module names is already imported in the
same Python interpreter. Its version can be `unknown` outside an installed
package or checkout. CI still needs to validate cross-platform behavior. The
bundle has not yet been registered in the parent vendor catalog.

OLNM can execute the generated `ErroRR.py` as a child process with an argv
list, or embed its source and call `main(argv)` in a namespace, following its
existing bundled-tool pattern. Namespace execution does not require `__file__`.
The OLNM command itself and source pin have not yet been implemented.

#### Proposed shared packaging path (local prototype)

The existing `scripts/build_standalone.py dist/ErroRR.py` command and OLNM
filename stay unchanged. To package the same generated bytes as a uv tool:

```bash
python scripts/build_standalone.py --uv-tool dist/uv-tool
uv tool install dist/uv-tool
```

This uses the unmodified common builder pinned directly from the parent in `vendor.lock.json`.
The temporary package module is named `erroroadrunner.py` because the shared
builder requires lowercase module names; it is byte-identical to `ErroRR.py`.
The only console command is `erroroadrunner`. The distribution name and
version remain `err-o-roadrunner` and `0.6.0`.
There are no Python runtime dependencies; packaging requires setuptools.
The source checkout's multi-file Hatch distribution uses the same controller.
These are alternative installation forms of the same distribution, not two packages to
install together. This proposal does not wire OLNM or register the bundle in
the parent vendor catalog. The Aoi consumer record must follow actual adoption.

#### Calling from OLNM and other hosts

To avoid collisions between bundled module names and the host interpreter,
prefer a child process with an argument list. With the existing `cli_args`
module available, the same common runner can be used by other tools too:

```python
import sys
from cli_args import Command, run_command

command = Command((sys.executable, "ErroRR.py", "--paste"))
result = run_command(command, stdin="ValueError: invalid input\n", timeout=20)  # seconds
print(result.stdout, end="")
print(result.returncode)
```

`run_command` buffers output; it does not provide live streaming. OLNM's
existing subprocess pattern can instead inherit stdin/stdout/stderr for
interactive paste and incremental output. Both approaches avoid shell
interpretation by passing an argument list. `cli_args` is optional for the
standalone file itself. OLNM integration and the source pin are pending.


## Patient-friendly entry point

Use the same entry point for initial assessment, diagnosis and treatment guidance.
Quotes are optional for ordinary words (shell metacharacters still require quoting).

```sh
python erroroadrunner.py triage ImportError
python erroroadrunner.py diagnose No module named yaml
python erroroadrunner.py guide ImportError
python erroroadrunner.py guide No module named yaml
```

```python
import erroroadrunner as err

report = err.diagnose(stderr_text="ImportError")
hits = err.guide("ImportError")
```

The clinical workflow is sentinel (intake), triage (assessment), diagnosis
(evidence analysis), guide (clinical knowledge), treatment (candidate fixes),
follow-up (verification), and corpus (case history). Squad provides specialist
investigation. Diagnosis currently shares the triage engine; no duplicate
engine is introduced. The guide accepts a prebuilt index via its public
Python API or the CLI `--guide` option.

## Reuse combined Actions step collection

Step analysis reuses `_collect_log_wide` for official errors, workflow errors and
pytest failures, replacing three separate passes. Cancellation checks reuse the
collected official messages; the redundant second scan used identical matching
and stripping logic. Existing standalone collectors remain available internally.
No error prioritization, output schema, dependencies or network behavior changed.

```sh
python -S -m unittest discover -s tests -p test_actions_log.py
python -S -m scripts.benchmark_step_scan
```

Two tests compare combined/separate collectors and check ordinary output,
cancellation, failure evidence, body identity and a process-exit message mentioning
timeout. The pinned-baseline benchmark compares every step metadata field on
20000 ordinary lines and the same log with three error records appended.
CPython 3.12.14/Linux, one warmup plus seven alternating timing samples:
ordinary median 13.277 ms → 11.575 ms; error median 12.146 ms → 10.951 ms.
Raw evidence is in the TOON below. Parsing/input construction and
full-report rendering excluded. No build-time, memory or full-CI speedup claimed.

~~~toon performance-evidence
baseline_sha: ff947a32ffdf89f69a372287adb8a9372b11b4b5
python: "3.12.14 (main, Aug 25 2026, 14:00:49) [Clang 22.1.3 ]"
records[2]:
  - kind: ordinary
    lines: 20000
    samples_ns:
      baseline[7]: 13295858,12946222,14029092,13485464,13106152,13276920,13064319
      combined[7]: 11686700,11340152,11574826,11312050,10985838,12269011,11760326
    median_ns:
      baseline: 13276920
      combined: 11574826
  - kind: error
    lines: 20003
    samples_ns:
      baseline[7]: 12668353,11636008,12665950,12145806,10846019,11311689,15173527
      combined[7]: 10806538,11043686,10676412,12292447,11980476,10771065,10951085
    median_ns:
      baseline: 12145806
      combined: 10951085
~~~
