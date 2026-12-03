#!/usr/bin/env bash
set -euo pipefail

if git diff --quiet && [ -z "$(git ls-files --others --exclude-standard tests/fixtures)" ]; then
  echo "No new corpus entries in confirmed scope; see coverage summary for unavailable repositories."
  exit 0
fi

# One rolling branch: a push updates the open PR; nothing accumulates when PR creation is blocked.
branch="corpus/harvest"
git config user.name "github-actions[bot]"
git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
git switch -c "$branch"
git add tests/fixtures
git commit -m "失敗コーパスを自動収集 ($(date -u +%F))"
git push --force origin "HEAD:$branch"
title="失敗コーパスの定期収集 $(date -u +%F)"
notice="失敗コーパスの定期収集: PR を開いてください"
note=$(gh issue list --state open --limit 100 --json number,title --jq "map(select(.title == \"$notice\")) | .[0].number // empty")
existing=$(gh pr list --base main --head "$branch" --state open --json number --jq '.[0].number // empty')
if [ -n "$existing" ]; then
  gh pr edit "$existing" --title "$title" --body-file "$RUNNER_TEMP/harvest-summary.md"
  echo "Refreshed PR #$existing" >> "$GITHUB_STEP_SUMMARY"
elif gh pr create --base main --head "$branch" --title "$title" --body-file "$RUNNER_TEMP/harvest-summary.md"; then
  existing="new"
fi
if [ -n "$existing" ]; then
  if [ -n "$note" ]; then gh issue close "$note" --comment "PR ができたので閉じます。"; fi
  exit 0
fi

# This token may not open PRs: leave one issue with a one-tap link, rewritten on every run.
link="https://github.com/${GITHUB_REPOSITORY}/compare/main...$branch?expand=1"
{
  echo "ブランチ \`$branch\` は検証を通って push 済みです。次のリンクから PR を開けます。"
  echo
  echo "$link"
  echo
  head -c 60000 "$RUNNER_TEMP/harvest-summary.md"
} > "$RUNNER_TEMP/harvest-notice.md"
if [ -n "$note" ]; then
  gh issue edit "$note" --body-file "$RUNNER_TEMP/harvest-notice.md"
else
  gh issue create --title "$notice" --body-file "$RUNNER_TEMP/harvest-notice.md"
fi
echo "PR creation refused; the notice issue links to $link" >> "$GITHUB_STEP_SUMMARY"
