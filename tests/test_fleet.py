"""Fleet contracts through the parent's shared checks (vendor/fleet_check.py): locks, pins, benchmark, CI lane, layout.

- fleet: Fleet contracts through the parent's shared checks (vendor/fleet_check.py): locks, pins, benchmark.
- ci_python_provider: Offline guards for the moving-latest CI interpreter lane.
- repo_layout: Repository layout: entry points at the repo root, shared helpers in errlib/ (no src/ package).
"""

from __future__ import annotations
import ast
from pathlib import Path
import unittest

import re

import pytest


from tests.support import load_vendored

fleet = load_vendored("err_o_roadrunner_fleet_check", "vendor/fleet_check.py")


# ──── fleet ───────────────────────────────────────────────────────

ROOT = fleet.repo_root(__file__)
PARENT_WORKFLOW_PIN = "main"  # 🔁 own sources follow main (2026-11-28)


def test_vendor_lock_matches_checked_in_bytes_and_accepted_commits():
    fleet.check_lock(ROOT)


def test_every_vendor_locked_destination_is_text_pinned():
    # 🪟 A Windows checkout must not CRLF-rewrite a digest-pinned vendor copy:
    # every vendor.lock.json destination is covered by a `-text` rule in
    # .gitattributes, the ones outside vendor/ included.
    import fnmatch, json
    rules = [line.split() for line in (ROOT / ".gitattributes").read_text(encoding="utf-8").splitlines()
             if line.strip() and not line.startswith("#")]
    patterns = [pattern for pattern, *attrs in rules if "-text" in attrs]
    destinations = [entry["destination"] for entry in
                    json.loads((ROOT / "vendor.lock.json").read_text(encoding="utf-8"))["files"]]
    uncovered = [path for path in destinations
                 if not any(fnmatch.fnmatch(path, pattern)
                            or fnmatch.fnmatch(path, pattern.removesuffix("/**") + "/*")
                            for pattern in patterns)]
    assert uncovered == [], uncovered



def test_parent_workflow_references_use_reviewed_rollout_commit():
    assert set(fleet.parent_refs(ROOT, skip=(".vendor-sync-tools",))) == {PARENT_WORKFLOW_PIN}


@pytest.mark.parametrize("optimized", [False, True], ids=["normal", "optimized"])
@pytest.mark.parametrize("mismatch", [False, True], ids=["same", "mismatch"])
def test_benchmark_parity_in_both_interpreter_modes(optimized, mismatch):
    patch = "mock.patch.object(g['subprocess'], 'check_output', return_value=open(%r, 'rb').read()).start()\n" % str(ROOT / "errlib" / "actions_log.py")
    if mismatch:
        patch += "mock.patch.object(g['actions_log'], '_analyze_step', return_value=g['actions_log']._StepMeta(name='different', body=[])).start()\n"
    result = fleet.run_main(ROOT, "scripts/benchmark_step_scan.py", patch, optimized=optimized)
    if mismatch:
        assert (result.returncode, result.stdout) == (1, ""), result.stderr
        assert "result mismatch" in result.stderr
    else:
        assert result.returncode == 0, result.stderr
        assert result.stdout.startswith("{"), result.stdout


# ──── ci_python_provider ──────────────────────────────────────────

def test_latest_python_policy_is_applied_during_setup_only():
    text = (ROOT / ".github/workflows/ci.yml").read_text()
    job = fleet.workflow_job(ROOT, "test")
    steps = re.split(r"^      - ", job, flags=re.M)[1:]
    setup = [step for step in steps if "uses: astral-sh/setup-uv@" in step]
    assert len(setup) == 1
    step = setup[0]
    overlap = "needs.vendor-locked.outputs.duplicate-python-version"
    distinct = "github.event_name != 'pull_request' && " + overlap + " == ''"
    assert "env:\n          UV_PYTHON_PREFERENCE:" in step
    assert "matrix.python-version == '3.x'" in step and "'only-managed'" in step
    assert "matrix.python-version == '3.x' && '3'" in step and overlap in step
    assert "activate-environment: true" in step
    assert text.count("UV_PYTHON_PREFERENCE") == 1
    assert "UV_PYTHON_PREFERENCE" not in job.split("steps:", 1)[0]
    assert f"(github.event_name == 'pull_request' || {overlap} != '')" in job
    assert text.count(distinct) == 2
    assert "junit-py3.x-rest/junit.xml" in text
    assert "junit-setup-py3.x-rest/setup.xml" in text
    vendor = fleet.workflow_job(ROOT, "vendor-locked")
    assert "duplicate-python-version: ${{ steps.python_overlap.outputs.version }}" in vendor
    assert 'run: python -S scripts/ci_test_runner.py duplicate-python-version --github-output "$GITHUB_OUTPUT"' in vendor


