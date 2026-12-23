"""Acceptance tests for `abash paste` and automatic bot privilege drop."""

import os
import pty
import signal
import subprocess
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ABASH = ROOT / "bin" / "abash"
PASTE_SH = ROOT / "src" / "bash" / "lib" / "paste.sh"


def _layout(tmp_path: Path):
    rt = tmp_path / "rt"
    sy = tmp_path / "sync"
    run = tmp_path / "run"
    out = tmp_path / "output"
    flush = tmp_path / "flush"
    home = tmp_path / "home"
    for p in (rt, sy, run, out, flush, home):
        p.mkdir(parents=True)
    (rt / "state").write_text("LIVE\n", encoding="utf-8")
    env = os.environ.copy()
    env.update(
        {
            "ABASH_RUNTIME_DIR": str(rt),
            "ABASH_SYNC_DIR": str(sy),
            "ABASH_RUN_DIR": str(run),
            "ABASH_SCRIPT_OUTPUT_DIR": str(out),
            "ABASH_FLUSH_DIR": str(flush),
            "ABASH_NONINTERACTIVE": "1",
            "ABASH_EXTRA_TMUX_SOCKETS": "",
            "ABASH_NO_DROP_PRIVS": "1",
            "HOME": str(home),
            "NO_COLOR": "1",
        }
    )
    return env, sy, run, out, rt


