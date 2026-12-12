"""Append-only Telegram Forum Topic ledger and bulk-purge operations."""

from __future__ import annotations

import json
import os
import time
import urllib.error
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple


def append_topic_ledger(
    event: str,
    chat_id: str,
    thread_id: int,
    session_name: str,
    title: str = "",
    extra: Optional[Dict[str, Any]] = None,
    *,
    is_pytest_fn: Callable[[], bool],
    meta_dir_fn: Callable[[], Path],
    topic_ledger_path: Path,
    router_config_path: Any,
) -> None:
    """Append-only host ledger of every real Telegram Forum Topic created/deleted."""
    custom_ledger = os.environ.get("ATOOLS_TOPIC_LEDGER_PATH")
    if is_pytest_fn() and not custom_ledger:
        return
    ledger_file = Path(custom_ledger or topic_ledger_path)
    sha = ""
    full_id = ""
    canonical_id = ""
    meta_path = ""
    router_cfg_snapshot: Dict[str, Any] = {}
    try:
        from router.process import load_session_metadata
        meta = load_session_metadata(session_name) if session_name else {}
        if not isinstance(meta, dict):
            meta = {}
        sroot = meta_dir_fn()
        cdirs = (
            [
                d
                for d in sroot.iterdir()
                if d.is_dir() and (d.name == session_name or d.name.startswith(session_name + "-"))
            ]
            if sroot.is_dir() and session_name
            else []
        )
        if not cdirs and session_name:
            try:
                from router.process import _find_canonical_dirs_by_label
                cdirs = [d for d in _find_canonical_dirs_by_label(session_name) if d.is_dir()]
            except Exception:
                pass
        if cdirs:
            cdirs.sort(key=lambda x: x.stat().st_mtime)
            canonical_id = cdirs[-1].name
            mfile = cdirs[-1] / "meta.json"
            meta_path = str(mfile)
            if not meta and mfile.is_file():
                try:
                    loaded = json.loads(mfile.read_text(encoding="utf-8"))
                    if isinstance(loaded, dict):
                        meta = loaded
                except Exception:
                    pass
        full_id = str(meta.get("id") or meta.get("chat_id") or meta.get("goose_session_id") or canonical_id or "")
        if not meta_path and full_id and (sroot / full_id / "meta.json").is_file():
            meta_path = str(sroot / full_id / "meta.json")
            if not canonical_id:
                canonical_id = full_id
        suffix_sha = (
            canonical_id[len(session_name) + 1 :]
            if (canonical_id and session_name and canonical_id.startswith(session_name + "-"))
            else ""
        )
        sha = str(meta.get("sha") or suffix_sha or (full_id[:8] if full_id else ""))
        from router.config import load_tier_config
        tcfg = load_tier_config()
        router_cfg_snapshot = {
            "config_path": str(os.environ.get("ATOOLS_CONFIG") or router_config_path),
            "engine": str(meta.get("engine") or tcfg.get("default_engine") or "cursor"),
            "tier": str(meta.get("tier") or ""),
            "model": str(meta.get("model") or ""),
            "watchdog_timeout": str(meta.get("watchdog_timeout") or ""),
            "tiers": {k: tcfg.get(k) for k in ("cheap", "balanced", "smart") if k in tcfg},
        }
    except Exception:
        pass
    record: Dict[str, Any] = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "epoch": round(time.time(), 3),
        "event": event,
        "chat_id": str(chat_id),
        "thread_id": int(thread_id),
        "session": str(session_name),
        "canonical_id": canonical_id or full_id or str(session_name),
        "sha": sha,
        "full_id": full_id,
        "meta_path": meta_path,
        "router_config": router_cfg_snapshot,
        "title": str(title),
        "pid": os.getpid(),
        "session_dir": str(meta_dir_fn()),
    }
    if extra:
        record.update(extra)
    try:
        ledger_file.parent.mkdir(parents=True, exist_ok=True)
        with ledger_file.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, sort_keys=False) + "\n")
            fh.flush()
    except Exception:
        pass


def load_unclosed_ledger_topics(
    chat_id: Optional[str] = None,
    *,
    topic_ledger_path: Path,
) -> Dict[int, Dict[str, Any]]:
    """Return {thread_id: latest_created_record} for topics not yet confirmed deleted in the ledger."""
    ledger_file = Path(os.environ.get("ATOOLS_TOPIC_LEDGER_PATH") or topic_ledger_path)
    active: Dict[int, Dict[str, Any]] = {}
    if not ledger_file.is_file():
        return active
    try:
        for line in ledger_file.read_text(encoding="utf-8", errors="replace").splitlines():
            if not line.strip():
                continue
            try:
                rec = json.loads(line)
            except Exception:
                continue
            if not isinstance(rec, dict):
                continue
            if chat_id and str(rec.get("chat_id") or "") != str(chat_id):
                continue
            tid = int(rec.get("thread_id") or 0)
            if tid <= 1:
                continue
            ev = str(rec.get("event") or "")
            if ev == "created":
                active[tid] = rec
            elif ev in ("deleted", "invalid"):
                active.pop(tid, None)
    except Exception:
        pass
    return active


