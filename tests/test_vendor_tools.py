"""The shared cli_args helper used by Err tests imports without site packages."""
import importlib.util
import sys
from pathlib import Path


def load_vendored(name, relpath):
    """Load a vendored file by path under a repo-unique name (cli_args README: Loading a vendored copy)."""
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, Path(__file__).resolve().parents[1] / relpath)
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    return sys.modules[name]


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
