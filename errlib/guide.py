"""🧭 What to do about a failure: a small knowledge graph of failure kinds, searched by words.

Each kind says what a failure means, how to confirm it and what to do (``KINDS``). Kinds sit on Python's exception
hierarchy (``ModuleNotFoundError`` is an ``ImportError``: its steps come with the ImportError's), and the failure corpus
(the CI failures harvested across the repositories) adds what really happened: how often, where, and a run to open.

``build(corpus)`` makes the whole guide as JSON (kinds, graph, cases, and the lexical index of errlib.knowledgegraph,
ONTO's, so a word or a pasted line finds its kind with no model). ``explain(text, guide)`` answers a word ("ImportError"),
a pasted line ("No module named 'yaml'") or a log; ``markdown(hits)`` says it. Both read only the guide, so a page that
runs Python (Pyodide) answers from the stored guide alone. Standard library only.
"""
from __future__ import annotations

import argparse
import builtins
import html
import importlib
import json
import re
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Mapping, Sequence

from errlib import graph_algorithms, knowledgegraph
from errlib.corpus import read_corpus_rows

SCHEMA = "error-guide/1"


@dataclass(frozen=True)
class Kind:
    """One kind of failure. ``is_a``: the kind or exception class it is a case of (its steps follow this one's).
    ``signals``: what a log line of it looks like (regex; a named group fills ``{name}`` in steps and checks)."""
    id: str
    label: str
    is_a: str
    words: str
    signals: tuple[str, ...] = ()                              # one pattern per signal (its groups are all kept)
    steps: tuple[str, ...] = ()
    check: tuple[str, ...] = ()


# 📦 import names whose distribution is named otherwise (pip install PyYAML gives import yaml)
DISTRIBUTIONS = {"yaml": "PyYAML", "cv2": "opencv-python", "PIL": "Pillow", "sklearn": "scikit-learn", "bs4": "beautifulsoup4",
                 "dateutil": "python-dateutil", "attr": "attrs", "jwt": "PyJWT", "Crypto": "pycryptodome", "dotenv": "python-dotenv",
                 "magic": "python-magic", "docx": "python-docx", "pptx": "python-pptx", "serial": "pyserial", "zmq": "pyzmq",
                 "google.protobuf": "protobuf", "OpenSSL": "pyOpenSSL", "fitz": "PyMuPDF", "skimage": "scikit-image"}

