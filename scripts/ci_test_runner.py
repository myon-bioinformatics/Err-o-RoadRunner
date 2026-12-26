#!/usr/bin/env python3
"""Declarative CI helpers for Err-o-RoadRunner: module import smoke, suite-selected pytest via cli_args,
and the 🎭 role report that gates the suite's own sentinel observation."""
from __future__ import annotations

import argparse
import importlib
import json
import os
import re
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SMOKE_MODULES = (
    "erroroadrunner",
    "errlib.triage",
    "errlib.sentinel",
    "errlib.squad",
    "errlib.actions_log",
    "errlib.junit_redact",
    "errlib.project_version",
)

# Exact integrated provider checkouts observed in successful EoRR CI 48651496889,
# job 149528133750. Keep the existing sparse import boundaries and real Git history.
# NagoyAction then moved to 956d394: `role-report` reads the observation and its plan from stdin and, with
# `--report PATH`, keeps the report in that file and one 🎭 line in the log.
# 2026-12-23: all five moved to their green `main` heads. SakAnalytics' statistics now live in
# `sakalib/metrics.py` (`sakanalytics.py` only re-exports them), so that file is the one fetched and loaded.
COLLECT_PROVIDERS = {
    "NagoyAction": ("1b0b58d177be3f3f0d32a2d5f2d2250b8f96d22b",
                    ("/nagoyaction.py", "/nagoyalib/__init__.py", "/nagoyalib/role_tests.py", "/nagoyalib/parallel.py",
                     "/vendor/cli_args.py")),
    "ONTO": ("1a13f3f6c2653c337b05a6e41094fe6d925b1bcb", ("/onto.py",)),
    "ascii_artist": ("1b1363a09bb5d24f62325d873d4fee69f38d43ec", ("/ascii_artist.py",)),
    "PythDRagoras": ("1573aa43d86abd03e9481b0aa1fb596b79869ee2", ("/pythlib/conditions.py",)),
    "SakAnalytics": ("550e1fabc36d337b8e8c22b9229a1669d5c96b2e", ("/sakalib/metrics.py",)),
}

# 🛤 The full suite runs as two lanes on separate runners. `heavy` is these files; `rest` is `tests` without
# them (the same list as --ignore), so every test file is in exactly one lane. Targeted suites stay in `rest`.
HEAVY_LANE = ("tests/test_version.py", "tests/test_triage.py", "tests/test_corpus.py", "tests/test_benchmarks.py",
              "tests/test_guide.py", "tests/test_squad.py")


if __name__ == "__main__" and not __package__:
    sys.path.insert(0, str(ROOT))
from scripts.cli_support import load_cli_args


def select_targets(run_ci_setup: str, run_junit: str) -> list[str]:
    """Select targeted test files from change-detection flags, defaulting to full tests/."""
    targets: list[str] = []
    if run_ci_setup == "true":
        targets.extend(["tests/test_ci_setup_junit.py", "tests/test_ci_setup_timeout_replays.py"])
    if run_junit == "true":
        targets.extend(["tests/test_junit.py", "tests/test_junit_redact.py", "tests/test_artifact_digest.py"])
    return targets or ["tests"]


def lane_targets(targets: list[str], lane: str | None) -> list[str]:
    """Narrow the full suite to one lane; a targeted selection is already narrow and belongs to `rest`."""
    if lane is None:
        return targets
    if targets != ["tests"]:
        if lane != "rest":
            raise ValueError(f"targeted suites run in the rest lane, not {lane}")
        return targets
    return list(HEAVY_LANE) if lane == "heavy" else ["tests", *(f"--ignore={path}" for path in HEAVY_LANE)]


