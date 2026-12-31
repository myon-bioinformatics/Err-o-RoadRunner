"""🧭 errlib.guide: a word, a pasted line or a log finds its kind, and the guide says what to do with the corpus's cases."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from errlib import guide as G
from errlib import graph_algorithms
from errlib.corpus import write_rows_atomic
from erroroadrunner import main

ROOT = Path(__file__).resolve().parents[1]
CORPUS = ROOT / "tests/fixtures/junit_corpus"


def _corpus(tmp_path: Path, failures: dict[str, tuple[str, str]]) -> Path:
    """A junit_corpus folder: id → (repository, failing text), one JUnit file each."""
    corpus = tmp_path / "junit_corpus"
    corpus.mkdir(parents=True)
    rows = []
    for i, (case, (repo, text)) in enumerate(failures.items()):
        (corpus / f"{case}.xml").write_text(
            f'<testsuites><testsuite><testcase name="t"><error message="x">{text}</error></testcase></testsuite></testsuites>',
            encoding="utf-8")
        rows.append({"id": case, "repo": f"myon-bioinformatics/{repo}", "run_id": 100 + i, "date": f"2026-11-{10 + i}T00:00:00Z",
                     "xml": f"{case}.xml", "golden": ""})
    write_rows_atomic(tmp_path / "corpus.jsonl", rows)
    return corpus


@pytest.fixture(scope="module")
def real() -> dict:
    return G.build(CORPUS, siblings={"QueRyu", "gh_identity", "Aoi", "DRAgoWing"})


def test_the_guide_is_json_on_the_exception_hierarchy_with_no_loop(real):
    json.dumps(real)
    assert real["schema"] == "error-guide/1" and real["index"]["schema"] == "kg-vectors/1"
    edges = {(e["source"], e["target"]) for e in real["graph"]["edges"]}
    for edge in (("import.third_party", "ModuleNotFoundError"), ("ModuleNotFoundError", "ImportError"), ("ImportError", "Exception"),
                 ("KeyError", "LookupError"), ("LookupError", "Exception"), ("TimeoutError", "OSError"), ("CalledProcessError", "SubprocessError")):
        assert edge in edges
    assert graph_algorithms.relation_cycles(real["graph"]["edges"]) == []
    nodes = {n["id"]: n["type"] for n in real["graph"]["nodes"]}
    assert nodes["ImportError"] == "exception" and nodes["import.shadow"] == "kind" and nodes["OSError"] == "exception"
    assert all(k["steps"] for k in real["kinds"].values())


def test_real_guide_and_cycle_witness_do_not_import_onto(real):
    # Compare the same actual fixture in a fresh stdlib process, where even
    # importing either provider package is forbidden. This verifies the
    # vendored module's import boundary as well as its exercised guide path.
    import subprocess
    import sys

    code = """
import importlib.abc
import json
import sys
from pathlib import Path