KINDS: tuple[Kind, ...] = (
    Kind("ImportError", "🚫 import できない", "Exception", "ImportError import インポート できない 読み込めない",
         (r"\bImportError\b",),
         ("トレースバックの最後の行で、何が読めなかったかを見る（モジュールそのものか、その中の名前か）",
          "同じ環境で 1 行だけ試す（下の確認）。手元で通って CI で落ちるなら、入っているものの差",
          "CI なら、そのジョブが入れている依存のグループ（uv sync の --group / --extra）を見る"),
         ("uv run python -c \"import {module}\"",)),
    Kind("ModuleNotFoundError", "🔎 モジュールが見つからない", "ImportError",
         "ModuleNotFoundError No module named module not found モジュール 見つからない 無い",
         (r"No module named ['\"](?P<module>[\w.]+)['\"]",),
         ("名前が 📦 外部パッケージか、📁 手元のファイルか、🔗 別のリポジトリかで直し方が違う",),
         ("uv run python -c \"import {module}\"",)),
    Kind("import.third_party", "📦 外部パッケージが入っていない", "ModuleNotFoundError",
         "依存 dependency pip install uv add パッケージ 入れ忘れ requirements pyproject",
         (),
         ("pyproject.toml の依存に足す: uv add {distribution}（テストだけで使うなら uv add --group test {distribution}）",
          "import 名と配布名が違うことがある（yaml → PyYAML、cv2 → opencv-python、PIL → Pillow）",
          "uv.lock も作り直して一緒に commit する（CI は --locked で、lock に無いものは入れない）",
          "CI のジョブが、そのグループを入れているか（uv sync --group … / uv run --group …）"),
         ("uv tree | grep -i {distribution}", "uv lock --check")),
    Kind("import.local", "📁 手元のモジュールがパスに無い", "ModuleNotFoundError",
         "sys.path pythonpath rootdir conftest 実行場所 カレントディレクトリ 改名 移動 local module",
         (),
         ("リポジトリの根で実行しているか（cd してから uv run pytest）",
          "pytest なら pyproject.toml の [tool.pytest.ini_options] に pythonpath = [\".\"]",
          "ファイルが改名・移動・削除されていないか（下の確認）。分割したなら呼ぶ側の import を新しい場所へ",
          "conftest.py で sys.path を足すのは最後の手（どこから実行しても同じに動く形を先に）"),
         ("git log --oneline --diff-filter=DR -- '*{module}*'", "git ls-files | grep -i {module}")),
    Kind("import.sibling", "🔗 別のリポジトリのモジュールが無い", "ModuleNotFoundError",
         "git dependency vendor vendor.lock 兄弟 リポジトリ 横断 固定 pin",
         (),
         ("pyproject.toml に git 依存をコミット固定で足す: {module} @ git+https://github.com/myon-bioinformatics/{repo}@<main のコミット>",
          "vendor するなら、写したファイルと vendor.lock.json の記録（コミット・sha256）を一緒に",
          "リポジトリが分割・改名されたなら、新しい名前で入れる（例: Aoi の queryu/ → QueRyu）",
          "固定先は main のコミット（ブランチのコミットに固定しない）"),
         ("uv tree | grep -i {module}", "grep -n {module} pyproject.toml vendor.lock.json")),
    Kind("import.shadow", "🪞 同じ名前のフォルダが邪魔をしている", "ImportError",
         "unknown location namespace package 名前空間 __init__ フォルダ 隠す shadow",
         (r"cannot import name ['\"](?P<name>\w+)['\"] from ['\"](?P<package>[\w.]+)['\"] \(unknown location\)",),
         ("(unknown location) は、読まれたのがファイルではなく __init__.py の無いフォルダ（名前空間パッケージ）という印",
          "{package}/ というフォルダ（データ・出力・テスト用）が {package}.py を隠していないか。改名するか消す",
          "パッケージにするつもりなら {package}/__init__.py を置く",
          "古い __pycache__ やビルドの残り（build/・*.egg-info）も消して試す"),
         ("uv run python -c \"import {package}; print({package}.__file__, list(getattr({package}, '__path__', [])))\"",)),
    Kind("import.name_gone", "✂️ 名前が消えた・変わった", "ImportError",
         "cannot import name 改名 rename 削除 互換 pin 固定先 上げた",
         (r"cannot import name ['\"](?P<name>\w+)['\"] from ['\"](?P<package>[\w.]+)['\"] \((?!unknown location)",),
         ("定義の行方を探す（下の確認）。改名・移動なら呼ぶ側を新しい名前へ",
          "依存の固定先（pin・vendor）を上げた直後なら、その間の変更で名前が消えていないか",
          "別名で残すより、呼ぶ側を直す"),
         ("git grep -n \"def {name}\\|class {name}\\|^{name} =\"",)),
    Kind("import.circular", "🔁 循環 import", "ImportError",
         "circular import partially initialized 循環 import 互いに",
         (r"partially initialized module|circular import",),
         ("トレースバックで同じモジュールが 2 回出るところが輪の場所",
          "片方の import を、使う関数の中へ移す",
          "両方が使う部分を 3 つ目のモジュールへ出す"),
         ()),
    Kind("pytest.collection", "🧺 テストを集める段階で失敗", "Exception",
         "collection error during collection ImportError while importing test module 収集 collect テストが集まらない",
         (r"ImportError while importing test module|error during collection|collection errors?",),
         ("テストの中身ではなく、テストのファイルを読む段階で落ちている",
          "多くは import の失敗（上の型）。1 ファイルだけ集めて試す",
          "同じ名前の test_*.py が別のフォルダにあり、__init__.py が無いと衝突する"),
         ("uv run pytest --collect-only -q",)),
    Kind("AssertionError", "❌ 期待と結果が違う", "Exception", "AssertionError assert 期待 違う 失敗 差分 snapshot",
         (r"\bAssertionError\b",),
         ("差分を見る（pytest -vv）。どちらが正しいかを先に決める",
          "期待値（スナップショット・GIF・固定値）が古いだけか、本当に壊れたか",
          "手元で通って CI で落ちるなら環境の差（OS・フォント・時刻・乱数の seed・並び順）",
          "直したら同じテストを 2 回通す（たまたまを除く）"),
         ("uv run pytest -vv -x {test}",)),
    Kind("playwright.timeout", "⏱️ ブラウザの待ち時間切れ", "TimeoutError",
         "playwright locator expect timeout 待ち 時間切れ ブラウザ 画面 要素",
         (r"Timeout \d+ms exceeded|TimeoutError: (?:locator|page|frame)\.|expect\(locator\)",),
         ("何を待っていたか（locator）と、その時の画面を見る（trace・スクリーンショット・GIF）",
          "その前の操作で画面が変わった・別のタブが開いた・要素が隠れた、を疑う",
          "固定の待ち（wait_for_timeout）ではなく、状態を待つ（expect(...).to_have_text など）",
          "CI だけで落ちるなら、遅い環境で間に合っていない。待つ対象を変える"),
         ()),
    Kind("TimeoutError", "⏱️ 時間切れ", "OSError", "TimeoutError timed out timeout 時間切れ 遅い 終わらない exit 124",
         (r"\bTimeoutError\b|timed out after|exit code: 124",),
         ("何を待っていたか（ネットワーク・子プロセス・ロック）を先に決める",
          "外のサービスなら、それが落ちていないか。手元で同じ呼び出しを 1 回",
          "時間を延ばすのは最後。延ばすなら理由を書く"),
         ()),
    Kind("command.not_found", "🔍 コマンドが見つからない", "FileNotFoundError",
         "command not found exit 127 PATH 実行ファイル インストール which",
         (r"command not found|exit code: 127", r"No such file or directory: ['\"](?P<command>[\w.-]+)['\"]"),
         ("そのコマンドを入れる手順が CI の前の段にあるか（setup-* の step・apt・npm i -g）",
          "PATH に入っているか（which）。uv / npx 経由で呼ぶなら、その形で",
          "名前の打ち間違い・OS の違い（python と python3、.exe）"),
         ("which {command}",)),
    Kind("PermissionError", "🔒 権限が無い", "OSError", "PermissionError permission denied exit 126 権限 実行権 chmod",
         (r"\bPermissionError\b|[Pp]ermission denied|exit code: 126",),
         ("実行するファイルなら実行権（git update-index --chmod=+x）",
          "書き込み先が読み取り専用・別の利用者のものではないか（CI のキャッシュ・一時フォルダ）"),
         ()),
    Kind("node.module", "📦 Node のモジュールが見つからない", "Exception",
         "Cannot find module ERR_MODULE_NOT_FOUND node npm package.json import require",
         (r"Cannot find module ['\"](?P<module>[^'\"]+)['\"]", r"ERR_MODULE_NOT_FOUND"),
         ("npm ci で package-lock.json どおりに入れたか",
          "ESM の import は拡張子まで書く（./x.js）",
          "相対パスか、パッケージ名か（./ の付け忘れ）"),
         ("npm ls {module}",)),
    Kind("uv.lock_stale", "🔒 lock が古い", "Exception", "uv.lock lockfile needs to be updated locked lock 古い",
         (r"lockfile (?:at \S+ )?needs to be updated|uv\.lock.*(?:out of date|needs to be updated)",),
         ("uv lock で作り直して、uv.lock を一緒に commit する",
          "手元と CI で uv の版が違うと書き方が変わる。同じ版で"),
         ("uv lock --check",)),
    Kind("ValueError", "🔢 値がおかしい", "Exception", "ValueError invalid literal 値 変換 不正",
         (r"\bValueError\b",),
         ("何の値を、何に変えようとしたかをメッセージから読む", "入力（ファイル・環境・引数）の形が変わっていないか"), ()),
    Kind("KeyError", "🗝️ キーが無い", "LookupError", "KeyError キー 無い dict 辞書",
         (r"\bKeyError\b",),
         ("そのキーを作る側（JSON・設定・前の段）が変わっていないか", "あってもなくてもよいキーなら .get と既定値で"), ()),
    Kind("AttributeError", "🏷️ 属性が無い", "Exception", "AttributeError has no attribute 属性 無い NoneType",
         (r"has no attribute ['\"](?P<name>\w+)['\"]", r"\bAttributeError\b"),
         ("'NoneType' なら、その前で None が返っている", "依存を上げた直後なら、名前の改名・削除"),
         ("git grep -n {name}",)),
    Kind("TypeError", "🧩 型が合わない", "Exception", "TypeError unexpected keyword argument 引数 型",
         (r"\bTypeError\b",),
         ("引数の数・名前の変更（unexpected keyword argument）を、呼ばれる側の定義と見比べる", "None が混ざっていないか"), ()),
    Kind("NameError", "❓ 名前が定義されていない", "Exception", "NameError is not defined 未定義 打ち間違い",
         (r"\bNameError\b", r"name ['\"](?P<name>\w+)['\"] is not defined"),
         ("打ち間違い・import 忘れ・定義より前で使っている", "消した名前の使い残し"), ("git grep -n {name}",)),
    Kind("SyntaxError", "✏️ 構文の誤り", "Exception", "SyntaxError invalid syntax 構文 文法",
         (r"\bSyntaxError\b",),
         ("示された行とその直前（閉じ忘れの括弧・引用符）", "その書き方が対象の Python の版にあるか（3.11 で読めるか）"),
         ("uv run python -m py_compile {file}",)),
    Kind("UnicodeDecodeError", "🔤 文字コードの読み違い", "ValueError", "UnicodeDecodeError utf-8 codec 文字化け encoding",
         (r"\bUnicodeDecodeError\b",),
         ("読むときに encoding=\"utf-8\" を指定する（OS の既定に任せない）", "そもそも文字ではない（画像・圧縮）ファイルを読んでいないか"), ()),
    Kind("FileNotFoundError", "📄 ファイルが無い", "OSError", "FileNotFoundError No such file ファイル 無い パス",
         (r"\bFileNotFoundError\b",),
         ("相対パスなら、どこから実行したかで変わる（__file__ からの位置で書く）", "前の段で作られるはずのファイルなら、その段"), ()),
    Kind("CalledProcessError", "⚙️ 子プロセスが失敗", "SubprocessError", "CalledProcessError returned non-zero exit status 子プロセス subprocess",
         (r"CalledProcessError|returned non-zero exit status",),
         ("失敗したのは呼んだ先。そのコマンドを手で 1 回実行して、出力（stderr）を見る",), ()),
    Kind("HTTPError", "🌐 HTTP のエラー", "URLError", "HTTPError HTTP Error 404 403 429 500 ネットワーク API",
         (r"HTTP Error (?P<status>\d{3})", r"\bHTTPError\b"),
         ("HTTP {status}: 404 なら住所、401 / 403 なら権限、429 なら回数の制限、5xx なら相手側",
          "テストが外に出ているなら、記録した応答（fixture）に替える"), ()),
)

