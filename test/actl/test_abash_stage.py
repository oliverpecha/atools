import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ABASH = ROOT / "bin" / "abash"


def _init_repos(tmp_path: Path):
    remote = tmp_path / "remote.git"
    repo = tmp_path / "repo"
    git_env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull}
    def _g(*args, **kw):
        return subprocess.run(list(args), env=git_env, **kw)
    _g("git", "init", "--bare", str(remote), check=True, capture_output=True)
    _g("git", "init", "-b", "main", str(repo), check=True, capture_output=True)
    _g("git", "-C", str(repo), "config", "user.name", "Test", check=True)
    _g("git", "-C", str(repo), "config", "user.email", "t@example.com", check=True)
    (repo / "bin").mkdir(parents=True)
    stub = repo / "bin" / "abash"
    stub.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    stub.chmod(0o755)
    _g("git", "-C", str(repo), "add", ".", check=True)
    _g("git", "-C", str(repo), "commit", "-m", "init", check=True, capture_output=True)
    _g("git", "-C", str(repo), "push", str(remote), "main", check=True, capture_output=True)
    _g("git", "-C", str(repo), "checkout", "-b", "wip/train-abash", check=True, capture_output=True)
    (repo / "marker.txt").write_text("staged\n", encoding="utf-8")
    _g("git", "-C", str(repo), "add", "marker.txt", check=True)
    _g("git", "-C", str(repo), "commit", "-m", "stage marker", check=True, capture_output=True)
    sha = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "--short", "HEAD"], text=True, env=git_env).strip()
    _g("git", "-C", str(repo), "push", str(remote), "wip/train-abash", check=True, capture_output=True)
    _g("git", "-C", str(repo), "checkout", "main", check=True, capture_output=True)
    return remote, repo, sha


def _env(tmp_path: Path, remote: Path, repo: Path, euid: str = "0"):
    sctl = tmp_path / "fake_systemctl.sh"
    slog = tmp_path / "systemctl.log"
    sctl.write_text(f"#!/usr/bin/env bash\necho \"$*\" >> \"{slog}\"\n", encoding="utf-8")
    sctl.chmod(0o755)
    rt = tmp_path / "rt"
    sy = tmp_path / "sync"
    rt.mkdir(exist_ok=True)
    (sy / "abash" / "run").mkdir(parents=True, exist_ok=True)
    (sy / "abash" / "output").mkdir(parents=True, exist_ok=True)
    (sy / "abash" / "flushed").mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env.update({
        "ABASH_TEST_EUID": euid,
        "ABASH_NO_DROP_PRIVS": "1",
        "ABASH_RUNTIME_DIR": str(rt),
        "ABASH_SYNC_DIR": str(sy),
        "ABASH_EXTRA_TMUX_SOCKETS": "",
        "NO_COLOR": "1",
        "ABASH_STAGE_REPO": str(repo),
        "ABASH_STAGE_REMOTE": str(remote),
        "ABASH_STAGE_WT": str(tmp_path / "wt" / "abash-stage"),
        "ABASH_STAGE_DROPIN": str(tmp_path / "systemd" / "abash-worker.service.d" / "staging.conf"),
        "ABASH_STAGE_SYSTEMCTL": str(sctl),
    })
    return env, slog


def test_bash_n_stage_and_amerge():
    for rel in ("src/bash/lib/stage.sh", "src/bash/lib/merge.sh", "src/bash/abash.sh", "src/bash/lib/status.sh"):
        res = subprocess.run(["bash", "-n", str(ROOT / rel)], check=False)
        assert res.returncode == 0, rel


def test_stage_requires_root_for_mutation(tmp_path: Path):
    remote, repo, _sha = _init_repos(tmp_path)
    env, _slog = _env(tmp_path, remote, repo, euid="1001")
    r_stat = subprocess.run([str(ABASH), "stage"], env=env, capture_output=True, text=True, check=False)
    assert r_stat.returncode == 0 and "Staging: OFF" in r_stat.stdout
    r_mut = subprocess.run([str(ABASH), "stage", "wip/train-abash"], env=env, capture_output=True, text=True, check=False)
    assert r_mut.returncode != 0 and "require root" in r_mut.stderr
    r_rst = subprocess.run([str(ABASH), "stage", "--reset"], env=env, capture_output=True, text=True, check=False)
    assert r_rst.returncode != 0 and "require root" in r_rst.stderr


