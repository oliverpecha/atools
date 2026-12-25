"""WI-S3CBG8-ABASH_DETACHED_LIVE: cross-UID detached tmux visibility and stale .meta reaping."""
from __future__ import annotations

import os
import stat
import subprocess
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ABASH = ROOT / "bin" / "abash"
ABASH_SH = ROOT / "src" / "bash" / "abash.sh"


def _layout(tmp_path: Path) -> tuple[dict[str, str], Path, Path]:
    rt = tmp_path / "rt"
    sy = tmp_path / "sync"
    run = tmp_path / "run"
    out = tmp_path / "output"
    flush = tmp_path / "flush"
    home = tmp_path / "home"
    for path in (rt, sy, run, out, flush, home):
        path.mkdir(parents=True)
    (rt / "detached").mkdir(parents=True, exist_ok=True)
    (rt / "outputs").mkdir(parents=True, exist_ok=True)
    (rt / "history.log").write_text("", encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if not k.startswith("ABASH_")}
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
    return env, rt, sy


def _write_meta(rt: Path, sha: str, fname: str, sess: str, label: str) -> None:
    meta = rt / "detached" / f"{sha}.meta"
    meta.write_text(
        f"{sha}\t2026-12-25 00:00:00\t{fname}\t{int(time.time())}\t{sess}\t{label}\n",
        encoding="utf-8",
    )
    (rt / "detached" / f"{sha}.runner.sh").write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    hist = rt / "history.log"
    prev = hist.read_text(encoding="utf-8") if hist.exists() else ""
    hist.write_text(prev + f"{sha}\t2026-12-25 00:00:00\tDETACHED\t{fname}\n", encoding="utf-8")