_ALIASES = {"CalledProcessError": "subprocess.CalledProcessError", "SubprocessError": "subprocess.SubprocessError",
            "HTTPError": "urllib.error.HTTPError", "URLError": "urllib.error.URLError"}


def _exception_class(name: str):
    target = _ALIASES.get(name, name)
    if "." in target:
        module, _, attr = target.rpartition(".")
        try:
            return getattr(importlib.import_module(module), attr)
        except (ImportError, AttributeError):
            return None
    found = getattr(builtins, target, None)
    return found if isinstance(found, type) and issubclass(found, BaseException) else None


def _graph(kinds: Sequence[Kind]) -> dict:
    """🕸️ Kinds and the exception classes under them, as nodes and is_a edges (each class up to Exception)."""
    ids = {k.id for k in kinds}
    nodes = {k.id: {"id": k.id, "type": "kind" if k.id not in _known_classes(kinds) else "exception", "label": k.label} for k in kinds}
    edges = []
    for k in kinds:
        edges.append({"source": k.id, "target": k.is_a, "relation": "is_a"})
    pending = [k.is_a for k in kinds if k.is_a not in ids]
    while pending:
        name = pending.pop()
        if name in nodes:
            continue
        nodes[name] = {"id": name, "type": "exception", "label": name}
        cls = _exception_class(name)
        if cls is not None and name not in ("Exception", "BaseException"):
            parent = next((b.__name__ for b in cls.__mro__[1:] if issubclass(b, BaseException)), "Exception")
            edges.append({"source": name, "target": parent, "relation": "is_a"})
            pending.append(parent)
    cycles = graph_algorithms.relation_cycles(edges)
    if cycles:
        raise ValueError(f"the guide's is_a edges loop: {cycles}")
    return {"nodes": sorted(nodes.values(), key=lambda n: n["id"]), "edges": sorted(edges, key=lambda e: (e["source"], e["target"]))}


