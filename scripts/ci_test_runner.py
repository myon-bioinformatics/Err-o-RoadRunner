#!/usr/bin/env python3
"""Declarative CI helpers for Err-o-RoadRunner: module import smoke, suite-selected pytest via cli_args,
and the 🎭 role report that gates the suite's own sentinel observation."""
from __future__ import annotations

import argparse
import importlib
import os
import sys
import tempfile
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
# NagoyAction then moved to its #210 merge: `role-report` reading the observation and its plan from stdin.
COLLECT_PROVIDERS = {
    "NagoyAction": ("6f84c1e243a4a571eefe22f3091bf032ad9afd9c",
                    ("/nagoyaction.py", "/nagoyalib/__init__.py", "/nagoyalib/role_tests.py", "/nagoyalib/parallel.py",
                     "/vendor/cli_args.py")),
    "ONTO": ("18e4fd61c7ae2b862230616e2d3ef113abb24f5b", ("/onto.py",)),
    "ascii_artist": ("e5990b57d1e72603b3a873bc71ead355186b3a65", ("/ascii_artist.py",)),
    "PythDRagoras": ("d43d28b7cf7f1702b78a97593c2a3fa52b35ab2c", ("/pythlib/conditions.py",)),
    "SakAnalytics": ("818b20d1549e276614eb9cce0cd59fa3facadd9f", ("/sakanalytics.py",)),
}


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
    for name, (commit, paths) in COLLECT_PROVIDERS.items():
        checkout_provider(root / name, f"https://github.com/myon-bioinformatics/{name}.git", commit, paths)
        print(f"collect provider {name}: {commit}", flush=True)


def run_role_report(scope: str, facts: Path, report: Path, providers: Path) -> int:
    """🎭 NagoyAction gates one sentinel observation on the plan it carries; PythDRagoras judges each condition.

    The observation (`run --require/--expect --facts-json`) goes to NagoyAction's stdin: no plan file.
    """
    import json

    try:
        observation = facts.read_text(encoding="utf-8")
    except OSError as error:
        print(f"🎭 ❔ no observation: {type(error).__name__}", file=sys.stderr, flush=True)
        return 2
    result = load_cli_args().run_command(load_cli_args().Command([
        sys.executable, "-S", str(providers / "NagoyAction/nagoyaction.py"), "role-report", "-",
        "--scope", scope, "--observation", "run=-",
        "--onto-source", str(providers / "ONTO/onto.py"),
        "--pyth-source", str(providers / "PythDRagoras/pythlib/conditions.py"),
        "--saka-source", str(providers / "SakAnalytics/sakanalytics.py")]), cwd=ROOT, capture=True, stdin=observation)
    if result.returncode in (0, 1):  # a report exists for a passed, failed or incomplete gate
        report.parent.mkdir(parents=True, exist_ok=True)
        report.write_text(result.stdout, encoding="utf-8")
        doc, icons = json.loads(result.stdout), {True: "✅", False: "❌", None: "❔"}
        print(f"🎭 {icons[{'passed': True, 'failed': False}.get(doc['gate'])]} {doc['gate']} · "
              + " · ".join(f"{row['proposition']} {icons[row['condition_result']]}" for row in doc["evaluations"]),
              flush=True)
    else:
        print(result.stderr, file=sys.stderr, end="", flush=True)
    return 1 if result.returncode is None else result.returncode


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("smoke", help="import core erroroadrunner and errlib modules")
    run_p = sub.add_parser("pytest", help="run selected or full pytest targets with JUnit output")
    run_p.add_argument("--junitxml", default="reports/junit.xml")
    run_p.add_argument("--prepare-providers", action="store_true", help="stage exact collect providers for the full suite")
    run_p.add_argument("--run-ci-setup", default=os.environ.get("RUN_CI_SETUP_TESTS", "false"))
    run_p.add_argument("--run-junit", default=os.environ.get("RUN_JUNIT_TESTS", "false"))
    role_p = sub.add_parser("role-report", help="🎭 gate one sentinel observation on the plan it carries")
    role_p.add_argument("--scope", required=True, help="🪪 the attempt this observation belongs to")
    role_p.add_argument("--facts", type=Path, required=True,
                        help="📇 `erroroadrunner run --require ... --facts-json` output")
    role_p.add_argument("--report", type=Path, required=True, help="📋 where the role report goes")
    args = parser.parse_args(argv)
    if args.command == "smoke":
        return run_smoke()
    if args.command == "role-report":
        with tempfile.TemporaryDirectory(prefix="eorr-role-", dir=os.environ.get("RUNNER_TEMP")) as directory:
            prepare_collect_providers(Path(directory))
            return run_role_report(args.scope, args.facts.resolve(), args.report.resolve(), Path(directory))
    targets = select_targets(args.run_ci_setup, args.run_junit)
    junit_path = ROOT / args.junitxml
    junit_path.parent.mkdir(parents=True, exist_ok=True)
    cli_args = load_cli_args()
    # The follow-main gate requires a clean candidate tree, including on retries.
    # Keep provider Git objects outside it and never stage unused targeted-suite inputs.
    stage = args.prepare_providers and targets == ["tests"]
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
