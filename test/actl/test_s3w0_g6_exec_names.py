"""G6 F002 matches only the eight explicit os.exec* names (WI-ACTL_S3W0-FORBID)."""
from __future__ import annotations

from actl.guards.g6_forbidden import _AST_TARGETS, _OS_EXEC_NAMES, _ast_match_rule

_EIGHT = (
    "os.execl",
    "os.execle",
    "os.execlp",
    "os.execlpe",
    "os.execv",
    "os.execve",
    "os.execvp",
    "os.execvpe",
)

_REJECT = (
    "os.exec",
    "os.execx",
    "os.exec_foo",
    "os.execvpe2",
    "os.spawnl",
    "exec",
)


def test_ast_match_rule_f002_accepts_eight_exec_names_and_system_popen() -> None:
    for name in _EIGHT:
        assert _ast_match_rule(name, "F002") is True
    assert _ast_match_rule("os.system", "F002") is True
    assert _ast_match_rule("os.popen", "F002") is True


def test_ast_match_rule_f002_rejects_prefix_lookalikes() -> None:
    for name in _REJECT:
        assert _ast_match_rule(name, "F002") is False
    assert _ast_match_rule("exec", "F001") is True


def test_f002_targets_contain_exactly_the_eight_os_exec_names() -> None:
    exec_names = {name for name in _AST_TARGETS["F002"] if name.startswith("os.exec")}
    assert len(exec_names) == 8
    assert exec_names == set(_OS_EXEC_NAMES)
    assert _OS_EXEC_NAMES == frozenset(_EIGHT)