def _known_classes(kinds: Sequence[Kind]) -> set[str]:
    return {k.id for k in kinds if _exception_class(k.id) is not None}


def _lines(text: str) -> list[str]:
    return [line.strip() for line in text.replace("\\n", "\n").splitlines() if line.strip()]


def _matches(kind: Kind, text: str) -> list[re.Match]:
    return [m for pattern in kind.signals for m in [re.search(pattern, text)] if m]


def classify(text: str, guide: Mapping | None = None, *, siblings: Iterable[str] = ()) -> list[tuple[str, dict]]:
    """🏷️ The kinds whose signals a text shows, most specific first, each with what its signals captured
    (``module``, ``name``, ``package``, …). A missing module is told apart: a known distribution or an installed-looking
    name is 📦 third_party, a sibling repository's module 🔗 sibling, the rest 📁 local."""
    kinds = _kinds(guide)
    found = []
    for kind in kinds.values():
        hits = _matches(kind, text)
        if hits:
            groups = {k: v for m in hits for k, v in m.groupdict().items() if v}
            found.append((kind.id, groups))
    ids = {kid for kid, _ in found}
    if "ModuleNotFoundError" in ids:
        module = dict(found)["ModuleNotFoundError"].get("module", "")
        top = module.split(".")[0]
        sib = {s.lower().replace("-", "_"): s for s in (guide or {}).get("siblings", siblings)}
        sub = "import.sibling" if top.lower() in sib else "import.third_party" if _third_party(module) else "import.local"
        extra = {"module": module, "distribution": DISTRIBUTIONS.get(module, DISTRIBUTIONS.get(top, top))}
        if sub == "import.sibling":
            extra["repo"] = sib[top.lower()]
        found.append((sub, extra))
    depth = _depths(kinds)                                      # deeper first; at a tie a kind of ours before a bare class
    return sorted(found, key=lambda kg: (-depth.get(kg[0], 0), _exception_class(kg[0]) is not None, kg[0]))