def test_duplicate_python_version_needs_the_same_executable(monkeypatch):
    from io import StringIO
    import json
    from types import SimpleNamespace
    from scripts import ci_test_runner as runner

    class Version(tuple):
        major, minor, micro, releaselevel = 3, 15, 3, "final"

    inputs = SimpleNamespace(
        version_info=Version((3, 15, 3)), implementation=SimpleNamespace(name="cpython"),
        executable="/managed/python", stderr=StringIO(),
    )
    monkeypatch.setattr(runner, "sys", inputs)
    for versions, same, expected in (
        (["3.16.0a2", "3.15.3"], True, "3.15.3"),
        (["3.15.3"], False, ""),
        (["3.15.3", "3.16.0"], True, ""),  # cached 3.15 must not conceal a new minor
        ([], True, ""),
    ):
        rows = [{"version": version, "implementation": "cpython", "variant": "default"} for version in versions]
        invocations = []

        def run(args, **kwargs):
            invocations.append(args[1:3])
            return SimpleNamespace(stdout=json.dumps(rows))

        monkeypatch.setattr(runner.subprocess, "run", run)
        monkeypatch.setattr(Path, "samefile", lambda self, other: same and other == inputs.executable)
        assert runner.duplicate_python_version() == expected
        if not versions or "3.16.0" in versions:
            assert invocations == [["python", "list"]]

    def unavailable(*args, **kwargs):
        raise runner.subprocess.TimeoutExpired(args[0], kwargs["timeout"])

    monkeypatch.setattr(runner.subprocess, "run", unavailable)
    assert runner.duplicate_python_version() == ""


# ──── repo_layout ─────────────────────────────────────────────────

ROOT_MODULES = (
    "erroroadrunner.py",
)
ERRLIB_MODULES = (
    "actions_log.py",
    "error_input.py",
    "graph_algorithms.py",
    "guide.py",
    "junit_redact.py",
    "knowledgegraph.py",
    "project_version.py",
    "relation_mermaid.py",
    "sentinel.py",
    "squad.py",
    "triage.py",
)


def test_main_modules_at_repository_root() -> None:
    for name in ROOT_MODULES:
        path = ROOT / name
        assert path.is_file(), f"expected module at repo root: {name}"
    assert [p.name for p in sorted(ROOT.glob("*.py"))] == list(ROOT_MODULES)


def test_helper_modules_live_in_errlib_package() -> None:
    assert (ROOT / "errlib" / "__init__.py").is_file()
    for name in ERRLIB_MODULES:
        assert (ROOT / "errlib" / name).is_file(), f"expected module in errlib/: {name}"
        assert not (ROOT / name).exists(), f"module must not also live at the repo root: {name}"


def test_no_src_package_layout() -> None:
    src = ROOT / "src"
    assert not src.exists(), "src/ must be removed after flattening modules to the repo root"


def test_no_stray_root_module_copies_under_tests_tree() -> None:
    allowed_names = set(ROOT_MODULES) | set(ERRLIB_MODULES)
    for path in (ROOT / "tests").rglob("*.py"):
        if path.name in allowed_names:
            pytest.fail(
                f"stray copy of root module {path.name} under tests/: {path.relative_to(ROOT)}"
            )