def duplicate_python_version() -> str:
    """When uv's moving 3.x and this stable 3.15 resolve to one executable, return its exact version."""
    v = sys.version_info
    if sys.implementation.name != "cpython" or v[:2] != (3, 15) or v.releaselevel != "final":
        return ""
    try:
        listed = subprocess.run(
            ["uv", "python", "list", "cpython@3", "--only-downloads", "--output-format", "json"],
            cwd=ROOT, check=True, timeout=10, text=True, stdout=subprocess.PIPE,
        )
        # An already installed 3.15 can win the local resolution even when uv
        # could choose a newer stable minor on a clean runner.
        available = json.loads(listed.stdout)
        if not isinstance(available, list) or any(not isinstance(row, dict) for row in available):
            return ""
        stable = []
        for row in available:
            version = row.get("version")
            if (row.get("implementation") == "cpython" and row.get("variant") == "default"
                    and isinstance(version, str) and re.fullmatch(r"3\.\d+\.\d+", version)):
                stable.append(tuple(map(int, version.split("."))))
        if max(stable, default=()) != v[:3]:
            return ""
        with tempfile.TemporaryDirectory(prefix="eorr-python-") as directory:
            env = Path(directory)
            subprocess.run(
                ["uv", "venv", "--python", "3", "--managed-python", str(env)],
                cwd=ROOT, check=True, timeout=45, stdout=sys.stderr,
            )
            latest = env / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
            return f"{v.major}.{v.minor}.{v.micro}" if latest.samefile(sys.executable) else ""
    except (OSError, subprocess.SubprocessError, ValueError):
        print("Latest managed Python identity unconfirmed; retain its test lane.", file=sys.stderr)
        return ""


def run_smoke() -> int:
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    for module_name in SMOKE_MODULES:
        importlib.import_module(module_name)
    return 0


def checkout_provider(checkout: Path, url: str, commit: str, paths: tuple[str, ...]) -> None:
    """Materialize an exact sparse Git checkout using the existing command provider."""
    checkout.mkdir()
    cli_args = load_cli_args()
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0")

    def git(*args: str, capture: bool = False):
        return cli_args.run_command(cli_args.Command(("git", *args)), cwd=checkout,
                                    env=env, check=True, capture=capture, timeout=60)

    git("init", "-q")
    git("remote", "add", "origin", url)
    git("sparse-checkout", "set", "--no-cone", "--", *paths)
    git("-c", "protocol.version=2", "fetch", "--no-tags", "--no-recurse-submodules",
        "--depth=1", "--filter=blob:none", "origin", commit)
    git("checkout", "--quiet", "--detach", commit)
    if git("rev-parse", "HEAD", capture=True).stdout.strip() != commit:
        raise RuntimeError(f"provider commit mismatch: {url}")
    if not all((checkout / path.lstrip("/")).is_file() for path in paths):
        raise RuntimeError(f"provider files missing: {url}")


def prepare_collect_providers(root: Path) -> None:
    # Initialize the vendored loader on the caller thread. Each checkout has
    # its own Git directory and immutable commit; only the receipt order is shared.
    load_cli_args()

    def fetch(item):
        name, (commit, paths) = item
        checkout_provider(root / name, f"https://github.com/myon-bioinformatics/{name}.git", commit, paths)
        return name, commit

    with ThreadPoolExecutor(max_workers=3) as pool:
        # map emits verified results in declaration order and propagates failures.
        # The context waits for active checkouts before temporary-root cleanup.
        for name, commit in pool.map(fetch, COLLECT_PROVIDERS.items()):
            print(f"collect provider {name}: {commit}", flush=True)