def _third_party(module: str) -> bool:
    top = module.split(".")[0]
    return module in DISTRIBUTIONS or top in DISTRIBUTIONS or top in _COMMON_THIRD_PARTY


_COMMON_THIRD_PARTY = {"numpy", "pandas", "requests", "pytest", "playwright", "httpx", "pydantic", "fastmcp", "rdflib", "plotly",
                       "matplotlib", "scipy", "torch", "onnxruntime", "tokenizers", "transformers", "jinja2", "markdown_it",
                       "lxml", "redis", "hypothesis", "tomli", "typing_extensions", "packaging", "anyio", "aiohttp", "flask",
                       "fastapi", "uvicorn", "click", "rich", "tqdm", "psutil", "beartype", "mcp", "openai", "anthropic"}


def _depths(kinds: Mapping[str, Kind]) -> dict[str, int]:
    def depth(kid, seen=()):
        k = kinds.get(kid)
        return 0 if k is None or kid in seen else 1 + depth(k.is_a, (*seen, kid))
    return {kid: depth(kid) for kid in kinds}


def _kinds(guide: Mapping | None) -> dict[str, Kind]:
    if guide is None:
        return {k.id: k for k in KINDS}
    return {kid: Kind(id=kid, **{f: (tuple(v) if isinstance(v, list) else v) for f, v in row.items() if f in Kind.__dataclass_fields__})
            for kid, row in guide["kinds"].items()}