def cross_check_ledger_sessions(
    chat_id: Optional[str] = None,
    *,
    load_unclosed_fn: Callable[..., Dict[int, Dict[str, Any]]],
    load_registry_fn: Callable[[], Dict[str, Any]],
    meta_dir_fn: Callable[[], Path],
) -> List[Dict[str, Any]]:
    """Cross-check unclosed ledger topics against canonical /var/log/atools/sessions and registry."""
    unclosed = load_unclosed_fn(chat_id=chat_id)
    reg_topics = load_registry_fn().get("topics") or {}
    live_tmux: Set[str] = set()
    try:
        from router.process import list_active_tmux_sessions
        live_tmux = set(list_active_tmux_sessions())
    except Exception:
        pass

    sroot = meta_dir_fn()
    report: List[Dict[str, Any]] = []
    for tid, rec in sorted(unclosed.items()):
        sess = str(rec.get("session") or "")
        cid = str(rec.get("canonical_id") or "")
        cdirs = (
            [
                d
                for d in sroot.iterdir()
                if d.is_dir() and (d.name == sess or d.name.startswith(sess + "-") or (cid and d.name == cid))
            ]
            if sroot.is_dir() and (sess or cid)
            else []
        )
        if not cdirs and sess:
            try:
                from router.process import _find_canonical_dirs_by_label
                cdirs = [d for d in _find_canonical_dirs_by_label(sess) if d.is_dir()]
            except Exception:
                pass
        if cdirs:
            cdirs.sort(key=lambda x: x.stat().st_mtime)
            if not cid:
                cid = cdirs[-1].name
        mpath_str = str(rec.get("meta_path") or "")
        has_meta = bool(
            (cdirs and (cdirs[-1] / "meta.json").is_file())
            or (cid and (sroot / cid / "meta.json").is_file())
            or (mpath_str and Path(mpath_str).is_file())
        )
        in_reg = sess in reg_topics
        is_live = sess in live_tmux
        status = "BOUND_LIVE" if is_live else ("BOUND_EXITED" if (has_meta or in_reg) else "ORPHANED_NO_SESSION")
        rcfg = rec.get("router_config") if isinstance(rec.get("router_config"), dict) else {}
        report.append({
            "thread_id": tid,
            "session": sess,
            "canonical_id": cid or "-",
            "sha": str(rec.get("sha") or "-"),
            "engine": str(rcfg.get("engine") or "-"),
            "tier": str(rcfg.get("tier") or "-"),
            "model": str(rcfg.get("model") or "-"),
            "router_config": rcfg,
            "in_registry": in_reg,
            "has_canonical_meta": has_meta,
            "status": status,
            "created": str(rec.get("ts") or ""),
        })
    return report