def _source_driver(body: str, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    script = f'source "{ABASH_SH}"\n{body}\n'
    return subprocess.run(
        ["bash", "-c", script],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def test_abash_tmux_dispatches_runuser_for_bot_owner(tmp_path: Path) -> None:
    env, rt, _sy = _layout(tmp_path)
    fake_bin = tmp_path / "fakebin"
    fake_bin.mkdir()
    runuser_log = tmp_path / "runuser.args"
    tmux_log = tmp_path / "tmux.args"

    fake_runuser = fake_bin / "runuser"
    fake_runuser.write_text(
        "#!/usr/bin/env bash\n"
        f"printf '%s\\n' \"$@\" > '{runuser_log}'\n"
        "if [ \"${1:-}\" = '-u' ]; then\n"
        "  shift 2\n"
        "fi\n"
        "if [ \"${1:-}\" = '--' ]; then\n"
        "  shift\n"
        "fi\n"
        "exec \"$@\"\n",
        encoding="utf-8",
    )
    fake_runuser.chmod(fake_runuser.stat().st_mode | stat.S_IXUSR)

    fake_tmux = fake_bin / "tmux"
    fake_tmux.write_text(
        "#!/usr/bin/env bash\n"
        f"printf '%s\\n' \"$@\" > '{tmux_log}'\n"
        "exit 0\n",
        encoding="utf-8",
    )
    fake_tmux.chmod(fake_tmux.stat().st_mode | stat.S_IXUSR)

    sock = f"abash_xuid_{os.getpid()}"
    env["PATH"] = f"{fake_bin}:{env.get('PATH', '/usr/bin:/bin')}"
    env["ABASH_TEST_EUID"] = "0"
    env["ABASH_TEST_DETACHED_OWNER"] = "bot"
    env["ABASH_TMUX_SOCKET"] = sock
    env["DETACHED_DIR"] = str(rt / "detached")

    res = _source_driver(f'_abash_tmux has-session -t abash-deadbee', env)
    assert res.returncode == 0, res.stderr
    recorded = runuser_log.read_text(encoding="utf-8")
    assert recorded.splitlines()[:2] == ["-u", "bot"]
    assert "--" in recorded.splitlines()
    assert "tmux" in recorded.splitlines()
    tmux_args = tmux_log.read_text(encoding="utf-8").splitlines()
    assert tmux_args[:4] == ["-L", sock, "has-session", "-t"]
    assert tmux_args[-1] == "abash-deadbee"


def test_abash_tmux_skips_runuser_when_not_root(tmp_path: Path) -> None:
    env, rt, _sy = _layout(tmp_path)
    fake_bin = tmp_path / "fakebin"
    fake_bin.mkdir()
    runuser_log = tmp_path / "runuser.args"
    tmux_log = tmp_path / "tmux.args"

    fake_runuser = fake_bin / "runuser"
    fake_runuser.write_text(
        "#!/usr/bin/env bash\n"
        f"printf '%s\\n' \"$@\" > '{runuser_log}'\n"
        "exit 0\n",
        encoding="utf-8",
    )
    fake_runuser.chmod(fake_runuser.stat().st_mode | stat.S_IXUSR)

    fake_tmux = fake_bin / "tmux"
    fake_tmux.write_text(
        "#!/usr/bin/env bash\n"
        f"printf '%s\\n' \"$@\" > '{tmux_log}'\n"
        "exit 0\n",
        encoding="utf-8",
    )
    fake_tmux.chmod(fake_tmux.stat().st_mode | stat.S_IXUSR)

    sock = f"abash_noroot_{os.getpid()}"
    env["PATH"] = f"{fake_bin}:{env.get('PATH', '/usr/bin:/bin')}"
    env["ABASH_TEST_EUID"] = "1001"
    env["ABASH_TEST_DETACHED_OWNER"] = "bot"
    env["ABASH_TMUX_SOCKET"] = sock

    res = _source_driver("_abash_tmux has-session -t abash-cafebabe", env)
    assert res.returncode == 0, res.stderr
    assert not runuser_log.exists()
    tmux_args = tmux_log.read_text(encoding="utf-8").splitlines()
    assert tmux_args[:2] == ["-L", sock]


def test_list_active_detached_sees_live_tmux_session(tmp_path: Path) -> None:
    env, rt, _sy = _layout(tmp_path)
    sha = "abc1234"
    sock = f"abash_live_{os.getpid()}_{sha}"
    sess = f"abash-{sha}"
    env["ABASH_TMUX_SOCKET"] = sock
    _write_meta(rt, sha, "live_job.sh", sess, "livejob")

    subprocess.run(
        ["tmux", "-L", sock, "new-session", "-d", "-s", sess, "sleep", "30"],
        check=True,
        capture_output=True,
    )
    try:
        res = _source_driver("list_active_detached", env)
        assert res.returncode == 0, res.stderr
        assert sha in res.stdout
        assert "livejob" in res.stdout
        assert sess in res.stdout

        status = subprocess.run(
            [str(ABASH), "status"],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert status.returncode == 0, status.stderr
        assert "[● RUNNING]" in status.stdout
        assert sha in status.stdout
        assert "livejob" in status.stdout
    finally:
        subprocess.run(["tmux", "-L", sock, "kill-server"], capture_output=True, check=False)


def test_kill_detached_by_id_reaps_stale_meta(tmp_path: Path) -> None:
    env, rt, _sy = _layout(tmp_path)
    sha = "def5678"
    sock = f"abash_stale_{os.getpid()}_{sha}"
    sess = f"abash-{sha}"
    env["ABASH_TMUX_SOCKET"] = sock
    _write_meta(rt, sha, "stale_job.sh", sess, "stalejob")

    res = _source_driver(f'kill_detached_by_id "{sha}"', env)
    assert res.returncode == 0, res.stderr + res.stdout
    assert "stale" in (res.stdout + res.stderr).lower()
    assert not (rt / "detached" / f"{sha}.meta").exists()
    assert not (rt / "detached" / f"{sha}.runner.sh").exists()
    done = rt / "detached" / f"{sha}.done"
    assert done.is_file()
    assert "rc=137" in done.read_text(encoding="utf-8")
    hist = (rt / "history.log").read_text(encoding="utf-8")
    assert f"{sha}\t" in hist and "\tFAIL\t" in hist

    # End-to-end: abash kill also succeeds on a second stale record.
    sha2 = "aaa9999"
    _write_meta(rt, sha2, "stale_job2.sh", f"abash-{sha2}", "stalejob2")
    kill = subprocess.run(
        [str(ABASH), "kill", sha2],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert kill.returncode == 0, kill.stderr + kill.stdout
    assert not (rt / "detached" / f"{sha2}.meta").exists()
    assert (rt / "detached" / f"{sha2}.done").is_file()
