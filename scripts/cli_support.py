"""Checkout-only bootstrap for the locked cli_args provider, shared by CI and test tools."""
from pathlib import Path
import runpy
import sys

ROOT = Path(__file__).resolve().parents[1]


def load_cli_args():
    """vendor/cli_args.py as "err_o_roadrunner_cli_args", loaded and source-checked by its own load_vendored."""
    source = ROOT / "vendor/cli_args.py"
    load = getattr(sys.modules.get("err_o_roadrunner_cli_args"), "load_vendored", None) or runpy.run_path(str(source))["load_vendored"]
    return load("err_o_roadrunner_cli_args", source)


def load_toon():
    """📜 Ironmate's pinned TOON reader and writer (vendor/ironmate, locked in vendor.lock.json): parse_toon / dump_toon."""
    return load_cli_args().load_vendored("err_o_roadrunner_json_structure",
                                         ROOT / "vendor/ironmate/ironlib/json_structure.py")


def read_toon(path):
    """📜 One TOON original file (manifests, the adoption snapshot, replay cases), read with load_toon's parse_toon."""
    return load_toon().parse_toon(Path(path).read_text(encoding="utf-8"))