def delete_all_forum_topics(
    include_kept: bool = True,
    pace_seconds: float = 0.65,
    cfg: Optional[Dict[str, Any]] = None,
    *,
    cfg_loader: Callable[[], Dict[str, Any]],
    creds_fn: Callable[[Dict[str, Any]], Tuple[str, str]],
    load_registry_fn: Callable[[], Dict[str, Any]],
    meta_dir_fn: Callable[[], Path],
    load_unclosed_fn: Callable[..., Dict[int, Dict[str, Any]]],
    post_fn: Callable[..., bytes],
    append_ledger_fn: Callable[..., None],
    aliases_for_thread_fn: Callable[[int], List[str]],
    topic_path_fn: Callable[[str], Path],
    upsert_record_fn: Callable[..., Dict[str, Any]],
    sleep_fn: Callable[[float], None] = time.sleep,
) -> List[int]:
    """Delete ALL known forum topics across registry, *.tg_topic files, and permanent ledger at a client-safe pace."""
    if cfg is None:
        cfg = cfg_loader()
    token, chat_id = creds_fn(cfg)
    if not token or not chat_id:
        return []

    tid_to_sess: Dict[int, str] = {}
    purged_tids: Set[int] = set()
    reg = load_registry_fn()
    topics = reg.get("topics") if isinstance(reg.get("topics"), dict) else {}
    keep_sessions: Set[str] = set()
    active_tmux: Set[str] = set()
    try:
        from router.process import list_active_tmux_sessions
        active_tmux = set(list_active_tmux_sessions() or [])
    except Exception:
        active_tmux = set()

    for name, rec in list(topics.items()):
        if not isinstance(rec, dict):
            continue
        sess = str(rec.get("session") or name)
        try:
            tid = int(rec.get("thread_id") or 0)
        except (TypeError, ValueError):
            tid = 0
        if str(rec.get("state") or "") == "purged":
            if tid > 1:
                purged_tids.add(tid)
            continue
        if not include_kept and rec.get("keep"):
            keep_sessions.add(sess)
            continue
        if sess in active_tmux:
            keep_sessions.add(sess)
            continue
        if tid > 1:
            tid_to_sess[tid] = sess

    meta = meta_dir_fn()
    if meta.is_dir():
        for p in meta.glob("*.tg_topic"):
            sess = p.name[: -len(".tg_topic")]
            if not include_kept and sess in keep_sessions:
                continue
            try:
                tid = int(p.read_text(encoding="utf-8").strip())
            except Exception:
                tid = 0
            if tid > 1 and tid not in purged_tids:
                tid_to_sess.setdefault(tid, sess)

    for tid, lrec in load_unclosed_fn(chat_id=chat_id).items():
        sess = str(lrec.get("session") or "")
        if not include_kept and sess in keep_sessions:
            continue
        if tid > 1 and tid not in purged_tids:
            tid_to_sess.setdefault(tid, sess)

    url = f"https://api.telegram.org/bot{token}/deleteForumTopic"
    headers = {"Content-Type": "application/json; charset=utf-8"}
    deleted_tids: List[int] = []

    for tid in sorted(tid_to_sess.keys(), reverse=True):
        sess = tid_to_sess[tid]
        payload = json.dumps({"chat_id": chat_id, "message_thread_id": tid}).encode("utf-8")
        confirmed_gone = False
        for attempt in range(3):
            try:
                post_fn(url, payload, headers, timeout=8.0)
                append_ledger_fn("deleted", str(chat_id), tid, sess, extra={"reason": "delete_all_topics"})
                deleted_tids.append(tid)
                confirmed_gone = True
                if pace_seconds > 0:
                    sleep_fn(pace_seconds)
                break
            except urllib.error.HTTPError as exc:
                body = ""
                try:
                    body = exc.read().decode("utf-8", "replace")
                except Exception:
                    pass
                if exc.code == 429:
                    try:
                        wait_s = float(json.loads(body).get("parameters", {}).get("retry_after", 5))
                    except Exception:
                        wait_s = 5.0
                    sleep_fn(wait_s + 0.5)
                    continue
                if "TOPIC_ID_INVALID" in body or "TOPIC_DELETED" in body:
                    append_ledger_fn("invalid", str(chat_id), tid, sess, extra={"reason": "already_gone"})
                    confirmed_gone = True
                break
            except urllib.error.URLError as exc:
                reason = str(getattr(exc, "reason", "") or exc)
                if "TOPIC_ID_INVALID" in reason or "TOPIC_DELETED" in reason:
                    append_ledger_fn("invalid", str(chat_id), tid, sess, extra={"reason": "already_gone"})
                    confirmed_gone = True
                break
            except Exception:
                break

        if confirmed_gone:
            for alias in aliases_for_thread_fn(tid) + ([sess] if sess else []):
                if not alias:
                    continue
                try:
                    topic_path_fn(alias).unlink(missing_ok=True)
                except Exception:
                    pass
                upsert_record_fn(alias, thread_id=0, state="purged", last_topic_name="", last_topic_icon="")

    return deleted_tids


def purge_unclosed_ledger_topics(
    keep_sessions: Optional[Set[str]] = None,
    pace_seconds: float = 0.6,
    cfg: Optional[Dict[str, Any]] = None,
    *,
    cfg_loader: Callable[[], Dict[str, Any]],
    creds_fn: Callable[[Dict[str, Any]], Tuple[str, str]],
    load_unclosed_fn: Callable[..., Dict[int, Dict[str, Any]]],
    post_fn: Callable[..., bytes],
    append_ledger_fn: Callable[..., None],
    sleep_fn: Callable[[float], None] = time.sleep,
) -> List[int]:
    """Delete all unclosed topics tracked in the permanent ledger at a client-safe pace."""
    if cfg is None:
        cfg = cfg_loader()
    token, chat_id = creds_fn(cfg)
    if not token or not chat_id:
        return []
    keep = set(keep_sessions or set())
    unclosed = load_unclosed_fn(chat_id=chat_id)
    purged: List[int] = []
    url = f"https://api.telegram.org/bot{token}/deleteForumTopic"
    headers = {"Content-Type": "application/json; charset=utf-8"}
    for tid in sorted(unclosed.keys(), reverse=True):
        rec = unclosed[tid]
        sess = str(rec.get("session") or "")
        if sess and sess in keep:
            continue
        payload = json.dumps({"chat_id": chat_id, "message_thread_id": tid}).encode("utf-8")
        try:
            post_fn(url, payload, headers, timeout=8.0)
            append_ledger_fn("deleted", chat_id, tid, sess, extra={"reason": "ledger_purge"})
            purged.append(tid)
            if pace_seconds > 0:
                sleep_fn(pace_seconds)
        except urllib.error.HTTPError as exc:
            body = ""
            try:
                body = exc.read().decode("utf-8", "replace")
            except Exception:
                pass
            if "TOPIC_ID_INVALID" in body or "TOPIC_DELETED" in body:
                append_ledger_fn("invalid", chat_id, tid, sess, extra={"reason": "already_gone"})
        except urllib.error.URLError as exc:
            reason = str(getattr(exc, "reason", "") or exc)
            if "TOPIC_ID_INVALID" in reason or "TOPIC_DELETED" in reason:
                append_ledger_fn("invalid", chat_id, tid, sess, extra={"reason": "already_gone"})
        except Exception:
            pass
    return purged
