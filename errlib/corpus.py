"""Read and atomically write row-oriented failure corpus records."""
from __future__ import annotations

import json
from collections.abc import Iterable
from pathlib import Path


def read_rows(path: Path | str) -> list[dict]:
    """Read UTF-8 JSONL records in file order; reject arrays and malformed rows."""
    rows = []
    with Path(path).open(encoding="utf-8") as stream:
        for number, line in enumerate(stream, 1):
            try:
                row = json.loads(line)
            except ValueError as exc:
                raise ValueError(f"{path}:{number}: invalid JSONL record") from exc
            if not isinstance(row, dict):
                raise ValueError(f"{path}:{number}: JSONL record must be an object")
            rows.append(row)
    return rows


def read_corpus_rows(path: Path | str, *, kind: str | None = None) -> list[dict]:
    """Read the single corpus ledger; optionally project XML or other result rows."""
    if kind not in (None, "xml", "data"):
        raise ValueError("unknown corpus row kind")
    rows = read_rows(path)
    for row in rows:
        if ("xml" in row) == ("data" in row):
            raise ValueError("corpus record must identify exactly one payload: xml or data")
    return rows if kind is None else [row for row in rows if kind in row]


def write_rows_atomic(path: Path | str, rows: Iterable[dict], *, sort_keys: bool = False) -> None:
    """Write one complete object per line, replacing the target only on success."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    try:
        with tmp.open("w", encoding="utf-8", newline="\n") as stream:
            for row in rows:
                if not isinstance(row, dict):
                    raise ValueError("JSONL record must be an object")
                stream.write(json.dumps(row, ensure_ascii=False, allow_nan=False,
                                        separators=(",", ":"), sort_keys=sort_keys) + "\n")
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)