# 🧰 Scripts: 📝 each one describes itself and ⌨️ one that reads sys.argv declares its arguments (argparse /
# cli_args). Read with ast, never run; the portfolio's script catalog reads the same facts.

class ScriptsDescribeThemselves(unittest.TestCase):
    def test_every_script_has_a_description_and_declared_arguments(self):
        fleet.check_scripts(fleet.repo_root(__file__))

    def test_no_top_level_vendor_package_imports(self):
        # 📦 vendored modules load by path under a repo-unique name (cli_args README: Loading a vendored copy)
        self.assertEqual(fleet.check_no_vendor_package_imports(ROOT), [])

    def test_pull_request_ci_stays_quick(self):
        # ⏱ push limited to branches, superseded PR runs cancelled, every job timed (fleet_check.check_ci)
        fleet.check_ci(fleet.repo_root(__file__))

    def test_root_scripts_import_only_the_standard_library(self):
        # 🏷 errlib/xml_structure.py is Ironmate's (fixed-SHA vendor); only its own CLI main() reaches ironlib.
        # 🏷 errlib/graph_algorithms.py is ONTO's; the guide's relation_cycles is stdlib-only.
        # ONTO's unused typed-graph operations may import their canonical normalizer lazily.
        fleet.check_imports(fleet.repo_root(__file__), "*.py", allow=("ironlib", "onto", "ontolib"))

    def test_ontolib_imports_are_local_to_unused_typed_graph_operations(self):
        tree = ast.parse((ROOT / "errlib/graph_algorithms.py").read_text(encoding="utf-8"))
        functions = {node.name: node for node in tree.body if isinstance(node, ast.FunctionDef)}
        imports = [node for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)
                   and (node.module or "").split(".")[0] == "ontolib"]
        expected = ("dependency_report", "_graph_permutation_matches")
        self.assertEqual(len(imports), len(expected))
        for name in expected:
            local = [node for node in imports if node in ast.walk(functions[name])]
            self.assertEqual(len(local), 1, name)
            self.assertEqual(local[0].module, "ontolib.knowledgegraph")
            self.assertEqual([(alias.name, alias.asname) for alias in local[0].names],
                             [("build_graph", None)])
        self.assertFalse(any(alias.name.split(".")[0] == "ontolib" for node in ast.walk(tree)
                             if isinstance(node, ast.Import) for alias in node.names))



