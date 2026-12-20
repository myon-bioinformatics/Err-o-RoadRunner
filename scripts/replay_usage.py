"""Run python -m scripts.replay_usage from a trusted sibling checkout.

Replay saved diagnostics only. Never execute commands from a report.
"""
import json
import os
import subprocess
import sys
from collections import Counter
from unittest.mock import patch

from tests.support import EMPTY, corpus_triage
from errlib import triage
from concurrent.futures import ThreadPoolExecutor

from scripts.harvest_corpus import harvest_sources
from scripts.usage_graph import ROOT, _corpus_rows, _evidence_path, _sha256, event_from_golden

CORPUS = ROOT / "tests/fixtures/junit_corpus"
FLEET = ROOT.parent


def latest(rows, policy):
    targets = {policy["org"] + "/" + name: None for name in policy["repos"]
               if name != "flutter_navigation_basic"}
    for row, _ in rows:
        repo = policy["repository_aliases"].get(row["repo"], row["repo"])
        if repo in targets and (targets[repo] is None or
                                row["date"] > targets[repo]["date"]):
            targets[repo] = row
    return targets


def launch(*args):
    return subprocess.run(
        [sys.executable, str(FLEET / "OneLaunchNumerousModules/olnm.py"), *args],
        cwd=ROOT, env=dict(os.environ, OLNM_CHECKOUTS=str(FLEET)),
        text=True, capture_output=True, check=True, timeout=60,
    ).stdout


def compare(row, receipt, live, saved):
    if receipt["truncated"] or not receipt["cases"]:
        return "incomplete"
    counts = Counter()
    for case in receipt["cases"]:
        context = case["context"]
        if (context["repository"], context["report_id"]) != (row["repo"], row["id"]):
            return "context_mismatch"
        counts[case["value"]["kind"]] += 1
    if any(not set(counts) <= {"failure", "error"} or
           counts[k] != (live[k + "_count"] or 0) for k in ("failure", "error")):
        return "count_mismatch"
    keys = ("failure_count", "error_count", "exception_type")
    return "matched" if all(live[k] == saved[k] for k in keys) else "changed"


def observe(targets):
    """Observe the real golden producer serially before launching worker threads."""
    plans = []
    with patch.object(triage, "triage", wraps=triage.triage) as call:
        render = corpus_triage(EMPTY)
    for repo, row in targets.items():
        if row is None:
            plans.append((repo, row, None))
            continue
        path = _evidence_path(CORPUS, row["xml"])
        if _sha256(path) != row["sha256"]:
            plans.append((repo, row, None))
            continue
        call.reset_mock()
        output = render(path)
        if call.call_count != 1:
            raise ValueError("expected one triage invocation")
        args = call.call_args.kwargs
        if (args["junit_paths"] != [str(path)] or args["project_root"] != EMPTY.resolve()
                or args["stderr_text"] is not None or args["log_text"] is not None):
            raise ValueError("unsupported corpus invocation")
        plans.append((repo, row, (str(args["exit_code"]), str(args["project_root"]), output)))
    return plans


def replay(item):
    repo, row, plan = item
    result = {"repository": repo, "status": "missing"}
    if row is None:
        return result
    result.update(case=row["id"], run=row["run_id"], sha256=row["sha256"])
    try:
        path = _evidence_path(CORPUS, row["xml"])
        if _sha256(path) != row["sha256"]:
            return dict(result, status="digest_mismatch")
        code, root, observed = plan
        saved = _evidence_path(CORPUS, row["golden"]).read_text(encoding="utf-8")
        receipt = json.loads(launch("xprobe", "--junit", str(path), "--repository",
                                    row["repo"], "--report-id", row["id"]))
        output = launch("erroroadrunner", "triage", "--exit-code", code, "--project-root", root, "--junit", str(path))
        live = event_from_golden(row, output)
        if compare(row, receipt, live, event_from_golden(row, observed)) == "changed":
            return dict(result, status="provider_drift")
        result.update(status=compare(row, receipt, live, event_from_golden(row, saved)),
                      identities=len(receipt["cases"]), failures=live["failure_count"],
                      errors=live["error_count"])
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        result.update(status="unavailable", reason=type(exc).__name__)
    return result


def main():
    rows, _ = _corpus_rows(CORPUS)
    targets = latest(rows, harvest_sources())
    failed = not targets
    with ThreadPoolExecutor(max_workers=4) as pool:
        for result in pool.map(replay, observe(targets)):
            print(json.dumps(result), flush=True)
            failed |= result["status"] != "matched"
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