def _case_line(text: str, signals: Sequence[str] = ()) -> str:
    """The line that shows the failure: one a signal of its kind matches, else the first error-looking line
    (pytest's "E   …" lines first)."""
    lines = _lines(text)
    lines = [l[1:].strip() for l in lines if re.match(r"E\s", l)] + lines
    shown = [l for l in lines if any(re.search(p, l) for p in signals)]
    for line in shown + lines:
        if re.search(r"(?:Error|Exception|Timeout|assert|exit code)\b", line) and not line.startswith(("Traceback", "File ")):
            return re.sub(r"</?\w+[^>]*>", "", line)[:200]
    return ""


def _raised(message: str) -> str:
    """The exception class a failure raised, from the start of its message ("ValueError: …", "playwright….TimeoutError: …")."""
    found = re.match(r"\s*(?:E\s+)?(?:[\w.]+\.)?(\w+(?:Error|Exception|Exit|Interrupt))\b", message)
    return found.group(1) if found else ""


def cases(corpus: Path | str, guide: Mapping | None = None, *, siblings: Iterable[str] = (), examples: int = 3) -> dict:
    """🧾 The corpus's cases by kind: how many, in which repositories, and the first ``examples`` (newest first) with the
    failing line and the run. ``corpus`` is a junit_corpus folder (the sibling corpus.jsonl ledger and the JUnit files it names)."""
    root = Path(corpus)
    rows = read_corpus_rows(root.parent / "corpus.jsonl", kind="xml")
    guide = guide or {"kinds": _rows(KINDS)}
    out: dict[str, dict] = {}
    for row in sorted(rows, key=lambda r: (r.get("date") or "", r["id"]), reverse=True):
        text = (root / row["xml"]).read_text(encoding="utf-8", errors="replace")
        failing = html.unescape("\n".join(re.findall(r"<(?:failure|error)\b[^>]*>(.*?)</(?:failure|error)>", text, re.S)) or text)
        message = html.unescape(next(iter(re.findall(r'<(?:failure|error)\b[^>]*\bmessage="([^"]*)"', text)), ""))
        found = classify(failing, guide, siblings=siblings)
        raised = _raised(message) or _raised(failing)
        if raised in guide["kinds"]:                           # 🎯 a test that asserts on an error's text raised AssertionError
            found = [kg for kg in found if raised in _chain(kg[0], guide)] or [(raised, {})]
        if not found:
            continue
        kid = found[0][0]                                      # the most specific kind
        slot = out.setdefault(kid, {"count": 0, "repos": Counter(), "examples": []})
        slot["count"] += 1
        repo = row["repo"].split("/")[-1]
        slot["repos"][repo] += 1
        if len(slot["examples"]) < examples and repo not in {e["repo"] for e in slot["examples"]}:
            signals = [p for k in _chain(kid, guide) for p in guide["kinds"][k]["signals"]]
            slot["examples"].append({"repo": repo, "date": (row.get("date") or "")[:10], "line": _case_line(failing, signals),
                                     "run": f"https://github.com/{row['repo']}/actions/runs/{row['run_id']}"})
    return {kid: {**slot, "repos": dict(slot["repos"].most_common())} for kid, slot in sorted(out.items())}


def _rows(kinds: Sequence[Kind]) -> dict:
    return {k.id: {"label": k.label, "is_a": k.is_a, "words": k.words, "signals": list(k.signals), "steps": list(k.steps),
                   "check": list(k.check)} for k in kinds}