class SharedFailureHandoffTests(unittest.TestCase):
    def test_parity_has_only_the_automatic_ci_entry(self):
        parity = fleet.workflow_job(ROOT, "python-result-parity", "ci.yml")
        self.assertIn("github.event_name == 'pull_request' || github.event_name == 'push'", parity)
        self.assertIn('candidate-versions: "3.12"', parity)
        self.assertIn("compare-python-results@main", parity)

    def test_all_ci_prerequisites_reach_parent_collector(self):
        with self.subTest(collector="failure-identity"):
            job = fleet.workflow_job(ROOT, "failure-identity", "ci.yml")
            self.assertIn("needs: [changes, vendor-locked, test, actionlint, python-result-parity]", job)
            self.assertNotIn("follow-main", job)  # the candidate checkout has its own collector below
            self.assertIn("log-only: ${{ needs.changes.result == 'success' && needs.changes.outputs.product_changed == 'false' }}", job)
            self.assertIn("expected-reports: ${{ (needs.changes.result == 'success' && needs.changes.outputs.product_changed == 'false') && '[]' || format('[{0}]', ", job)
            self.assertIn('artifact-pattern: "junit-py*"', job)
            self.assertIn("if: ${{ !cancelled() && (needs.changes.outputs.product_changed == 'true' || contains(needs.*.result, 'failure')) }}", job)
            self.assertIn("producer-failed: ${{ contains(needs.*.result, 'failure') }}", job)
            self.assertIn("reusable-junit-identity.yml@main", job)
            self.assertIn("contents: read", job)
            self.assertIn("actions: read", job)
            self.assertNotIn(": write", job)
        with self.subTest(collector="follow-main-failure-identity"):
            job = fleet.workflow_job(ROOT, "follow-main-failure-identity", "ci.yml")
            for expected in ("needs: [follow-main]", "if: ${{ !cancelled() && contains(needs.*.result, 'failure') }}",
                             "producer-failed: ${{ contains(needs.*.result, 'failure') }}",
                             "commit-sha: ${{ needs.follow-main.outputs.tested-commit-sha }}",
                             "expected-reports: ${{ format('[\"junit-follow-main-{0}/follow-main-junit.xml\"]', github.run_attempt) }}",
                             "artifact-pattern: ${{ format('junit-follow-main-{0}', github.run_attempt) }}",
                             "output-artifact: ${{ format('follow-main-failure-identity-{0}', github.run_attempt) }}",
                             "reusable-junit-identity.yml@main", "contents: read", "actions: read"):
                self.assertIn(expected, job)
            self.assertNotIn("github.sha", job)
            self.assertNotIn("junit-py", job)
            self.assertNotIn(": write", job)
        with self.subTest(collector="setup-identity"):
            job = fleet.workflow_job(ROOT, "setup-identity", "ci.yml")
            vendor = fleet.workflow_job(ROOT, "vendor-locked", "ci.yml")
            self.assertIn("setup-artifact-id: ${{ steps.setup_artifact.outputs.artifact-id }}", vendor)
            preserve = vendor.split("- name: Preserve setup JUnit", 1)[1]
            self.assertIn("id: setup_artifact", preserve)
            self.assertIn("name: junit-setup-vendor", preserve)
            self.assertIn("artifact-id: ${{ needs.vendor-locked.outputs.setup-artifact-id }}", job)
            self.assertIn("exact-artifact-name: junit-setup-vendor", job)
            self.assertIn("require-artifact-id: true", job)
            self.assertIn("needs: [changes, vendor-locked, test]", job)
            self.assertIn("if: ${{ !cancelled() && (needs.changes.outputs.product_changed == 'true' || contains(needs.*.result, 'failure')) }}", job)
            self.assertIn("producer-failed: ${{ contains(needs.*.result, 'failure') }}", job)
            self.assertIn("reusable-junit-identity.yml@main", job)
            self.assertIn("contents: read", job)
            self.assertIn("actions: read", job)
            self.assertNotIn(": write", job)
        lint = fleet.workflow_job(ROOT, "actionlint", "ci.yml")
        self.assertIn("enforce-rfp: true", lint)
        runner = load_vendored("err_o_roadrunner_ci_test_runner", "scripts/ci_test_runner.py")
        self.assertEqual(runner.select_targets("false", "false"), ["tests"])
        self.assertEqual(runner.select_targets("true", "false"),
                         ["tests/test_ci_setup_junit.py", "tests/test_ci_setup_timeout_replays.py"])
        self.assertEqual(runner.select_targets("false", "true"),
                         ["tests/test_junit.py", "tests/test_junit_redact.py", "tests/test_artifact_digest.py"])
        self.assertEqual(runner.select_targets("true", "true"),
                         runner.select_targets("true", "false") + runner.select_targets("false", "true"))
        self.assertEqual(runner.run_smoke(), 0)

    def test_ci_runner_shares_provider_and_rejects_unknown_status(self):
        from unittest.mock import patch
        from scripts.cli_support import load_cli_args

        runner = load_vendored("err_o_roadrunner_ci_test_runner", "scripts/ci_test_runner.py")
        provider = load_cli_args()
        self.assertIs(runner.load_cli_args(), provider)
        self.assertIs(load_vendored("err_o_roadrunner_cli_args", "vendor/cli_args.py"), provider)
        import tempfile
        with tempfile.TemporaryDirectory() as directory:
            report = str(Path(directory) / "junit.xml")
            for status in (0, 7, None):
                with self.subTest(status=status), patch.object(
                    provider, "run_command",
                    return_value=provider.CommandResult(("uv",), status, "", "", True),
                ) as execute:
                    self.assertEqual(runner.main(["pytest", "--junitxml", report]), 1 if status is None else status)
                    execute.assert_called_once()
                    self.assertEqual(execute.call_args.args[0].argv,
                                     ("uv", "run", "--locked", "pytest", "-q", "tests", f"--junitxml={report}"))
                    self.assertEqual(execute.call_args.kwargs, {"cwd": ROOT, "capture": False, "env": None})


