"""Build/search a read-only error advice graph from curated rules and saved triage events.

The graph stays in Err-o-RoadRunner; ONTO owns lexical vectorisation. No model,
network, or third-party package is needed at query time. Search needs an ONTO
checkout (with knowledgegraph.vector_index and search) on PYTHONPATH.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RULES = ROOT / "docs" / "error-guide-rules.json"
EVENTS = ROOT / "docs" / "usage" / "triage-events.jsonl"
OUTPUT = ROOT / "docs" / "usage" / "error-guide.json"
ERROR_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_.]*(?:Error|Exception|Warning)")
REPO = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
MAX_BYTES = 8_000_000


def read_bounded(path: Path) -> bytes:
    if path.stat().st_size > MAX_BYTES or not path.is_file():
        raise ValueError(f"invalid or oversized input: {path}")
    with path.open("rb") as stream:
        blob = stream.read(MAX_BYTES + 1)
    if len(blob) > MAX_BYTES:
        raise ValueError(f"oversized input: {path}")
    return blob


def load_sources(rules_path: Path, events_path: Path) -> tuple[list[dict], list[dict], dict]:
    rules_raw, events_raw = read_bounded(rules_path), read_bounded(events_path)
    rules_doc = json.loads(rules_raw.decode("utf-8"))
    if rules_doc.get("schema") != "errorr-guide-rules/1" or not isinstance(rules_doc.get("rules"), list):
        raise ValueError("unsupported rules schema")
    events = []
    for line in events_raw.decode("utf-8").splitlines():
        if line.strip():
            item = json.loads(line)
            if item.get("schema") != "errorr-triage-event/v1":
                raise ValueError("unsupported event schema")
            events.append(item)
    origin = {"rules": {"path": rules_path.name, "sha256": hashlib.sha256(rules_raw).hexdigest()},
              "events": {"path": events_path.name, "sha256": hashlib.sha256(events_raw).hexdigest()}}
    return rules_doc["rules"], events, origin


def make_graph(rules: list[dict], events: list[dict], origin: dict, vector_index) -> dict:
    """Cause/check/action edges are *hypotheses*; historical events only support the observed exception type."""
    nodes: dict[str, dict] = {}
    edges: dict[tuple[str, str, str], dict] = {}
    searchable: dict[str, str] = {}
    types: set[str] = set()

    def node(ident: str, kind: str, label: str, **extra) -> None:
        candidate = {"id": ident, "type": kind, "name": label, **extra}
        if ident in nodes and nodes[ident] != candidate:
            raise ValueError(f"conflicting node: {ident}")
        nodes[ident] = candidate

    def edge(source: str, relation: str, target: str, basis: str) -> None:
        edges[(source, relation, target)] = {"source": source, "relation": relation,
                                            "target": target, "basis": basis}

    for rule in rules:
        kind = rule["exception"]
        if not ERROR_NAME.fullmatch(kind) or kind in types:
            raise ValueError(f"duplicate or malformed exception: {kind}")
        types.add(kind)
        identifier = "error:" + kind
        aliases = rule.get("aliases", [])
        if not isinstance(aliases, list) or not all(isinstance(s, str) for s in aliases):
            raise ValueError(f"invalid aliases for {kind}")
        node(identifier, "ErrorType", kind, summary=rule["summary"], aliases=aliases)
        searchable[identifier] = " ".join([kind, rule["summary"], *aliases])
        causes = rule.get("causes")
        if not isinstance(causes, list) or not causes:
            raise ValueError(f"missing causes for {kind}")
        for cause in causes:
            slug = cause["id"]
            if not re.fullmatch(r"[a-z0-9-]+", slug):
                raise ValueError(f"invalid cause id: {slug}")
            cid = f"cause:{kind}:{slug}"
            node(cid, "CandidateCause", cause["title"], note=cause["note"])
            edge(identifier, "may_have_cause", cid, "hypothesis")
            for field, kind_name, relation in (("checks", "Check", "check_with"), ("actions", "Action", "may_try")):
                entries = cause[field]
                if not isinstance(entries, list) or not entries or not all(isinstance(x, str) and x.strip() for x in entries):
                    raise ValueError(f"invalid {field} for {cid}")
                for ordinal, instruction in enumerate(entries, 1):
                    aid = f"{kind_name.lower()}:{kind}:{slug}:{ordinal}"
                    node(aid, kind_name, instruction)
                    edge(cid, relation, aid, "hypothesis")

    # Deterministic, bounded examples; duplicate CI runs do not inflate evidence counts.
    evidence: dict[str, dict[tuple[str, int], dict]] = {kind: {} for kind in types}
    for item in events:
        kind = item.get("exception_type")
        repo, run_id = item.get("repository"), item.get("run_id")
        if kind not in types or not isinstance(repo, str) or not REPO.fullmatch(repo):
            continue
        if type(run_id) is not int or run_id <= 0 or not isinstance(item.get("case_id"), str):
            continue
        key = (repo, run_id)
        old = evidence[kind].get(key)
        if old is None or item["case_id"] < old["case_id"]:
            evidence[kind][key] = item

    counts = {}
    for kind in sorted(types):
        records = sorted(evidence[kind].values(), key=lambda e: (e["repository"], e["run_id"], e["case_id"]))
        counts[kind] = {"distinct_runs": len(records), "repositories": len({e["repository"] for e in records})}
        for item in records[:3]:
            repo, run_id = item["repository"], item["run_id"]
            case = f"run:{repo}:{run_id}:{kind}"
            node(case, "ObservedFailure", item["case_id"], repository=repo, run_id=run_id,
                 url=f"https://github.com/{repo}/actions/runs/{run_id}")
            edge(case, "observed_exception", "error:" + kind, "observed")

    return {"schema": "errorr-error-guide/1", "provenance": origin,
            "nodes": sorted(nodes.values(), key=lambda n: n["id"]),
            "edges": [edges[key] for key in sorted(edges)],
            "coverage": counts, "index": vector_index(searchable)}


def write_if_changed(path: Path, value: dict) -> bool:
    encoded = (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")
    if path.exists() and path.read_bytes() == encoded:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(encoded)
    return True


def query(graph: dict, words: str, search, *, limit: int = 5) -> list[dict]:
    if graph.get("schema") != "errorr-error-guide/1" or graph.get("index", {}).get("schema") != "kg-vectors/1":
        raise ValueError("unsupported guide/index schema")
    nodes = {node["id"]: node for node in graph["nodes"]}
    outgoing: dict[str, list[dict]] = {}
    for edge in graph["edges"]:
        outgoing.setdefault(edge["source"], []).append(edge)
    results = []
    for ident, score in search(graph["index"], words[:1000], k=limit):
        if ident not in nodes or nodes[ident]["type"] != "ErrorType":
            raise ValueError("vector index references an unknown ErrorType")
        causes = []
        for edge in outgoing.get(ident, []):
            if edge["relation"] != "may_have_cause":
                continue
            cause = nodes[edge["target"]]
            checks = [nodes[e["target"]]["name"] for e in outgoing.get(cause["id"], []) if e["relation"] == "check_with"]
            actions = [nodes[e["target"]]["name"] for e in outgoing.get(cause["id"], []) if e["relation"] == "may_try"]
            causes.append({"title": cause["name"], "note": cause["note"], "checks": checks, "actions": actions,
                           "status": "hypothesis"})
        related = [nodes[e["source"]] for e in graph["edges"] if e["relation"] == "observed_exception" and e["target"] == ident]
        results.append({"exception": nodes[ident]["name"], "score": score, "causes": causes,
                        "historical_examples": related, "coverage": graph["coverage"][nodes[ident]["name"]]})
    return results


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    build = sub.add_parser("build")
    build.add_argument("--rules", type=Path, default=RULES)
    build.add_argument("--events", type=Path, default=EVENTS)
    build.add_argument("--output", type=Path, default=OUTPUT)
    lookup = sub.add_parser("query")
    lookup.add_argument("words", nargs="+")
    lookup.add_argument("--guide", type=Path, default=OUTPUT)
    lookup.add_argument("--limit", type=int, default=5)
    args = parser.parse_args(argv)
    import knowledgegraph as kg  # shared ONTO API, caller supplies pinned checkout on PYTHONPATH
    if args.command == "build":
        rules, events, origin = load_sources(args.rules, args.events)
        changed = write_if_changed(args.output, make_graph(rules, events, origin, kg.vector_index))
        print("updated" if changed else "unchanged", args.output)
    else:
        if not 1 <= args.limit <= 20:
            parser.error("--limit must be 1..20")
        graph = json.loads(read_bounded(args.guide))
        print(json.dumps(query(graph, " ".join(args.words), kg.search, limit=args.limit), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
