"""CI helper commands for Err-o-RoadRunner declarative workflows."""
from __future__ import annotations

import argparse
import datetime
import importlib
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

SMOKE_MODULES = (
    "erroroadrunner",
    "triage",
    "sentinel",
    "squad",
    "errlib.actions_log",
    "errlib.junit_redact",
    "errlib.project_version",
)


def _run(cmd: list[str], *, cwd: Path | None = None, check: bool = True,
         capture: bool = False) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        cwd=str(cwd) if cwd else None,
        text=True,
        capture_output=capture,
        check=check,
    )


def _append_summary(text: str) -> None:
    target = os.environ.get("GITHUB_STEP_SUMMARY")
    if target:
        with open(target, "a", encoding="utf-8") as handle:
            handle.write(text)


def cmd_verify_vendor() -> int:
    _run([sys.executable, "-S", ".vendor-sync-tools/vendor_sync.py", "check", "--manifest", "vendor.lock.json"], cwd=ROOT)
    _run([sys.executable, "-S", ".vendor-sync-tools/vendor_sync.py", "recreate", "--manifest", "vendor.lock.json"], cwd=ROOT)
    return 0


def cmd_import_smoke() -> int:
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    for mod in SMOKE_MODULES:
        importlib.import_module(mod)
    return 0


def cmd_run_tests(*, run_ci_setup: str, run_junit: str, junitxml: Path) -> int:
    (ROOT / junitxml).parent.mkdir(parents=True, exist_ok=True)
    targets: list[str] = []
    if run_ci_setup == "true":
        targets.extend(["tests/test_ci_setup_junit.py", "tests/test_ci_setup_timeout_replays.py"])
    if run_junit == "true":
        targets.extend(["tests/test_junit.py", "tests/test_junit_redact.py", "tests/test_artifact_digest.py"])
    if not targets:
        targets = ["tests"]
    result = _run(["uv", "run", "pytest", "-q", *targets, f"--junitxml={junitxml}"], cwd=ROOT, check=False)
    return result.returncode


def cmd_publish_coverage(*, summary: Path) -> int:
    if not summary.is_file():
        _append_summary("Collection unavailable; no coverage report was produced.\n")
        return 1
    _append_summary(summary.read_text(encoding="utf-8"))
    return 0


def cmd_prepare_corpus_goldens() -> int:
    _run([sys.executable, "-S", "scripts/harvest_corpus.py", "jobs"], cwd=ROOT)
    _run([sys.executable, "-S", "scripts/capture_goldens.py", "junit-corpus"], cwd=ROOT)
    return 0


def cmd_harvest_pr(*, summary: Path, notice_file: Path) -> int:
    diff = _run(["git", "diff", "--quiet"], cwd=ROOT, check=False)
    untracked = _run(["git", "ls-files", "--others", "--exclude-standard", "tests/fixtures"],
                     cwd=ROOT, capture=True).stdout.strip()
    if diff.returncode == 0 and not untracked:
        print("No new corpus entries in confirmed scope; see coverage summary for unavailable repositories.")
        return 0

    branch = "corpus/harvest"
    today = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d")
    _run(["git", "config", "user.name", "github-actions[bot]"], cwd=ROOT)
    _run(["git", "config", "user.email", "41898282+github-actions[bot]@users.noreply.github.com"], cwd=ROOT)
    _run(["git", "switch", "-c", branch], cwd=ROOT)
    _run(["git", "add", "tests/fixtures"], cwd=ROOT)
    _run(["git", "commit", "-m", f"失敗コーパスを自動収集 ({today})"], cwd=ROOT)
    _run(["git", "push", "--force", "origin", f"HEAD:{branch}"], cwd=ROOT)

    title = f"失敗コーパスの定期収集 {today}"
    notice = "失敗コーパスの定期収集: PR を開いてください"
    note = _run([
        "gh", "issue", "list", "--state", "open", "--limit", "100",
        "--json", "number,title", "--jq", f'map(select(.title == "{notice}")) | .[0].number // empty',
    ], cwd=ROOT, capture=True).stdout.strip()
    existing = _run([
        "gh", "pr", "list", "--base", "main", "--head", branch,
        "--state", "open", "--json", "number", "--jq", ".[0].number // empty",
    ], cwd=ROOT, capture=True).stdout.strip()

    if existing:
        _run(["gh", "pr", "edit", existing, "--title", title, "--body-file", str(summary)], cwd=ROOT)
        _append_summary(f"Refreshed PR #{existing}\n")
    else:
        created = _run([
            "gh", "pr", "create", "--base", "main", "--head", branch,
            "--title", title, "--body-file", str(summary),
        ], cwd=ROOT, check=False)
        if created.returncode == 0:
            existing = "new"

    if existing:
        if note:
            _run(["gh", "issue", "close", note, "--comment", "PR ができたので閉じます。"], cwd=ROOT)
        return 0

    repo = os.environ.get("GITHUB_REPOSITORY", "")
    link = f"https://github.com/{repo}/compare/main...{branch}?expand=1"
    summary_head = summary.read_bytes()[:60000].decode("utf-8", errors="ignore")
    notice_file.write_text(
        f"ブランチ `{branch}` は検証を通って push 済みです。次のリンクから PR を開けます。\n\n{link}\n\n{summary_head}",
        encoding="utf-8",
    )
    if note:
        _run(["gh", "issue", "edit", note, "--body-file", str(notice_file)], cwd=ROOT)
    else:
        _run(["gh", "issue", "create", "--title", notice, "--body-file", str(notice_file)], cwd=ROOT)
    _append_summary(f"PR creation refused; the notice issue links to {link}\n")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("verify-vendor", help="Check and recreate locked vendor snapshot.")
    sub.add_parser("import-smoke", help="Smoke import root entrypoints and errlib modules.")

    rt = sub.add_parser("run-tests", help="Run affected or full pytest suite with JUnit output.")
    rt.add_argument("--run-ci-setup", default=os.environ.get("RUN_CI_SETUP_TESTS", "false"), help="Run ci-setup tests.")
    rt.add_argument("--run-junit", default=os.environ.get("RUN_JUNIT_TESTS", "false"), help="Run junit tests.")
    rt.add_argument("--junitxml", type=Path, default=Path("reports/junit.xml"), help="JUnit XML output path.")

    pc = sub.add_parser("publish-coverage", help="Append harvest summary Markdown to GITHUB_STEP_SUMMARY.")
    pc.add_argument("--summary", type=Path, required=True, help="Harvest summary Markdown file.")

    sub.add_parser("prepare-corpus-goldens", help="Update harvest jobs and capture corpus goldens.")

    hp = sub.add_parser("harvest-pr", help="Commit harvested corpus and open/refresh rolling PR.")
    hp.add_argument("--summary", type=Path, required=True, help="Harvest summary Markdown file.")
    hp.add_argument("--notice", type=Path, required=True, help="Fallback notice Markdown path.")

    args = parser.parse_args(argv)
    if args.command == "verify-vendor":
        return cmd_verify_vendor()
    if args.command == "import-smoke":
        return cmd_import_smoke()
    if args.command == "run-tests":
        return cmd_run_tests(run_ci_setup=args.run_ci_setup, run_junit=args.run_junit, junitxml=args.junitxml)
    if args.command == "publish-coverage":
        return cmd_publish_coverage(summary=args.summary)
    if args.command == "prepare-corpus-goldens":
        return cmd_prepare_corpus_goldens()
    if args.command == "harvest-pr":
        return cmd_harvest_pr(summary=args.summary, notice_file=args.notice)
    raise SystemExit(2)


if __name__ == "__main__":
    raise SystemExit(main())
