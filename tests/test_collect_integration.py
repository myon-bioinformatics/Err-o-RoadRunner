"""Real collect and role-report providers handed to squad without reevaluation."""
from __future__ import annotations

import hashlib
import json
import os
import runpy
import subprocess
import sys
from html.parser import HTMLParser
from pathlib import Path

import pytest

from errlib import squad
from errlib.corpus import read_rows, write_rows_atomic
from errlib.squad import observe_pipeline_receipts, project_pipeline_run
from erroroadrunner import run_squad

from scripts.ci_test_runner import COLLECT_PROVIDERS

PROVIDERS = tuple(COLLECT_PROVIDERS)


@pytest.fixture(scope="module")
def providers():
    root = os.environ.get("PIPELINE_PROVIDER_ROOT")
    if not root:
        if os.environ.get("GITHUB_ACTIONS") == "true":
            pytest.fail("CI must provide the collect providers")
        pytest.skip("set PIPELINE_PROVIDER_ROOT to the provider checkouts")
    paths = {name: Path(root).resolve() / name for name in PROVIDERS}
    for name, path in paths.items():
        clean = subprocess.run(["git", "-C", str(path), "status", "--porcelain",
                                "--untracked-files=no"], check=True, capture_output=True,
                               text=True, timeout=10)
        assert not clean.stdout
    onto = runpy.run_path(str(paths["ONTO"] / "onto.py"))
    artist = runpy.run_path(str(paths["ascii_artist"] / "ascii_artist.py"))
    return paths["NagoyAction"] / "nagoyaction.py", onto, artist


class DiagramTags(HTMLParser):
    def __init__(self, fragment):
        super().__init__()
        self.nodes, self.edges = {}, []
        self.feed(fragment)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if "data-diagram-node" in attrs:
            self.nodes[attrs["data-diagram-node"]] = attrs
        if "data-diagram-edge-source" in attrs:
            self.edges.append((attrs["data-diagram-edge-source"], attrs["data-diagram-edge-target"]))


def _receipt_text(rows):
    return "".join(json.dumps(row) + "\n" for row in rows)


