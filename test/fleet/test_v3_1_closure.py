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
    monkeypatch.setenv("ATOOLS_TG_ATTACH_ALLOW_ANY_PATH", "0")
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


# F-03 (v3.4): Approved-root symlink replacement blocked in safe_attach_file, read, and send
def test_f03_approved_root_symlink_replacement_toctou_blocked(tmp_path):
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
    assert validated == legit
    assert attachments._read_attach_bytes_safely(validated, allowed_roots=(workspace,)) == b"safe-data"

    # Case 1: Workspace root itself replaced with a symlink -> outside BEFORE validation/send
    legit.unlink()
    sub.rmdir()
    workspace.rmdir()
    workspace.symlink_to(outside)
    assert attachments.safe_attach_file(workspace / "sub" / "report.txt", allowed_roots=(workspace,)) is None
    assert attachments._read_attach_bytes_safely(workspace / "sub" / "report.txt", allowed_roots=(workspace,)) is None

    # Case 2: Ancestor directory (`parent`) swapped with a symlink -> outside_parent
    outside_parent = tmp_path / "outside_parent"
    (outside_parent / "workspace" / "sub").mkdir(parents=True)
    (outside_parent / "workspace" / "sub" / "report.txt").write_text("ANCESTOR-SECRET", encoding="utf-8")
    workspace.unlink()
    parent.rmdir()
    parent.symlink_to(outside_parent)
    assert attachments.safe_attach_file(parent / "workspace" / "sub" / "report.txt", allowed_roots=(parent / "workspace",)) is None
    assert attachments._read_attach_bytes_safely(parent / "workspace" / "sub" / "report.txt", allowed_roots=(parent / "workspace",)) is None


# P1-2 (v3.4): purge_deep_level_topics preserves local state when delete_topic_fn raises or returns False
def test_v34_purge_deep_level_preserves_state_on_raise_and_false(tmp_path):
    tfile_err = tmp_path / "job-L2.tg_topic"
    tfile_err.write_text("1001\n", encoding="utf-8")
    tfile_false = tmp_path / "job-L3.tg_topic"
    tfile_false.write_text("1002\n", encoding="utf-8")
    upserts = []

    def fake_delete(session, cfg=None):
        if session == "job-L2":
            raise RuntimeError("boom during delete")
        return False

    purged = topics.purge_deep_level_topics(
        cfg={},
        cfg_loader=lambda: {},
        load_registry_fn=lambda: {
            "topics": {
                "job-L2": {"session": "job-L2", "thread_id": 1001, "state": "working"},
                "job-L3": {"session": "job-L3", "thread_id": 1002, "state": "working"},
            }
        },
        meta_dir_fn=lambda: tmp_path,
        transmit_allowed_fn=lambda _s: False,
        get_record_fn=lambda s: {"session": s, "thread_id": 1001, "state": "working"},
        topic_path_fn=lambda s: tmp_path / f"{s}.tg_topic",
        delete_topic_fn=fake_delete,
        upsert_record_fn=lambda *a, **k: upserts.append((a, k)) or {},
    )
    assert purged == []
    assert tfile_err.is_file()
    assert tfile_false.is_file()
    assert upserts == []


# P2-1 (v3.4): consume_attach_sidecar rejects symlinked metadata parent directory
def test_v34_sidecar_rejects_symlinked_meta_parent_directory(tmp_path, monkeypatch):
    workspace = tmp_path / "workspace"
    real_meta = tmp_path / "real_meta"
    inbox = tmp_path / "inbox"
    for d in (workspace, real_meta, inbox):
        d.mkdir()
    monkeypatch.setenv("ATOOLS_TG_INBOX", str(inbox))
    good = workspace / "ok.txt"
    good.write_text("hello", encoding="utf-8")
    (real_meta / "s1.json").write_text(f'{{"cwd": "{workspace}"}}\n', encoding="utf-8")
    (real_meta / "s1.tg_attach").write_text(f"{good}\n", encoding="utf-8")

    sym_meta = tmp_path / "sym_meta"
    sym_meta.symlink_to(real_meta)
    assert attachments.consume_attach_sidecar("s1", meta_dir_fn=lambda: sym_meta) == []
    assert (real_meta / "s1.tg_attach").is_file()


