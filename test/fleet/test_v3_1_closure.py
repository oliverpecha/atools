"""v3.1 closure regression tests covering F-01 through F-07."""

from __future__ import annotations

import multiprocessing
import os
import pathlib
import subprocess
import sys

from fleet.transports.telegram import api, attachments, topic_store, topics

ROOT = pathlib.Path(__file__).resolve().parents[2]
SRC = ROOT / "src"


def _run_py(code: str, extra_env: dict | None = None) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(SRC)
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )


# F-01: Standalone router emits all lifecycle events with 0 fleet modules loaded
def test_f01_standalone_router_hooks_emit_without_loading_fleet():
    res = _run_py(
        "import sys; "
        "import router.process, router.hooks; "
        "router.hooks.clear_hooks(); "
        "router.hooks.emit_session_started('s1', 'hello', origin='vps'); "
        "router.hooks.emit_user_turn('s1', 'follow', sha='abc'); "
        "router.hooks.emit_session_finished('s1'); "
        "loaded = [m for m in sys.modules if m == 'fleet' or m.startswith('fleet.') or m == 'router.notify']; "
        "assert not loaded, f'unexpectedly loaded: {loaded}'",
        extra_env={"ATOOLS_NOTIFY_DISABLE": "0"},
    )
    assert res.returncode == 0, res.stderr


# F-02: Missing Telegram credentials must NOT purge local topic file or registry
def test_f02_delete_forum_topic_missing_creds_preserves_local_state(tmp_path):
    tfile = tmp_path / "sess-nocreds.tg_topic"
    tfile.write_text("4242\n", encoding="utf-8")
    upserts = []

    res = topics.delete_forum_topic(
        "sess-nocreds",
        cfg={},
        dedicated_topic_id_fn=lambda _s: 4242,
        get_record_fn=lambda _s: {"thread_id": 4242, "state": "working"},
        load_unclosed_fn=lambda: {},
        cfg_loader=lambda: {},
        creds_fn=lambda _c: ("", ""),
        post_fn=lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("post must not be called")),
        append_ledger_fn=lambda *_a, **_k: None,
        aliases_for_thread_fn=lambda _tid: ["sess-nocreds"],
        topic_path_fn=lambda _s: tfile,
        upsert_record_fn=lambda *a, **k: upserts.append((a, k)) or {},
    )
    assert res is False
    assert tfile.is_file()
    assert upserts == []


# F-03: Sidecar traversal, outside root, symlinked parent, symlinked sidecar, and direct send_telegram_document
def test_f03_sidecar_and_direct_send_enforce_approved_roots(tmp_path, monkeypatch):
    workspace = tmp_path / "workspace"
    outside = tmp_path / "outside"
    inbox = tmp_path / "inbox"
    meta_dir = tmp_path / "meta"
    for d in (workspace, outside, inbox, meta_dir):
        d.mkdir()
    monkeypatch.setenv("ATOOLS_TG_INBOX", str(inbox))
    (meta_dir / "s1.json").write_text(f'{{"cwd": "{workspace}"}}\n', encoding="utf-8")

    good = workspace / "ok.txt"
    good.write_text("good", encoding="utf-8")
    secret = outside / "id_ed25519"
    secret.write_text("private-key", encoding="utf-8")

    # Symlinked parent directory inside workspace pointing outside
    sym_dir = workspace / "escape_dir"
    sym_dir.symlink_to(outside)

    sidecar = meta_dir / "s1.tg_attach"
    sidecar.write_text(
        f"{good}\n"
        f"{secret}\n"
        f"../outside/id_ed25519\n"
        f"{sym_dir / 'id_ed25519'}\n",
        encoding="utf-8",
    )
    found = attachments.consume_attach_sidecar("s1", meta_dir_fn=lambda: meta_dir)
    assert found == [good.resolve()]

    # Symlinked .tg_attach file itself is rejected
    real_sc = workspace / "real_sc.txt"
    real_sc.write_text(f"{good}\n", encoding="utf-8")
    sidecar.symlink_to(real_sc)
    assert attachments.consume_attach_sidecar("s1", meta_dir_fn=lambda: meta_dir) == []

    # Direct send_telegram_document with external file is blocked
    posted = []
    ok = attachments.send_telegram_document(
        "s1",
        secret,
        cfg_loader=lambda: {"telegram": {"bot_token": "t", "chat_id": "1"}},
        creds_fn=lambda _c: ("t", "1"),
        transmit_allowed_fn=lambda _s: True,
        get_or_create_topic_fn=lambda _s, cfg=None: 10,
        post_fn=lambda *a, **k: posted.append(a) or b'{"ok":true,"result":{"message_id":1}}',
        notify_fail_fn=lambda _m: None,
        message_id_fn=lambda _r: 1,
        remember_topic_message_fn=lambda *_a, **_k: None,
        meta_dir_fn=lambda: meta_dir,
    )
    assert ok is False
    assert posted == []