def test_ci_full_and_follow_main_share_collect_preparation():
    normal = fleet.workflow_job(ROOT, "test", "ci.yml")
    follow = fleet.workflow_job(ROOT, "follow-main", "ci.yml")
    for job in (normal, follow):
        assert "scripts/ci_test_runner.py pytest --prepare-providers" in job
        assert "PIPELINE_PROVIDER_ROOT:" not in job
    assert "junit-report: true" in follow
    assert '--junitxml "$RUNNER_TEMP/follow-main-junit.xml"' in follow
    assert "--run-ci-setup false --run-junit false" in follow
    assert "Checkout NagoyAction collect regression provider" not in normal
    # The same job-scoped selection drives pytest and the targeted-only fallback.
    prefix = normal.split("steps:", 1)[0]
    for flag in ("RUN_CI_SETUP_TESTS", "RUN_JUNIT_TESTS"):
        assert flag + ":" in prefix
        assert normal.count(flag + ":") == 1
    combo = normal.split("- name: Combo mutation (zero survivors)", 1)[1].split("- name:", 1)[0]
    assert "if: github.event_name == 'push' && matrix.python-version == '3.15' && matrix.lane == 'rest' && (env.RUN_CI_SETUP_TESTS == 'true' || env.RUN_JUNIT_TESTS == 'true')" in combo
    assert "uv run --locked python scripts/check_mutations.py combo" in combo


def _workflow_value(expression, event, run_all, suites, vendor="success", overlap=""):
    """Evaluate one `${{ }}` of ci.yml for a given event and change-detection result (the operators it uses only)."""
    import json
    source = expression.strip().removeprefix("${{").removesuffix("}}")
    for old, new in (("&&", " and "), ("||", " or "), ("!=", " <> "), ("!", " not "), (" <> ", " != "), ("'[]'", "'[ ]'"),
                     ("github.event_name", "event"), ("needs.changes.outputs.run_all", "run_all"),
                     ("needs.changes.outputs.selected_suites", "suites"),
                     ("needs.changes.outputs.product_changed", "'true'"), ("needs.changes.result", "'success'"),
                     ("needs.vendor-locked.result", "vendor"), ("needs.vendor-locked.outputs.duplicate-python-version", "overlap"),
                     ("fromJSON", "json.loads"), ("'[ ]'", "'[]'")):
        source = source.replace(old, new)
    scope = {"json": json, "event": event, "run_all": run_all, "suites": suites, "vendor": vendor, "overlap": overlap,
             "contains": lambda items, item: item in items,
             "format": lambda text, *values: re.sub(r"\{(\d)\}", lambda found: str(values[int(found[1])]), text)}
    value = eval(source, {"__builtins__": {}}, scope)  # noqa: S307 - the repository's own workflow text
    return json.loads(value) if isinstance(value, str) else value