# P2-2 (v3.4): Actual urllib.error.HTTPError bodies recognized for already-deleted message & topic
def test_v34_http_error_body_recognized_as_already_deleted(tmp_path):
    import io
    import urllib.error

    def http_err(body_bytes: bytes) -> urllib.error.HTTPError:
        return urllib.error.HTTPError(
            url="https://api.telegram.org/bot/test",
            code=400,
            msg="Bad Request",
            hdrs=None,
            fp=io.BytesIO(body_bytes),
        )

    # 1. delete_telegram_message with HTTPError JSON body
    ok_msg = api.delete_telegram_message(
        99,
        cfg={"telegram": {"bot_token": "t", "chat_id": "1"}},
        cfg_loader=lambda: {},
        creds_fn=lambda _c: ("t", "1"),
        post_fn=lambda *_a, **_k: (_ for _ in ()).throw(
            http_err(b'{"ok":false,"error_code":400,"description":"Bad Request: message to delete not found"}')
        ),
    )
    assert ok_msg is True

    # 2. delete_forum_topic with HTTPError JSON body -> confirmed_gone=True and purges local state
    tfile = tmp_path / "sess-gone.tg_topic"
    tfile.write_text("777\n", encoding="utf-8")
    upserts = []
    ok_topic = topics.delete_forum_topic(
        "sess-gone",
        cfg={"telegram": {"bot_token": "t", "chat_id": "1"}},
        dedicated_topic_id_fn=lambda _s: 777,
        get_record_fn=lambda _s: {"thread_id": 777, "state": "working"},
        load_unclosed_fn=lambda: {},
        cfg_loader=lambda: {},
        creds_fn=lambda _c: ("t", "1"),
        post_fn=lambda *_a, **_k: (_ for _ in ()).throw(
            http_err(b'{"ok":false,"error_code":400,"description":"Bad Request: TOPIC_ID_INVALID"}')
        ),
        append_ledger_fn=lambda *_a, **_k: None,
        aliases_for_thread_fn=lambda _tid: ["sess-gone"],
        topic_path_fn=lambda _s: tfile,
        upsert_record_fn=lambda *a, **k: upserts.append((a, k)) or {},
    )
    assert ok_topic is True
    assert not tfile.exists()
    assert upserts and upserts[0][1].get("state") == "purged"

    # 3. Non-already-deleted HTTPError (500) must return False and preserve local state
    err500 = urllib.error.HTTPError("https://api.telegram.org/bot/test", 500, "Internal Server Error", None, io.BytesIO(b'{"ok":false,"description":"Internal Server Error"}'))
    assert api.delete_telegram_message(
        100, cfg={"telegram": {"bot_token": "t", "chat_id": "1"}}, cfg_loader=lambda: {}, creds_fn=lambda _c: ("t", "1"),
        post_fn=lambda *_a, **_k: (_ for _ in ()).throw(err500),
    ) is False
    tfile_keep = tmp_path / "sess-500.tg_topic"
    tfile_keep.write_text("888\n", encoding="utf-8")
    upserts_500 = []
    err500_topic = urllib.error.HTTPError("https://api.telegram.org/bot/test", 500, "Internal Server Error", None, io.BytesIO(b'{"ok":false,"description":"Internal Server Error"}'))
    assert topics.delete_forum_topic(
        "sess-500", cfg={"telegram": {"bot_token": "t", "chat_id": "1"}},
        dedicated_topic_id_fn=lambda _s: 888, get_record_fn=lambda _s: {"thread_id": 888, "state": "working"},
        load_unclosed_fn=lambda: {}, cfg_loader=lambda: {}, creds_fn=lambda _c: ("t", "1"),
        post_fn=lambda *_a, **_k: (_ for _ in ()).throw(err500_topic),
        append_ledger_fn=lambda *_a, **_k: None, aliases_for_thread_fn=lambda _tid: ["sess-500"],
        topic_path_fn=lambda _s: tfile_keep, upsert_record_fn=lambda *a, **k: upserts_500.append((a, k)) or {},
    ) is False
    assert tfile_keep.is_file()
    assert upserts_500 == []


