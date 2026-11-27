"""Opt-in Telegram Bot API wiretap logger (ATOOLS_TELEGRAM_AUDIT_LOG & per-session tg_wire.jsonl)."""

from __future__ import annotations

import fcntl
import json
import os
import re
import time
from pathlib import Path
from typing import Any, Dict, Optional

_TG_BOT_TOKEN_RE = re.compile(r"(/bot)([^/]+)(/)")
MAX_WIRETAP_BYTES = 20 * 1024 * 1024


def _rotate_wiretap_if_needed(path_str: str, max_bytes: Optional[int] = None) -> None:
    limit = MAX_WIRETAP_BYTES if max_bytes is None else max_bytes
    if limit <= 0:
        return
    try:
        p = Path(path_str)
        if not p.exists():
            return
        if p.stat().st_size >= limit:
            backup = Path(f"{p}.1")
            if backup.exists():
                backup.unlink()
            p.replace(backup)
    except Exception:
        pass


def _sessions_root_dir() -> Path:
    raw = (os.environ.get("ATOOLS_SESSIONS_ROOT") or "/var/log/atools/sessions").strip()
    return Path(raw).expanduser()


def _resolve_canonical_id_for_wire(
    payload: Optional[Dict[str, Any]] = None,
    session_hint: str = "",
) -> str:
    """Resolve canonical session ID from explicit session hint, thread_id, or message_id."""
    hint = (session_hint or "").strip()
    req = payload if isinstance(payload, dict) else {}
    thread_id = req.get("message_thread_id")
    msg_id = req.get("message_id")

    tid_int: Optional[int] = None
    if thread_id is not None:
        try:
            v = int(thread_id)
            if v > 1:
                tid_int = v
        except (TypeError, ValueError):
            pass

    mid_int: Optional[int] = None
    if msg_id is not None:
        try:
            v = int(msg_id)
            if v > 0:
                mid_int = v
        except (TypeError, ValueError):
            pass

    if not hint and tid_int is None and mid_int is None:
        return ""

    roots: list[Path] = []
    s_root = _sessions_root_dir()
    roots.append(s_root)
    try:
        from fleet.notify import _session_meta_dir

        m_dir = _session_meta_dir()
        if m_dir not in roots:
            roots.append(m_dir)
    except Exception:
        pass

    matched_label = hint
    for root in roots:
        if not root.is_dir():
            continue
        # 1. Check topics registry for thread_id or label -> canonical_id
        topics_file = root / "arouter-fleet.topics.json"
        if topics_file.is_file():
            try:
                tdata = json.loads(topics_file.read_text(encoding="utf-8"))
                tmap = tdata.get("topics") if isinstance(tdata, dict) else {}
                if isinstance(tmap, dict):
                    for k, val in tmap.items():
                        k_str = str(k).strip()
                        rec_cid = str(val.get("canonical_id") or "").strip() if isinstance(val, dict) else ""
                        rec_tid = None
                        if isinstance(val, dict):
                            rec_tid = val.get("thread_id") or val.get("topic_id") or val.get("message_thread_id")
                        elif isinstance(val, int):
                            rec_tid = val
                        try:
                            rec_tid_int = int(rec_tid) if rec_tid is not None else None
                        except (TypeError, ValueError):
                            rec_tid_int = None

                        if (tid_int is not None and rec_tid_int == tid_int) or (hint and hint in (k_str, rec_cid)):
                            if rec_cid:
                                return rec_cid
                            if k_str:
                                matched_label = k_str
            except Exception:
                pass

        # 2. Check <label>.tg_msgs for message_id or thread_id -> label
        if (tid_int is not None or mid_int is not None) and not matched_label:
            for mf in root.glob("*.tg_msgs"):
                if mf.stem == "arouter-fleet":
                    continue
                try:
                    raw_m = json.loads(mf.read_text(encoding="utf-8"))
                    rows = raw_m.get("messages") if isinstance(raw_m, dict) else (raw_m if isinstance(raw_m, list) else [])
                    for r in rows:
                        if not isinstance(r, dict):
                            continue
                        r_th = r.get("thread") or r.get("message_thread_id")
                        r_id = r.get("id") or r.get("message_id")
                        if (tid_int is not None and r_th == tid_int) or (mid_int is not None and r_id == mid_int):
                            matched_label = mf.stem
                            break
                except Exception:
                    continue
                if matched_label:
                    break

        # 3. Resolve canonical directory from matched_label or hint
        for cand in [x for x in (hint, matched_label) if x]:
            cand_dir = root / cand
            if (cand_dir / "meta.json").is_file():
                return cand
            for meta_file in root.glob("*/meta.json"):
                try:
                    m_data = json.loads(meta_file.read_text(encoding="utf-8"))
                except Exception:
                    continue
                if not isinstance(m_data, dict):
                    continue
                cid = str(m_data.get("canonical_id") or m_data.get("id") or meta_file.parent.name).strip()
                lbl = str(m_data.get("label") or m_data.get("session_name") or "").strip()
                if cand in (cid, lbl) or (cid and cid.startswith(cand)):
                    return cid
    return ""