def _text(kind: Kind) -> str:
    return " ".join([kind.id.replace(".", " "), kind.label, kind.words, *kind.steps])


def build(corpus: Path | str | None = None, *, siblings: Iterable[str] = ()) -> dict:
    """🧭 The whole guide as JSON (``error-guide/1``): kinds, their graph, the corpus's cases and the lexical index.
    ``siblings``: the repositories whose modules count as 🔗 another repository's (their names as written)."""
    siblings = sorted(set(siblings))
    guide = {"schema": SCHEMA, "siblings": siblings, "kinds": _rows(KINDS), "graph": _graph(KINDS), "distributions": DISTRIBUTIONS}
    guide["cases"] = cases(corpus, guide, siblings=siblings) if corpus is not None else {}
    guide["through"] = max((e["date"] for c in guide["cases"].values() for e in c["examples"]), default="")   # 🗓️ newest case shown
    guide["index"] = knowledgegraph.vector_index({k.id: _text(k) for k in KINDS})
    guide["neighbors"] = {}                                    # 🧭 filled from embeddings made elsewhere (knowledgegraph.neighbors)
    return guide


def _chain(kid: str, guide: Mapping) -> list[str]:
    chain, kinds = [], guide["kinds"]
    while kid in kinds and kid not in chain:
        chain.append(kid)
        kid = kinds[kid]["is_a"]
    return chain


def _fill(line: str, values: Mapping[str, str]) -> str | None:
    names = re.findall(r"\{(\w+)\}", line)
    if any(n not in values for n in names):
        return None if names else line
    return re.sub(r"\{(\w+)\}", lambda m: values[m.group(1)], line)


def _children(kid: str, guide: Mapping) -> list[dict]:
    """The kinds under ``kid`` (any depth) that the corpus has seen, most seen first."""
    under = [other for other in guide["kinds"] if other != kid and kid in _chain(other, guide)[1:]]
    seen = [{"id": o, "label": guide["kinds"][o]["label"], "count": guide["cases"][o]["count"]} for o in under if o in guide["cases"]]
    return sorted(seen, key=lambda c: (-c["count"], c["id"]))


def explain(text: str, guide: Mapping, *, k: int = 3, floor: float = 0.15) -> list[dict]:
    """💡 What to do about ``text`` (a word, a pasted line or a log): the ``k`` best kinds, best first. A kind whose signal
    the text shows comes first (``how``: 🎯), then the lexical index's (🔤, from ``floor`` up). Each hit carries its label,
    steps (its own, then its parents' under ``also``), checks with the captured values filled in, the corpus's cases, the
    kinds under it the corpus has seen (``children``: where to narrow down to) and near kinds."""
    signalled = classify(text, guide)
    scores = {kid: 1.0 + 0.01 * i for i, (kid, _) in enumerate(reversed(signalled))}
    values = {key: value for _, groups in signalled for key, value in groups.items()}
    order = [(kid, "🎯", scores[kid]) for kid, _ in signalled]
    order += [(kid, "🔤", score) for kid, score in knowledgegraph.search(guide["index"], text, k=k + len(order))
              if kid not in scores and score >= floor]           # a faint lexical likeness is not shown
    hits = []
    for kid, how, score in order[:k]:
        row, chain = guide["kinds"][kid], _chain(kid, guide)
        steps = [s for s in (_fill(line, values) for line in row["steps"]) if s]
        also = [{"id": parent, "label": guide["kinds"][parent]["label"],
                 "steps": [s for s in (_fill(line, values) for line in guide["kinds"][parent]["steps"]) if s]} for parent in chain[1:]]
        checks = [c for c in (_fill(line, values) for kind in chain for line in guide["kinds"][kind]["check"]) if c]
        hits.append({"id": kid, "label": row["label"], "how": how, "score": round(score, 4), "steps": steps, "also": also,
                     "check": list(dict.fromkeys(checks)), "cases": guide["cases"].get(kid, {}), "children": _children(kid, guide),
                     "near": [n for n, _ in guide.get("neighbors", {}).get(kid, [])][:3]})
    return hits