@pytest.mark.parametrize("event, run_all, suites, vendor, overlap, lanes", [
    ("push", "true", "[]", "success", "", ["heavy", "rest"]),
    ("push", "true", "[]", "success", "3.15.3", ["heavy", "rest"]),
    ("push", "false", "[]", "success", "", ["heavy", "rest"]),
    ("push", "false", '["junit"]', "success", "", ["rest"]),
    ("push", "false", '["junit"]', "success", "3.15.3", ["rest"]),
    ("pull_request", "true", '["ci-setup"]', "success", "3.15.3", ["heavy", "rest"]),
    ("pull_request", "false", '["ci-setup","junit"]', "success", "", ["rest"]),
    ("schedule", "", "", "failure", "", ["heavy", "rest"]),
    ("schedule", "true", "[]", "success", "3.15.3", ["heavy", "rest"]),
])
def test_collectors_expect_exactly_the_reports_the_lane_matrix_schedules(event, run_all, suites, vendor, overlap, lanes):
    """🛤 Each Python × lane the test matrix schedules owes one JUnit and one setup report: no more, no fewer."""
    test = fleet.workflow_job(ROOT, "test", "ci.yml")
    assert "name: pytest (Python ${{ matrix.python-version }}, ${{ matrix.lane }})" in test
    assert "pytest --prepare-providers --lane ${{ matrix.lane }}\n" in test
    for artifact in ("junit-setup-py", "junit-py", "sentinel-py", "collect-evidence-py"):
        assert f"name: {artifact}${{{{ matrix.python-version }}}}-${{{{ matrix.lane }}}}\n" in test
    assert '/py${{ matrix.python-version }}-${{ matrix.lane }}"' in test  # 🪪 the role-report scope
    assert "pytest-py${{ matrix.python-version }}-${{ matrix.lane }} reports/setup.xml" in test
    axes = {name: _workflow_value(test.split(f"        {name}: ", 1)[1].split("\n", 1)[0], event, run_all, suites, overlap=overlap)
            for name in ("python-version", "lane")}
    assert axes["lane"] == lanes
    cells = [f"py{python}-{lane}" for python in axes["python-version"] for lane in axes["lane"]]
    assert len(cells) == (1 if event == "pull_request" or overlap else 2) * len(lanes)

    def expected(job):
        body = fleet.workflow_job(ROOT, job, "ci.yml")
        return _workflow_value(body.split("expected-reports: ", 1)[1].split("\n", 1)[0], event, run_all, suites, vendor, overlap)

    assert sorted(expected("failure-identity")) == sorted(f"junit-{cell}/junit.xml" for cell in cells)
    setup = [] if vendor != "success" else [f"junit-setup-{cell}/setup.xml" for cell in cells]
    assert sorted(expected("setup-identity")) == sorted(["junit-setup-vendor/setup.xml", *setup])


def test_ci_lanes_partition_the_full_suite_and_keep_targeted_suites_whole():
    from scripts import ci_test_runner as runner

    assert all((ROOT / path).is_file() for path in runner.HEAVY_LANE) and len(set(runner.HEAVY_LANE)) == 6
    assert runner.lane_targets(["tests"], None) == ["tests"]
    assert runner.lane_targets(["tests"], "heavy") == list(runner.HEAVY_LANE)
    assert runner.lane_targets(["tests"], "rest") == ["tests", *(f"--ignore={path}" for path in runner.HEAVY_LANE)]
    targeted = runner.select_targets("true", "true")
    assert not set(targeted) & set(runner.HEAVY_LANE)  # every targeted suite is a rest-lane file
    assert runner.lane_targets(targeted, "rest") == targeted == runner.lane_targets(targeted, None)
    with pytest.raises(ValueError, match="rest lane"):
        runner.lane_targets(targeted, "heavy")
    with pytest.raises(SystemExit) as stopped:  # a heavy lane never runs a targeted selection as if it passed
        runner.main(["pytest", "--lane", "heavy", "--run-junit", "true", "--junitxml", "unused.xml"])
    assert stopped.value.code == 2


