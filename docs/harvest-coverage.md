# Harvest coverage

The scheduled `.github/workflows/harvest-corpus.yml` (`scripts/harvest_corpus.py harvest`)
uses a 90-minute timeout, preserves the JSON/Markdown reports even on collection
failure, publishes Markdown to the job summary, and reuses it verbatim as the generated
corpus PR body. No automatic merge is performed.

When the workflow token may not open pull requests, the run still succeeds: it pushes
`corpus/harvest` and leaves one issue, 「失敗コーパスの定期収集: PR を開いてください」,
with a link that opens the PR in one tap. Later runs rewrite that issue and close it once
the PR exists.

If a fast-forward publication is refused, the validated commit is preserved under
`refs/tags/corpus-recovery/<commit SHA>` without changing the rolling branch or PR.
If that push also fails, the workflow prepares a verified Git bundle containing only
the validated fixture commit relative to its parent, and uploads it as the separate
`harvest-recovery` artifact for 14 days. Raw downloads and the working directory are
not included. The publication step remains failed even when recovery succeeds.
A failed artifact upload does not confirm retention.

To inspect a downloaded recovery bundle in a clone that has its prerequisite commit:

```sh
git bundle verify harvest-recovery.bundle
git fetch harvest-recovery.bundle refs/heads/corpus/harvest:refs/heads/corpus/recovered
git show --stat corpus/recovered
```

Review the recovered evidence against current main, preserving existing manifest rows,
payloads, and the original commit. Do not force-push or delete the recovery ref before
successful integration. A bundle requires its original parent and does not by itself
establish that a merge is safe.

The JSON `repositories` mapping records each requested repository, its status,
number of failed runs returned, checked result files, and failures with stage,
run ID, artifact name and reason. `failures` also contains the aggregate list.

- `complete`: a valid failed-run query confirmed no relevant failed runs, or at
  least one readable test result was inspected without collection failures.
- `partial`: at least one readable test result was inspected, but other work in
  that repository failed or an artifact expired.
- `unavailable`: no readable result was confirmed and the repository could not be
  confirmed to have no failed runs. Empty/malformed artifacts, missing result
  artifacts, API/download failures and expired-only artifacts fall here.

With `--allow-partial`, at least one `complete` or `partial` repository is required.
If every repository is unavailable (or the source list is empty), exit status is 1
and corpus manifests/files are untouched. Expiration remains visible; it is never
evidence that no failures occurred. Without `--allow-partial`, any recorded failure
still prevents writes and exits 1. All statuses describe the configured recent-run
window and per-repository new-entry limit, rather than unlimited historical coverage.

That window is the raw-result retention, 14 days (`RUN_WINDOW_DAYS`): a failed run last
updated earlier keeps only its 90-day `failure-identity` receipt, so the daily harvest
already had its chance at the raw results. Such runs are left out of the query and
counted per repository as `older_failed_runs` (listed in the summary), so a repository
with only aged failures is `complete` for the window rather than `unavailable`. A run
without a readable timestamp stays in scope. `Dependabot Updates` runs are skipped like
Copilot review runs: they never upload test results.

A successful empty run query is affirmative evidence that no collection is needed
in that scope, so it counts as complete even without an artifact. A failed run
query returning invalid/empty response text does not count as that evidence.
Zero new entries means only that no new entries were found in confirmed scope;
`status`, `repositories`, and `failures` must be checked for collection gaps. Existing
corpus entries do not establish current coverage: their artifacts are rechecked.

The schedule itself is not run as a PR check: its cross-repository permissions and
PR creation still require validation after placement on main. Offline regression
tests exercise collection failure, partial/full success, empty run lists, expiration,
invalid responses, missing targets and already recorded artifacts.
