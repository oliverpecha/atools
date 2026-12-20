"""Hermetic checks for the abash OOM shield and opt-in retry."""

import os
import signal
import subprocess
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ABASH = ROOT / "bin" / "abash"
ABASH_SH = ROOT / "src" / "bash" / "abash.sh"


def _layout(tmp_path: Path):
    rt = tmp_path / "rt"
    sy = tmp_path / "sync"
    run = tmp_path / "run"
    out = tmp_path / "output"
    flush = tmp_path / "flush"
    home = tmp_path / "home"
    for path in (rt, sy, run, out, flush, home):
        path.mkdir(parents=True)
    env = {k: v for k, v in os.environ.items() if not k.startswith("ABASH_")}
    clean_path = [p for p in env.get("PATH", "/usr/bin:/bin").split(":") if "oom-shim" not in p]
    env["PATH"] = ":".join(clean_path) or "/usr/bin:/bin"
    env.update(
        {
            "ABASH_RUNTIME_DIR": str(rt),
            "ABASH_SYNC_DIR": str(sy),
            "ABASH_RUN_DIR": str(run),
            "ABASH_SCRIPT_OUTPUT_DIR": str(out),
            "ABASH_FLUSH_DIR": str(flush),
            "ABASH_NONINTERACTIVE": "1",
            "ABASH_OOM_BACKOFF_SEC": "0",
            "ABASH_EXTRA_TMUX_SOCKETS": "",
            "HOME": str(home),
        }
    )
    return env, sy, out, rt


def _run(env, *args):
    return subprocess.run(
        [str(ABASH), *args],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def test_bash_n_abash():
    proc = subprocess.run(["bash", "-n", str(ABASH_SH)], check=False)
    assert proc.returncode == 0


def test_worker_oom_score_protected(tmp_path):
    if os.geteuid() != 0:
        assert "printf '%s' '-900' > /proc/$$/oom_score_adj" in ABASH_SH.read_text(encoding="utf-8")
        return
    env, _sy, _out, _rt = _layout(tmp_path)
    inherited = Path("/proc/self/oom_score_adj").read_text().strip()
    allowed = {"-900"} if os.geteuid() == 0 else {"-900", inherited}
    proc = subprocess.Popen(
        [str(ABASH), "__worker"],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    try:
        score = ""
        for step in range(50):
            if os.geteuid() != 0 and step > 6:
                assert proc.poll() is None
            score_path = Path(f"/proc/{proc.pid}/oom_score_adj")
            if score_path.exists():
                score = score_path.read_text().strip()
                if score == "-900" or (os.geteuid() != 0 and step >= 8):
                    break
            time.sleep(0.05)
        assert proc.poll() is None
        assert score in allowed
    finally:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=3)


def test_default_oom_exit_runs_once_and_marks_fail(tmp_path):
    env, sync, out, rt = _layout(tmp_path)
    counter = tmp_path / "count"
    score = tmp_path / "score"
    name = "20261217T211801Z_1_once.sh"
    script = sync / name
    script.write_text(
        "\n".join(
            [
                "#!/bin/bash",
                'n=0; [ -f "%s" ] && n=$(cat "%s"); n=$((n + 1)); printf "%%s\\n" "$n" > "%s"'
                % (counter, counter, counter),
                f'cat /proc/self/oom_score_adj > "{score}"',
                f'printf "%s\\n" once > "{out / (name[:-3] + ".txt")}"',
                "exit 137",
                "",
            ]
        )
    )
    script.chmod(0o755)
    proc = _run(env, "run", "1")
    assert counter.read_text().strip() == "1"
    assert score.read_text().strip() == "300"
    history = (rt / "history.log").read_text()
    assert "[OOM_KILLED rc=137]" in history
    assert "\tFAIL\t" in history
    logs = list((rt / "outputs").glob("*.log"))
    assert logs and "[OOM_KILLED rc=137]" in logs[0].read_text()
    assert "oom-retry" not in logs[0].read_text()
    assert (out / "20261217T211801Z_1_once_FAIL.txt").is_file()
    assert not (out / "20261217T211801Z_1_once.txt").exists()
    assert not list(out.glob("*_OK.txt"))
    assert proc.returncode != 0


def test_opt_in_oom_retry_heals(tmp_path):
    env, sync, out, rt = _layout(tmp_path)
    counter = tmp_path / "count"
    name = "20261217T211802Z_1_heal.sh"
    script = sync / name
    script.write_text(
        "\n".join(
            [
                "#!/bin/bash",
                "# abash: provider=gemini session=test symbol=tbd oom-retry=1",
                'n=0; [ -f "%s" ] && n=$(cat "%s"); n=$((n + 1)); printf "%%s\\n" "$n" > "%s"'
                % (counter, counter, counter),
                f'printf "%s\\n" heal > "{out / (name[:-3] + ".txt")}"',
                'if [ "$n" -eq 1 ]; then exit 137; fi',
                "exit 0",
                "",
            ]
        )
    )
    script.chmod(0o755)
    proc = _run(env, "run", "1")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert counter.read_text().strip() == "2"
    history = (rt / "history.log").read_text()
    assert "\tOK\t" in history
    logs = (rt / "outputs").glob("*.log")
    text = "\n".join(path.read_text() for path in logs)
    assert (
        "[abash] OOM_KILLED (rc=137) — waiting for MemAvailable >= 800MB before oom-retry 1/1"
        in text
    )
    assert (out / "20261217T211802Z_1_heal_OK.txt").is_file()
    assert not (out / "20261217T211802Z_1_heal.txt").exists()
    assert not list(out.glob("*_FAIL.txt"))


def test_oom_shim_enforces_job_max_procs(tmp_path):
    shim_path = tmp_path / 'bash'
    probe_script = tmp_path / 'probe.sh'
    probe_script.write_text('#!/usr/bin/env bash\nulimit -Su\n', encoding='utf-8')
    probe_script.chmod(0o755)
    gen_cmd = f'source {ABASH_SH} >/dev/null 2>&1 || true; _abash_write_oom_shim "{shim_path}"'
    gen = subprocess.run(['bash', '-c', gen_cmd], check=False, capture_output=True, text=True)
    assert gen.returncode == 0 and shim_path.is_file(), gen.stderr
    shim_path.chmod(0o755)
    env_cap = dict(os.environ, ABASH_JOB_MAX_PROCS='256')
    r_cap = subprocess.run([str(shim_path), str(probe_script)], env=env_cap, capture_output=True, text=True, check=False)
    assert r_cap.returncode == 0, r_cap.stderr
    assert int(r_cap.stdout.strip()) <= 256
    env_off = dict(os.environ, ABASH_JOB_MAX_PROCS='0')
    r_off = subprocess.run([str(shim_path), str(probe_script)], env=env_off, capture_output=True, text=True, check=False)
    assert r_off.returncode == 0, r_off.stderr
    val_off = r_off.stdout.strip()
    assert val_off == 'unlimited' or int(val_off) >= 256


def test_status_fetch_frame_guards_oserror():
    status_src = (ROOT / 'src' / 'bash' / 'lib' / 'status.sh').read_text(encoding='utf-8')
    assert 'except OSError as exc:' in status_src
    chk = subprocess.run(['bash', '-n', str(ROOT / 'src' / 'bash' / 'lib' / 'status.sh')], check=False)
    assert chk.returncode == 0
