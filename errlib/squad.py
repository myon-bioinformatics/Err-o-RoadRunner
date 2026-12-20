"""Parallel specialist investigations for Err-o-RoadRunner (stdlib only)."""

from __future__ import annotations

import ast, json, os, re, subprocess, threading, time, xml.etree.ElementTree as ET
from concurrent.futures import as_completed, ThreadPoolExecutor; from dataclasses import dataclass; from pathlib import Path; from typing import Any, Callable, Mapping, Sequence

from functools import lru_cache

from errlib.junit_redact import redact_text
from errlib.triage import _junit_case_label, parse_junit_file

DEFAULT_SQUAD_TIMEOUT = 10.0
DEFAULT_SQUAD_BUDGET = 30.0
DEFAULT_SQUAD_WORKERS = 3

SQUAD_CODE = "code"
SQUAD_HISTORY = "history"
SQUAD_WEB = "web"
ALL_SQUADS = (SQUAD_CODE, SQUAD_HISTORY, SQUAD_WEB)
DEFAULT_SQUADS = (SQUAD_CODE, SQUAD_HISTORY)

GITHUB_SEARCH_API = "https://api.github.com/search/issues"


def observe_parent_audit(snapshot: Mapping[str, Any], repository: str) -> dict[str, Any]:
    """Read saved parent-audit/1 records (moved from BlueProbe's github observer).

    The parent supplies the observation. No live status, provenance verification,
    required-check conclusion or remote execution is inferred.
    """
    from collections import Counter
    from datetime import datetime
    if not isinstance(snapshot, dict) or snapshot.get("schema") != "parent-audit/1":
        raise ValueError("expected parent-audit/1 snapshot")
    if not isinstance(repository, str) or not repository or "/" in repository:
        raise ValueError("repository must be the repository name in the snapshot")
    if not isinstance(snapshot.get("records"), list) or not isinstance(snapshot.get("repositories"), list):
        raise ValueError("snapshot records and repositories must be lists")
    report = {"records": [], "counts": Counter(), "unknown": []}
    generated_at = snapshot.get("generated_at")
    try:
        observed = datetime.fromisoformat(generated_at.replace("Z", "+00:00"))
        if observed.tzinfo is None:
            raise ValueError("observation time requires a timezone")
    except (AttributeError, TypeError, ValueError):
        report["unknown"].append({"key": repository, "reason": "snapshot observation time unavailable or invalid"})
    if not isinstance(snapshot.get("owner"), str) or not snapshot["owner"].strip():
        report["unknown"].append({"key": repository, "reason": "snapshot owner unavailable or invalid"})
    if repository not in snapshot["repositories"]:
        report["unknown"].append({"key": repository, "reason": "repository not listed in snapshot"})
    truncated = snapshot.get("truncated")
    if not isinstance(truncated, list) or not all(isinstance(name, str) for name in truncated):
        report["unknown"].append({"key": repository, "reason": "snapshot truncation list unavailable or invalid"})
    elif repository in truncated:
        report["unknown"].append({"key": repository, "reason": "repository observation truncated"})
    errors = snapshot.get("errors")
    if not isinstance(errors, list):
        report["unknown"].append({"key": repository, "reason": "snapshot error list unavailable"})
    elif any(not isinstance(error, dict) or not isinstance(error.get("repository"), str) for error in errors):
        report["unknown"].append({"key": repository, "reason": "invalid collection error entries"})
    else:
        relevant = [error for error in errors if error["repository"] == repository]
        if relevant:
            report["unknown"].append({"key": repository, "reason": "repository collection failed", "raw": relevant})
    seen = set()
    for index, item in enumerate(snapshot["records"]):
        if not isinstance(item, dict):
            report["unknown"].append({"key": str(index), "reason": "invalid record", "raw": item})
            continue
        if item.get("repository") != repository:
            continue
        kind = item.get("kind")
        if kind not in ("issue", "pr") or not isinstance(item.get("id"), str) or not item["id"].strip():
            report["unknown"].append({"key": str(index), "reason": "unsupported record", "raw": item})
            continue
        if item["id"] in seen:
            report["unknown"].append({"key": item["id"], "reason": "duplicate record identity", "raw": item})
            continue
        seen.add(item["id"])
        ci = item.get("ci")
        if kind == "pr":
            head = item.get("head_sha")
            if (not isinstance(ci, str)
                    or ci not in ("FAILED", "RUNNING", "INCOMPLETE", "NO CHECKS", "COMPLETE")
                    or not isinstance(head, str) or re.fullmatch(r"[0-9a-f]{40}", head) is None
                    or ("ci_head" in item and item["ci_head"] != head)):
                report["unknown"].append({"key": item["id"], "reason": "PR CI or head identity unavailable or inconsistent", "raw": item})
                ci = None
        report["records"].append({"key": item["id"], "raw": item,
                                  "derived": {"repository": repository, "kind": kind,
                                              "observed_ci": ci,
                                              "labels": item.get("labels"),
                                              "head_sha": item.get("head_sha")}})
        report["counts"][kind] += 1
    return {"schema": "github-repository-observations/1", "generated_at": snapshot.get("generated_at"),
            "owner": snapshot.get("owner"), "repository": repository, "report": report,
            "provenance_verified": False, "rerun_performed": False, "current_ci_failed": None}


def follow_main_checkout_scope(paths: Sequence[str]) -> dict[str, Any] | None:
    """Return the one NagoyAction checkout-scope receipt carried by saved candidate JUnit.

    The candidate check attaches it as testcase ``checkout_scope`` with the JSON
    receipt in system-out. Ordinary main JUnit has none, so None is not a pass.
    Several receipts are ambiguous and rejected rather than picked from.
    """
    found = []
    for raw in paths:
        for case in parse_junit_file(Path(raw)).iter():
            if case.tag.split("}")[-1] != "testcase" or case.get("name") != "checkout_scope":
                continue
            for child in case:
                if child.tag.split("}")[-1] != "system-out" or not (child.text or "").strip():
                    continue
                try:
                    value = json.loads(child.text)
                except ValueError:
                    continue
                if (isinstance(value, dict) and isinstance(value.get("report"), dict)
                        and value["report"].get("schema") == "nagoyaction-checkout-scope-report/1"):
                    found.append(value)
    if len(found) > 1:
        raise ValueError("ambiguous checkout scope evidence in candidate JUnit")
    return found[0] if found else None


def _bind_checkout_scope(evidence: Any, observed: list[dict[str, Any]],
                         audit: Mapping[str, Any]) -> dict[str, Any]:
    """Bind a checkout-scope receipt to the last recorded check, or reject it.

    The scope names the checked candidate commit and, in Actions, run/attempt.
    A receipt for another commit, a superseded check or a different attempt is
    never reused. Equality only: provenance stays unverified.
    """
    report = evidence.get("report") if isinstance(evidence, dict) else None
    verdicts = report.get("verdicts") if isinstance(report, dict) else None
    if (not isinstance(report, dict) or report.get("schema") != "nagoyaction-checkout-scope-report/1"
            or report.get("gate") not in ("passed", "failed", "incomplete")
            or not isinstance(report.get("scope"), str) or not isinstance(verdicts, dict)
            or any(value is not True and value is not False and value is not None
                   for value in verdicts.values())):
        raise ValueError("expected nagoyaction-checkout-scope-report/1")
    unmatched = sorted(name for name, value in verdicts.items() if value is not True)
    if (report["gate"] == "passed" and unmatched) or (report["gate"] == "failed") != any(
            value is False for value in verdicts.values()):
        raise ValueError("checkout scope gate contradicts its verdicts")
    match = re.fullmatch(r"follow-main-check/([0-9a-f]{40})(?:/run-([1-9][0-9]*)/attempt-([1-9][0-9]*))?",
                         report["scope"])
    if match is None:
        raise ValueError("unrecognized follow-main checkout scope")
    commit, run, attempt = match.groups()
    if (evidence.get("run_id"), evidence.get("run_attempt")) != (run, attempt):
        raise ValueError("checkout scope run/attempt mismatch")
    checked = {audit.get(key) for key in ("last_check_commit_sha", "junit_commit_sha")} - {None}
    if observed:
        checked.add(observed[-1]["commit_sha"])
        if observed[-1]["superseded_by"]:
            raise ValueError("superseded check left no candidate evidence")
    if checked != {commit}:
        raise ValueError("checkout scope belongs to a different or unrecorded check")
    if report["gate"] != "passed" and observed and observed[-1]["exit_code"] == 0:
        raise ValueError("check exited 0 with an unpassed checkout scope gate")
    inventory = report.get("inventory")
    return {"scope": report["scope"], "commit_sha": commit, "run_id": run, "run_attempt": attempt,
            "gate": report["gate"], "unmatched": unmatched,
            "inventory_complete": inventory.get("complete") if isinstance(inventory, dict) else None}