def _resolve_canonical_session_wiretap_path(
    payload: Optional[Dict[str, Any]] = None,
    session_hint: str = "",
) -> Optional[Path]:
    """Return <ATOOLS_SESSIONS_ROOT>/<canonical_id>/tg_wire.jsonl iff that canonical session dir exists."""
    cid = _resolve_canonical_id_for_wire(payload=payload, session_hint=session_hint)
    if not cid or "/" in cid or ".." in cid or "\x00" in cid:
        return None
    root = _sessions_root_dir()
    sess_dir = root / cid
    try:
        if not sess_dir.is_dir():
            return None
        if sess_dir.resolve().parent != root.resolve():
            return None
    except OSError:
        return None
    return sess_dir / "tg_wire.jsonl"


def _append_wire_line(target_path: str, line: str) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(target_path)), exist_ok=True)
    _rotate_wiretap_if_needed(target_path)
    with open(target_path, "a", encoding="utf-8") as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        try:
            fh.write(line)
            fh.flush()
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def audit_telegram_wire(
    url: str,
    body: bytes,
    headers: Dict[str, str],
    *,
    status: Optional[int],
    raw_response: bytes = b"",
    error: str = "",
    session_hint: str = "",
) -> None:
    """Append a token-redacted JSONL record of an outbound Telegram API call.

    Writes to ATOOLS_TELEGRAM_AUDIT_LOG (when set) and mirrors session-scoped calls
    into <ATOOLS_SESSIONS_ROOT>/<canonical_id>/tg_wire.jsonl when that session dir exists.
    """
    if "api.telegram.org" not in url:
        return
    audit_path = (os.environ.get("ATOOLS_TELEGRAM_AUDIT_LOG") or "").strip()
    try:
        sanitized_url = _TG_BOT_TOKEN_RE.sub(r"\1<REDACTED>\3", url)
        method = sanitized_url.rstrip("/").rsplit("/", 1)[-1].split("?", 1)[0]
        ctype = ""
        for k, v in (headers or {}).items():
            if k.lower() == "content-type":
                ctype = str(v).lower()
                break
        if "application/json" in ctype:
            try:
                req_payload: Any = json.loads(body.decode("utf-8", errors="replace"))
            except Exception:
                req_payload = {"_raw_len": len(body)}
        else:
            req_payload = {"_multipart_bytes": len(body), "_content_type": ctype}

        session_wire_path = _resolve_canonical_session_wiretap_path(
            payload=req_payload if isinstance(req_payload, dict) else None,
            session_hint=session_hint,
        )
        if not audit_path and session_wire_path is None:
            return

        resp_payload: Any = None
        if raw_response:
            try:
                resp_payload = json.loads(raw_response.decode("utf-8", errors="replace"))
            except Exception:
                resp_payload = raw_response[:512].decode("utf-8", errors="replace")
        rec = {
            "ts": round(time.time(), 3),
            "method": method,
            "url": sanitized_url,
            "request": req_payload,
            "status": status,
            "response": resp_payload,
            "error": error or None,
        }
        line = json.dumps(rec, ensure_ascii=False) + "\n"
        targets: list[str] = []
        if audit_path:
            targets.append(os.path.abspath(audit_path))
        if session_wire_path is not None:
            sp_abs = os.path.abspath(str(session_wire_path))
            if sp_abs not in targets:
                targets.append(sp_abs)
        for tp in targets:
            try:
                _append_wire_line(tp, line)
            except Exception:
                pass
    except Exception:
        pass