@pytest.mark.sentinel
def test_real_collect_pipeline_across_providers(tmp_path, providers):
    cli, onto, artist = providers
    source = tmp_path / "collect.toml"
    # Only this controlled test writes raw commands to a retained artifact.
    # A pre-existing directory is a collision, never an append target.
    evidence = Path(os.environ.get("PIPELINE_EVIDENCE_DIR") or
                    tmp_path / "collect-evidence").resolve()
    evidence.mkdir(parents=True)
    receipt = evidence / "receipt.jsonl"
    plan_path = evidence / "plan.json"
    output = tmp_path / "report.json"

    def save_json(name, value):
        (evidence / name).write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n",
                                     encoding="utf-8")

    def save_projection(name, view):
        save_json(name + ".json", view)
        fragment = artist["figure_html"](view["figure"])
        (evidence / (name + ".html")).write_text(fragment, encoding="utf-8")
        return fragment
    steps = [
        ("first", [], 5, "raise SystemExit(7)"),
        ("dependent", ["first"], 5, "open('blocked-marker','w').close()"),
        ("independent", [], 5, "open('independent-marker','w').close()"),
        ("raw124", [], 5, "raise SystemExit(124)"),
        ("slow", [], 1, "import time; time.sleep(30)"),
        ("after-timeout", [], 5, "open('unsafe-marker','w').close()"),
        ("transitive", ["dependent"], 5, "open('transitive-marker','w').close()"),
    ]
    declaration = 'name = "collect"\nfailure_policy = "collect"\n'
    for name, needs, timeout, code in steps:
        declaration += ("\n[[step]]\nname = " + json.dumps(name)
                        + "\nneeds = " + json.dumps(needs)
                        + "\ntimeout_seconds = " + str(timeout)
                        + "\nrun = " + json.dumps([sys.executable, "-c", code]) + "\n")
    source.write_text(declaration, encoding="utf-8")
    (evidence / "collect.toml").write_bytes(source.read_bytes())

    def invoke(*args):
        return subprocess.run([sys.executable, "-S", str(cli), *map(str, args)],
                              cwd=tmp_path, text=True, capture_output=True, timeout=30)

    shown = invoke("show", source, "--json")
    assert shown.returncode == 0, shown.stderr
    plan_path.write_text(shown.stdout, encoding="utf-8")
    plan = json.loads(shown.stdout)

    exits = {}

    def collect(attempt, *args):
        result = invoke("run", source, "--receipt", receipt, *args)
        exits[attempt] = result.returncode
        save_json("producer-exits.json", exits)
        return result

    first = collect("first")
    assert first.returncode == 7, (first.stdout, first.stderr)
    original = receipt.read_bytes()
    assert (tmp_path / "independent-marker").exists()
    assert not any((tmp_path / name).exists() for name in
                   ("blocked-marker", "unsafe-marker", "transitive-marker"))
    repeated = collect("repeated")
    assert repeated.returncode == 7, repeated.stderr
    assert receipt.read_bytes().startswith(original)
    dry = collect("dry_run", "--dry-run")
    assert dry.returncode == 0, dry.stderr

    before = receipt.read_bytes()
    plan_before = plan_path.read_bytes()
    args = ["--pipeline-receipt", str(receipt), "--pipeline-plan", str(plan_path),
            "--offline", "--squads", "none", "--report-json"]
    assert run_squad([*args, str(output)]) == 0
    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["mode"] == "evidence" and report["outcome"]["exit_code"] is None
    assert not report.get("records")
    observation = report["pipeline_observation"]
    # Retain only the pipeline section, not the full environment-bearing report.
    save_json("pipeline-observation.json", observation)
    assert not observation["provenance_verified"] and not observation["rerun_performed"]
    runs = observation["runs"]
    raw = [json.loads(line) for line in before.splitlines()]
    ids = list(dict.fromkeys(row["run_id"] for row in raw))
    assert len(ids) == 3 and [run["run_id"] for run in runs] == ids
    expected = ["failed", "blocked", "completed", "failed", "failed", "blocked", "blocked"]
    for index, run in enumerate(runs[:2], 1):
        observed = run["steps"]
        assert [s["sequence"] for s in observed] == list(range(1, 8))
        assert [s["status"] for s in observed] == expected
        assert [s["needs"] for s in observed] == [[], [1], [], [], [], [], [2]]
        assert observed[0]["failure_kind"] == "nonzero_exit"
        assert observed[1]["blocked_by"] == [1]
        assert (observed[3]["failure_kind"], observed[3]["returncode"]) == ("nonzero_exit", 124)
        assert (observed[4]["failure_kind"], observed[4]["returncode"],
                observed[4]["effective_exit_code"]) == ("timeout", None, 124)
        assert observed[5]["blocked_by"] == [5] and observed[6]["blocked_by"] == [2, 5]
        assert run["plan_coverage_verified"]
        view = project_pipeline_run(run, graph_factory=onto["Graph"],
                                    execution_conformance=onto["execution_conformance"],
                                    make_figure=artist["make_figure"])
        assert view["run_id"] == run["run_id"]
        assert view["conformance"]["complete"] and not view["conformance"]["passed"]
        assert view["conformance"]["satisfied_ids"] == ["3"]
        fragment = save_projection("run-" + str(index), view)
        tags = DiagramTags(fragment)
        assert set(tags.nodes) == set(map(str, range(1, 8)))
        assert sorted(tags.edges) == [("1", "2"), ("2", "7")]
        assert "timeout" in fragment and "nonzero_exit" in fragment
        assert "blocked_by=5" in fragment
    assert runs[2]["plan_coverage_verified"]
    assert [s["status"] for s in runs[2]["steps"]] == ["not_run"] * 7
    dry_view = project_pipeline_run(runs[2], graph_factory=onto["Graph"],
                                    execution_conformance=onto["execution_conformance"],
                                    make_figure=artist["make_figure"])
    assert dry_view["conformance"]["complete"] and not dry_view["conformance"]["passed"]
    assert not dry_view["conformance"]["satisfied_ids"]
    assert "not_run" in save_projection("dry-run", dry_view)
    assert "blocked-marker" not in output.read_text(encoding="utf-8")
    assert run_squad([*args, str(receipt)]) == 2
    assert run_squad([*args, str(plan_path)]) == 2
    assert receipt.read_bytes() == before and plan_path.read_bytes() == plan_before

    first_rows = [row for row in raw if row["run_id"] == ids[0]]
    # Preserve the byte-exact first line as an intentionally incomplete
    # derivative, separate from the full producer receipt.
    prefix = original.splitlines(keepends=True)[0]
    (evidence / "receipt-prefix.jsonl").write_bytes(prefix)
    partial = observe_pipeline_receipts(prefix.decode("utf-8"), plan=plan)["runs"][0]
    assert [s["status"] for s in partial["declared_steps"]] == [
        "outcome_unobserved", *["evidence_missing"] * 6]
    assert not partial["plan_coverage_verified"]
    assert "returncode" not in partial["steps"][0]
    view = project_pipeline_run(partial, graph_factory=onto["Graph"],
                                execution_conformance=onto["execution_conformance"],
                                make_figure=artist["make_figure"])
    assert not view["conformance"]["complete"]
    assert view["conformance"]["missing_ids"] == list(map(str, range(1, 8)))
    partial_fragment = save_projection("incomplete-prefix", view)
    assert "evidence_missing" in partial_fragment
    assert "outcome_unobserved" in partial_fragment

    # Mutate real evidence, never handcraft a successful substitute.
    for index, change in ((0, {"run_id": "bad"}), (1, {"sequence": 2}),
                          (1, {"status": "completed"}), (1, {"failure_kind": "timeout"}),
                          (2, {"needs": []}), (2, {"blocked_by": []}),
                          (1, {"blocked_by": ["first"]})):
        altered = [{**row, **change} if i == index else row
                   for i, row in enumerate(first_rows)]
        with pytest.raises(ValueError):
            observe_pipeline_receipts(_receipt_text(altered), plan=plan)
    with pytest.raises(ValueError):
        observe_pipeline_receipts(_receipt_text(first_rows[1:]), plan=plan)
    with pytest.raises(ValueError):
        observe_pipeline_receipts(_receipt_text(first_rows[:2] + first_rows[3:]), plan=plan)

    # A manifest exists only after the controlled regression assertions pass.
    # Hash the original bytes; this is integrity information, not proof of origin.
    expected_files = {
        "collect.toml", "plan.json", "receipt.jsonl", "producer-exits.json",
        "pipeline-observation.json", "receipt-prefix.jsonl",
        "run-1.json", "run-1.html", "run-2.json", "run-2.html",
        "dry-run.json", "dry-run.html",
        "incomplete-prefix.json", "incomplete-prefix.html",
    }
    assert {path.name for path in evidence.iterdir()} == expected_files
    manifest = {
        "schema": "errorr-collect-regression-evidence/1",
        "scope": "controlled_regression_not_production",
        "contract_passed": True,
        "provenance_verified": False,
        "provider_commits": {
            name: subprocess.run(["git", "-C", str(Path(os.environ["PIPELINE_PROVIDER_ROOT"]) / name), "rev-parse", "HEAD"],
                                 check=True, capture_output=True, text=True, timeout=10).stdout.strip()
            for name in PROVIDERS},
        "github_run_id": os.environ.get("GITHUB_RUN_ID"),
        "github_run_attempt": os.environ.get("GITHUB_RUN_ATTEMPT"),
        "github_context_sha": os.environ.get("GITHUB_SHA"),
        "pipeline_run_ids": ids,
        "files": {},
    }
    for name in sorted(expected_files):
        data = (evidence / name).read_bytes()
        manifest["files"][name] = {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
    save_json("manifest.json", manifest)


@pytest.mark.sentinel
@pytest.mark.parametrize("separator", ["\u0085", "\u2028", "\u2029"],
                         ids=["next-line", "line-separator", "paragraph-separator"])
def test_real_collect_unicode_identity_is_preserved(tmp_path, providers, separator):
    cli, onto, artist = providers
    source = tmp_path / "unicode.toml"
    receipt = tmp_path / "receipt.jsonl"
    plan_path = tmp_path / "plan.json"
    output = tmp_path / "report.json"
    first_name = "日本" + separator + "語"
    code = 'value = "before' + separator + 'after"'
    declaration = 'name = "unicode"\nfailure_policy = "collect"\n'
    for name, needs in ((first_name, []), ("dependent", [first_name])):
        declaration += ("\n[[step]]\nname = " + json.dumps(name)
                        + "\nneeds = " + json.dumps(needs)
                        + "\ntimeout_seconds = 5\nrun = "
                        + json.dumps([sys.executable, "-c", code]) + "\n")
    source.write_text(declaration, encoding="utf-8")

    def invoke(*args):
        return subprocess.run([sys.executable, "-S", str(cli), *map(str, args)],
                              cwd=tmp_path, text=True, capture_output=True, timeout=30)

    shown = invoke("show", source, "--json")
    assert shown.returncode == 0, shown.stderr
    plan_path.write_text(shown.stdout, encoding="utf-8")
    plan = json.loads(shown.stdout)
    produced = invoke("run", source, "--receipt", receipt)
    assert produced.returncode == 0, produced.stderr
    original = receipt.read_bytes()
    assert separator.encode("utf-8") in original
    assert len(original.split(b"\n")) == 5

    # CRLF is a separately derived transport representation of real JSONL.
    for data in (original, original.replace(b"\n", b"\r\n")):
        run = observe_pipeline_receipts(data.decode("utf-8"), plan=plan)["runs"][0]
        assert run["plan_coverage_verified"]
        assert [step["step"] for step in run["steps"]] == [first_name, "dependent"]
        assert [step["status"] for step in run["steps"]] == ["completed", "completed"]
        assert [step["needs"] for step in run["steps"]] == [[], [1]]
        view = project_pipeline_run(run, graph_factory=onto["Graph"],
                                    execution_conformance=onto["execution_conformance"],
                                    make_figure=artist["make_figure"])
        assert view["conformance"]["complete"] and view["conformance"]["passed"]
        assert view["conformance"]["satisfied_ids"] == ["1", "2"]
        tags = DiagramTags(artist["figure_html"](view["figure"]))
        assert set(tags.nodes) == {"1", "2"} and tags.edges == [("1", "2")]

    args = ["--pipeline-receipt", str(receipt), "--pipeline-plan", str(plan_path),
            "--offline", "--squads", "none", "--report-json", str(output)]
    assert run_squad(args) == 0
    observation = json.loads(output.read_text(encoding="utf-8"))["pipeline_observation"]
    assert observation["runs"][0]["steps"][0]["step"] == first_name
    assert not observation["provenance_verified"] and not observation["rerun_performed"]
    assert receipt.read_bytes() == original

    # Removing a Unicode character changes command identity, even when a
    # terminal log reader would normally discard that character as a control.
    plan["steps"][0]["expanded_run"][2] = code.replace(separator, "")
    plan_path.write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
    before = output.read_bytes()
    assert run_squad(args) == 2
    assert output.read_bytes() == before and receipt.read_bytes() == original


@pytest.fixture(scope="module")
def role_reports(providers):
    cli, _, _ = providers
    root = cli.parent.parent
    plan = {
        "schema": "nagoyaction-role-tests/1",
        "roles": [{"id": "verify", "functions": ["controlled.py:observe"]}],
        "propositions": [
            {"id": "required_truth", "roles": ["verify"], "required": True, "weight": 0},
            {"id": "optional_truth", "roles": ["verify"], "required": False, "weight": 1},
        ],
        "tests": [
            {"id": name, "checks": [{"proposition": name + "_truth", "condition":
                {"col": "valid", "op": "==", "value": True}}], "needs": [], "factors": {}}
            for name in ("required", "optional")
        ],
        "priority_weights": {},
    }
    cases = {}
    for case in ("all_true", "required_false", "unknown", "missing", "failed",
                 "timed_out", "optional_false", "optional_missing", "optional_failed",
                 "optional_timed_out"):
        rows = [{"id": name, "status": "passed", "facts": {"valid": True}}
                for name in ("required", "optional")]
        if case == "required_false":
            rows[0]["facts"]["valid"] = False
        elif case == "unknown":
            rows[0]["facts"] = {}
        elif case == "missing":
            rows.pop(0)
        elif case in ("failed", "timed_out"):
            rows[0]["status"] = case
        elif case == "optional_false":
            rows[1]["facts"]["valid"] = False
        elif case == "optional_missing":
            rows.pop(1)
        elif case in ("optional_failed", "optional_timed_out"):
            rows[1]["status"] = case.removeprefix("optional_")
        cases[case] = rows
    # These observation cases are explicitly synthetic. The actual providers
    # evaluate them in an isolated interpreter; no sibling imports reach EoRR.
    program = """
import json, runpy, sys
from pathlib import Path
root = Path(sys.argv[1])
sys.path.insert(0, str(root / "NagoyAction"))
from nagoyalib.role_tests import role_test_plan, role_test_report
onto = runpy.run_path(str(root / "ONTO/onto.py"))
pyth = runpy.run_path(str(root / "PythDRagoras/pythlib/conditions.py"))
saka = runpy.run_path(str(root / "SakAnalytics/sakalib/metrics.py"))
source = json.load(sys.stdin)
before = json.dumps(source, sort_keys=True, allow_nan=False)
plan = source["plan"]
definition = role_test_plan(plan, graph_factory=onto["Graph"])["definition_sha256"]
reports = {}
for case, rows in source["cases"].items():
    scope = "synthetic/role-handoff/" + case + "/attempt-1"
    evidence = {"schema": "nagoyaction-role-evidence/1", "scope": scope,
                "plan_sha256": definition, "observations": rows}
    reports[case] = role_test_report(plan, evidence, expected_scope=scope,
        graph_factory=onto["Graph"], execution_conformance=onto["execution_conformance"],
        compare_condition=pyth["compare_condition"],
        weighted_proportion=saka["weighted_observed_proportion"],
        density=saka["observed_density"])
assert json.dumps(source, sort_keys=True, allow_nan=False) == before
print(json.dumps(reports, sort_keys=True, ensure_ascii=False, allow_nan=False))
"""
    source = {"plan": plan, "cases": cases}
    produced = subprocess.run([sys.executable, "-S", "-c", program, str(root)],
                              input=json.dumps(source), capture_output=True, text=True,
                              check=False, timeout=30)
    assert produced.returncode == 0, produced.stderr
    commits = {
        name: subprocess.run(["git", "-C", str(root / name), "rev-parse", "HEAD"],
                             check=True, capture_output=True, text=True, timeout=10).stdout.strip()
        for name in PROVIDERS
    }
    return source, json.loads(produced.stdout), commits


@pytest.mark.sentinel
@pytest.mark.parametrize("case,gate,verdict", [
    ("all_true", "passed", True),
    ("required_false", "failed", False),
    ("unknown", "incomplete", None),
    ("missing", "incomplete", None),
    ("failed", "failed", None),
    ("timed_out", "failed", None),
    ("optional_false", "passed", True),
    ("optional_missing", "passed", True),
    ("optional_failed", "passed", True),
    ("optional_timed_out", "passed", True),
])
def test_real_role_report_handoff(tmp_path, role_reports, case, gate, verdict):
    source, reports, commits = role_reports
    report = reports[case]
    raw = json.dumps(report, ensure_ascii=False, sort_keys=True, allow_nan=False) + "\n"
    before = json.loads(raw)
    scope, definition = report["scope"], report["plan"]["definition_sha256"]
    observation = squad.observe_role_test_report(
        report, expected_scope=scope, expected_plan_sha256=definition)
    assert observation == {
        "schema": "errorr-role-test-observation/1", "report": before,
        "provenance_verified": False, "rerun_performed": False,
    }
    assert report["gate"] == gate
    assert report["propositions"]["required_truth"] is verdict
    if case == "required_false":
        assert report["status_counts"] == {"passed": 2}
        # Zero weight never removes a required obligation from the producer gate.
        assert report["metrics"]["weighted"]["rate"] == 1
    elif case in ("failed", "timed_out"):
        assert report["status_counts"][case] == 1
        evaluation = next(row for row in report["evaluations"] if row["test"] == "required")
        assert evaluation["condition_result"] is True and evaluation["verdict"] is None
    elif case == "optional_false":
        assert report["propositions"]["optional_truth"] is False
        assert report["roles"]["verify"] is False
    elif case == "optional_missing":
        assert not report["inventory"]["complete"]
        assert report["propositions"]["optional_truth"] is None
    elif case in ("optional_failed", "optional_timed_out"):
        assert report["status_counts"][case.removeprefix("optional_")] == 1
        assert report["propositions"]["optional_truth"] is None
    # Mutating the consumer copy cannot alter the provider's result.
    observation["report"]["propositions"].clear()
    observation["report"]["plan"]["graph"]["nodes"].clear()
    assert report == before

    evidence = Path(os.environ.get("PIPELINE_EVIDENCE_DIR") or
                    tmp_path / "collect-evidence").resolve() / "role-handoff" / case
    evidence.mkdir(parents=True)
    report_path = evidence / "producer-report.json"
    report_path.write_text(raw, encoding="utf-8")
    original = report_path.read_bytes()
    output = tmp_path / "squad-report.json"
    args = ["--role-test-report", str(report_path), "--role-test-scope", scope,
            "--role-test-plan-sha256", definition, "--offline", "--squads", "none",
            "--report-json"]
    assert run_squad([*args, str(output)]) == 0
    result = json.loads(output.read_text(encoding="utf-8"))
    assert result["mode"] == "evidence" and result["outcome"]["exit_code"] is None
    assert not result.get("records")
    consumed = result["role_test_observation"]
    assert consumed["report"] == before
    assert not consumed["provenance_verified"] and not consumed["rerun_performed"]
    assert run_squad([*args, str(report_path)]) == 2
    assert report_path.read_bytes() == original and report == before

    # Retain only controlled producer inputs and the read-only handoff, not
    # the environment-bearing full squad report. The earlier collect manifest
    # is complete before these separate role-handoff directories are created.
    for filename, value in (("producer-input.json", {"plan": source["plan"],
                                 "observations": source["cases"][case], "scope": scope}),
                            ("observation.json", consumed)):
        (evidence / filename).write_text(json.dumps(value, ensure_ascii=False, indent=2,
                                                     allow_nan=False) + "\n", encoding="utf-8")
    files = {}
    for path in sorted(evidence.iterdir()):
        data = path.read_bytes()
        files[path.name] = {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
    manifest = {"schema": "errorr-role-handoff-regression-evidence/1",
                "scope": "controlled_synthetic_regression_not_production",
                "contract_passed": True, "provenance_verified": False,
                "provider_commits": commits, "files": files,
                "github_run_id": os.environ.get("GITHUB_RUN_ID"),
                "github_run_attempt": os.environ.get("GITHUB_RUN_ATTEMPT"),
                "github_context_sha": os.environ.get("GITHUB_SHA")}
    (evidence / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n",
                                           encoding="utf-8")


@pytest.mark.sentinel
@pytest.mark.parametrize("identity", ["scope", "plan"])
def test_real_role_report_rejects_wrong_identity(tmp_path, role_reports, identity):
    _, reports, _ = role_reports
    report = reports["required_false"]
    raw = json.dumps(report, ensure_ascii=False, sort_keys=True, allow_nan=False)
    scope = report["scope"] + "/different" if identity == "scope" else report["scope"]
    definition = "0" * 64 if identity == "plan" else report["plan"]["definition_sha256"]
    with pytest.raises(ValueError):
        squad.observe_role_test_report(report, expected_scope=scope,
                                       expected_plan_sha256=definition)
    source = tmp_path / "producer-report.json"
    source.write_text(raw, encoding="utf-8")
    original = source.read_bytes()
    output = tmp_path / "previous.json"
    output.write_text("previous report\n", encoding="utf-8")
    before = output.read_bytes()
    assert run_squad(["--role-test-report", str(source), "--role-test-scope", scope,
                      "--role-test-plan-sha256", definition, "--offline", "--squads", "none",
                      "--report-json", str(output)]) == 2
    assert source.read_bytes() == original and output.read_bytes() == before
    assert json.dumps(report, ensure_ascii=False, sort_keys=True, allow_nan=False) == raw

@pytest.mark.sentinel
@pytest.mark.skipif(not os.path.isdir("/proc"), reason="the 🎤 answer is read from /proc")
@pytest.mark.parametrize("script, timeout, status, hung, lock_free, code, gate, verdict", [
    ("print('ok')", "20", "passed", True, None, 0, "passed", True),
    ("import threading; lock = threading.Lock(); lock.acquire(); lock.acquire()", "1", "timed_out",
     False, False, 1, "failed", None),
])
def test_real_sentinel_facts_reach_the_propositions(tmp_path, providers, capsys, script, timeout, status,
                                                    hung, lock_free, code, gate, verdict):
    """📇 run --require/--expect --facts-json → 🎭 NagoyAction role-report on stdin, all real providers."""
    from erroroadrunner import run_command
    from scripts.ci_test_runner import run_role_report

    cli, _, _ = providers
    root = cli.parent.parent
    path = tmp_path / "facts.json"
    run_command(["--timeout", timeout, "--facts-json", str(path), "--squads", "none",
                 "--require", "finishes=timed_out == false", "--require", "not_hung=hung == false",
                 "--expect", "keeps_talking=longest_silence_seconds < 300",
                 "--", sys.executable, "-c", script])
    observed = json.loads(path.read_text(encoding="utf-8"))
    assert observed["status"] == status and set(observed) == {"schema", "status", "facts", "plan"}
    # The kernel names the lock wait differently by version (futex_do_wait, __futex_wait, futex_wait_queue...),
    # so the proposition names the ones observed as futex waits instead of one kernel's spelling.
    futex_waits = sorted(name for name in observed["facts"]["waiting_on"] or () if "futex" in name)
    assert bool(futex_waits) == (lock_free is False), observed["facts"]["waiting_on"]
    conditions = {"not_hung": {"col": "hung", "op": "==", "value": False},
                  "lock_free": {"col": "waiting_on", "op": "disjoint", "value": futex_waits or ["futex_do_wait"]},
                  "stable_under_load": {"col": "again_failure_ratio", "op": "<=", "value": 0.2}}
    pyth = runpy.run_path(str(root / "PythDRagoras/pythlib/conditions.py"))
    assert pyth["compare_conditions"](observed["facts"], conditions) == {
        "not_hung": hung, "lock_free": lock_free, "stable_under_load": None}
    capsys.readouterr()
    assert run_role_report("sentinel/facts/attempt-1", path, tmp_path / "role.json", root) == code
    report = json.loads((tmp_path / "role.json").read_text(encoding="utf-8"))
    assert report["scope"] == "sentinel/facts/attempt-1" and report["gate"] == gate
    assert report["propositions"] == dict.fromkeys(("finishes", "keeps_talking", "not_hung"), verdict)
    results = {row["proposition"]: row["condition_result"] for row in report["evaluations"]}
    assert results == {"finishes": hung, "not_hung": hung, "keeps_talking": True}
    line = capsys.readouterr().out
    assert line.startswith(f"🎭 {'✅' if code == 0 else '❌'} {gate} · 🏁 {status} 1 · ") and line.count("\n") == 1
    assert f"not_hung {'✅' if hung else '❌'}" in line  # the line and the report file are NagoyAction's own


@pytest.mark.sentinel
def test_role_report_without_a_readable_observation_is_not_a_pass(tmp_path, providers, capsys):
    from scripts.ci_test_runner import run_role_report

    cli, _, _ = providers
    root = cli.parent.parent
    assert run_role_report("sentinel/facts/attempt-1", tmp_path / "absent.json", tmp_path / "role.json", root) == 2
    undeclared = tmp_path / "facts.json"  # an observation that carries no plan cannot be gated
    undeclared.write_text(json.dumps({"schema": "sentinel-facts/v1", "status": "passed", "facts": {}}), encoding="utf-8")
    assert run_role_report("sentinel/facts/attempt-1", undeclared, tmp_path / "role.json", root) == 2
    assert not (tmp_path / "role.json").exists()
    assert "nagoyaction-role-report-error/1" in capsys.readouterr().err


@pytest.mark.sentinel
@pytest.mark.parametrize("mutation", [
    "append", "missing_sha", "missing_source", "changed_sha", "missing_row",
    "new_missing_sha", "overwrite_payload", "wrong_payload_sha", "second_wrong_payload_sha",
])
def test_harvest_preserves_manifest_evidence(tmp_path, providers, mutation):
    from scripts.harvest_corpus import PendingCorpusWrite, apply_harvest_success

    cli, _, _ = providers
    compare = runpy.run_path(str(cli.parent.parent / "PythDRagoras/pythlib/conditions.py"))["compare_conditions"]
    manifest = tmp_path / "corpus.jsonl"
    old_payload = tmp_path / "junit_corpus/cases/old.xml"
    old_payload.parent.mkdir(parents=True)
    old_payload.write_bytes(b"<old/>")
    original = {"id": "old", "xml": "cases/old.xml", "repo": "example/repo",
                "run_id": 1, "artifact_id": 2, "source_file": "old.xml",
                "sha256": hashlib.sha256(b"<old/>").hexdigest()}
    new = {"id": "new", "xml": "cases/new.xml", "repo": "example/repo",
           "run_id": 3, "artifact_id": 4, "source_file": "new.xml",
           "sha256": hashlib.sha256(b"<new/>").hexdigest()}
    write_rows_atomic(manifest, [original])
    candidate = [dict(original), dict(new)]
    relative = Path(new["xml"])
    if mutation == "missing_sha":
        del candidate[0]["sha256"]
    elif mutation == "missing_source":
        del candidate[0]["source_file"]
    elif mutation == "changed_sha":
        candidate[0]["sha256"] = new["sha256"]
    elif mutation == "missing_row":
        candidate.pop(0)
    elif mutation == "new_missing_sha":
        del candidate[1]["sha256"]
    elif mutation == "overwrite_payload":
        relative = Path(original["xml"])
        candidate[1]["xml"] = relative.as_posix()

    pending = [PendingCorpusWrite(rel_path=relative, content="<new/>")]
    if mutation == "wrong_payload_sha":
        candidate[1]["sha256"] = original["sha256"]
    elif mutation == "second_wrong_payload_sha":
        candidate.append({**new, "id": "second", "xml": "cases/second.xml"})
        pending.append(PendingCorpusWrite(rel_path=Path("cases/second.xml"), content="<wrong/>"))

    before = manifest.read_bytes()
    accepted = True
    try:
        apply_harvest_success(manifest, candidate, pending)
    except ValueError:
        accepted = False

    expected_success = mutation == "append"
    expected = [original, new] if expected_success else [original]
    observed = read_rows(manifest)
    row_text = lambda rows: [json.dumps(row, sort_keys=True) for row in rows]
    new_payload = tmp_path / "junit_corpus" / new["xml"]
    facts = {
        "accepted": accepted,
        "manifest_rows": row_text(observed),
        "existing_payload_sha256": hashlib.sha256(old_payload.read_bytes()).hexdigest(),
        "new_payload_exists": new_payload.is_file(),
        "payload_paths": [path.relative_to(tmp_path / "junit_corpus").as_posix() for path in old_payload.parent.iterdir()],
        "manifest_unchanged": manifest.read_bytes() == before,
    }
    rules = {
        "acceptance": {"col": "accepted", "op": "==", "value": expected_success},
        "all_fields_and_order": {"col": "manifest_rows", "op": "sequence_equals",
                                 "value": row_text(expected)},
        "old_payload_preserved": {"col": "existing_payload_sha256", "op": "==",
                                  "value": original["sha256"]},
        "new_payload_written": {"col": "new_payload_exists", "op": "==", "value": expected_success},
        "exact_payload_inventory": {"col": "payload_paths", "op": "set_equals",
                                    "value": [row["xml"] for row in expected]},
        "no_partial_manifest_write": {"col": "manifest_unchanged", "op": "==",
                                      "value": not expected_success},
    }
    if expected_success:
        facts["new_payload_sha256"] = hashlib.sha256(new_payload.read_bytes()).hexdigest()
        rules["new_payload_preserved"] = {"col": "new_payload_sha256", "op": "==", "value": new["sha256"]}
    assert compare(facts, rules) == dict.fromkeys(rules, True)

