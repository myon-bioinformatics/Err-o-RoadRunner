"""The shared cli_args helper used by Err tests imports without site packages."""
import sys
from pathlib import Path

import pytest


from tests.support import load_vendored

_cli_args = load_vendored("err_o_roadrunner_cli_args", "vendor/cli_args.py")
Command = _cli_args.Command
run_command = _cli_args.run_command

ROOT = Path(__file__).resolve().parents[1]
VENDOR = ROOT / "vendor"


def test_cli_args_compiles_and_imports_standalone() -> None:
    name = "cli_args.py"
    path = VENDOR / name
    compiled = run_command(Command((sys.executable, "-m", "py_compile", str(path))))
    assert compiled.returncode == 0, compiled.stderr
    imported = run_command(
        Command((
            sys.executable,
            "-S",
            "-c",
            "import sys; sys.path.insert(0, r'"
            + str(VENDOR)
            + "'); __import__('"
            + name[:-3]
            + "')",
        )),
        cwd=ROOT,
    )
    assert imported.returncode == 0, imported.stderr


def test_vendor_loader_delegates_and_cleans_failed_imports(tmp_path, monkeypatch):
    name = "err_o_roadrunner_loader_regression"
    monkeypatch.delitem(sys.modules, name, raising=False)
    first = tmp_path / "first.py"
    second = tmp_path / "second.py"
    first.write_text("VALUE = 7\n", encoding="utf-8")
    second.write_text("raise RuntimeError('broken')\n", encoding="utf-8")
    try:
        module = load_vendored(name, first)
        assert module is _cli_args.load_vendored(name, first)
        assert module.VALUE == 7
        with pytest.raises(ImportError, match="another source"):
            load_vendored(name, second)
        sys.modules.pop(name)
        with pytest.raises(RuntimeError, match="broken"):
            load_vendored(name, second)
        assert name not in sys.modules
    finally:
        sys.modules.pop(name, None)