def test_stage_lifecycle_and_status_banner(tmp_path: Path):
    remote, repo, sha = _init_repos(tmp_path)
    env, slog = _env(tmp_path, remote, repo, euid="0")
    dropin = Path(env["ABASH_STAGE_DROPIN"])
    wt = Path(env["ABASH_STAGE_WT"])

    r_on = subprocess.run([str(ABASH), "stage", "wip/train-abash"], env=env, capture_output=True, text=True, check=False)
    assert r_on.returncode == 0, r_on.stderr
    assert "HINT:" in r_on.stdout and "abash stage --reset" in r_on.stdout
    assert dropin.is_file()
    assert (wt / "marker.txt").is_file()
    dropin_txt = dropin.read_text(encoding="utf-8")
    assert f"# abash-stage-sha: {sha}" in dropin_txt
    assert f"ExecStart={wt}/bin/abash start" in dropin_txt

    r_st = subprocess.run([str(ABASH), "stage"], env=env, capture_output=True, text=True, check=False)
    assert r_st.returncode == 0 and "Staging: ACTIVE" in r_st.stdout and sha in r_st.stdout

    r_frame = subprocess.run([str(ABASH), "__status_frame", "0", "0", ""], env=env, capture_output=True, text=True, check=False)
    assert r_frame.returncode == 0, r_frame.stderr
    assert "Staging:" in r_frame.stdout and "wip/train-abash" in r_frame.stdout and "abash stage --reset" in r_frame.stdout

    r_off = subprocess.run([str(ABASH), "stage", "--reset"], env=env, capture_output=True, text=True, check=False)
    assert r_off.returncode == 0, r_off.stderr
    assert not dropin.exists()
    assert not wt.exists()

    r_noop = subprocess.run([str(ABASH), "stage", "--reset"], env=env, capture_output=True, text=True, check=False)
    assert r_noop.returncode == 0 and "Already on main" in r_noop.stdout

    calls = slog.read_text(encoding="utf-8").splitlines()
    assert calls == ["daemon-reload", "restart abash-worker", "daemon-reload", "restart abash-worker"]


def test_unicode_symbol_filename_parsed():
    exec_src = (ROOT / 'src' / 'bash' / 'lib' / 'executor.sh').read_text(encoding='utf-8')
    assert r'[^[:space:]/]+\.sh' in exec_src
    cmd = r'line="echo ▶ 20261220T1921Z_⌖_1_probe.sh"; [[ "$line" =~ ▶[[:space:]]+([^[:space:]/]+\.sh) ]] && printf "%s" "${BASH_REMATCH[1]}"'
    res = subprocess.run(['bash', '-c', cmd], capture_output=True, text=True, check=False)
    assert res.returncode == 0 and res.stdout == '20261220T1921Z_⌖_1_probe.sh'


def test_retry_enqueues_to_sync_when_worker_alive(tmp_path: Path):
    rt = tmp_path / 'rt'
    sy = tmp_path / 'sync'
    run = sy / 'abash' / 'run'
    rt.mkdir()
    run.mkdir(parents=True)
    (sy / 'abash' / 'output').mkdir(parents=True)
    (sy / 'abash' / 'flushed').mkdir(parents=True)
    (rt / 'state').write_text('LIVE\n', encoding='utf-8')
    (rt / 'daemon.pid').write_text(f'{os.getpid()}\n', encoding='utf-8')
    (run / 'sample.sh').write_text('#!/usr/bin/env bash\necho ok\n', encoding='utf-8')
    (rt / 'history.log').write_text('abc1234\t2026-12-20 19:00:00 UTC\tFAIL\tsample.sh\n', encoding='utf-8')
    env = dict(os.environ, ABASH_NO_DROP_PRIVS='1', ABASH_RUNTIME_DIR=str(rt), ABASH_SYNC_DIR=str(sy), ABASH_RUN_DIR=str(run), ABASH_EXTRA_TMUX_SOCKETS='', NO_COLOR='1')
    res = subprocess.run([str(ABASH), 'retry', 'abc1234'], env=env, capture_output=True, text=True, check=False)
    assert res.returncode == 0, res.stderr
    assert 'Queued retry via abash-worker' in res.stdout
    assert (sy / 'sample.sh').is_file()
