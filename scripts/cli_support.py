"""Checkout-only bootstrap for the locked cli_args provider, shared by CI and test tools."""
from pathlib import Path
import importlib.util
import sys

ROOT = Path(__file__).resolve().parents[1]


def load_cli_args():
    """Bootstrap only the trusted loader provider itself."""
    key = "err_o_roadrunner_cli_args"
    source = (ROOT / "vendor/cli_args.py").resolve(strict=True)
    if key not in sys.modules:
        spec = importlib.util.spec_from_file_location(key, source)
        if spec is None or spec.loader is None:
            raise ImportError("canonical cli_args loader unavailable")
        module = importlib.util.module_from_spec(spec)
        sys.modules[key] = module
        try:
            spec.loader.exec_module(module)
        except BaseException:
            sys.modules.pop(key, None)
            raise
    provider = sys.modules[key]
    if Path(provider.__file__).resolve() != source:
        raise ImportError("cli_args already loaded from a different source")
    return provider