def _start_worker(env):
    proc = subprocess.Popen(
        [str(ABASH), "__worker"],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    time.sleep(0.15)
    return proc


def _stop_worker(proc):
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    try:
        proc.wait(timeout=3)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.wait(timeout=3)


def _run_pty_paste(env, payload: bytes, extra_args=()):
    master_fd, slave_fd = pty.openpty()
    proc = subprocess.Popen(
        [str(ABASH), "paste", "--timeout", "15", *extra_args],
        stdin=slave_fd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        close_fds=True,
    )
    os.close(slave_fd)
    try:
        time.sleep(0.2)
        os.write(master_fd, payload)
        stdout, stderr = proc.communicate(timeout=15)
    finally:
        os.close(master_fd)
    return proc.returncode, stdout.decode("utf-8", errors="replace"), stderr.decode("utf-8", errors="replace")


def test_paste_sh_syntax():
    res = subprocess.run(["bash", "-n", str(PASTE_SH)], check=False)
    assert res.returncode == 0


def test_bracketed_paste_preserves_verbatim_and_prints_ok_output(tmp_path):
    env, sy, run, out, rt = _layout(tmp_path)
    worker = _start_worker(env)
    try:
        out_file = out / "20261219T2100Z_bp_demo.txt"
        script = (
            "#!/usr/bin/env bash\n"
            "# abash: provider=gemini session=paste_test symbol=flag\n"
            "set -euo pipefail\n"
            f'OUT="{out_file}"\n'
            "{\n"
            '  echo "▶ 20261219T2100Z_bp_demo.sh"\n'
            '  VAR="hello"\n'
            "  printf 'single=$VAR backtick=`ok` double=\"%s\"\\n' \"$VAR\"\n"
            '  echo "▶ 20261219T2100Z_bp_demo.sh"\n'
            '} 2>&1 | tee "$OUT"\n'
        )
        payload = b"\x1b[200~" + script.encode("utf-8") + b"\x1b[201~"
        rc, stdout, stderr = _run_pty_paste(env, payload)

        assert rc == 0, f"stderr={stderr} stdout={stdout}"
        assert "\x1b[?2004h" in stderr
        assert "\x1b[?2004l" in stderr
        assert 'single=$VAR backtick=`ok` double="hello"' in stdout

        ok_file = out / "20261219T2100Z_bp_demo_OK.txt"
        assert ok_file.exists()
        archived = list(run.glob("20261219T2100Z_bp_demo*.sh"))
        assert len(archived) == 1
        archived_text = archived[0].read_text(encoding="utf-8")
        assert "# abash: provider=gemini session=paste_test symbol=flag" in archived_text
    finally:
        _stop_worker(worker)


def test_strips_web_ui_noise_and_rejects_empty(tmp_path):
    env, sy, run, out, rt = _layout(tmp_path)

    noisy_empty = "\n  bash  \n\nUse code with caution.\n\n"
    res_empty = subprocess.run(
        [str(ABASH), "paste", "--no-wait"],
        input=noisy_empty,
        text=True,
        capture_output=True,
        env=env,
    )
    assert res_empty.returncode != 0
    assert "Empty input" in res_empty.stderr
    assert list(sy.glob("*.sh")) == []

    noisy_script = (
        "bash\n"
        "#!/usr/bin/env bash\n"
        "# abash: provider=gemini session=clean_test symbol=flag\n"
        'echo "▶ 20261219T2101Z_cleaned.sh"\n'
        "echo hi\n"
        "Use code with caution.\n"
    )
    res_ok = subprocess.run(
        [str(ABASH), "paste", "--no-wait"],
        input=noisy_script,
        text=True,
        capture_output=True,
        env=env,
    )
    assert res_ok.returncode == 0, res_ok.stderr
    dropped = sy / "20261219T2101Z_cleaned.sh"
    assert dropped.exists()
    content = dropped.read_text(encoding="utf-8")
    assert content.startswith("#!/usr/bin/env bash\n")
    assert "Use code with caution." not in content


def test_surfaces_blocked_guard_output_to_stdout(tmp_path):
    env, sy, run, out, rt = _layout(tmp_path)
    worker = _start_worker(env)
    try:
        forbidden_flag = "--no-" + "verify"
        bad_script = (
            "#!/usr/bin/env bash\n"
            "# abash: provider=gemini session=guard_test symbol=flag\n"
            'echo "▶ 20261219T2102Z_bad_paste.sh"\n'
            f"git commit {forbidden_flag} -m nope\n"
        )
        res = subprocess.run(
            [str(ABASH), "paste", "--timeout", "15"],
            input=bad_script,
            text=True,
            capture_output=True,
            env=env,
        )
        assert res.returncode != 0
        assert "[BLOCKED]" in res.stdout
    finally:
        _stop_worker(worker)


def test_rejects_oversized_paste(tmp_path):
    env, sy, _run, _out, _rt = _layout(tmp_path)
    env["ABASH_PASTE_MAX_BYTES"] = "128"
    big = "#!/usr/bin/env bash\n" + ("echo x\n" * 40)
    res = subprocess.run(
        [str(ABASH), "paste", "--no-wait"],
        input=big,
        text=True,
        capture_output=True,
        env=env,
    )
    assert res.returncode == 2
    assert "exceeds" in res.stderr
    assert list(sy.glob("*.sh")) == []


def test_drop_to_bot_helper_preserves_runtime_dir(tmp_path):
    fake_bin = tmp_path / "fakebin"
    fake_bin.mkdir()
    marker = tmp_path / "runuser_args.txt"
    fake_runuser = fake_bin / "runuser"
    fake_runuser.write_text(
        f"#!/usr/bin/env bash\nprintf '%s\\n' \"$@\" > {marker}\n",
        encoding="utf-8",
    )
    fake_runuser.chmod(0o755)

    cmd = (
        f'export PATH="{fake_bin}:$PATH" '
        'ABASH_RUNTIME_DIR="/var/log/abash" '
        'ABASH_FORCE_DROP_PRIVS=1 '
        'ABASH_TEST_EUID=0; '
        f'source "{ROOT / "src" / "bash" / "abash.sh"}"; '
        '_abash_maybe_drop_to_bot start'
    )
    res = subprocess.run(["bash", "-c", cmd], capture_output=True, text=True)
    assert res.returncode == 0, res.stderr
    recorded = marker.read_text(encoding="utf-8")
    assert "-u\nbot\n" in recorded
    assert "ABASH_RUNTIME_DIR=/var/log/abash" in recorded
    assert "\nstart\n" in recorded


def test_paste_streams_output_live_before_exit(tmp_path):
    env, sy, run, out, rt = _layout(tmp_path)
    worker = _start_worker(env)
    try:
        script = (
            "#!/usr/bin/env bash\n"
            "# abash: provider=gemini session=stream_test symbol=flag\n"
            'echo "▶ 20261219T2202Z_live_stream.sh"\n'
            'echo "FIRST_TICK"\n'
            "sleep 1.2\n"
            'echo "SECOND_TICK"\n'
        )
        proc = subprocess.Popen(
            [str(ABASH), "paste", "--timeout", "15"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
        )
        assert proc.stdin is not None and proc.stdout is not None
        proc.stdin.write(script.encode("utf-8"))
        proc.stdin.close()

        saw_first_while_running = False
        buf = b""
        deadline = time.time() + 10.0
        while time.time() < deadline:
            line = proc.stdout.readline()
            if not line:
                break
            buf += line
            if b"FIRST_TICK" in buf and proc.poll() is None:
                saw_first_while_running = True
                break
        rest = proc.stdout.read()
        proc.wait(timeout=10)
        full_out = (buf + rest).decode("utf-8", errors="replace")
        assert proc.returncode == 0
        assert saw_first_while_running, f"Expected FIRST_TICK before exit; full_out={full_out!r}"
        assert full_out.count("FIRST_TICK") == 1
        assert full_out.count("SECOND_TICK") == 1
    finally:
        _stop_worker(worker)


def test_worker_flock_prevents_duplicates(tmp_path):
    env, _sy, _run, _out, _rt = _layout(tmp_path)
    w1 = _start_worker(env)
    try:
        w2 = subprocess.Popen(
            [str(ABASH), "__worker"],
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        rc2 = w2.wait(timeout=3)
        assert rc2 == 0, f"second worker should exit cleanly when lock is held, got {rc2}"
        assert w1.poll() is None, "primary worker must remain alive"
    finally:
        _stop_worker(w1)


def test_untitled_script_promoted_and_executed(tmp_path):
    env, sy, run, out, rt = _layout(tmp_path)
    w = _start_worker(env)
    try:
        note = sy / "Untitled 2"
        note.write_text("just a random shopping list\n", encoding="utf-8")
        stem = "20261220T1146Z_from_untitled"
        u = sy / "Untitled"
        u.write_text(
            "#!/usr/bin/env bash\n"
            f"OUT=\"{out}/{stem}.txt\"\n"
            f"{{ echo \"▶ {stem}.sh\"; echo UNTITLED_OK; }} 2>&1 | tee \"$OUT\"\n",
            encoding="utf-8",
        )
        ok_out = out / f"{stem}_OK.txt"
        deadline = time.time() + 8.0
        while not ok_out.exists() and time.time() < deadline:
            time.sleep(0.05)
        assert ok_out.exists(), f"expected {ok_out} to be produced from Untitled"
        assert "UNTITLED_OK" in ok_out.read_text(encoding="utf-8")
        assert not u.exists(), "Untitled should have been promoted and moved to run/"
        assert (run / f"{stem}.sh").exists()
        assert note.exists(), "non-abash Untitled note must not be touched"
    finally:
        _stop_worker(w)