class RejectOnto(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split('.')[0] in ('onto', 'ontolib'):
            raise AssertionError('unexpected ONTO import: ' + fullname)

sys.meta_path.insert(0, RejectOnto())
from errlib import guide, graph_algorithms
assert graph_algorithms.relation_cycles([
    {'source': 'a', 'target': 'b'}, {'source': 'b', 'target': 'a'}
]) == [['a', 'b', 'a']]
result = guide.build(Path('tests/fixtures/junit_corpus'),
                     siblings={'QueRyu', 'gh_identity', 'Aoi', 'DRAgoWing'})
sys.stdout.buffer.write(json.dumps(result, ensure_ascii=False, sort_keys=True).encode())
"""
    observed = subprocess.check_output([sys.executable, "-S", "-c", code], cwd=ROOT)
    assert observed == json.dumps(real, ensure_ascii=False, sort_keys=True).encode()


@pytest.mark.parametrize(("text", "first", "filled"), [
    ("No module named 'yaml'", "import.third_party", "uv add PyYAML"),
    ("ModuleNotFoundError: No module named 'neighbors'", "import.local", "*neighbors*"),
    ("E   ModuleNotFoundError: No module named 'queryu'", "import.sibling", "git+https://github.com/myon-bioinformatics/QueRyu@"),
    ("ImportError: cannot import name 'xyz_figure' from 'dragowing' (unknown location)", "import.shadow", "dragowing/ というフォルダ"),
    ("ImportError: cannot import name 'Query' from 'ask' (/x/ask/__init__.py)", "import.name_gone", 'def Query'),
    ("ImportError: cannot import name 'a' from partially initialized module 'b'", "import.circular", "2 回"),
    ("ImportError while importing test module '/w/tests/test_x.py'.", "pytest.collection", "--collect-only"),
    ("Error: Cannot find module './util'", "node.module", "npm ls ./util"),
    ("urllib.error.HTTPError: HTTP Error 429: Too Many Requests", "HTTPError", "429"),
])
def test_a_pasted_line_finds_its_kind_and_fills_in_what_it_named(real, text, first, filled):
    hits = G.explain(text, real)
    assert hits[0]["id"] == first and hits[0]["how"] == "🎯"
    said = G.markdown(hits)
    assert filled in said, said


@pytest.mark.parametrize(("word", "first"), [
    ("ImportError", "ImportError"), ("importerror", "ImportError"), ("module not found", "ModuleNotFoundError"),
    ("モジュールが見つからない", "ModuleNotFoundError"), ("uv lock", "uv.lock_stale"), ("循環 import", "import.circular"),
    ("権限", "PermissionError"),
])
def test_a_word_finds_its_kind_through_the_lexical_index(real, word, first):
    assert G.explain(word, real)[0]["id"] == first


def test_a_broad_kind_shows_the_narrower_ones_the_corpus_has_seen(real):
    hit = G.explain("ImportError", real)[0]
    children = [c["id"] for c in hit["children"]]
    assert {"import.local", "import.shadow", "import.third_party", "import.sibling"} <= set(children)
    assert [c["count"] for c in hit["children"]] == sorted((c["count"] for c in hit["children"]), reverse=True)
    assert "🔽" in G.markdown([hit])
    assert G.explain("zzzz qqqq", real) == [] and "🤔" in G.markdown([])


def test_cases_come_from_the_corpus_by_most_specific_kind(tmp_path):
    corpus = _corpus(tmp_path, {
        "a": ("Aoi", "E   ModuleNotFoundError: No module named &apos;yaml&apos;"),          # XML escapes are read as text
        "b": ("Aoi", "E   ModuleNotFoundError: No module named 'yaml'"),
        "c": ("DRAgoWing", "E   ModuleNotFoundError: No module named 'yaml'"),
        "d": ("Aoi", "E   ModuleNotFoundError: No module named 'gh_identity'"),
        "e": ("Aoi", "E   AssertionError: assert 1 == 2"),
        "g": ("Aoi", "E   AssertionError: assert &quot;No module named &apos;yaml&apos;&quot; in out"),   # a test asserting on an error's text
        "f": ("Aoi", "nothing we know"),
    })
    built = G.build(corpus, siblings={"gh_identity"})
    third = built["cases"]["import.third_party"]
    assert third["count"] == 3 and third["repos"] == {"Aoi": 2, "DRAgoWing": 1}
    assert [e["repo"] for e in third["examples"]] == ["DRAgoWing", "Aoi"]          # newest first, one per repository
    assert third["examples"][0]["run"] == "https://github.com/myon-bioinformatics/DRAgoWing/actions/runs/102"
    assert third["examples"][0]["line"] == "ModuleNotFoundError: No module named 'yaml'"
    assert built["cases"]["import.sibling"]["count"] == 1 and built["cases"]["AssertionError"]["count"] == 2
    assert sum(c["count"] for c in built["cases"].values()) == 6
    assert built["through"] == "2026-11-15" and G.build()["through"] == ""


def test_the_real_corpus_gives_cases_to_the_import_kinds(real):
    assert real["cases"]["import.shadow"]["count"] >= 10 and real["cases"]["import.local"]["count"] >= 10
    assert all(e["run"].startswith("https://github.com/myon-bioinformatics/") for c in real["cases"].values() for e in c["examples"])


def test_the_command_builds_the_guide_and_answers_from_it(tmp_path, capsys):
    (tmp_path / "c").mkdir()
    corpus = _corpus(tmp_path / "c", {"a": ("Aoi", "E   ModuleNotFoundError: No module named 'yaml'")})
    out = tmp_path / "guide.json"
    assert main(["guide", "build", "--corpus", str(corpus), "--out", str(out)]) == 0
    assert "1 cases" in capsys.readouterr().out
    assert main(["guide", "No module named 'yaml'", "--guide", str(out)]) == 0
    assert "uv add PyYAML" in capsys.readouterr().out
    assert main(["guide", "ImportError", "--json"]) == 0                      # no guide: built now, without the corpus
    assert json.loads(capsys.readouterr().out)[0]["id"] == "ImportError"