def observe_follow_main_audit(audit: Mapping[str, Any],
                              checkout_scope: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Read the existing follow-main/1 receipt without promoting it to CI proof.

    The producer owns commit/tree identity and history. Here we only distinguish
    a check failure, interrupted check, a check stopped because main moved
    (``superseded_by``, phase ``during_check``) and a failure of the surrounding gate.
    An optional checkout-scope receipt from the candidate JUnit separates a candidate
    test failure from a dependency mismatch or missing dependency observation.
    Missing historical fields stay unknown; no commands or retries are run.
    """
    if not isinstance(audit, dict) or audit.get("schema") != "follow-main/1":
        raise ValueError("expected follow-main/1 audit")
    status = audit.get("status")
    if status not in ("failed", "pushed", "preview", "unchanged", "unverified"):
        raise ValueError("invalid follow-main status")
    if type(audit.get("pushed")) is not bool or audit["pushed"] != (status == "pushed"):
        raise ValueError("inconsistent follow-main publication status")
    count = audit.get("check_runs")
    phase = audit.get("conflict_phase")
    if type(count) is not int or count < 0 or phase not in (None, "before_check", "during_check", "after_check"):
        raise ValueError("invalid follow-main check count or conflict phase")

    history = audit.get("check_history")
    observed = []
    if history is not None:
        if not isinstance(history, list) or len(history) != count:
            raise ValueError("follow-main check history count mismatch")
        for index, row in enumerate(history, 1):
            if (not isinstance(row, dict) or "exit_code" not in row
                    or any(not isinstance(row.get(key), str)
                           or re.fullmatch(r"[0-9a-f]{40}", row[key]) is None
                           for key in ("commit_sha", "tree_sha"))
                    or (row["exit_code"] is not None and type(row["exit_code"]) is not int)
                    or type(row.get("elapsed_ms")) is not int or row["elapsed_ms"] < 0
                    or ("superseded_by" in row and (
                        row["exit_code"] is not None or not isinstance(row["superseded_by"], str)
                        or re.fullmatch(r"[0-9a-f]{40}", row["superseded_by"]) is None))):
                raise ValueError("invalid follow-main check observation")
            observed.append({"index": index, **{key: row[key] for key in
                             ("commit_sha", "tree_sha", "exit_code", "elapsed_ms")},
                             "superseded_by": row.get("superseded_by")})
        if "check_elapsed_ms" in audit and (
                type(audit["check_elapsed_ms"]) is not int
                or audit["check_elapsed_ms"] != sum(row["elapsed_ms"] for row in observed)):
            raise ValueError("follow-main check elapsed time mismatch")
    last_exit = observed[-1]["exit_code"] if observed else None
    scope = None if checkout_scope is None else _bind_checkout_scope(checkout_scope, observed, audit)
    if status == "failed":
        if history is None:
            diagnosis = "needs_evidence"
        elif not observed:
            diagnosis = "before_check_gate_failure"
        elif observed[-1]["superseded_by"]:
            diagnosis = "check_superseded"
        elif last_exit is None:
            diagnosis = "check_outcome_unobserved"
        elif last_exit != 0:
            diagnosis = {"failed": "dependency_scope_mismatch",
                         "incomplete": "dependency_observation_missing"}.get(
                             scope and scope["gate"], "check_failed")
        else:
            diagnosis = "post_check_gate_failure"
    else:
        diagnosis = "publication_reported" if status == "pushed" else "no_failure_reported"
    return {"schema": "errorr-follow-main-observation/1", "status": status,
            "diagnosis": diagnosis, "conflict_phase": phase, "check_runs": count,
            "check_history_available": history is not None, "checks": observed,
            "checkout_scope": scope,
            "check_elapsed_ms": sum(row["elapsed_ms"] for row in observed) if history is not None else None,
            "provenance_verified": False, "rerun_performed": False}

def observe_role_test_report(report: Mapping[str, Any], *, expected_scope: str,
                             expected_plan_sha256: str) -> dict[str, Any]:
    """Receive NagoyAction's evaluated results without evaluating them again.

    The caller supplies the expected attempt and definition independently.
    Equality checks prevent mixed inputs; they do not authenticate provenance.
    NagoyAction owns gate/aggregation, PythDRagoras the conditions and
    SakAnalytics the statistics. Execution counts stay separate from verdicts.
    """
    def identity(value):
        if (not isinstance(value, str) or not value or value.strip() != value
                or len(value) > 512):
            raise ValueError("invalid role-test identity")
        return value

    def ids(values):
        if not isinstance(values, list) or len(values) > 5000:
            raise ValueError("expected bounded role-test identity list")
        checked = [identity(value) for value in values]
        if len(set(checked)) != len(checked):
            raise ValueError("duplicate role-test identity")
        return set(checked)

    def truth(value):
        if value is not None and type(value) is not bool:
            raise ValueError("role-test verdict must be Boolean or null")

    fields = {"schema", "scope", "plan", "inventory", "conformance", "accepted_test_ids",
              "status_counts", "status_count_unit", "evaluations", "propositions", "roles",
              "uncovered_propositions", "metrics", "required_metrics", "density", "gate"}
    if (not isinstance(report, dict) or set(report) != fields
            or report["schema"] != "nagoyaction-role-test-report/1"):
        raise ValueError("expected nagoyaction-role-test-report/1")
    if identity(report["scope"]) != identity(expected_scope):
        raise ValueError("role-test scope mismatch")
    plan = report["plan"]
    plan_fields = {"schema", "definition_sha256", "basis", "required_tests", "ready_layers",
                   "priorities", "priority_policy", "graph"}
    if (not isinstance(expected_plan_sha256, str)
            or re.fullmatch(r"[0-9a-f]{64}", expected_plan_sha256) is None
            or not isinstance(plan, dict) or set(plan) != plan_fields
            or plan.get("schema") != "nagoyaction-role-test-plan/1"
            or plan.get("definition_sha256") != expected_plan_sha256):
        raise ValueError("role-test plan identity mismatch")
    if report["gate"] not in ("passed", "failed", "incomplete"):
        raise ValueError("invalid role-test gate")
    priorities = plan.get("priorities")
    if not isinstance(priorities, dict) or not priorities:
        raise ValueError("role-test plan lacks declared tests")
    declared = ids(list(priorities))
    accepted = ids(report["accepted_test_ids"])
    if not accepted <= declared:
        raise ValueError("accepted role-test identity is undeclared")
    for field in ("propositions", "roles"):
        values = report[field]
        if not isinstance(values, dict) or not values:
            raise ValueError("expected role-test verdict mapping")
        ids(list(values))
        for value in values.values():
            truth(value)
    graph = plan["graph"]
    if (not isinstance(graph, dict) or set(graph) != {"nodes", "edges"}
            or not isinstance(graph["nodes"], list) or not isinstance(graph["edges"], list)
            or len(graph["edges"]) > 20000
            or any(not isinstance(node, dict) or set(node) != {"id", "type", "label"}
                   for node in graph["nodes"])):
        raise ValueError("invalid role-test declaration graph")
    node_ids = ids([node["id"] for node in graph["nodes"]])
    for kind, prefix, expected in (("TestCase", "test/", declared),
                                   ("Proposition", "proposition/", set(report["propositions"])),
                                   ("Role", "role/", set(report["roles"]))):
        actual = {node["id"] for node in graph["nodes"] if node["type"] == kind}
        if actual != {prefix + name for name in expected}:
            raise ValueError("role-test report identities differ from declared graph")
    checks = set()
    for edge in graph["edges"]:
        if (not isinstance(edge, list) or len(edge) != 3
                or any(not isinstance(value, str) for value in edge)
                or edge[0] not in node_ids or edge[2] not in node_ids):
            raise ValueError("invalid role-test declaration edge")
        if edge[1] == "checks":
            pair = (edge[0].removeprefix("test/"), edge[2].removeprefix("proposition/"))
            if pair in checks or pair[0] not in declared or pair[1] not in report["propositions"]:
                raise ValueError("invalid role-test declared check")
            checks.add(pair)
    if not ids(report["uncovered_propositions"]) <= report["propositions"].keys():
        raise ValueError("uncovered proposition is undeclared")
    evaluations = report["evaluations"]
    if not isinstance(evaluations, list) or len(evaluations) > 5000:
        raise ValueError("expected bounded role-test evaluations")
    seen = set()
    for row in evaluations:
        if not isinstance(row, dict) or set(row) != {"test", "proposition", "condition_result", "verdict"}:
            raise ValueError("invalid role-test evaluation fields")
        pair = (identity(row["test"]), identity(row["proposition"]))
        if pair[0] not in declared or pair[1] not in report["propositions"] or pair in seen:
            raise ValueError("undeclared or duplicate role-test evaluation")
        seen.add(pair)
        truth(row["condition_result"])
        truth(row["verdict"])
        expected = row["condition_result"] if pair[0] in accepted else None
        if row["verdict"] is not expected:
            raise ValueError("role-test verdict contradicts accepted execution evidence")
    if seen != checks:
        raise ValueError("role-test evaluations differ from declared checks")
    counts = report["status_counts"]
    statuses = {"passed", "restored", "failed", "timed_out", "blocked", "skipped", "cancelled", "not_run"}
    if (not isinstance(counts, dict) or not counts.keys() <= statuses
            or any(type(value) is not int or value < 0 for value in counts.values())
            or report["status_count_unit"] != "observed_rows_before_id_reconciliation"):
        raise ValueError("invalid role-test execution status counts")
    for field in ("inventory", "conformance", "metrics", "required_metrics", "density"):
        if not isinstance(report[field], dict):
            raise ValueError("invalid role-test report section")
    inventory, conformance = report["inventory"], report["conformance"]
    if (set(inventory) != {"expected_count", "observed_count", "missing", "unexpected", "duplicates", "complete"}
            or any(type(inventory[key]) is not int or inventory[key] < 0
                   for key in ("expected_count", "observed_count"))
            or type(inventory["complete"]) is not bool
            or inventory["expected_count"] != len(declared)):
        raise ValueError("invalid role-test inventory")
    for key in ("missing", "unexpected", "duplicates"):
        ids(inventory[key])
    if (set(conformance) != {"schema", "complete", "passed", "missing_ids", "satisfied_ids", "findings"}
            or conformance["schema"] != "onto-execution-conformance/1"
            or any(type(conformance[key]) is not bool for key in ("complete", "passed"))
            or not isinstance(conformance["findings"], list)):
        raise ValueError("invalid role-test execution conformance")
    for key in ("missing_ids", "satisfied_ids"):
        if not ids(conformance[key]) <= {"test/" + name for name in declared}:
            raise ValueError("undeclared role-test conformance identity")
    # Copy the producer results, including zero/unknown statistics, without
    # recomputing gate, conjunctions, rates, weights or execution conformance.
    try:
        received = json.loads(json.dumps(report, ensure_ascii=False, allow_nan=False))
    except (TypeError, ValueError, RecursionError) as error:
        raise ValueError("role-test report must contain finite JSON values") from error
    return {"schema": "errorr-role-test-observation/1", "report": received,
            "provenance_verified": False, "rerun_performed": False}


def _collect_plan_steps(plan: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Index the producer's show JSON, without executing or publishing its commands."""
    if (not isinstance(plan, dict) or plan.get("schema") != "nagoyaction-pipeline/1"
            or plan.get("failure_policy") != "collect"
            or not isinstance(plan.get("name"), str)
            or not isinstance(plan.get("steps"), list)
            or not 1 <= len(plan["steps"]) <= 5000):
        raise ValueError("expected bounded NagoyAction collect plan")
    names = {}
    steps = []
    for sequence, step in enumerate(plan["steps"], 1):
        if not isinstance(step, dict):
            raise ValueError("invalid declared pipeline step")
        name, needs = step.get("name"), step.get("needs")
        timeout, argv = step.get("timeout_seconds"), step.get("expanded_run")
        if (not isinstance(name, str) or not name or len(name) > 512 or name in names
                or not isinstance(needs, list) or any(not isinstance(n, str) for n in needs)
                or len(set(needs)) != len(needs) or any(n not in names for n in needs)
                or type(timeout) is not int or not 1 <= timeout <= 3600
                or not isinstance(argv, list) or any(not isinstance(a, str) for a in argv)):
            raise ValueError("invalid declared pipeline step")
        steps.append({"step": name, "needs": needs, "timeout_seconds": timeout, "argv": argv,
                      "view": {"sequence": sequence, "step": redact_text(name)[:160],
                               "needs": [names[n] for n in needs], "timeout_seconds": timeout}})
        names[name] = sequence
    return steps


def observe_pipeline_receipts(text: str, *, plan: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Inspect NagoyAction collect JSONL; receipts are observations, not proof.

    Match start/terminal rows within each run. A missing terminal row means
    outcome unknown, and a missing run-end/plan inventory cannot prove coverage.
    Only observed step names and timings are projected; never commands or env.
    """
    declared = _collect_plan_steps(plan) if plan is not None else None
    runs = {}
    # JSONL records end at LF; Unicode separators inside JSON strings are data.
    # json.loads accepts CRLF's remaining CR as JSON whitespace.
    rows = text.split("\n")
    if rows[-1] == "":
        rows.pop()
    if not rows or len(rows) > 5000:
        raise ValueError("pipeline receipt row budget exceeded or empty")
    for line in rows:
        row = json.loads(line)
        if not isinstance(row, dict) or row.get("failure_policy") != "collect":
            raise ValueError("expected NagoyAction collect receipt")
        run_id, name, sequence = row.get("run_id"), row.get("step"), row.get("sequence")
        needs, timeout, status = row.get("needs"), row.get("timeout_seconds"), row.get("status")
        if (not isinstance(run_id, str) or re.fullmatch(r"[0-9a-f]{32}", run_id) is None
                or not isinstance(name, str) or not name or len(name) > 512
                or type(sequence) is not int or sequence < 1
                or not isinstance(needs, list) or any(not isinstance(n, str) for n in needs)
                or len(set(needs)) != len(needs)
                or type(timeout) is not int or not 1 <= timeout <= 3600
                or not isinstance(row.get("argv"), list)
                or any(not isinstance(arg, str) for arg in row["argv"])
                or not isinstance(row.get("started"), str)
                or "pipeline" not in row
                or not (row.get("pipeline") is None or isinstance(row["pipeline"], str))):
            raise ValueError("invalid pipeline receipt identity")
        if declared is not None:
            if (sequence > len(declared)
                    or (row.get("pipeline") != plan["name"]
                        and not (row.get("pipeline") is None and plan["name"] == ""))):
                raise ValueError("pipeline receipt does not match declared plan")
            expected = declared[sequence - 1]
            if any(row.get(k) != expected[k] for k in ("step", "needs", "timeout_seconds", "argv")):
                raise ValueError("pipeline receipt does not match declared step")
        run = runs.setdefault(run_id, {"pipeline": row["pipeline"], "steps": [], "names": {},
                                        "pending": None, "unsafe": None, "dry": None})
        if row["pipeline"] != run["pipeline"]:
            raise ValueError("pipeline receipt mixes plans within one run")
        steps, names, pending = run["steps"], run["names"], run["pending"]
        if sequence != len(steps) + 1 or name in names or any(n not in names for n in needs):
            raise ValueError("pipeline receipt has duplicate, missing or unordered step")
        identity = {k: row[k] for k in ("step", "sequence", "needs", "timeout_seconds",
                                        "argv", "started")}
        blocked = list(dict.fromkeys([*(n for n in needs if names[n]["status"] != "completed"),
                                      *([run["unsafe"]] if run["unsafe"] is not None else [])]))
        view = {"sequence": sequence, "step": redact_text(name)[:160],
                "needs": [names[n]["sequence"] for n in needs], "timeout_seconds": timeout,
                "status": status}
        dry = status == "not_run"
        if run["dry"] is not None and run["dry"] != dry:
            raise ValueError("pipeline receipt mixes dry-run and execution")
        run["dry"] = dry
        if status == "started":
            if pending is not None or blocked or any(k in row for k in
                    ("returncode", "effective_exit_code", "elapsed_ms", "ended", "skipped", "failure_kind", "blocked_by")):
                raise ValueError("invalid pipeline start boundary")
            run["pending"] = (identity, view)
            continue
        if status in ("completed", "failed"):
            if (pending is None or pending[0] != identity or blocked
                    or "skipped" in row or "blocked_by" in row):
                raise ValueError("pipeline terminal boundary does not match start")
            code, elapsed, kind = row.get("effective_exit_code"), row.get("elapsed_ms"), row.get("failure_kind")
            if (type(code) is not int or type(elapsed) is not int or elapsed < 0
                    or not isinstance(row.get("ended"), str)
                    or (status == "completed") != (code == 0)):
                raise ValueError("invalid pipeline terminal outcome")
            raw = row.get("returncode")
            if status == "completed":
                valid = type(raw) is int and raw == 0 and "failure_kind" not in row
            elif kind in ("nonzero_exit", "signal"):
                valid = type(raw) is int and raw == code and (code < 0 if kind == "signal" else code > 0)
            elif kind in ("timeout", "launch_error", "process_control_error"):
                valid = "returncode" not in row and code in {
                    "timeout": (124,), "launch_error": (126, 127), "process_control_error": (125,),
                }[kind]
            else:
                valid = False
            if not valid:
                raise ValueError("pipeline failure kind contradicts exit evidence")
            view.update(effective_exit_code=code, returncode=raw, elapsed_ms=elapsed,
                        failure_kind=kind)
            if kind in ("timeout", "signal", "process_control_error"):
                run["unsafe"] = name
            run["pending"] = None
        elif status in ("blocked", "not_run"):
            if (pending is not None or row.get("skipped") is not True
                    or any(k in row for k in ("returncode", "effective_exit_code", "elapsed_ms", "ended", "failure_kind"))):
                raise ValueError("invalid unexecuted pipeline step")
            if status == "blocked":
                if not blocked or row.get("blocked_by") != blocked:
                    raise ValueError("pipeline block lacks matching observed prerequisites")
                view["blocked_by"] = [names[n]["sequence"] for n in blocked]
            elif row.get("reason") != "dry-run" or "blocked_by" in row:
                raise ValueError("invalid pipeline dry-run receipt")
        else:
            raise ValueError("unknown pipeline receipt status")
        steps.append(view)
        names[name] = view

    observations = []
    for run_id, run in runs.items():
        steps = run["steps"]
        if run["pending"] is not None:
            view = run["pending"][1]
            steps.append({**view, "status": "outcome_unobserved"})
        # Adjacent boundaries are not necessarily data dependencies.
        failures = []
        for index, view in enumerate(steps):
            if view["status"] in ("failed", "outcome_unobserved"):
                failures.append({"sequence": view["sequence"],
                                 "symptom": view.get("failure_kind") or "outcome_unobserved",
                                 "previous": steps[index - 1]["sequence"] if index else None,
                                 "next": steps[index + 1]["sequence"] if index + 1 < len(steps) else None,
                                 "needs": view["needs"]})
        observation = {"run_id": run_id, "steps": steps, "failure_boundaries": failures,
                       "plan_coverage_verified": False}
        if declared is not None:
            # Missing declarations are projections, never fabricated receipt events.
            observed = {step["sequence"]: step for step in steps}
            inventory = [observed.get(d["view"]["sequence"],
                         {**d["view"], "status": "evidence_missing"}) for d in declared]
            observation["declared_steps"] = inventory
            observation["plan_coverage_verified"] = all(
                step["status"] not in ("evidence_missing", "outcome_unobserved")
                for step in inventory)
        observations.append(observation)
    return {"schema": "errorr-pipeline-observation/1", "runs": observations,
            "provenance_verified": False, "rerun_performed": False}


def project_pipeline_run(run: Mapping[str, Any], *, graph_factory, execution_conformance, make_figure):
    """Project one plan-matched run via explicit canonical ONTO/ascii_artist providers.

    Only declared needs form graph edges. blocked_by may also name an unsafe
    process boundary; it remains an annotation, never an invented dependency.
    The conformance API checks completion, not origin or permission to retry.
    """
    steps = run["declared_steps"]
    graph = graph_factory()
    for step in steps:
        graph.add(str(step["sequence"]), "Step")
    for step in steps:
        for need in step["needs"]:
            graph.link(str(step["sequence"]), "needs", str(need))
    statuses = {"completed": "completed", "failed": "failed", "blocked": "skipped",
                "not_run": "skipped"}
    events = [{"id": str(step["sequence"]), "status": statuses[step["status"]]}
              for step in steps if step["status"] in statuses]
    conformance = execution_conformance(graph, events, step_type="Step",
                                        dependency_predicate="needs")
    tones = {"completed": "success", "failed": "danger"}
    nodes = []
    for step in steps:
        status = step["status"]
        note = status
        if step.get("failure_kind"):
            note += " | " + step["failure_kind"]
        if step.get("blocked_by"):
            note += " | blocked_by=" + ",".join(map(str, step["blocked_by"]))
        nodes.append({"id": str(step["sequence"]), "label": "Step " + str(step["sequence"]),
                      "note": note, "tone": tones.get(status, "neutral")})
    edges = [{"source": prerequisite, "target": dependent, "label": predicate}
             for dependent, predicate, prerequisite in graph.edges]
    figure = make_figure("diagram", title="Collect pipeline evidence", layout="cards",
                         nodes=nodes, edges=edges)
    return {"run_id": run["run_id"], "conformance": conformance, "figure": figure,
            "provenance_verified": False, "rerun_performed": False}


_PYTEST_VARIANT_RE = re.compile(r"junit-(py3\.(?:\d+|x(?![a-z0-9])))", re.I)
_FLUTTER_CORE_VARIANT_RE = re.compile(r"junit-flutter-core-(\d+)", re.I)
_FLUTTER_REFACTOR_VARIANT_RE = re.compile(r"junit-flutter-refactor", re.I)
_PLAYWRIGHT_E2E_VARIANT_RE = re.compile(r"junit-playwright-e2e", re.I)
_DART_COMPILER_ERROR_RE = re.compile(
    r"^(?P<file>\S+\.dart):(?P<line>\d+):(?P<col>\d+):\s*Error:\s*(?P<rest>.+)$"
)
_DART_READ_ERROR_RE = re.compile(
    r"Error when reading ['\"](?P<path>[^'\"]+)['\"]\s*:\s*No such file or directory",
    re.I,
)
_DART_IMPORT_SITE_RE = re.compile(
    r"(?P<file>(?:lib|test)/\S+\.dart):(?P<line>\d+):(?P<col>\d+):"
    r"\s*Error:\s*Error when reading",
    re.I,
)
_DART_TYPE_NOT_FOUND_RE = re.compile(
    r"Type ['\"](?P<type>[^'\"]+)['\"] not found",
    re.I,
)
_DART_COMPILATION_FAILED_RE = re.compile(
    r"Compilation failed for testPath=",
    re.I,
)
_PYTHON_FRAME_RE = re.compile(
    r'^  File "(?P<file>[^"]+)", line (?P<line>\d+)(?:, in (?P<func>.*))?$'
)
_PYTEST_FILE_LINE_RE = re.compile(r"^(?P<file>[^\s:]+\.py):(?P<line>\d+):\s*$")
_PYTEST_E_EXC_LINE_RE = re.compile(
    r"^\s*E\s+(?P<exc>[A-Za-z_][\w.]*(?:Error|Exception|Failed|Timeout|Exit))(?:\s*:|$)"
)
_JUNIT_MSG_EXCEPTION_RE = re.compile(
    r"^([A-Za-z_][\w.]*(?:Error|Exception|Failed|Timeout|Exit))(?:\s*:\s*|$)"
)
_JUNIT_BARE_EXCEPTION_RE = re.compile(r"^[A-Za-z_][\w.]+$")
_SIGNATURE_PATH_RE = re.compile(
    r"(?:/[\w.~$-]+)+|(?:[A-Za-z]:\\[\w.~$-\\]+)+|<repo>[\w./-]*"
)
_SIGNATURE_NUMBER_RE = re.compile(r"\b\d+(?:\.\d+)?\b")
_SIGNATURE_UUID_RE = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
    re.I,
)
_SIGNATURE_HEX_RE = re.compile(r"\b0x[0-9a-f]+\b", re.I)
_ASSERT_EQ_RE = re.compile(
    r"(?:AssertionError:\s*)?assert\s+(.+?)\s+==\s+(.+?)\s*$",
    re.I,
)
_ASSERT_IS_NONE_RE = re.compile(
    r"(?:AssertionError:\s*)?assert\s+(.+?)\s+is\s+(None|not\s+None)\s*$",
    re.I,
)
_METADATA_HINT_RE = re.compile(r"(version|metadata|pyproject)", re.I)
_OPERAND_MAX_LEN = 80
_DID_YOU_MEAN_SUFFIX_RE = re.compile(
    r"\.\s*Did you mean:\s*(?:'[^']*'|\"[^\"]*\"|\S.*)?$",
    re.I,
)
_MODULE_NOT_FOUND_RE = re.compile(
    r"No module named ['\"](?P<mod>[^'\"]+)['\"]", re.I
)
_ATTRIBUTE_ERROR_MOD_RE = re.compile(
    r"(?:AttributeError:\s*)?<module ['\"](?P<mod>[^'\"]+)['\"]", re.I
)

SquadRunner = Callable[..., dict[str, Any]]


@dataclass
class SquadContext:
    records: list[dict[str, Any]]
    project_root: Path | None
    junit_paths: tuple[str, ...]
    corpus_dirs: tuple[str, ...]
    offline: bool
    web_endpoints: tuple[str, ...]
    timeout: float
    project_root_explicit: bool = False


def _cap_redacted_operand(fragment: str) -> str:
    text = redact_text(fragment.strip())
    text = _SIGNATURE_PATH_RE.sub("<path>", text)
    if len(text) > _OPERAND_MAX_LEN:
        return text[: _OPERAND_MAX_LEN - 1] + "…"
    return text


def _assert_line_candidates(message: str, blob: str, first_line: str) -> list[str]:
    lines: list[str] = []
    if first_line.strip():
        lines.append(first_line.strip())
    msg = (message or "").strip()
    if msg:
        for part in msg.splitlines()[:3]:
            part = part.strip()
            if part and part not in lines:
                lines.append(part)
    for raw in blob.splitlines():
        stripped = raw.strip()
        if "assert " not in stripped:
            continue
        if stripped.startswith("E "):
            stripped = stripped[2:].strip()
        if stripped.startswith("AssertionError:"):
            stripped = stripped.split(":", 1)[1].strip()
        if stripped and stripped not in lines:
            lines.append(stripped)
    return lines


def extract_assert_operands(message: str, blob: str, first_line: str) -> tuple[str | None, str | None]:
    """Parse pytest assert left/right operands (redacted, capped) from failure text."""
    for line in _assert_line_candidates(message, blob, first_line):
        match = _ASSERT_EQ_RE.search(line)
        if match:
            return _cap_redacted_operand(match.group(1)), _cap_redacted_operand(match.group(2))
        match = _ASSERT_IS_NONE_RE.search(line)
        if match:
            return _cap_redacted_operand(match.group(1)), _cap_redacted_operand(match.group(2))
    return None, None


def normalize_signature(message: str) -> str:
    text = message.strip()
    text = _DID_YOU_MEAN_SUFFIX_RE.sub("", text).strip()
    text = _SIGNATURE_PATH_RE.sub("<path>", text)
    text = _SIGNATURE_UUID_RE.sub("<id>", text)
    text = _SIGNATURE_HEX_RE.sub("<id>", text)
    text = _SIGNATURE_NUMBER_RE.sub("<n>", text)
    text = " ".join(text.split())
    if len(text) > 160:
        text = text[:159] + "…"
    return text or "generic"


def _variant_from_pytest_junit(path: str) -> str | None:
    match = _PYTEST_VARIANT_RE.search(path)
    if match:
        return match.group(1).lower()
    return None


def _variant_from_flutter_core(path: str) -> str | None:
    match = _FLUTTER_CORE_VARIANT_RE.search(path)
    if match:
        return f"flutter-core-{match.group(1)}"
    return None


def _variant_from_flutter_refactor(path: str) -> str | None:
    if _FLUTTER_REFACTOR_VARIANT_RE.search(path):
        return "flutter-refactor"
    return None


def _variant_from_playwright_e2e(path: str) -> str | None:
    if _PLAYWRIGHT_E2E_VARIANT_RE.search(path):
        return "playwright-e2e"
    return None


VariantParser = Callable[[str], str | None]

VARIANT_PARSERS: list[VariantParser] = [
    _variant_from_pytest_junit,
    _variant_from_flutter_core,
    _variant_from_flutter_refactor,
    _variant_from_playwright_e2e,
]


def variant_from_artifact(path: str) -> str:
    for parser in VARIANT_PARSERS:
        variant = parser(path)
        if variant:
            return variant
    return "unknown"


def _artifact_label(path: Path) -> str:
    """Keep flat artifact names or recover their nearest download directory.

    Actions downloads commonly place a generic ``junit.xml`` beneath an
    artifact directory such as ``junit-py3.15``. Only known artifact names
    supply metadata; ordinary checkout and temporary directories do not.
    """
    name = path.name
    if variant_from_artifact(name) != "unknown" or _variant_axes_from_artifact(name):
        return name
    for parent in path.parents:
        candidate = parent.name
        if not candidate.lower().startswith(("junit-", "test-report-")):
            continue
        if variant_from_artifact(candidate) != "unknown" or _variant_axes_from_artifact(candidate):
            return candidate
    return name


def _local_tag(elem: ET.Element) -> str:
    return elem.tag.split("}")[-1]


def _failure_blob(testcase: ET.Element, elem: ET.Element) -> str:
    parts: list[str] = []
    msg = (elem.attrib.get("message") or "").strip()
    body = (elem.text or "").strip()
    if msg and body:
        if body == msg or msg in body:
            parts.append(body)
        elif body in msg:
            parts.append(msg)
        else:
            parts.extend([msg, body])
    elif msg:
        parts.append(msg)
    elif body:
        parts.append(body)
    for extra in ("system-out", "system-err"):
        for child in testcase:
            if _local_tag(child) == extra and (child.text or "").strip():
                parts.append((child.text or "").strip())
    return "\n".join(parts)


def _message_first_line(message: str, blob: str) -> str:
    msg = (message or "").strip()
    first = msg.splitlines()[0].strip() if msg else ""
    if first:
        return first
    for line in blob.splitlines():
        if line.strip():
            return line.strip()
    return ""


ExceptionParser = Callable[[str, str, str], str | None]


def _exc_from_pytest_e_lines(message: str, blob: str, first_line: str) -> str | None:
    for line in blob.splitlines():
        match = _PYTEST_E_EXC_LINE_RE.match(line)
        if match:
            return match.group("exc")
    return None


def _exc_from_assert_prefix(message: str, blob: str, first_line: str) -> str | None:
    if first_line.startswith("assert "):
        return "AssertionError"
    return None


def _exc_from_message_attr(message: str, blob: str, first_line: str) -> str | None:
    msg = (message or "").strip()
    if not msg:
        return None
    head = msg.splitlines()[0]
    match = _JUNIT_MSG_EXCEPTION_RE.match(head)
    if match:
        return match.group(1)
    if _JUNIT_BARE_EXCEPTION_RE.match(head.strip()) and head.strip()[0].isupper():
        return head.strip()
    return None


def _exc_from_first_line(message: str, blob: str, first_line: str) -> str | None:
    match = _JUNIT_MSG_EXCEPTION_RE.match(first_line)
    if match:
        return match.group(1)
    return None


def parse_dart_error(message: str, blob: str, first_line: str) -> str | None:
    text = "\n".join(part for part in (message, blob, first_line) if part)
    if _DART_READ_ERROR_RE.search(text):
        return "DartMissingImport"
    if _DART_TYPE_NOT_FOUND_RE.search(text):
        return "DartCompileError"
    if _DART_COMPILATION_FAILED_RE.search(text):
        return "DartCompileError"
    for line in text.splitlines():
        if _DART_COMPILER_ERROR_RE.match(line.strip()):
            return "DartCompileError"
    return None


EXCEPTION_PARSERS: list[ExceptionParser] = [
    _exc_from_pytest_e_lines,
    _exc_from_assert_prefix,
    _exc_from_message_attr,
    _exc_from_first_line,
    parse_dart_error,
]

RecordFieldParser = Callable[[str, str, str], dict[str, Any] | None]

RECORD_FIELD_PARSERS: list[RecordFieldParser] = []


def _exception_type(message: str, blob: str, first_line: str) -> str:
    for parser in EXCEPTION_PARSERS:
        exc = parser(message, blob, first_line)
        if exc:
            return exc
    return "Unknown"


def _parse_message_text(message: str, blob: str) -> str:
    first = _message_first_line(message, blob)
    match = _JUNIT_MSG_EXCEPTION_RE.match(first)
    if match and first.startswith(f"{match.group(1)}:"):
        rest = first[match.end() :].strip()
        return rest or first
    return first or blob.splitlines()[0].strip() if blob else ""


LanguageDetector = Callable[[Mapping[str, Any]], str | None]


def _detect_language_python(record: Mapping[str, Any]) -> str | None:
    variant = str(record.get("variant") or "")
    if variant.startswith("py3."):
        return "python"
    artifact = str(record.get("artifact") or "")
    if _PYTEST_VARIANT_RE.search(artifact):
        return "python"
    return None


def detect_language_dart(record: Mapping[str, Any]) -> str | None:
    error_type = str(record.get("error_type") or "")
    if error_type.startswith("Dart"):
        return "dart"
    variant = str(record.get("variant") or "")
    if variant.startswith("flutter-core-") or variant in (
        "flutter-refactor",
        "playwright-e2e",
    ):
        return "dart"
    artifact = str(record.get("artifact") or "").lower()
    if "flutter" in artifact or "playwright-e2e" in artifact:
        return "dart"
    return None


LANGUAGE_DETECTORS: list[LanguageDetector] = [
    _detect_language_python,
    detect_language_dart,
]


def _record_language(record: Mapping[str, Any]) -> str | None:
    for detector in LANGUAGE_DETECTORS:
        language = detector(record)
        if language:
            return language
    return None


TracebackLocationParser = Callable[[str], tuple[str, int | None] | None]


def _dart_error_locations(
    blob: str,
) -> tuple[tuple[str, int | None], tuple[str, int | None]]:
    primary: tuple[str, int | None] = ("", None)
    secondary: tuple[str, int | None] = ("", None)
    # ⏱ Both patterns need a literal ".dart": other failure text skips the three per-line scans.
    if ".dart" not in blob.lower():
        return primary, secondary
    for line in blob.splitlines():
        site = _DART_IMPORT_SITE_RE.search(line)
        if site and not primary[0]:
            primary = (site.group("file"), int(site.group("line")))
    for line in blob.splitlines():
        stripped = line.strip()
        match = _DART_COMPILER_ERROR_RE.match(stripped) or _DART_COMPILER_ERROR_RE.search(
            stripped
        )
        if not match:
            continue
        loc = (match.group("file"), int(match.group("line")))
        if primary[0] and loc == primary:
            continue
        if not secondary[0]:
            secondary = loc
            break
    if not primary[0]:
        for line in blob.splitlines():
            stripped = line.strip()
            match = _DART_COMPILER_ERROR_RE.match(stripped) or _DART_COMPILER_ERROR_RE.search(
                stripped
            )
            if match:
                primary = (match.group("file"), int(match.group("line")))
                break
    if primary[0] and secondary[0] and primary == secondary:
        secondary = ("", None)
    return primary, secondary


def _dart_record_message(blob: str) -> str:
    match = _DART_READ_ERROR_RE.search(blob)
    if match:
        return (
            f"Error when reading '{match.group('path')}': No such file or directory"
        )
    for line in blob.splitlines():
        stripped = line.strip()
        if _DART_COMPILER_ERROR_RE.match(stripped):
            return stripped[:500]
    return ""


def _tb_from_python_frame(blob: str) -> tuple[str, int | None] | None:
    for line in blob.splitlines():
        match = _PYTHON_FRAME_RE.match(line)
        if match:
            return match.group("file"), int(match.group("line"))
    return None


def _tb_from_pytest_file_line(blob: str) -> tuple[str, int | None] | None:
    for line in blob.splitlines():
        match = _PYTEST_FILE_LINE_RE.match(line.strip())
        if match:
            return match.group("file"), int(match.group("line"))
    return None


TRACEBACK_LOCATION_PARSERS: list[TracebackLocationParser] = [
    _tb_from_python_frame,
    _tb_from_pytest_file_line,
]


def _traceback_location_from_parsers(blob: str) -> tuple[str, int | None]:
    for parser in TRACEBACK_LOCATION_PARSERS:
        found = parser(blob)
        if found and found[0]:
            return found
    return "", None


def _traceback_location(blob: str) -> tuple[str, int | None, str, int | None]:
    (dart_file, dart_line), (dart_file2, dart_line2) = _dart_error_locations(blob)
    if dart_file:
        return dart_file, dart_line, dart_file2, dart_line2
    py_file, py_line = _traceback_location_from_parsers(blob)
    return py_file, py_line, "", None


def parse_junit_failure_records(
    path: Path, *, identity_only: bool = False,
    _signature_for: Callable[[str], str] | None = None,
) -> list[dict[str, Any]]:
    """Failure records of one JUnit file.

    ``identity_only`` keeps what identifies a failure (error type, message, signature,
    test id, variant, artifact) and skips the per-line scans for assert operands,
    traceback locations, variant axes and language; the identity fields are the same.
    The internal signature callback is for scan-local reuse of this same normalizer.
    """
    try:
        root = parse_junit_file(path)
    except (OSError, ValueError):
        return []

    signature_for = _signature_for if _signature_for is not None else normalize_signature
    artifact = _artifact_label(path)
    variant = variant_from_artifact(artifact)
    records: list[dict[str, Any]] = []

    for testcase in root.iter():
        if _local_tag(testcase) != "testcase":
            continue
        for child in testcase:
            tag = _local_tag(child)
            if tag not in ("failure", "error"):
                continue
            blob = _failure_blob(testcase, child)
            message_attr = (child.attrib.get("message") or "").strip()
            first_line = _message_first_line(message_attr, blob)
            record_fields: dict[str, Any] = {}
            for field_parser in RECORD_FIELD_PARSERS:
                chunk = field_parser(message_attr, blob, first_line)
                if chunk:
                    record_fields.update(chunk)
            error_type = str(
                record_fields.pop("error_type", None)
                or _exception_type(message_attr, blob, first_line)
            )
            message = _parse_message_text(message_attr, blob)
            if error_type.startswith("Dart"):
                dart_message = _dart_record_message(blob)
                if dart_message:
                    message = dart_message
            if not message and message_attr:
                match = _JUNIT_MSG_EXCEPTION_RE.match(message_attr.splitlines()[0])
                message = (
                    message_attr.split(":", 1)[1].strip()
                    if match and ":" in message_attr
                    else message_attr
                )
            signature = signature_for(message or error_type)
            if identity_only:
                records.append({
                    "error_type": error_type,
                    "message": message[:500],
                    "signature": signature,
                    "test_id": _junit_case_label(testcase),
                    "variant": variant,
                    "artifact": artifact,
                })
                continue
            assert_left, assert_right = extract_assert_operands(message_attr, blob, first_line)
            source_file, line_no, source_file_secondary, line_no_secondary = (
                _traceback_location(blob)
            )
            test_id = _junit_case_label(testcase)
            draft = {
                "error_type": error_type,
                "message": message[:500],
                "signature": signature,
                "test_id": test_id,
                "source_file": source_file,
                "line": line_no,
                "variant": variant,
                "artifact": artifact,
                **record_fields,
            }
            if assert_left is not None:
                draft["assert_left"] = assert_left
            if assert_right is not None:
                draft["assert_right"] = assert_right
            if source_file_secondary:
                draft["source_file_secondary"] = source_file_secondary
            if line_no_secondary is not None:
                draft["line_secondary"] = line_no_secondary
            axes = _variant_axes_from_artifact(artifact)
            if axes:
                _attach_variant_axes_to_draft(draft, axes)
            draft["language"] = _record_language(draft)
            records.append(draft)
    return records


def collect_junit_paths(
    junit_paths: Sequence[str],
    corpus_dirs: Sequence[str],
) -> list[Path]:
    paths: list[Path] = []
    seen: set[str] = set()
    for raw in junit_paths:
        p = Path(raw)
        key = str(p.resolve()) if p.exists() else raw
        if key not in seen:
            seen.add(key)
            paths.append(p)
    for raw_dir in corpus_dirs:
        base = Path(raw_dir)
        if not base.is_dir():
            continue
        for xml in sorted(base.glob("*.xml")):
            key = str(xml.resolve())
            if key not in seen:
                seen.add(key)
                paths.append(xml)
    return paths


def merge_failure_records(
    paths: Sequence[Path],
) -> list[dict[str, Any]]:
    merged: dict[str, dict[str, Any]] = {}
    matrix_ctx = _matrix_context_from_paths(paths)
    for path in paths:
        path_axes = _variant_axes_from_artifact(_artifact_label(path)) or {}
        for rec in parse_junit_failure_records(path):
            key = str(rec["test_id"])
            variant = rec.get("variant") or "unknown"
            if key in merged:
                entry = merged[key]
                variants = entry.setdefault("variants", [])
                if variant != "unknown" and variant not in variants:
                    variants.append(variant)
                _merge_variant_axes(entry, path_axes)
                for cell in rec.get("matrix_cells") or []:
                    _merge_variant_axes(entry, cell)
                if not entry.get("source_file") and rec.get("source_file"):
                    entry["source_file"] = rec["source_file"]
                    entry["line"] = rec.get("line")
            else:
                copy = dict(rec)
                copy["variants"] = [variant] if variant != "unknown" else []
                if path_axes:
                    _merge_variant_axes(copy, path_axes)
                merged[key] = copy
            # Keep public testcase grouping unchanged, but do not combine distinct
            # failures when deciding whether one failure spans every matrix cell.
            failure_key = json.dumps([rec.get("error_type"), rec.get("signature")])
            failures = merged[key].setdefault("matrix_failure_cells", {})
            failure_cells = failures.setdefault(failure_key, [])
            for cell in rec.get("matrix_cells") or []:
                if cell not in failure_cells:
                    failure_cells.append(dict(cell))
    for entry in merged.values():
        entry["variants"] = sorted(set(entry.get("variants") or []))
        axes = entry.get("variant_axes")
        if isinstance(axes, dict):
            entry["variant_axes"] = {
                key: sorted(set(axes.get(key) or []))
                for key in ("os", "python", "flavor")
                if axes.get(key)
            }
        if matrix_ctx:
            entry["matrix_total"] = matrix_ctx["total"]
            entry["matrix_axes"] = matrix_ctx["axes"]
    return list(merged.values())


def records_to_normalized_errors(
    records: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    errors: list[dict[str, Any]] = []
    for idx, rec in enumerate(records):
        location: dict[str, str] = {}
        if rec.get("source_file"):
            location["loc"] = str(rec["source_file"])
        if rec.get("line") is not None:
            location["line"] = str(rec["line"])
        if rec.get("source_file_secondary"):
            location["loc_secondary"] = str(rec["source_file_secondary"])
        if rec.get("line_secondary") is not None:
            location["line_secondary"] = str(rec["line_secondary"])
        error_type = str(rec.get("error_type") or "generic")
        kind = "python_import" if error_type in ("ModuleNotFoundError", "ImportError") else "junit"
        if error_type == "AssertionError":
            kind = "assertion"
        language = rec.get("language")
        if not language:
            language = "python" if error_type not in ("Unknown", "generic") else "junit"
        errors.append(
            {
                "error_type": error_type,
                "language": str(language),
                "phase": "test",
                "signature": str(rec.get("signature") or "generic"),
                "location": location,
                "kind": kind,
                "first_seen": idx,
                "message": str(rec.get("message") or "")[:500],
                "source_line": str(rec.get("test_id") or ""),
                "test_id": str(rec.get("test_id") or ""),
                "variants": list(rec.get("variants") or []),
                "variant_axes": dict(rec.get("variant_axes") or {}),
            }
        )
    return errors


def records_for_report(records: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    public: list[dict[str, Any]] = []
    for rec in records:
        public.append(
            {
                key: value
                for key, value in rec.items()
                if key not in (
                    "matrix_cells", "matrix_total", "matrix_axes", "matrix_failure_cells"
                )
            }
        )
    return public


def _repo_module_exists(project_root: Path | None, mod: str) -> bool:
    if not project_root or not mod:
        return False
    top = mod.split(".")[0]
    candidates = [
        project_root / f"{top}.py",
        project_root / top / "__init__.py",
    ]
    for rel in (top, *mod.split(".")):
        candidates.append(project_root / rel.replace(".", os.sep) / "__init__.py")
    return any(p.is_file() for p in candidates)


def _import_contamination_module(record: Mapping[str, Any]) -> str | None:
    message = str(record.get("message") or "")
    error_type = str(record.get("error_type") or "")
    mod = ""
    if error_type == "ModuleNotFoundError":
        match = _MODULE_NOT_FOUND_RE.search(message)
        if match:
            mod = match.group("mod").split(".")[0]
    elif error_type == "AttributeError":
        match = _ATTRIBUTE_ERROR_MOD_RE.search(message)
        if match:
            mod = match.group("mod").split(".")[-1]
    if mod and re.match(r"^[A-Za-z_]\w*$", mod):
        return mod
    return None


def _test_module_from_test_id(test_id: str) -> str:
    if "::" in test_id:
        return test_id.split("::", 1)[0]
    return test_id


def _import_related_error(record: Mapping[str, Any]) -> bool:
    return str(record.get("error_type") or "") in (
        "ModuleNotFoundError",
        "AttributeError",
        "ImportError",
    )


HypothesisRule = Callable[
    [Sequence[Mapping[str, Any]], Path | None, Sequence[str]],
    list[dict[str, Any]],
]


def rule_import_cascade(
    records: Sequence[Mapping[str, Any]],
    project_root: Path | None,
    squad_names: Sequence[str],
) -> list[dict[str, Any]]:
    if not records:
        return []
    explained: list[str] = []
    confidence = "medium"
    for rec in records:
        mod = _import_contamination_module(rec)
        if not mod:
            continue
        test_id = str(rec.get("test_id") or rec.get("signature"))
        if mod and _repo_module_exists(project_root, mod):
            if test_id not in explained:
                explained.append(test_id)
    if len(explained) >= 2:
        total = len(records)
        confidence = "high" if len(explained) >= total // 2 else "medium"
    else:
        explained = []
        by_module: dict[str, list[str]] = {}
        for rec in records:
            if not _import_related_error(rec) or not _import_contamination_module(rec):
                continue
            test_id = str(rec.get("test_id") or "")
            module = _test_module_from_test_id(test_id)
            by_module.setdefault(module, [])
            if test_id and test_id not in by_module[module]:
                by_module[module].append(test_id)
        for test_ids in by_module.values():
            if len(test_ids) >= 2:
                for test_id in test_ids:
                    if test_id not in explained:
                        explained.append(test_id)
        confidence = "medium"
    if len(explained) < 2:
        return []
    return [
        {
            "summary": "import-path contamination",
            "confidence": confidence,
            "explains": explained,
            "source_squads": list(squad_names),
        }
    ]


def _dart_missing_import_path(record: Mapping[str, Any]) -> str | None:
    text = str(record.get("message") or "")
    match = _DART_READ_ERROR_RE.search(text)
    if match:
        return match.group("path")
    return None


def rule_dart_compile_cascade(
    records: Sequence[Mapping[str, Any]],
    project_root: Path | None,
    squad_names: Sequence[str],
) -> list[dict[str, Any]]:
    if not records:
        return []
    by_path: dict[str, list[str]] = {}
    for rec in records:
        missing = _dart_missing_import_path(rec)
        if not missing:
            continue
        test_id = str(rec.get("test_id") or rec.get("signature") or "")
        if not test_id:
            continue
        by_path.setdefault(missing, [])
        if test_id not in by_path[missing]:
            by_path[missing].append(test_id)
    if not by_path:
        return []
    _path, explained = max(by_path.items(), key=lambda item: len(item[1]))
    if len(explained) < 2:
        return []
    total = len(records)
    confidence = "high" if len(explained) >= total else "medium"
    return [
        {
            "summary": "dart-compile-cascade",
            "confidence": confidence,
            "explains": explained,
            "source_squads": list(squad_names),
        }
    ]


def _base_test_id(test_id: str) -> str:
    if "[" in test_id:
        return test_id.split("[", 1)[0]
    return test_id


def rule_stale_package_metadata(
    records: Sequence[Mapping[str, Any]],
    project_root: Path | None,
    squad_names: Sequence[str],
) -> list[dict[str, Any]]:
    by_base: dict[str, list[Mapping[str, Any]]] = {}
    for rec in records:
        if str(rec.get("error_type") or "") != "AssertionError":
            continue
        left = rec.get("assert_left")
        if left is None:
            continue
        base = _base_test_id(str(rec.get("test_id") or ""))
        if not base:
            continue
        by_base.setdefault(base, []).append(rec)

    explained: list[str] = []
    for group in by_base.values():
        if len(group) < 2:
            continue
        left_values = {str(item.get("assert_left") or "") for item in group}
        if len(left_values) < 2:
            continue
        combined = " ".join(
            " ".join(
                (
                    str(item.get("test_id") or ""),
                    str(item.get("message") or ""),
                    str(item.get("assert_left") or ""),
                    str(item.get("assert_right") or ""),
                )
            )
            for item in group
        )
        if not _METADATA_HINT_RE.search(combined):
            continue
        for item in group:
            test_id = str(item.get("test_id") or "")
            if test_id and test_id not in explained:
                explained.append(test_id)

    if len(explained) < 2:
        return []
    confidence = "high" if len(explained) >= 6 else "medium"
    return [
        {
            "summary": "stale installed metadata or env override",
            "confidence": confidence,
            "explains": explained,
            "source_squads": list(squad_names),
        }
    ]


HYPOTHESIS_RULES: list[HypothesisRule] = [
    rule_import_cascade,
    rule_dart_compile_cascade,
    rule_stale_package_metadata,
]


def summarize_top_causes(
    records: Sequence[Mapping[str, Any]],
    *,
    limit: int = 3,
) -> list[dict[str, Any]]:
    """Rank dominant failure signatures for large JUnit runs (report JSON)."""
    if not records:
        return []
    buckets: dict[str, dict[str, Any]] = {}
    for rec in records:
        signature = str(rec.get("signature") or "generic")
        entry = buckets.setdefault(
            signature,
            {
                "signature": signature,
                "count": 0,
                "error_type": str(rec.get("error_type") or "generic"),
            },
        )
        entry["count"] = int(entry["count"]) + 1
    ranked = sorted(
        buckets.values(),
        key=lambda item: (-int(item["count"]), str(item["signature"])),
    )
    return ranked[: max(0, limit)]


def _classify_matrix_record(
    cells: Sequence[Mapping[str, str]],
    matrix_total: int,
    matrix_axes: Mapping[str, int],
) -> str | None:
    if not cells or matrix_total <= 0:
        return None
    if len(cells) >= matrix_total:
        return "invariant"
    os_seen = {c.get("os") for c in cells if c.get("os")}
    py_seen = {c.get("python") for c in cells if c.get("python")}
    os_n = int(matrix_axes.get("os") or 0)
    py_n = int(matrix_axes.get("python") or 0)
    if os_n and len(os_seen) < os_n and (not py_n or len(py_seen) >= py_n):
        return "os-specific"
    if py_n and len(py_seen) < py_n and (not os_n or len(os_seen) >= os_n):
        return "python-specific"
    return None


def rule_matrix_invariance(
    records: Sequence[Mapping[str, Any]],
    project_root: Path | None,
    squad_names: Sequence[str],
) -> list[dict[str, Any]]:
    if not records:
        return []
    matrix_total = max(int(rec.get("matrix_total") or 0) for rec in records)
    if matrix_total <= 1:
        return []
    matrix_axes: dict[str, int] = {}
    for rec in records:
        matrix_axes = rec.get("matrix_axes") or matrix_axes
    buckets: dict[str, list[str]] = {
        "invariant": [],
        "os-specific": [],
        "python-specific": [],
    }
    for rec in records:
        test_id = str(rec.get("test_id") or "")
        if not test_id:
            continue
        failures = rec.get("matrix_failure_cells")
        cell_groups = (
            failures.values()
            if isinstance(failures, dict)
            else [rec.get("matrix_cells") or []]
        )
        for cells in cell_groups:
            classification = _classify_matrix_record(cells, matrix_total, matrix_axes)
            if classification and classification in buckets:
                buckets[classification].append(test_id)
    hypotheses: list[dict[str, Any]] = []
    summary_map = {
        "invariant": "matrix-invariant failure",
        "os-specific": "matrix os-specific failure",
        "python-specific": "matrix python-specific failure",
    }
    for classification, test_ids in buckets.items():
        if not test_ids:
            continue
        hyp: dict[str, Any] = {
            "summary": summary_map[classification],
            "classification": classification,
            "confidence": "high" if classification == "invariant" else "medium",
            "explains": sorted(dict.fromkeys(test_ids)),
            "source_squads": list(squad_names),
        }
        if classification == "invariant":
            os_n = int(matrix_axes.get("os") or 0)
            py_n = int(matrix_axes.get("python") or 0)
            if os_n:
                hyp["os_coverage"] = f"{os_n}/{os_n}"
            if py_n:
                hyp["python_coverage"] = f"{py_n}/{py_n}"
            hyp["variant_count"] = matrix_total
        hypotheses.append(hyp)
    return hypotheses


def build_cascade_hypotheses(
    records: Sequence[Mapping[str, Any]],
    project_root: Path | None,
    squad_names: Sequence[str],
) -> list[dict[str, Any]]:
    hypotheses: list[dict[str, Any]] = []
    for rule in HYPOTHESIS_RULES:
        hypotheses.extend(rule(records, project_root, squad_names))
    return hypotheses


def _read_context_lines(path: Path, line: int | None, radius: int = 5) -> str:
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    if line is None or line < 1:
        start, end = 0, min(len(lines), radius * 2 + 1)
    else:
        start = max(0, line - 1 - radius)
        end = min(len(lines), line + radius)
    return "\n".join(lines[start:end])


def _resolve_imports(tree: ast.AST, source_path: Path) -> tuple[list[str], list[str]]:
    resolved: list[str] = []
    unresolved: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                resolved.append(alias.name)
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            if node.level:
                unresolved.append(f"relative:{mod or '.'}")
            elif mod:
                resolved.append(mod)
    return resolved, unresolved


def _find_call_sites(root: Path, symbol: str, limit: int = 8) -> list[str]:
    hits: list[str] = []
    pattern = re.compile(rf"\b{re.escape(symbol)}\b")
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in (".git", ".venv", "node_modules", "__pycache__")]
        for name in filenames:
            if not name.endswith(".py"):
                continue
            path = Path(dirpath) / name
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            if pattern.search(text):
                rel = path.relative_to(root) if path.is_relative_to(root) else path
                hits.append(str(rel))
                if len(hits) >= limit:
                    return hits
    return hits


def _scan_path_contamination(
    paths: Sequence[Path],
    root: Path | None,
) -> list[dict[str, str]]:
    findings: list[dict[str, str]] = []
    patterns = (
        ("sys.path.insert", re.compile(r"sys\.path\.(insert|append)\s*\(")),
        ("sys.modules", re.compile(r"sys\.modules\s*\[")),
    )
    seen_files: set[Path] = set()
    for anchor in paths:
        for directory in (anchor.parent, anchor):
            if not directory.is_dir():
                continue
            for name in sorted(os.listdir(directory)):
                if not name.endswith(".py"):
                    continue
                if "conftest" not in name and not name.startswith("test_"):
                    continue
                path = (directory / name).resolve()
                if path in seen_files:
                    continue
                seen_files.add(path)
                try:
                    text = path.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue
                for label, pattern in patterns:
                    if pattern.search(text):
                        findings.append(
                            {
                                "kind": label,
                                "file": _report_path(path, root),
                            }
                        )
    return findings


def _source_matches_test_module(test_id: str, source: str) -> bool:
    expected = _test_module_from_test_id(test_id).replace(".", "/") + ".py"
    norm = source.replace("\\", "/")
    return norm == expected or norm.endswith("/" + expected)


def _resolve_record_test_file(root: Path, source: str) -> Path | None:
    if not source:
        return None
    candidate = (root / source).resolve()
    try:
        candidate.relative_to(root.resolve())
    except ValueError:
        return None
    return candidate if candidate.is_file() else None


def _report_path(path: Path, root: Path | None) -> str:
    if root is not None:
        try:
            return redact_text(str(path.resolve().relative_to(root.resolve())))
        except ValueError:
            pass
    return redact_text(path.name)


def run_code_squad(ctx: SquadContext) -> dict[str, Any]:
    started = time.monotonic()
    findings: list[dict[str, Any]] = []
    hypotheses: list[dict[str, Any]] = []
    root = ctx.project_root
    test_files: dict[str, Path] = {}
    if root:
        for rec in ctx.records:
            test_id = str(rec.get("test_id") or "")
            source = str(rec.get("source_file") or "")
            if not source:
                continue
            if ctx.project_root_explicit:
                resolved = _resolve_record_test_file(root, source)
            elif _source_matches_test_module(test_id, source):
                resolved = _resolve_record_test_file(root, source)
            else:
                resolved = None
            if resolved is not None:
                test_files[test_id] = resolved

    scan_allowed = bool(test_files)
    locations: list[dict[str, Any]] = []
    related_files: set[str] = set()
    unresolved_imports: set[str] = set()

    for test_id, path in list(test_files.items())[:12]:
        line = None
        for rec in ctx.records:
            if rec.get("test_id") == test_id:
                line = rec.get("line")
                break
        snippet = _read_context_lines(path, line if isinstance(line, int) else None)
        locations.append(
            {
                "test_id": test_id,
                "file": _report_path(path, root),
                "snippet": snippet[:800],
            }
        )
        try:
            tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
            resolved, unresolved = _resolve_imports(tree, path)
            for mod in unresolved:
                unresolved_imports.add(mod)
            if root and ctx.project_root_explicit:
                for mod in resolved[:6]:
                    hits = _find_call_sites(root, mod.split(".")[-1], limit=3)
                    for hit in hits:
                        related_files.add(hit)
        except SyntaxError:
            unresolved_imports.add(f"syntax_error:{path.name}")

    if scan_allowed:
        for item in _scan_path_contamination(list(test_files.values()), root):
            findings.append(item)

    findings.extend({"location": loc} for loc in locations[:8])
    if unresolved_imports:
        findings.append({"unresolved_imports": sorted(unresolved_imports)[:20]})
    if related_files:
        findings.append({"related_files": sorted(related_files)[:20]})

    elapsed_ms = int((time.monotonic() - started) * 1000)
    return {
        "name": SQUAD_CODE,
        "status": "ok",
        "elapsed_ms": elapsed_ms,
        "findings": findings,
        "hypotheses": hypotheses,
    }


def _git_root(start: Path | None) -> Path | None:
    if start is None:
        start = Path.cwd()
    try:
        completed = subprocess.run(
            ["git", "-C", str(start), "rev-parse", "--show-toplevel"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if completed.returncode == 0:
            return Path(completed.stdout.strip())
    except (OSError, subprocess.TimeoutExpired):
        pass
    return None


def _git_log_file(repo: Path, file_path: str, limit: int = 20) -> list[str]:
    try:
        completed = subprocess.run(
            [
                "git",
                "-C",
                str(repo),
                "log",
                f"-n{limit}",
                "--oneline",
                "--",
                file_path,
            ],
            capture_output=True,
            text=True,
            timeout=8,
            check=False,
        )
        if completed.returncode == 0:
            return [ln.strip() for ln in completed.stdout.splitlines() if ln.strip()]
    except (OSError, subprocess.TimeoutExpired):
        pass
    return []


def _git_blame_line(repo: Path, file_path: str, line: int) -> str:
    try:
        completed = subprocess.run(
            [
                "git",
                "-C",
                str(repo),
                "blame",
                "-L",
                f"{line},{line}",
                "--porcelain",
                "--",
                file_path,
            ],
            capture_output=True,
            text=True,
            timeout=8,
            check=False,
        )
        if completed.returncode == 0:
            return completed.stdout.strip()[:400]
    except (OSError, subprocess.TimeoutExpired):
        pass
    return ""


_CORPUS_RUN_ID_RE = re.compile(r"_(\d{10,})_")


_CorpusIndexes = tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]
_CORPUS_INDEX_CACHE: dict[tuple[str, int, int], _CorpusIndexes] = {}


def _corpus_dir_key(base: Path) -> tuple[str, int, int]:
    files = list(base.glob("*.xml"))
    newest = max((int(p.stat().st_mtime_ns) for p in files), default=0)
    return (str(base.resolve()), len(files), newest)


def _corpus_indexes(corpus_dirs: Sequence[str]) -> _CorpusIndexes:
    """(signature index, test-module index) built in one pass per corpus directory.

    Each XML is parsed once for both indexes and the result is cached per
    directory (invalidated by file count / newest mtime), so a 450-case corpus
    stays inside the squad time budget on repeated runs.
    """
    sig_index: dict[str, dict[str, Any]] = {}
    mod_index: dict[str, dict[str, Any]] = {}
    for raw_dir in corpus_dirs:
        base = Path(raw_dir)
        if not base.is_dir():
            continue
        key = _corpus_dir_key(base)
        cached = _CORPUS_INDEX_CACHE.get(key)
        if cached is None:
            cached = _build_corpus_indexes(base)
            _CORPUS_INDEX_CACHE[key] = cached
        for target, part in zip((sig_index, mod_index), cached, strict=True):
            for name, entry in part.items():
                merged = target.setdefault(name, {k: (set(v) if isinstance(v, set) else v) for k, v in entry.items()})
                if merged is not entry:
                    merged["last_seen"] = entry["last_seen"]
                    for field in ("repos", "variants", "run_ids"):
                        if field in merged:
                            merged[field] |= entry.get(field, set())
    return sig_index, mod_index


def _build_corpus_indexes(base: Path) -> _CorpusIndexes:
    sig_index: dict[str, dict[str, Any]] = {}
    mod_index: dict[str, dict[str, Any]] = {}
    # The same failure message may recur across matrix variants. Reuse only
    # exact inputs to the pure normalizer, bounded to this scan. Large inputs
    # are normalized normally but not retained in the cache.
    cached_signature = lru_cache(maxsize=128)(normalize_signature)

    def signature_for(message: str) -> str:
        return cached_signature(message) if len(message) <= 1024 else normalize_signature(message)

    for xml in sorted(base.glob("*.xml")):
        run_match = _CORPUS_RUN_ID_RE.search(xml.name)
        run_id = run_match.group(1) if run_match else ""
        # The indexes read only signature, variant and test id of each record.
        for rec in parse_junit_failure_records(xml, identity_only=True, _signature_for=signature_for):
            sig = str(rec.get("signature") or "")
            if sig:
                entry = sig_index.setdefault(
                    sig,
                    {"first_seen": xml.name, "last_seen": xml.name, "repos": set(), "variants": set(), "run_ids": set()},
                )
                entry["last_seen"] = xml.name
                entry["variants"].add(rec.get("variant") or "unknown")
                if run_id:
                    entry["run_ids"].add(run_id)
            module = _test_module_from_test_id(str(rec.get("test_id") or ""))
            if module:
                entry = mod_index.setdefault(module, {"first_seen": xml.name, "last_seen": xml.name, "run_ids": set()})
                entry["last_seen"] = xml.name
                if run_id:
                    entry["run_ids"].add(run_id)
    return sig_index, mod_index


def run_history_squad(ctx: SquadContext) -> dict[str, Any]:
    started = time.monotonic()
    repo = _git_root(ctx.project_root)
    if repo is None:
        return {
            "name": SQUAD_HISTORY,
            "status": "skipped",
            "elapsed_ms": int((time.monotonic() - started) * 1000),
            "findings": [],
            "hypotheses": [],
            "skip_reason": "no_git",
        }

    findings: list[dict[str, Any]] = []
    seen_files: set[str] = set()
    for rec in ctx.records[:15]:
        source = str(rec.get("source_file") or "")
        if not source or source in seen_files:
            continue
        seen_files.add(source)
        log_lines = _git_log_file(repo, source)
        if log_lines:
            findings.append({"file": source, "git_log": log_lines[:5]})
        line = rec.get("line")
        if isinstance(line, int) and line > 0:
            blame = _git_blame_line(repo, source, line)
            if blame:
                findings.append({"file": source, "line": line, "blame": blame})

    # No failure record to look up: do not parse the whole corpus for an index nobody reads.
    corpus_sig, corpus_mod = _corpus_indexes(ctx.corpus_dirs) if ctx.records else ({}, {})
    for rec in ctx.records[:20]:
        sig = str(rec.get("signature") or "")
        module = _test_module_from_test_id(str(rec.get("test_id") or ""))
        sig_meta = corpus_sig.get(sig)
        mod_meta = corpus_mod.get(module)
        if sig_meta is None and mod_meta is None:
            continue
        base = sig_meta or mod_meta or {}
        run_ids: set[str] = set()
        if sig_meta:
            run_ids |= set(sig_meta.get("run_ids") or ())
        if mod_meta:
            run_ids |= set(mod_meta.get("run_ids") or ())
        variants = set(rec.get("variants") or [])
        corpus_variants = (sig_meta or {}).get("variants") or set()
        flaky = bool(variants and corpus_variants - variants)
        findings.append(
            {
                "signature": sig,
                "test_module": module,
                "corpus_first": base.get("first_seen"),
                "corpus_last": base.get("last_seen"),
                "corpus_run_ids": sorted(run_ids),
                "flaky_marker": flaky,
            }
        )

    elapsed_ms = int((time.monotonic() - started) * 1000)
    return {
        "name": SQUAD_HISTORY,
        "status": "ok",
        "elapsed_ms": elapsed_ms,
        "findings": findings,
        "hypotheses": [],
    }


def _allowed_endpoint(url: str, allowlist: Sequence[str]) -> bool:
    for prefix in allowlist:
        if url.startswith(prefix):
            return True
    return False


def _framework_guess(records: Sequence[Mapping[str, Any]]) -> str:
    for rec in records:
        test_id = str(rec.get("test_id") or "")
        if "tests." in test_id or ".tests." in test_id:
            return "pytest"
    return "python"


def _web_queries(records: Sequence[Mapping[str, Any]]) -> list[str]:
    queries: list[str] = []
    framework = _framework_guess(records)
    for rec in records[:5]:
        error_type = str(rec.get("error_type") or "error")
        message = normalize_signature(str(rec.get("message") or ""))
        q = f"{error_type} {message} {framework}".strip()
        queries.append(redact_text(q)[:200])
    return queries


def run_web_squad(ctx: SquadContext) -> dict[str, Any]:
    import urllib.error
    import urllib.parse
    import urllib.request

    started = time.monotonic()
    queries = _web_queries(ctx.records)
    allowlist = tuple(ctx.web_endpoints) if ctx.web_endpoints else (GITHUB_SEARCH_API,)

    if ctx.offline:
        return {
            "name": SQUAD_WEB,
            "status": "skipped",
            "elapsed_ms": int((time.monotonic() - started) * 1000),
            "findings": [],
            "hypotheses": [],
            "queries": queries,
            "skip_reason": "offline",
        }

    results: list[dict[str, Any]] = []
    for query in queries[:3]:
        params = urllib.parse.urlencode({"q": query, "per_page": "5"})
        url = f"{GITHUB_SEARCH_API}?{params}"
        if not _allowed_endpoint(url, allowlist):
            continue
        try:
            request = urllib.request.Request(
                url,
                headers={"Accept": "application/vnd.github+json", "User-Agent": "err-o-roadrunner-sentinel"},
            )
            with urllib.request.urlopen(request, timeout=min(ctx.timeout, 8)) as response:
                payload = json.loads(response.read().decode("utf-8", errors="replace"))
            for item in (payload.get("items") or [])[:5]:
                results.append(
                    {
                        "title": redact_text(str(item.get("title") or ""))[:200],
                        "url": str(item.get("html_url") or ""),
                        "score": float(item.get("score") or 0.0),
                    }
                )
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, json.JSONDecodeError, OSError):
            continue

    elapsed_ms = int((time.monotonic() - started) * 1000)
    status = "ok_empty" if not results else "ok"
    return {
        "name": SQUAD_WEB,
        "status": status,
        "elapsed_ms": elapsed_ms,
        "findings": results[:5],
        "hypotheses": [],
        "queries": queries,
    }


_SQUAD_RUNNERS: dict[str, SquadRunner] = {
    SQUAD_CODE: run_code_squad,
    SQUAD_HISTORY: run_history_squad,
    SQUAD_WEB: run_web_squad,
}


def _run_one_squad(
    name: str,
    ctx: SquadContext,
    squad_timeout: float,
    deadline: float,
) -> dict[str, Any]:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return {
            "name": name,
            "status": "skipped",
            "elapsed_ms": 0,
            "findings": [],
            "hypotheses": [],
            "skip_reason": "budget",
        }
    timeout = min(squad_timeout, remaining)
    runner = _SQUAD_RUNNERS.get(name)
    if runner is None:
        return {
            "name": name,
            "status": "error",
            "elapsed_ms": 0,
            "findings": [],
            "hypotheses": [],
            "error": "unknown_squad",
        }
    result_box: dict[str, Any] = {}
    error_box: list[BaseException] = []
    started = time.monotonic()

    def _target() -> None:
        try:
            result_box["result"] = runner(ctx)
        except BaseException as exc:  # noqa: BLE001 — squads must never escape
            error_box.append(exc)

    thread = threading.Thread(target=_target, daemon=True)
    thread.start()
    thread.join(timeout=timeout)
    if thread.is_alive():
        return {
            "name": name,
            "status": "timeout",
            "elapsed_ms": int((time.monotonic() - started) * 1000),
            "findings": [],
            "hypotheses": [],
        }
    if error_box:
        return {
            "name": name,
            "status": "error",
            "elapsed_ms": 0,
            "findings": [],
            "hypotheses": [],
            "error": type(error_box[0]).__name__,
        }
    return result_box.get(
        "result",
        {
            "name": name,
            "status": "error",
            "elapsed_ms": 0,
            "findings": [],
            "hypotheses": [],
        },
    )


def _merge_hypothesis_into(
    by_summary: dict[str, dict[str, Any]],
    hyp: Mapping[str, Any],
    squad_names: Sequence[str],
) -> None:
    summary = str(hyp.get("summary") or "")
    if not summary:
        return
    entry = by_summary.get(summary)
    squads = {str(name) for name in squad_names if name}
    if entry:
        entry["source_squads"] = sorted(set(entry.get("source_squads") or []) | squads)
        entry["explains"] = list(
            dict.fromkeys([*(entry.get("explains") or []), *(hyp.get("explains") or [])])
        )
        if hyp.get("confidence") == "high":
            entry["confidence"] = "high"
    else:
        copy = dict(hyp)
        copy["source_squads"] = sorted(squads)
        by_summary[summary] = copy


def merge_squad_hypotheses(
    squad_results: Sequence[Mapping[str, Any]],
    *,
    records: Sequence[Mapping[str, Any]] | None = None,
    project_root: Path | None = None,
) -> list[dict[str, Any]]:
    by_summary: dict[str, dict[str, Any]] = {}
    active_squads = [
        str(squad.get("name") or "")
        for squad in squad_results
        if squad.get("status") in ("ok", "timeout")
    ]
    for squad in squad_results:
        if squad.get("status") not in ("ok", "timeout"):
            continue
        for hyp in squad.get("hypotheses") or []:
            _merge_hypothesis_into(by_summary, hyp, (str(squad.get("name") or ""),))
    if records is not None:
        for rule in HYPOTHESIS_RULES:
            for hyp in rule(records, project_root, active_squads):
                _merge_hypothesis_into(by_summary, hyp, active_squads)
    ordered = sorted(
        by_summary.values(),
        key=lambda h: (
            0 if h.get("confidence") == "high" else 1,
            -len(h.get("explains") or []),
            str(h.get("id") or ""),
        ),
    )
    for idx, hyp in enumerate(ordered, start=1):
        hyp["id"] = f"H{idx}"
    return ordered


FixRule = Callable[[list[dict[str, Any]], Sequence[Mapping[str, Any]]], list[dict[str, Any]] | None]


def rule_fix_import_cascade(
    candidates: list[dict[str, Any]],
    hypotheses: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]] | None:
    for hyp in hypotheses:
        if hyp.get("summary") != "import-path contamination":
            continue
        out = list(candidates)
        squads = list(hyp.get("source_squads") or [])
        entry = {
            "id": f"F{len(out) + 1}",
            "kind": "import_cascade",
            "confidence": hyp.get("confidence", "medium"),
            "evidence": [f"hypothesis {hyp.get('id')}: import-path contamination"],
            "location": {},
            "suggestion": (
                "Treat as import-path cascade: isolate the failing test module imports and "
                "remove sys.path / sys.modules side effects in tests or conftest."
            ),
            "verify_command": out[0].get("verify_command", "") if out else "",
            "source_squads": squads,
        }
        out.insert(0, entry)
        return out
    return None


def rule_fix_dart_missing_import(
    candidates: list[dict[str, Any]],
    hypotheses: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]] | None:
    for hyp in hypotheses:
        if hyp.get("summary") != "dart-compile-cascade":
            continue
        out = list(candidates)
        squads = list(hyp.get("source_squads") or [])
        entry = {
            "id": f"F{len(out) + 1}",
            "kind": "dart_import",
            "confidence": hyp.get("confidence", "medium"),
            "evidence": [f"hypothesis {hyp.get('id')}: dart-compile-cascade"],
            "location": {},
            "suggestion": (
                "Restore or rename the missing Dart import target, then run "
                "flutter analyze to confirm the project compiles."
            ),
            "verify_command": "flutter analyze",
            "source_squads": squads,
        }
        out.insert(0, entry)
        return out
    return None


def rule_fix_reinstall_editable(
    candidates: list[dict[str, Any]],
    hypotheses: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]] | None:
    for hyp in hypotheses:
        if hyp.get("summary") != "stale installed metadata or env override":
            continue
        out = list(candidates)
        squads = list(hyp.get("source_squads") or [])
        entry = {
            "id": f"F{len(out) + 1}",
            "kind": "stale_metadata",
            "confidence": hyp.get("confidence", "medium"),
            "evidence": [
                f"hypothesis {hyp.get('id')}: stale installed metadata or env override"
            ],
            "location": {},
            "suggestion": (
                "Reinstall the package in editable mode (`pip install -e .` or "
                "`uv sync --reinstall`) and compare `importlib.metadata.version(...)` "
                "against the version in pyproject.toml / source."
            ),
            "verify_command": out[0].get("verify_command", "") if out else "",
            "source_squads": squads,
        }
        out.insert(0, entry)
        return out
    return None


FIX_RULES: list[FixRule] = [
    rule_fix_import_cascade,
    rule_fix_dart_missing_import,
    rule_fix_reinstall_editable,
]


_DID_NOT_RAISE_RE = re.compile(
    r"Failed:\s+DID NOT RAISE\s+(?P<exc>[A-Za-z_][\w.]*)",
    re.I,
)
_PYTEST_FAILED_PREFIX_RE = re.compile(r"^Failed:\s*", re.I)
_XPASS_STRICT_RE = re.compile(r"XPASS\s*\(\s*strict\s*\)", re.I)
_PYTEST_SKIPPED_RE = re.compile(r"^Skipped(?:\s*:|$)", re.I)
_OS_VARIANT_RE = re.compile(r"junit-(?:core-)?(windows|macos|ubuntu)", re.I)
_CLI_ARGS_RUN_RE = re.compile(r"cli_args_(\d+)_", re.I)
_PLATFORM_MSG_RE = re.compile(
    r"symlink|exclusive|x-mode|permissions|\bpaths?\b|line endings?",
    re.I,
)
_WINDOWS_COMPACT_TB_RE = re.compile(
    r"^(?P<file>(?:[A-Za-z]:)?(?:[^:\r\n]*\\)?[^:\r\n]+\.py):(?P<line>\d+):"
)
_WINDOWS_FRAME_FILE_RE = re.compile(
    r'^  File "(?P<file>(?:[A-Za-z]:)?[^"]+)", line (?P<line>\d+)'
)


def parse_pytest_outcome(message: str, blob: str, first_line: str) -> dict[str, Any] | None:
    for line in (first_line, message.splitlines()[0] if message else "", blob):
        text = (line or "").strip()
        if not text:
            continue
        match = _DID_NOT_RAISE_RE.search(text)
        if match:
            return {
                "error_type": "pytest.Failed.DidNotRaise",
                "expected_exception": match.group("exc"),
            }
        if _XPASS_STRICT_RE.search(text):
            return {"error_type": "pytest.XPass.Strict"}
        if _PYTEST_SKIPPED_RE.match(text):
            return {"error_type": "pytest.Skipped"}
        if _PYTEST_FAILED_PREFIX_RE.match(text):
            return {"error_type": "pytest.Failed"}
    return None


def _exc_from_pytest_outcome(message: str, blob: str, first_line: str) -> str | None:
    fields = parse_pytest_outcome(message, blob, first_line)
    if not fields:
        return None
    return str(fields.get("error_type") or "")


EXCEPTION_PARSERS.append(_exc_from_pytest_outcome)
RECORD_FIELD_PARSERS.append(parse_pytest_outcome)


def _normalize_windows_path(path: str) -> str:
    normalized = path.replace("\\", "/")
    if len(normalized) >= 2 and normalized[1] == ":":
        normalized = normalized[2:]
    return normalized.lstrip("/")


def parse_windows_traceback_location(blob: str) -> tuple[str, int | None] | None:
    for line in blob.splitlines():
        if "\\" not in line and not re.search(r"[A-Za-z]:[\\/]", line):
            continue
        stripped = line.strip()
        match = _WINDOWS_COMPACT_TB_RE.match(stripped)
        if not match:
            match = _WINDOWS_FRAME_FILE_RE.match(stripped)
        if match:
            return (
                _normalize_windows_path(match.group("file")),
                int(match.group("line")),
            )
    return None


TRACEBACK_LOCATION_PARSERS.append(parse_windows_traceback_location)


VariantAxesParser = Callable[[str], dict[str, str] | None]

VARIANT_AXES_PARSERS: list[VariantAxesParser] = []


def _variant_axes_from_artifact(artifact: str) -> dict[str, str] | None:
    for parser in VARIANT_AXES_PARSERS:
        axes = parser(artifact)
        if axes:
            return axes
    return None


def _merge_variant_axes(entry: dict[str, Any], axes: Mapping[str, str]) -> None:
    if not axes:
        return
    merged_axes: dict[str, list[str]] = entry.setdefault(
        "variant_axes",
        {"os": [], "python": [], "flavor": []},
    )
    for key in ("os", "python", "flavor"):
        value = axes.get(key)
        if not value:
            continue
        bucket = merged_axes.setdefault(key, [])
        if value not in bucket:
            bucket.append(value)
    cells: list[dict[str, str]] = entry.setdefault("matrix_cells", [])
    cell = {k: axes[k] for k in ("os", "python", "flavor") if axes.get(k)}
    if cell and cell not in cells:
        cells.append(cell)


def _attach_variant_axes_to_draft(draft: dict[str, Any], axes: Mapping[str, str]) -> None:
    draft["variant_axes"] = {
        key: [axes[key]] for key in ("os", "python", "flavor") if axes.get(key)
    }
    draft["matrix_cells"] = [
        {key: axes[key] for key in ("os", "python", "flavor") if axes.get(key)}
    ]


def parse_os_junit_variant_axes(path: str) -> dict[str, str] | None:
    """Matrix axes for OS-tagged JUnit artifacts (S3 ``parse_matrix_variant`` compatible)."""
    name = path.rsplit("/", 1)[-1]
    match = _OS_VARIANT_RE.search(name)
    if not match:
        return None
    os_tag = match.group(1).lower()
    flavor = "core-windows" if "core-windows" in name.lower() else "os-junit"
    run_match = _CLI_ARGS_RUN_RE.search(name)
    if run_match:
        flavor = f"{flavor}:{run_match.group(1)}"
    return {"os": os_tag, "flavor": flavor}


VARIANT_AXES_PARSERS.append(parse_os_junit_variant_axes)

_TEST_REPORT_MATRIX_RE = re.compile(
    r"test-report-(?P<os>[\w-]+)-(py3\.\d+)",
    re.I,
)
_JUNIT_CONTROLLED_MATRIX_RE = re.compile(
    r"junit-controlled(?:-(py3\.\d+))?",
    re.I,
)


def parse_test_report_variant_axes(path: str) -> dict[str, str] | None:
    name = path.rsplit("/", 1)[-1]
    match = _TEST_REPORT_MATRIX_RE.search(name)
    if not match:
        return None
    return {
        "os": match.group("os").lower(),
        "python": match.group(2).lower(),
        "flavor": "test-report",
    }


def parse_junit_controlled_variant_axes(path: str) -> dict[str, str] | None:
    name = path.rsplit("/", 1)[-1]
    match = _JUNIT_CONTROLLED_MATRIX_RE.search(name)
    if not match:
        return None
    axes: dict[str, str] = {"flavor": "controlled"}
    py = match.group(1)
    if py:
        axes["python"] = py.lower()
    return axes


def parse_junit_py_variant_axes(path: str) -> dict[str, str] | None:
    name = path.rsplit("/", 1)[-1]
    match = _PYTEST_VARIANT_RE.search(name)
    if not match:
        return None
    return {"python": match.group(1).lower(), "flavor": "junit"}


VARIANT_AXES_PARSERS.append(parse_test_report_variant_axes)
VARIANT_AXES_PARSERS.append(parse_junit_controlled_variant_axes)
VARIANT_AXES_PARSERS.append(parse_junit_py_variant_axes)


def parse_matrix_variant(path: str) -> dict[str, str] | None:
    """Parse CI matrix axes from ``test-report``, ``junit-py``, or ``junit-controlled`` artifacts."""
    artifact = _artifact_label(Path(path))
    for parser in (
        parse_test_report_variant_axes,
        parse_junit_controlled_variant_axes,
        parse_junit_py_variant_axes,
    ):
        axes = parser(artifact)
        if axes:
            return axes
    return None


def _matrix_context_from_paths(paths: Sequence[Path]) -> dict[str, Any]:
    axis_sets: dict[str, set[str]] = {"os": set(), "python": set(), "flavor": set()}
    for path in paths:
        axes = _variant_axes_from_artifact(_artifact_label(path))
        if not axes:
            continue
        for key, value in axes.items():
            if key in axis_sets and value:
                axis_sets[key].add(value)
    axis_counts = {key: len(values) for key, values in axis_sets.items() if values}
    if not axis_counts and not paths:
        return {}
    return {"total": len(paths), "axes": axis_counts}


def build_report_matrix(
    paths: Sequence[Path],
    records: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    ctx = _matrix_context_from_paths(paths)
    if not ctx:
        return {}
    failing_cells: set[str] = set()
    for rec in records:
        for cell in rec.get("matrix_cells") or []:
            failing_cells.add(json.dumps(cell, sort_keys=True))
    return {
        "axes": ctx["axes"],
        "failing": len(failing_cells),
        "total": ctx["total"],
    }


def _variant_from_test_report_python(path: str) -> str | None:
    axes = parse_test_report_variant_axes(path)
    if axes and axes.get("python"):
        return axes["python"]
    return None


VARIANT_PARSERS.append(_variant_from_test_report_python)


def _variant_os_run_from_artifact(path: str) -> str | None:
    axes = parse_os_junit_variant_axes(path)
    if not axes:
        return None
    os_tag = axes["os"]
    run_match = _CLI_ARGS_RUN_RE.search(path)
    if run_match:
        return f"{os_tag}:{run_match.group(1)}"
    return os_tag


VARIANT_PARSERS.append(_variant_os_run_from_artifact)


def _detect_language_os_pytest_junit(record: Mapping[str, Any]) -> str | None:
    artifact = str(record.get("artifact") or "")
    if _OS_VARIANT_RE.search(artifact):
        return "python"
    return None


LANGUAGE_DETECTORS.append(_detect_language_os_pytest_junit)


def _record_is_windows_variant(record: Mapping[str, Any]) -> bool:
    axes = record.get("variant_axes")
    if isinstance(axes, dict):
        for value in axes.get("os") or []:
            if str(value).lower() == "windows":
                return True
    for item in (record.get("variant"), *(record.get("variants") or [])):
        text = str(item or "").lower()
        if text == "windows" or text.startswith("windows:"):
            return True
    artifact = str(record.get("artifact") or "").lower()
    return "windows" in artifact or "core-windows" in artifact


def rule_platform_specific(
    records: Sequence[Mapping[str, Any]],
    project_root: Path | None,
    squad_names: Sequence[str],
) -> list[dict[str, Any]]:
    if not records:
        return []
    if not all(_record_is_windows_variant(rec) for rec in records):
        return []
    explained: list[str] = []
    for rec in records:
        haystack = " ".join(
            [
                str(rec.get("message") or ""),
                str(rec.get("test_id") or ""),
                str(rec.get("signature") or ""),
            ]
        )
        if not _PLATFORM_MSG_RE.search(haystack):
            continue
        test_id = str(rec.get("test_id") or "")
        if test_id and test_id not in explained:
            explained.append(test_id)
    if not explained:
        return []
    return [
        {
            "summary": "platform-specific failure",
            "confidence": "medium",
            "explains": explained,
            "source_squads": list(squad_names),
        }
    ]


HYPOTHESIS_RULES.append(rule_platform_specific)
HYPOTHESIS_RULES.append(rule_matrix_invariance)


def rule_fix_platform_specific(
    candidates: list[dict[str, Any]],
    hypotheses: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]] | None:
    for hyp in hypotheses:
        if hyp.get("summary") != "platform-specific failure":
            continue
        out = list(candidates)
        squads = list(hyp.get("source_squads") or [])
        entry = {
            "id": f"F{len(out) + 1}",
            "kind": "platform_specific",
            "confidence": hyp.get("confidence", "medium"),
            "evidence": [f"hypothesis {hyp.get('id')}: platform-specific failure"],
            "location": {},
            "suggestion": (
                "Treat as OS-specific behaviour on Windows: check symlink handling, "
                "exclusive file creation, x-mode permissions, path separators, and "
                "line-ending assumptions before changing shared logic."
            ),
            "verify_command": out[0].get("verify_command", "") if out else "",
            "source_squads": squads,
        }
        out.insert(0, entry)
        return out
    return None


FIX_RULES.append(rule_fix_platform_specific)


def enrich_fix_candidates(
    candidates: list[dict[str, Any]],
    hypotheses: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    if not hypotheses:
        return candidates
    out = list(candidates)
    for rule in FIX_RULES:
        updated = rule(out, hypotheses)
        if updated is not None:
            out = updated
    if any(cand.get("kind") == "dart_import" for cand in out):
        out = [cand for cand in out if cand.get("kind") != "missing_command"]
    return out


def run_error_squads(
    *,
    enabled: frozenset[str],
    records: Sequence[Mapping[str, Any]],
    project_root: Path | None,
    project_root_explicit: bool = False,
    junit_paths: Sequence[str],
    corpus_dirs: Sequence[str],
    offline: bool,
    web_endpoints: Sequence[str],
    squad_timeout: float = DEFAULT_SQUAD_TIMEOUT,
    squad_budget: float = DEFAULT_SQUAD_BUDGET,
    squad_workers: int = DEFAULT_SQUAD_WORKERS,
) -> dict[str, Any]:
    if not enabled:
        return {"squads": [], "hypotheses": []}

    ctx = SquadContext(
        records=[dict(r) for r in records],
        project_root=project_root,
        project_root_explicit=project_root_explicit,
        junit_paths=tuple(junit_paths),
        corpus_dirs=tuple(corpus_dirs),
        offline=offline,
        web_endpoints=tuple(web_endpoints),
        timeout=squad_timeout,
    )

    budget_start = time.monotonic()
    deadline = budget_start + max(0.1, squad_budget)
    names = [name for name in ALL_SQUADS if name in enabled]
    results: list[dict[str, Any]] = []

    workers = max(1, min(squad_workers, len(names) or 1))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {}
        for name in names:
            futures[pool.submit(_run_one_squad, name, ctx, squad_timeout, deadline)] = name
        for future in as_completed(futures):
            try:
                results.append(future.result())
            except Exception:  # noqa: BLE001
                results.append(
                    {
                        "name": futures[future],
                        "status": "error",
                        "elapsed_ms": 0,
                        "findings": [],
                        "hypotheses": [],
                    }
                )

    results.sort(key=lambda r: ALL_SQUADS.index(r["name"]) if r["name"] in ALL_SQUADS else 99)
    hypotheses = merge_squad_hypotheses(
        results,
        records=ctx.records,
        project_root=ctx.project_root,
    )
    return {"squads": results, "hypotheses": hypotheses}


def load_failure_records_for_escalation(
    junit_paths: Sequence[str],
) -> list[dict[str, Any]]:
    paths = collect_junit_paths(junit_paths, ())
    if not paths:
        return []
    return merge_failure_records(paths)