def test_f03_read_attach_bytes_safely_rejects_symlink_swap(tmp_path):
    target = tmp_path / "secret.txt"
    target.write_text("secret", encoding="utf-8")
    link = tmp_path / "swapped.txt"
    link.symlink_to(target)
    assert attachments._read_attach_bytes_safely(link) is None


# F-05: Two-pass partial deletion converges per message ID
def test_f05_partial_delete_converges_across_two_passes(tmp_path):
    meta_fn = lambda: tmp_path
    topic_store.save_topic_message_records(
        "arouter-fleet",
        [{"id": 10, "thread": 0}, {"id": 20, "thread": 0}],
        meta_dir_fn=meta_fn,
    )
    eph = [{"id": 10, "kind": "panel"}, {"id": 20, "kind": "panel"}]

    # Pass 1: batch fails, single delete succeeds for 10, fails transiently for 20
    def post_pass1(url, body, headers, timeout=8.0):
        if "deleteMessages" in url:
            raise RuntimeError("batch failed")
        if b'"message_id": 10' in body:
            return b'{"ok":true}'
        raise RuntimeError("transient 502")

    d1 = topic_store.clear_forum_topic_messages(
        "arouter-fleet",
        cfg={"telegram": {"bot_token": "t", "chat_id": "1"}},
        meta_dir_fn=meta_fn,
        cfg_loader=lambda: {"telegram": {"bot_token": "t", "chat_id": "1"}},
        dedicated_topic_id_fn=lambda _s: None,
        delete_messages_fn=lambda ids, cfg=None: api.delete_telegram_messages_ids(
            ids,
            cfg=cfg,
            cfg_loader=lambda: {"telegram": {"bot_token": "t", "chat_id": "1"}},
            creds_fn=lambda _c: ("t", "1"),
            post_fn=post_pass1,
            delete_single_fn=lambda mid, cfg=None: api.delete_telegram_message(
                mid,
                cfg=cfg,
                cfg_loader=lambda: {"telegram": {"bot_token": "t", "chat_id": "1"}},
                creds_fn=lambda _c: ("t", "1"),
                post_fn=post_pass1,
            ),
        ),
        load_ephemeral_fn=lambda: list(eph),
        save_ephemeral_fn=lambda rows: (eph.clear(), eph.extend(rows)),
    )
    assert d1 == 1
    assert topic_store.load_topic_message_ids("arouter-fleet", meta_dir_fn=meta_fn) == [20]
    assert [r["id"] for r in eph] == [20]

    # Pass 2: 20 now succeeds -> converges to empty
    def post_pass2(url, body, headers, timeout=8.0):
        return b'{"ok":true}'

    d2 = topic_store.clear_forum_topic_messages(
        "arouter-fleet",
        cfg={"telegram": {"bot_token": "t", "chat_id": "1"}},
        meta_dir_fn=meta_fn,
        cfg_loader=lambda: {"telegram": {"bot_token": "t", "chat_id": "1"}},
        dedicated_topic_id_fn=lambda _s: None,
        delete_messages_fn=lambda ids, cfg=None: api.delete_telegram_messages_ids(
            ids,
            cfg=cfg,
            cfg_loader=lambda: {"telegram": {"bot_token": "t", "chat_id": "1"}},
            creds_fn=lambda _c: ("t", "1"),
            post_fn=post_pass2,
            delete_single_fn=lambda mid, cfg=None: True,
        ),
        load_ephemeral_fn=lambda: list(eph),
        save_ephemeral_fn=lambda rows: (eph.clear(), eph.extend(rows)),
    )
    assert d2 == 1
    assert topic_store.load_topic_message_ids("arouter-fleet", meta_dir_fn=meta_fn) == []
    assert eph == []


