# ErrORR footprint (`errorr-footprint/v1`)

ErrORR prints a triage report and can write a `sentinel-report/v1` JSON file
on `run` escalation or an explicit `squad` investigation. Neither is a fleet
record: no workflow uploads the sentinel JSON, and the JUnit goldens are text. This schema is the small
stable shape those observations need before ONTO can draw them.

The corpus ledger, goldens and adoption evidence are the sources. Derive the
footprint from the current checkout without creating a file:

```bash
python3 -S scripts/usage_graph.py from-checkout
```

To export for another tool, specify only the outputs needed:

```bash
python3 -S scripts/usage_graph.py from-checkout --out /tmp/fleet.json --events /tmp/triage.jsonl --view /tmp/fleet.md
```

The pinned ONTO modules in `errlib/` supply both vocabulary validation and Mermaid
rendering. No external checkout is needed. Generated summaries are not committed.

## `errorr-triage-event/v1` (JSONL)

One object per harvested JUnit golden. Paths and environment names stay in the
golden file; the event keeps the join keys and the headline.

| Field | Meaning |
| --- | --- |
| `schema` | `errorr-triage-event/v1` |
| `repository` | `owner/name` recorded on the corpus row |
| `run_id`, `run_url` | GitHub Actions run that produced the artifact |
| `artifact` | Artifact name |
| `case_id` | Corpus manifest id (unique in one file) |
| `observed_at` | Manifest timestamp |
| `classification` | `well_handled`, `partial`, or `unknown` (from `errlib.error_input.report_richness`) |
| `exception_type` | Pytest exception type, or the first Dart error line, capped at 80 characters |
| `failure_count`, `error_count` | Integers from the `junit failures` / `junit errors` FOUND lines, or null |
| `found_keys` | Which richness keys were present on FOUND lines (canonical richness keys: pytest exception type, Dart error, collection error, system-err, testcase classname, Playwright error, collection import mismatch; two or more is `well_handled`, one is `partial`) |

`case_id` is a key of the events file after shaping, not of the raw manifest.
Exact repeated rows collapse (`duplicate_manifest_rows`). When several different
rows share one id and one golden path, the event keeps the row whose `sha256`
matches the XML still on disk and lists the others in `colliding_sources`
(`colliding_manifest_rows`). A shared id that points at two files, or at a file
matching none of the recorded hashes, stops the export. `repository` + `run_id`
is not a key: a matrix run has several artifacts.

## `errorr-footprint/v1` (JSON)

Aggregates the events with the adoption snapshot (`docs/usage/adoption.toon`, 📜 TOON original):

- `totals` — case counts and exception-type counts
- `repositories[]` — `harvest_source`, `uses[]` (`feature`, `kind`, `evidence`), `triage`
- `renames[]` — older corpus names that now point at another public repository
- `vendor_entries_sourcing_errorr` — count of `vendor-consumers.json` entries whose source repository is ErrORR
- `workflow_invocations_outside_errorr` — workflow calls found outside this repository (empty in the 2026-11-24 snapshot)
- Classification and events are derived from the saved goldens, not stored as separate snapshots.

`uses[].kind` is a single token such as `documented`, `catalog`, `harvest-step`, or `workflow`.
It is an observation label, not proof that a step ran on a given day.

## ONTO graph

`usage_graph.py graph` prints `{nodes, edges}` for `ontology.violations` and
DRAgoWing's `relation_mermaid.graph_mermaid` (`errlib/relation_mermaid.py`, locked).

| Relation | From | To | `basis` |
| --- | --- | --- | --- |
| `exposes` | Tool | Feature | |
| `observed_use` | Repository | Feature | the use `kind` |
| `harvests` | Feature `corpus-harvest` | Repository | `source-list` |
| `triaged` | Repository | Outcome | case count |
| `same_as` | Repository | Repository | `renamed` |

Classes are `Tool`, `Feature`, `Repository`, and `Outcome`. Repositories with no
use, no harvest listing, and no triage cases stay in the JSON inventory and out
of the diagram, so the picture stays the path from repositories through ErrORR
features to outcomes.

`relation_mermaid.graph_mermaid` does not draw the node `type`. The `name` is the
label. No DRAgoWing change is required for that; a type badge on the node would be
the only addition worth making there later.

## Case-level provenance

`usage_graph.py case-graph` reads the current local corpus, independently of the
saved aggregate. One `FailureCase` is one manifest item, not necessarily one
failed test. Runs are keyed by repository and run ID, not by artifact name.
A case links to the saved JUnit XML, triage output and assessment. The
`derived_from` relation records the manifest pairing, not a re-execution.
Assessments describe available signals, not established causes. Evidence nodes
carry corpus-relative paths and SHA-256 digests, not copied log or XML bodies.
When the original vanished and the same path now holds a different XML, the
historical record keeps the ledger link, not a link to that replacement.

JSON uses ONTO's `nodes` and `edges` shape, with an independent
`expected_links` list of directed triples for coverage checks. It allows a
consumer to tell whether a required link is absent despite both endpoints
being available, or whether an endpoint is missing or explicitly unavailable.
A missing file or checksum mismatch is not counted as linked evidence.
`--format markdown` requires a case ID and
`--revision` with the full Git commit SHA of the inspected corpus. For an
unmodified checked-in corpus, use `git rev-parse HEAD`. GitHub file links
use that commit and the displayed digests identify the inspected content.