def run_role_report(scope: str, facts: Path, report: Path, providers: Path) -> int:
    """🎭 NagoyAction gates one sentinel observation on the plan it carries; PythDRagoras judges each condition.

    The observation (`run --require/--expect --facts-json`) goes to NagoyAction's stdin: no plan file.
    NagoyAction's own `--report` writes the report and the one 🎭 log line; nothing is rendered here.
    """
    try:
        observation = facts.read_text(encoding="utf-8")
    except OSError as error:
        print(f"🎭 ❔ no observation: {type(error).__name__}", file=sys.stderr, flush=True)
        return 2
    result = load_cli_args().run_command(load_cli_args().Command([
        sys.executable, "-S", str(providers / "NagoyAction/nagoyaction.py"), "role-report", "-",
        "--scope", scope, "--observation", "run=-", "--report", str(report),
        "--onto-source", str(providers / "ONTO/onto.py"),
        "--pyth-source", str(providers / "PythDRagoras/pythlib/conditions.py"),
        "--saka-source", str(providers / "SakAnalytics/sakalib/metrics.py")]), cwd=ROOT, capture=True, stdin=observation)
    print(result.stdout or "", end="", flush=True)  # 🎭 the gate, the observed statuses and each proposition
    print(result.stderr or "", file=sys.stderr, end="", flush=True)
    return 1 if result.returncode is None else result.returncode


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("smoke", help="import core erroroadrunner and errlib modules")
    overlap_p = sub.add_parser("duplicate-python-version", help="identify when the exact 3.15 version covers the moving 3.x lane")
    overlap_p.add_argument("--github-output", type=Path, help="append the resolved version to the step outputs")
    run_p = sub.add_parser("pytest", help="run selected or full pytest targets with JUnit output")
    run_p.add_argument("--junitxml", default="reports/junit.xml")
    run_p.add_argument("--prepare-providers", action="store_true", help="stage exact collect providers for the full suite")
    run_p.add_argument("--run-ci-setup", default=os.environ.get("RUN_CI_SETUP_TESTS", "false"))
    run_p.add_argument("--run-junit", default=os.environ.get("RUN_JUNIT_TESTS", "false"))
    run_p.add_argument("--lane", choices=("heavy", "rest"), help="🛤 run one lane of the full suite")
    role_p = sub.add_parser("role-report", help="🎭 gate one sentinel observation on the plan it carries")
    role_p.add_argument("--scope", required=True, help="🪪 the attempt this observation belongs to")
    role_p.add_argument("--facts", type=Path, required=True,
                        help="📇 `erroroadrunner run --require ... --facts-json` output")
    role_p.add_argument("--report", type=Path, required=True, help="📋 where the role report goes")
    args = parser.parse_args(argv)
    if args.command == "smoke":
        return run_smoke()
    if args.command == "duplicate-python-version":
        version = duplicate_python_version()
        if args.github_output is None:
            print(version)
        else:
            with args.github_output.open("a", encoding="utf-8") as output:
                print(f"version={version}", file=output)
            print(f"Duplicate Python lane version: {version or 'none'}")
        return 0
    if args.command == "role-report":
        with tempfile.TemporaryDirectory(prefix="eorr-role-", dir=os.environ.get("RUNNER_TEMP")) as directory:
            prepare_collect_providers(Path(directory))
            return run_role_report(args.scope, args.facts.resolve(), args.report.resolve(), Path(directory))
    selected = select_targets(args.run_ci_setup, args.run_junit)
    try:
        targets = lane_targets(selected, args.lane)
    except ValueError as error:
        parser.error(str(error))
    junit_path = ROOT / args.junitxml
    junit_path.parent.mkdir(parents=True, exist_ok=True)
    cli_args = load_cli_args()
    # The follow-main gate requires a clean candidate tree, including on retries.
    # Keep provider Git objects outside it and never stage unused targeted-suite inputs.
    # The provider-backed tests are in the rest lane; the heavy lane has no use for the checkouts.
    stage = args.prepare_providers and selected == ["tests"] and args.lane != "heavy"
    with (tempfile.TemporaryDirectory(prefix="eorr-collect-", dir=os.environ.get("RUNNER_TEMP"))
          if stage else nullcontext()) as directory:
        env = None
        if directory is not None:
            prepare_collect_providers(Path(directory))
            env = dict(os.environ, PIPELINE_PROVIDER_ROOT=directory)
        result = cli_args.run_command(
            cli_args.Command(["uv", "run", "--locked", "pytest", "-q", *targets, f"--junitxml={args.junitxml}"]),
            cwd=ROOT, capture=False, env=env,
        )
        return 1 if result.returncode is None else result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