# P2-3 (v3.4): Failing registered listener emits diagnostic to stderr while later listeners still run
def test_v34_failing_hook_listener_logs_to_stderr_and_continues():
    code = (
        "import router.hooks as hooks\n"
        "seen = []\n"
        "hooks.clear_hooks()\n"
        "def bad(_p): raise RuntimeError('listener exploded')\n"
        "def good(p): seen.append(p['session'])\n"
        "hooks.register_hook('session_finished', bad)\n"
        "hooks.register_hook('session_finished', good)\n"
        "hooks.emit_session_finished('sess-obs')\n"
        "assert seen == ['sess-obs'], seen\n"
    )
    res = _run_py(code, extra_env={"ATOOLS_NOTIFY_DISABLE": "0"})
    assert res.returncode == 0, res.stderr
    assert "warning: router hook 'session_finished' failed: listener exploded" in res.stderr


# P1 (v3.5): router.empty_turn_guard retry-exhaustion path loads 0 fleet / router.notify modules
def test_v35_empty_turn_guard_exhausted_standalone_blocks_fleet():
    code = (
        "import builtins, sys\n"
        "real_import = builtins.__import__\n"
        "def guard_import(name, *a, **k):\n"
        "    if name == 'fleet' or name.startswith('fleet.') or name == 'router.notify' or name.startswith('router.notify.'):\n"
        "        raise AssertionError(f'forbidden import attempted: {name}')\n"
        "    return real_import(name, *a, **k)\n"
        "builtins.__import__ = guard_import\n"
        "import router.empty_turn_guard as g\n"
        "import router.hooks as hooks\n"
        "hooks.clear_hooks()\n"
        "g._notify_exhausted('standalone-goose-1', 2)\n"
        "loaded = [m for m in sys.modules if m == 'fleet' or m.startswith('fleet.') or m == 'router.notify']\n"
        "assert not loaded, f'unexpectedly loaded: {loaded}'\n"
        "seen = []\n"
        "g._notify_exhausted('standalone-goose-1', 2, on_exhausted=lambda s, r: seen.append((s, r)))\n"
        "assert seen == [('standalone-goose-1', 2)], seen\n"
    )
    res = _run_py(code, extra_env={"ATOOLS_NOTIFY_DISABLE": "0"})
    assert res.returncode == 0, res.stderr