@pytest.mark.parametrize("mode", ["full", "rest", "heavy", "targeted", "acquisition_failure"])
def test_ci_collect_preparation_boundary(tmp_path, monkeypatch, mode):
    from scripts import ci_test_runner as runner
    from unittest.mock import patch

    provider = runner.load_cli_args()
    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path))
    argv = ["pytest", "--prepare-providers", "--junitxml", str(tmp_path / "junit.xml"),
            "--run-ci-setup", "true" if mode == "targeted" else "false", "--run-junit", "false",
            *(("--lane", mode) if mode in ("rest", "heavy") else ())]
    seen = []

    def prepare(path):
        assert path.parent == tmp_path and path.is_dir()
        seen.append(path)
        if mode == "acquisition_failure":
            raise RuntimeError("provider unavailable")

    def execute(command, **kwargs):
        if mode in ("full", "rest"):
            assert Path(kwargs["env"]["PIPELINE_PROVIDER_ROOT"]) == seen[0]
            assert seen[0].is_dir()
            assert "tests" in command.argv
            assert ("--ignore=tests/test_version.py" in command.argv) == (mode == "rest")
        elif mode == "heavy":  # no provider-backed test is in the heavy lane, so nothing is staged for it
            assert kwargs["env"] is None
            assert tuple(command.argv[5:5 + len(runner.HEAVY_LANE)]) == runner.HEAVY_LANE
        else:
            assert kwargs["env"] is None
            assert "tests/test_ci_setup_junit.py" in command.argv
        return provider.CommandResult(command.argv, 7, "", "", True)

    monkeypatch.setattr(runner, "prepare_collect_providers", prepare)
    with patch.object(provider, "run_command", side_effect=execute) as run:
        if mode == "acquisition_failure":
            with pytest.raises(RuntimeError, match="provider unavailable"):
                runner.main(argv)
            run.assert_not_called()
        else:
            assert runner.main(argv) == 7
            run.assert_called_once()
    assert len(seen) == (0 if mode in ("targeted", "heavy") else 1)
    assert all(not path.exists() for path in seen)


def test_collect_checkout_preserves_exact_sparse_source(tmp_path):
    from scripts import ci_test_runner as runner
    from subprocess import run

    source = tmp_path / "source"
    source.mkdir()

    def git(*args):
        return run(["git", "-C", str(source), *args], check=True, capture_output=True, text=True).stdout.strip()

    git("init", "-q")
    git("config", "uploadpack.allowFilter", "true")
    (source / "keep.py").write_text("old = 1\n")
    (source / "omit.py").write_text("other = 2\n")
    git("add", ".")
    git("-c", "user.name=fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", "first")
    commit = git("rev-parse", "HEAD")
    (source / "keep.py").write_text("new = 3\n")
    git("add", ".")
    git("-c", "user.name=fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", "second")
    checkout = tmp_path / "checkout"
    runner.checkout_provider(checkout, source.as_uri(), commit, ("/keep.py",))
    assert (checkout / "keep.py").read_text() == "old = 1\n"
    assert not (checkout / "omit.py").exists()
    with pytest.raises(RuntimeError, match="provider files missing"):
        runner.checkout_provider(tmp_path / "missing", source.as_uri(), commit, ("/missing.py",))

def test_collect_provider_preparation_is_bounded_ordered_and_fails_closed(tmp_path, monkeypatch, capsys):
    from threading import Barrier, Lock
    from scripts import ci_test_runner as runner

    provider_items = list(runner.COLLECT_PROVIDERS.items())
    names = [name for name, _ in provider_items]
    barrier = Barrier(3)
    lock = Lock()
    active = peak = 0
    seen = {}

    def checkout(path, url, commit, paths):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        try:
            if path.name in names[:3]:
                barrier.wait(timeout=10)
            path.mkdir()
            with lock:
                assert path.name not in seen
                seen[path.name] = (url, commit, paths)
        finally:
            with lock:
                active -= 1

    monkeypatch.setattr(runner, "checkout_provider", checkout)
    runner.prepare_collect_providers(tmp_path)
    assert peak == 3 and active == 0
    assert seen == {name: (f"https://github.com/myon-bioinformatics/{name}.git", commit, paths)
                    for name, (commit, paths) in provider_items}
    assert capsys.readouterr().out.splitlines() == [
        f"collect provider {name}: {commit}" for name, (commit, _) in provider_items
    ]

    def failed(path, url, commit, paths):
        if path.name == names[0]:
            raise RuntimeError("provider unavailable")
        path.mkdir()

    monkeypatch.setattr(runner, "checkout_provider", failed)
    failure_root = tmp_path / "failure"
    failure_root.mkdir()
    with pytest.raises(RuntimeError, match="provider unavailable"):
        runner.prepare_collect_providers(failure_root)
    assert capsys.readouterr().out == ""
