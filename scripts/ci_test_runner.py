#!/usr/bin/env python3
"""Declarative CI helpers for Err-o-RoadRunner: module import smoke and suite-selected pytest via cli_args."""
from __future__ import annotations

import argparse
import importlib
import importlib.util
import os
import sys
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


def _load_cli_args():
    name = "err_o_roadrunner_ci_cli_args"
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, ROOT / "vendor/cli_args.py")
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    return sys.modules[name]


def select_targets(run_ci_setup: str, run_junit: str) -> list[str]:
    """Select targeted test files from change-detection flags, defaulting to full tests/."""
    targets: list[str] = []
    if run_ci_setup == "true":
        targets.extend(["tests/test_ci_setup_junit.py", "tests/test_ci_setup_timeout_replays.py"])
    if run_junit == "true":
        targets.extend(["tests/test_junit.py", "tests/test_junit_redact.py", "tests/test_artifact_digest.py"])
    return targets or ["tests"]


def run_smoke() -> int:
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    for module_name in SMOKE_MODULES:
        importlib.import_module(module_name)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("smoke", help="import core erroroadrunner and errlib modules")
    run_p = sub.add_parser("pytest", help="run selected or full pytest targets with JUnit output")
    run_p.add_argument("--junitxml", default="reports/junit.xml")
    run_p.add_argument("--run-ci-setup", default=os.environ.get("RUN_CI_SETUP_TESTS", "false"))
    run_p.add_argument("--run-junit", default=os.environ.get("RUN_JUNIT_TESTS", "false"))
    args = parser.parse_args(argv)
    if args.command == "smoke":
        return run_smoke()
    targets = select_targets(args.run_ci_setup, args.run_junit)
    junit_path = ROOT / args.junitxml
    junit_path.parent.mkdir(parents=True, exist_ok=True)
    cli_args = _load_cli_args()
    result = cli_args.run_command(
        cli_args.Command(["uv", "run", "pytest", "-q", *targets, f"--junitxml={args.junitxml}"]),
        cwd=ROOT,
        capture=False,
    )
    return 0 if result.returncode is None else result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