# F-06: Multiprocess concurrent registry writes preserve all records
def _worker_upsert(meta_dir_str: str, worker_id: int) -> None:
    meta_p = pathlib.Path(meta_dir_str)
    for j in range(10):
        topic_store.upsert_topic_record(
            f"sess-w{worker_id}-{j}",
            meta_dir_fn=lambda: meta_p,
            thread_id=worker_id * 100 + j,
            state="working",
        )


def test_f06_multiprocess_registry_writes_preserve_all_records(tmp_path):
    ctx = multiprocessing.get_context("spawn")
    procs = [ctx.Process(target=_worker_upsert, args=(str(tmp_path), w)) for w in range(4)]
    for p in procs:
        p.start()
    for p in procs:
        p.join(timeout=30)
        assert p.exitcode == 0

    reg = topic_store.load_topics_registry(meta_dir_fn=lambda: tmp_path)
    topics_map = reg.get("topics") or {}
    assert len(topics_map) == 40
    for w in range(4):
        for j in range(10):
            assert f"sess-w{w}-{j}" in topics_map


# F-07: Clean module execution of `python3 -m fleet` produces zero runpy RuntimeWarning
def test_f07_module_launch_has_no_runpy_warning():
    env = os.environ.copy()
    env["PYTHONPATH"] = str(SRC)
    res = subprocess.run(
        [
            sys.executable,
            "-W",
            "error::RuntimeWarning",
            "-c",
            "import runpy, fleet.daemon; "
            "fleet.daemon.main = lambda: None; "
            "runpy.run_module('fleet', run_name='__main__')",
        ],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert res.returncode == 0, res.stderr


# F-01 (v3.2): Production CLI & bin/arouter launch composition roots wire fleet hooks
def test_f01_production_cli_wiring_delivers_lifecycle_events():
    res = _run_py(
        "import router.cli as cli, router.hooks as hooks, fleet.notify as fn; "
        "seen = []; "
        "fn.announce_session_started = lambda s, p='', **k: seen.append(('started', s, p)); "
        "fn.mirror_user_turn_if_needed = lambda s, t, **k: seen.append(('user_turn', s, t)); "
        "fn.notify_session_finished = lambda s, **k: seen.append(('finished', s)); "
        "hooks.clear_hooks(); "
        "cli._wire_optional_fleet_hooks(); "
        "hooks.emit_session_started('launch-1', 'hello', origin='vps'); "
        "hooks.emit_user_turn('launch-1', 'next', sha='deadbeef'); "
        "hooks.emit_session_finished('launch-1'); "
        "assert seen == [('started', 'launch-1', 'hello'), ('user_turn', 'launch-1', 'next'), ('finished', 'launch-1')], seen",
        extra_env={"ATOOLS_NOTIFY_DISABLE": "0"},
    )
    assert res.returncode == 0, res.stderr


def test_f01_bin_arouter_wires_fleet_hooks_before_spawn():
    arouter_src = (ROOT / "bin" / "arouter").read_text(encoding="utf-8")
    hook_idx = arouter_src.find("register_fleet_hooks()")
    spawn_idx = arouter_src.find("from router.process import spawn_detached_session")
    assert hook_idx != -1 and spawn_idx != -1 and hook_idx < spawn_idx, (
        "bin/arouter must wire register_fleet_hooks() before calling spawn_detached_session"
    )


# F-03 (v3.2): Adversarial parent-directory symlink swap AFTER validation and BEFORE open
def test_f03_parent_directory_symlink_swap_toctou_blocked(tmp_path):
    workspace = tmp_path / "workspace"
    outside = tmp_path / "outside"
    sub = workspace / "sub"
    workspace.mkdir()
    outside.mkdir()
    sub.mkdir()

    legit = sub / "report.txt"
    legit.write_text("safe-workspace-data", encoding="utf-8")
    secret = outside / "report.txt"
    secret.write_text("TOP-SECRET-OUTSIDE-DATA", encoding="utf-8")

    # Step 1: Path passes initial validation under approved workspace root
    validated = attachments.safe_attach_file(legit, allowed_roots=(workspace,))
    assert validated == legit.resolve()

    # Baseline: reading before swap succeeds
    assert attachments._read_attach_bytes_safely(validated, allowed_roots=(workspace,)) == b"safe-workspace-data"

    # Step 2: Attacker replaces intermediate directory `sub` with symlink -> `outside`
    legit.unlink()
    sub.rmdir()
    sub.symlink_to(outside)

    # Step 3: Anchored dir_fd + O_DIRECTORY|O_NOFOLLOW walk must reject the swapped parent
    assert attachments._read_attach_bytes_safely(validated, allowed_roots=(workspace,)) is None


# F-01 (v3.3): Missing internal dependency inside fleet surfaces warning to stderr;
# absent top-level 'fleet' package stays silent.
def test_f01_missing_internal_dependency_surfaces_warning_to_stderr():
    # 1. Internal missing module inside fleet -> warning printed to stderr
    code_internal = (
        "import builtins, router.cli as cli\n"
        "real_import = builtins.__import__\n"
        "def fake_import(name, *a, **k):\n"
        "    if name == 'fleet.daemon':\n"
        "        raise ModuleNotFoundError('No module named broken_dep', name='broken_dep')\n"
        "    return real_import(name, *a, **k)\n"
        "builtins.__import__ = fake_import\n"
        "cli._wire_optional_fleet_hooks()\n"
    )
    res_internal = _run_py(code_internal, extra_env={"ATOOLS_NOTIFY_DISABLE": "0"})
    assert res_internal.returncode == 0, res_internal.stderr
    assert "warning: register_fleet_hooks failed:" in res_internal.stderr
    assert "broken_dep" in res_internal.stderr

    # 2. Absent optional top-level 'fleet' package -> silent no-op
    code_absent = (
        "import builtins, router.cli as cli\n"
        "real_import = builtins.__import__\n"
        "def fake_import(name, *a, **k):\n"
        "    if name == 'fleet.daemon':\n"
        "        raise ModuleNotFoundError('No module named fleet', name='fleet')\n"
        "    return real_import(name, *a, **k)\n"
        "builtins.__import__ = fake_import\n"
        "cli._wire_optional_fleet_hooks()\n"
    )
    res_absent = _run_py(code_absent, extra_env={"ATOOLS_NOTIFY_DISABLE": "0"})
    assert res_absent.returncode == 0, res_absent.stderr
    assert res_absent.stderr == ""


# F-03 (v3.3): Approved-root symlink replacement (both pre-open and mid-resolution race)
def test_f03_approved_root_symlink_replacement_toctou_blocked(tmp_path, monkeypatch):
    parent = tmp_path / "parent"
    workspace = parent / "workspace"
    sub = workspace / "sub"
    outside = tmp_path / "outside"
    outside_sub = outside / "sub"
    for d in (parent, workspace, sub, outside, outside_sub):
        d.mkdir()

    legit = sub / "report.txt"
    legit.write_text("safe-data", encoding="utf-8")
    secret = outside_sub / "report.txt"
    secret.write_text("SECRET-OUTSIDE", encoding="utf-8")

    validated = attachments.safe_attach_file(legit, allowed_roots=(workspace,))
    assert validated == legit.resolve()
    assert attachments._read_attach_bytes_safely(validated, allowed_roots=(workspace,)) == b"safe-data"

    # Case 1: Mid-call race — swap `workspace` with a symlink to `outside` RIGHT AFTER
    # Path.resolve() returns and BEFORE os.open() acquires the root directory fd.
    orig_resolve = pathlib.Path.resolve
    swapped = {"done": False}

    def racing_resolve(self, *args, **kwargs):
        res = orig_resolve(self, *args, **kwargs)
        if not swapped["done"] and res == orig_resolve(workspace):
            swapped["done"] = True
            legit.unlink()
            sub.rmdir()
            workspace.rmdir()
            workspace.symlink_to(outside)
        return res

    monkeypatch.setattr(pathlib.Path, "resolve", racing_resolve)
    assert attachments._read_attach_bytes_safely(validated, allowed_roots=(workspace,)) is None
    assert swapped["done"] is True
    monkeypatch.undo()

    # Case 2: Ancestor directory (`parent`) swapped with a symlink -> outside_parent
    outside_parent = tmp_path / "outside_parent"
    (outside_parent / "workspace" / "sub").mkdir(parents=True)
    (outside_parent / "workspace" / "sub" / "report.txt").write_text("ANCESTOR-SECRET", encoding="utf-8")
    workspace.unlink()
    parent.rmdir()
    parent.symlink_to(outside_parent)
    assert attachments._read_attach_bytes_safely(validated, allowed_roots=(parent / "workspace",)) is None