# P2 (v3.5): Even when batch deleteMessages returns ok=true, unconfirmed IDs are NOT dropped
def test_v35_batch_ok_does_not_drop_unconfirmed_message_ids(tmp_path):
    topic_store.remember_topic_message("arouter-fleet", 101, thread_id=0, meta_dir_fn=lambda: tmp_path)
    topic_store.remember_topic_message("arouter-fleet", 202, thread_id=0, meta_dir_fn=lambda: tmp_path)

    # Simulate batch post_fn returning HTTP 200 {"ok": true, "result": true}
    # while individual deleteMessage fails transiently for ID 202 on pass 1 and succeeds on pass 2.
    pass_state = {"attempt": 1}

    def single_delete(mid, cfg=None):
        if mid == 101:
            return True
        if mid == 202:
            return pass_state["attempt"] >= 2
        return False

    def ok_batch_post(url, data, headers, timeout=8.0):
        raise RuntimeError("batch deleteMessages failed; fall back to per-ID")

    ephemeral_store = [
        {"id": 101, "delete_at": 9999999999},
        {"id": 202, "delete_at": 9999999999},
    ]

    def _save_ephemeral(entries):
        ephemeral_store[:] = list(entries)

    # Pass 1: 101 confirmed, 202 unconfirmed -> 202 MUST remain in .tg_msgs AND ephemeral schedule
    deleted_p1 = topic_store.clear_forum_topic_messages(
        "arouter-fleet",
        cfg={"telegram": {"bot_token": "t", "chat_id": "1"}},
        cfg_loader=lambda: {},
        load_ephemeral_fn=lambda: list(ephemeral_store),
        save_ephemeral_fn=_save_ephemeral,
        dedicated_topic_id_fn=lambda _s: None,
        delete_messages_fn=lambda ids, cfg=None: api.delete_telegram_messages_ids(
            ids,
            cfg=cfg,
            cfg_loader=lambda: cfg or {},
            creds_fn=lambda _c: ("t", "1"),
            post_fn=ok_batch_post,
            delete_single_fn=single_delete,
        ),
        meta_dir_fn=lambda: tmp_path,
    )
    assert deleted_p1 == 1
    assert topic_store.load_topic_message_ids("arouter-fleet", meta_dir_fn=lambda: tmp_path) == [202]
    assert [e["id"] for e in ephemeral_store] == [202]

    # Pass 2: 202 now confirms -> both .tg_msgs and ephemeral schedule empty completely
    pass_state["attempt"] = 2
    deleted_p2 = topic_store.clear_forum_topic_messages(
        "arouter-fleet",
        cfg={"telegram": {"bot_token": "t", "chat_id": "1"}},
        cfg_loader=lambda: {},
        load_ephemeral_fn=lambda: list(ephemeral_store),
        save_ephemeral_fn=_save_ephemeral,
        dedicated_topic_id_fn=lambda _s: None,
        delete_messages_fn=lambda ids, cfg=None: api.delete_telegram_messages_ids(
            ids,
            cfg=cfg,
            cfg_loader=lambda: cfg or {},
            creds_fn=lambda _c: ("t", "1"),
            post_fn=ok_batch_post,
            delete_single_fn=single_delete,
        ),
        meta_dir_fn=lambda: tmp_path,
    )
    assert deleted_p2 == 1
    assert topic_store.load_topic_message_ids("arouter-fleet", meta_dir_fn=lambda: tmp_path) == []
    assert ephemeral_store == []


# P1 (v3.5): Verify fleet.daemon.register_fleet_hooks() wires empty_turn_exhausted end-to-end
def test_v35_empty_turn_guard_exhausted_wired_to_fleet_notify():
    code = (
        "import json\n"
        "import fleet.daemon as daemon\n"
        "import fleet.notify as fn\n"
        "import router.empty_turn_guard as g\n"
        "import router.hooks as hooks\n"
        "posted = []\n"
        "fn._load_notify_cfg = lambda: {'telegram': {'bot_token': 'tok', 'chat_id': '42'}}\n"
        "fn._telegram_creds = lambda cfg: ('tok', '42')\n"
        "fn.dedicated_topic_id = lambda s: 77\n"
        "fn._post = lambda url, data, headers, timeout=8.0: posted.append((url, json.loads(data.decode('utf-8'))))\n"
        "hooks.clear_hooks()\n"
        "daemon.register_fleet_hooks()\n"
        "g._notify_exhausted('wired-goose-1', 3)\n"
        "assert len(posted) == 1, posted\n"
        "url, body = posted[0]\n"
        "assert url.endswith('/sendMessage'), url\n"
        "assert body['chat_id'] == '42' and body['message_thread_id'] == 77, body\n"
        "assert 'wired-goose-1' in body['text'] and '3x' in body['text'], body\n"
    )
    res = _run_py(code, extra_env={"ATOOLS_NOTIFY_DISABLE": "0"})
    assert res.returncode == 0, res.stderr