def markdown(hits: Sequence[Mapping], *, limit: int = 2) -> str:
    """📝 ``explain``'s hits as Markdown: the best ``limit`` kinds, each with steps, checks, cases and where to look next."""
    if not hits:
        return "🤔 この失敗に近い型が見つからない（エラーの最後の行をそのまま貼ると当たりやすい）"
    out = []
    for hit in hits[:limit]:
        part = [f"### {hit['how']} {hit['label']}（`{hit['id']}`）", "\n".join(f"{i}. {s}" for i, s in enumerate(hit["steps"], 1))]
        for parent in hit["also"]:
            if parent["steps"]:
                part.append(f"**{parent['label']}**（`{parent['id']}`）でも\n\n" + "\n".join(f"- {s}" for s in parent["steps"]))
        if hit["check"]:
            part.append("🔬 確かめる\n\n" + "\n".join(f"```sh\n{c}\n```" for c in hit["check"]))
        cases_ = hit["cases"]
        if cases_:
            repos = " · ".join(f"{r} {n}" for r, n in list(cases_["repos"].items())[:4])
            part.append(f"🧾 実際の CI で {cases_['count']} 件（{repos}）\n\n"
                        + "\n".join(f"- [{e['repo']} {e['date']}]({e['run']}) `{e['line']}`" for e in cases_["examples"]))
        if hit["children"]:
            part.append("🔽 この中で実際に多いのは: " + " · ".join(f"{c['label']} `{c['id']}` {c['count']}" for c in hit["children"][:5]))
        if hit["near"]:
            part.append("🧭 近い型: " + " · ".join(f"`{n}`" for n in hit["near"]))
        out.append("\n\n".join(p for p in part if p))
    rest = [f"`{h['id']}`" for h in hits[limit:]]
    return "\n\n".join(out) + (f"\n\nほかの候補: {' · '.join(rest)}" if rest else "")


def run_guide(argv: Sequence[str]) -> int:
    """🧭 ``erroroadrunner guide build`` (the guide as JSON) and ``guide TEXT`` (what to do, as Markdown)."""
    parser = argparse.ArgumentParser(prog="erroroadrunner guide", description="What to do about a failure, from the error guide.")
    building = bool(argv and argv[0] == "build")
    make = argparse.ArgumentParser(prog="erroroadrunner guide build", description="Build the guide JSON.")
    make.add_argument("--corpus", type=Path, required=True, help="a junit_corpus folder (the sibling corpus.jsonl ledger and JUnit files), "
                      "such as tests/fixtures/junit_corpus")
    make.add_argument("--sibling", action="append", default=[], help="a repository whose modules are another repository's (repeat)")
    make.add_argument("--out", type=Path, required=True)
    query = parser
    query.epilog = "Use guide build --help to generate a reusable index."
    query.add_argument("text", nargs="+")
    query.add_argument("--guide", type=Path, help="a guide built before (default: build one now, without the corpus)")
    query.add_argument("--json", action="store_true", help="the hits as JSON")
    args = make.parse_args(list(argv[1:])) if building else query.parse_args(list(argv))
    if building:
        rows = read_corpus_rows(args.corpus.parent / "corpus.jsonl", kind="xml")
        siblings = {row["repo"].split("/")[-1] for row in rows} | set(args.sibling)   # 🔗 every repository the corpus has seen
        guide = build(args.corpus, siblings=siblings)
        args.out.write_text(json.dumps(guide, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
        print(f"🧭 {len(guide['kinds'])} kinds · {sum(c['count'] for c in guide['cases'].values())} cases → {args.out}")
        return 0
    guide = json.loads(args.guide.read_text(encoding="utf-8")) if args.guide else build()
    hits = explain(sys.stdin.read() if args.text == ["-"] else " ".join(args.text), guide)
    print(json.dumps(hits, ensure_ascii=False, indent=1) if args.json else markdown(hits))
    return 0
