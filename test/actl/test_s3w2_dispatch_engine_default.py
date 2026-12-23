"""WI-ACTL_S3W2-ENGDEFAULT: dispatch-impl defaults to the goose engine and always passes the engine on (D-56)."""
import argparse
import ast
from pathlib import Path

from actl import cmd_dispatch_impl


def _parse(argv):
    parser = argparse.ArgumentParser(prog="actl")
    sub = parser.add_subparsers(dest="cmd")
    cmd_dispatch_impl.register(sub)
    return parser.parse_args(argv)


def test_dispatch_impl_engine_defaults_to_goose():
    assert _parse(["dispatch-impl", "--sprint", "T"]).engine == "goose"


def test_dispatch_impl_engine_can_be_overridden():
    assert _parse(["dispatch-impl", "--sprint", "T", "--engine", "grok"]).engine == "grok"


def test_dispatch_impl_always_passes_engine_to_start_session():
    tree = ast.parse(Path(cmd_dispatch_impl.__file__).read_text(encoding="utf-8"))
    calls = [
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.Call) and getattr(n.func, "attr", getattr(n.func, "id", "")) == "start_session"
    ]
    assert calls, "no start_session call found"
    for call in calls:
        kwargs = {k.arg: ast.unparse(k.value) for k in call.keywords}
        assert kwargs.get("engine") == "args.engine"
