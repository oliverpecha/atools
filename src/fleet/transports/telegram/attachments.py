"""Telegram outbound document attachments and inbound media ingestion."""

from __future__ import annotations

import json
import mimetypes
import os
import re
import stat
import time
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple

_MAX_TG_ATTACH_BYTES = 49 * 1024 * 1024
_MAX_TG_ATTACH_COUNT = 8
_MD_LINK_RE = re.compile(r"\[[^\]]*\]\(([^)]+)\)")
_BACKTICK_RE = re.compile(r"`([^`]+)`")
_ABS_PATH_RE = re.compile(r"(/(?:[^\s`'\"<>]+)+)")


def tg_attach_path(session_name: str, *, meta_dir_fn: Callable[[], Path]) -> Path:
    return meta_dir_fn() / f"{session_name}.tg_attach"


def session_cwd(session_name: str, *, meta_dir_fn: Callable[[], Path]) -> str:
    try:
        from router.process import load_session_metadata
        cmeta = load_session_metadata(session_name) or {}
        ccwd = str(cmeta.get("cwd") or "").strip()
        if ccwd and os.path.isdir(ccwd):
            return ccwd
    except Exception:
        pass
    meta = meta_dir_fn() / f"{session_name}.json"
    try:
        data = json.loads(meta.read_text(encoding="utf-8"))
        cwd = str((data or {}).get("cwd") or "").strip()
        if cwd and os.path.isdir(cwd):
            return cwd
    except Exception:
        pass
    return os.getcwd()


def _has_symlink_component(raw: Path, *, stop_at: Optional[Sequence[Path]] = None) -> bool:
    """Return True if raw or any non-root ancestor (below approved root) is a symlink."""
    if raw.is_symlink():
        return True
    root_prefixes: List[Path] = []
    for r in stop_at or ():
        try:
            root_prefixes.append(Path(r).expanduser())
        except Exception:
            continue
    cur = raw
    while True:
        if cur.is_symlink():
            return True
        if any(cur == rp for rp in root_prefixes):
            break
        parent = cur.parent
        if parent == cur:
            break
        cur = parent
    return False


def _approved_roots_for_session(session_name: str, *, meta_dir_fn: Callable[[], Path]) -> Tuple[Path, ...]:
    return (Path(session_cwd(session_name, meta_dir_fn=meta_dir_fn)), telegram_inbound_dir())


def safe_attach_file(
    path: Path,
    *,
    allowed_roots: Optional[Sequence[Path]] = None,
) -> Optional[Path]:
    try:
        raw = path.expanduser()
        if not raw.is_absolute():
            raw = Path.cwd() / raw
        if _has_symlink_component(raw, stop_at=allowed_roots):
            return None
        resolved = raw.resolve()
    except Exception:
        return None
    if not resolved.is_file():
        return None
    parts = {p.lower() for p in resolved.parts}
    if parts & {"proc", "sys", "dev"}:
        return None
    if allowed_roots is not None:
        in_root = False
        for root in allowed_roots:
            try:
                rroot = Path(root).expanduser().resolve()
                if resolved == rroot or rroot in resolved.parents:
                    in_root = True
                    break
            except Exception:
                continue
        if not in_root:
            return None
    try:
        st = os.lstat(resolved)
    except Exception:
        return None
    if not stat.S_ISREG(st.st_mode):
        return None
    if st.st_size <= 0 or st.st_size > _MAX_TG_ATTACH_BYTES:
        return None
    return resolved


def _read_attach_bytes_safely(
    resolved: Path,
    *,
    allowed_roots: Optional[Sequence[Path]] = None,
) -> Optional[bytes]:
    """Anchor open beneath an approved-root dir_fd, walking each component with O_NOFOLLOW.

    Prevents both final-component and intermediate-directory symlink TOCTOU swaps.
    """
    nofollow = getattr(os, 'O_NOFOLLOW', 0)
    o_dir = getattr(os, 'O_DIRECTORY', 0)
    anchor_root: Optional[Path] = None
    rel_parts: Tuple[str, ...] = ()
    if allowed_roots is not None:
        for root in allowed_roots:
            try:
                rroot = Path(root).expanduser().resolve()
                rel = resolved.relative_to(rroot)
                if rel.parts:
                    anchor_root = rroot
                    rel_parts = rel.parts
                    break
            except Exception:
                continue
        if anchor_root is None or not rel_parts:
            return None
    else:
        if not resolved.is_absolute() or len(resolved.parts) < 2:
            return None
        anchor_root = Path(resolved.parts[0])
        rel_parts = resolved.parts[1:]

    cur_fd = -1
    file_fd = -1
    try:
        # Walk from filesystem root '/' with O_DIRECTORY | O_NOFOLLOW so neither
        # the approved root nor any ancestor can be swapped with a symlink.
        if not anchor_root.is_absolute():
            return None
        cur_fd = os.open(anchor_root.parts[0], os.O_RDONLY | o_dir)
        for root_part in anchor_root.parts[1:]:
            if not root_part or root_part in ('.', '..'):
                return None
            next_fd = os.open(root_part, os.O_RDONLY | o_dir | nofollow, dir_fd=cur_fd)
            os.close(cur_fd)
            cur_fd = next_fd
        for part in rel_parts[:-1]:
            if not part or part in ('.', '..'):
                return None
            next_fd = os.open(part, os.O_RDONLY | o_dir | nofollow, dir_fd=cur_fd)
            os.close(cur_fd)
            cur_fd = next_fd
        final_name = rel_parts[-1]
        if not final_name or final_name in ('.', '..'):
            return None
        file_fd = os.open(final_name, os.O_RDONLY | nofollow, dir_fd=cur_fd)
        st = os.fstat(file_fd)
        if not stat.S_ISREG(st.st_mode):
            return None
        if st.st_size <= 0 or st.st_size > _MAX_TG_ATTACH_BYTES:
            return None
        with os.fdopen(file_fd, 'rb') as fh:
            file_fd = -1
            data = fh.read(_MAX_TG_ATTACH_BYTES + 1)
        if not data or len(data) > _MAX_TG_ATTACH_BYTES:
            return None
        return data
    except Exception:
        return None
    finally:
        if file_fd >= 0:
            try:
                os.close(file_fd)
            except Exception:
                pass
        if cur_fd >= 0:
            try:
                os.close(cur_fd)
            except Exception:
                pass


def consume_attach_sidecar(session_name: str, *, meta_dir_fn: Callable[[], Path]) -> List[Path]:
    path = tg_attach_path(session_name, meta_dir_fn=meta_dir_fn)
    if path.is_symlink() or not path.is_file():
        return []
    try:
        fd = os.open(str(path), os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0))
        with os.fdopen(fd, 'r', encoding='utf-8') as fh:
            raw = fh.read()
    except Exception:
        return []
    try:
        path.unlink()
    except Exception:
        pass
    roots = _approved_roots_for_session(session_name, meta_dir_fn=meta_dir_fn)
    base = roots[0]
    out: List[Path] = []
    for line in raw.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        cand = Path(line)
        if not cand.is_absolute():
            cand = base / cand
        found = safe_attach_file(cand, allowed_roots=roots)
        if found:
            out.append(found)
    return out


def extract_attachment_paths(text: str, cwd: Optional[str] = None) -> List[Path]:
    """Local files mentioned in assistant text (markdown, backticks, absolute paths)."""
    blob = str(text or "")
    if not blob.strip():
        return []
    base = Path(cwd) if cwd and os.path.isdir(cwd) else Path.cwd()
    candidates: List[str] = []
    for match in _MD_LINK_RE.finditer(blob):
        candidates.append(match.group(1).strip())
    for match in _BACKTICK_RE.finditer(blob):
        candidates.append(match.group(1).strip())
    for match in _ABS_PATH_RE.finditer(blob):
        candidates.append(match.group(1).strip())
    out: List[Path] = []
    seen: Set[str] = set()
    for raw in candidates:
        token = raw.split()[0] if raw else ""
        if not token or "://" in token or token.startswith("mailto:"):
            continue
        token = token.strip(".,);]\"'")
        path = Path(token)
        if not path.is_absolute():
            path = base / token
        found = safe_attach_file(path, allowed_roots=(base, telegram_inbound_dir()))
        if not found:
            continue
        key = str(found)
        if key in seen:
            continue
        seen.add(key)
        out.append(found)
        if len(out) >= _MAX_TG_ATTACH_COUNT:
            break
    return out


def collect_turn_attachments(
    session_name: str,
    text: str,
    *,
    meta_dir_fn: Callable[[], Path],
) -> List[Path]:
    files = consume_attach_sidecar(session_name, meta_dir_fn=meta_dir_fn)
    seen = {str(p) for p in files}
    for path in extract_attachment_paths(text, cwd=session_cwd(session_name, meta_dir_fn=meta_dir_fn)):
        key = str(path)
        if key in seen:
            continue
        seen.add(key)
        files.append(path)
        if len(files) >= _MAX_TG_ATTACH_COUNT:
            break
    return files[:_MAX_TG_ATTACH_COUNT]


def encode_multipart(
    fields: Dict[str, str],
    filename: str,
    data: bytes,
    content_type: str,
    field: str = "document",
) -> Tuple[bytes, str]:
    boundary = f"----atools{os.urandom(8).hex()}"
    chunks: List[bytes] = []
    for name, value in fields.items():
        chunks.append(f"--{boundary}\r\n".encode("utf-8"))
        chunks.append(
            f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode("utf-8")
        )
        chunks.append(str(value).encode("utf-8") + b"\r\n")
    safe_name = filename.replace('"', "_").replace("\r", "_").replace("\n", "_")
    chunks.append(f"--{boundary}\r\n".encode("utf-8"))
    chunks.append(
        (
            f'Content-Disposition: form-data; name="{field}"; filename="{safe_name}"\r\n'
            f"Content-Type: {content_type}\r\n\r\n"
        ).encode("utf-8")
    )
    chunks.append(data)
    chunks.append(b"\r\n")
    chunks.append(f"--{boundary}--\r\n".encode("utf-8"))
    return b"".join(chunks), f"multipart/form-data; boundary={boundary}"


def send_telegram_document(
    session_name: str,
    path: Path,
    caption: str = "",
    extra: Optional[Dict[str, Any]] = None,
    *,
    cfg_loader: Callable[[], Dict[str, Any]],
    creds_fn: Callable[[Dict[str, Any]], Tuple[str, str]],
    transmit_allowed_fn: Callable[[str], bool],
    get_or_create_topic_fn: Callable[..., Optional[int]],
    post_fn: Callable[..., bytes],
    notify_fail_fn: Callable[[str], None],
    message_id_fn: Callable[[bytes], Optional[int]],
    remember_topic_message_fn: Callable[..., None],
    meta_dir_fn: Optional[Callable[[], Path]] = None,
    allowed_roots: Optional[Sequence[Path]] = None,
) -> bool:
    cfg = cfg_loader()
    token, chat_id = creds_fn(cfg)
    if not token or not chat_id:
        return False
    extra = extra or {}
    mode = str(extra.get("mode") or "turn")
    skip_topic = mode in ("system", "ps") or session_name in (
        "arouter-fleet",
        "notify-test",
        "fleet",
    )
    if not skip_topic and not transmit_allowed_fn(session_name):
        return False
    thread_id = extra.get("message_thread_id")
    if thread_id is None and not skip_topic:
        thread_id = get_or_create_topic_fn(session_name, cfg=cfg)
    if not skip_topic and not thread_id:
        return False
    roots = allowed_roots
    if roots is None:
        if meta_dir_fn is not None:
            roots = _approved_roots_for_session(session_name, meta_dir_fn=meta_dir_fn)
        else:
            roots = (Path.cwd(), telegram_inbound_dir())
    found = safe_attach_file(Path(path), allowed_roots=roots)
    if not found:
        return False
    data = _read_attach_bytes_safely(found, allowed_roots=roots)
    if data is None:
        return False
    ctype = mimetypes.guess_type(found.name)[0] or "application/octet-stream"
    fields: Dict[str, str] = {"chat_id": str(chat_id)}
    if thread_id:
        fields["message_thread_id"] = str(int(thread_id))
    cap = str(caption or found)[:1024]
    if cap:
        fields["caption"] = cap
    body, content_type = encode_multipart(fields, found.name, data, ctype)
    url = f"https://api.telegram.org/bot{token}/sendDocument"
    try:
        raw = post_fn(url, body, {"Content-Type": content_type}, timeout=60.0)
    except Exception as exc:
        notify_fail_fn(f"sendDocument failed session={session_name} err={exc}")
        return False
    mid = message_id_fn(raw)
    if mid:
        remember_topic_message_fn(session_name, mid, thread_id=thread_id)
    return True


def send_telegram_documents(
    session_name: str,
    sha: str,
    paths: List[Path],
    extra: Optional[Dict[str, Any]] = None,
    *,
    send_document_fn: Callable[..., bool],
) -> int:
    sent = 0
    extra = extra or {}
    for path in paths:
        resolved = safe_attach_file(Path(path)) or Path(path)
        cap = str(resolved)
        if send_document_fn(session_name, path, caption=cap, extra=extra):
            sent += 1
    return sent


def get_bytes(url: str, timeout: float = 20.0) -> bytes:
    req = urllib.request.Request(url, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def telegram_inbound_dir() -> Path:
    env = (os.environ.get("ATOOLS_TG_INBOX") or "").strip()
    if env:
        return Path(env)
    return Path("/home/syncer/Sync/fleet")


def save_inbound_telegram_file(
    file_id: str,
    dest_name: str,
    session_name: str,
    cfg: Optional[Dict[str, Any]] = None,
    *,
    cfg_loader: Callable[[], Dict[str, Any]],
    creds_fn: Callable[[Dict[str, Any]], Tuple[str, str]],
    post_fn: Callable[..., bytes],
    get_bytes_fn: Callable[..., bytes] = get_bytes,
    inbound_dir_fn: Callable[[], Path] = telegram_inbound_dir,
) -> Optional[Path]:
    """Download a Telegram file into the session inbox; return local path."""
    file_id = str(file_id or "").strip()
    if not file_id:
        return None
    if cfg is None:
        cfg = cfg_loader()
    token, _chat = creds_fn(cfg)
    if not token:
        return None
    url = f"https://api.telegram.org/bot{token}/getFile"
    headers = {"Content-Type": "application/json; charset=utf-8"}
    try:
        raw = post_fn(url, json.dumps({"file_id": file_id}).encode("utf-8"), headers, timeout=12.0)
        data = json.loads(raw.decode("utf-8", errors="replace"))
        file_path = str(((data.get("result") or {}).get("file_path") or "")).strip()
    except Exception:
        return None
    if not file_path:
        return None
    safe = os.path.basename(dest_name or file_path) or "attachment"
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", safe)[:120]
    folder = inbound_dir_fn()
    try:
        folder.mkdir(parents=True, exist_ok=True)
        dest = folder / safe
        if dest.exists():
            stem, suffix = dest.stem, dest.suffix
            dest = folder / f"{stem}_{session_name or 'general'}_{int(time.time())}{suffix}"
        blob = get_bytes_fn(f"https://api.telegram.org/file/bot{token}/{file_path}")
        dest.write_bytes(blob)
        return dest.resolve()
    except Exception:
        return None


def ingest_telegram_media(
    message: Dict[str, Any],
    session_name: str,
    *,
    save_file_fn: Callable[[str, str, str], Optional[Path]],
) -> str:
    """Persist inbound Telegram files and return text to inject, or empty."""
    if not isinstance(message, dict):
        return ""
    session = session_name or "arouter-fleet"
    items: List[Tuple[str, str]] = []
    doc = message.get("document")
    if isinstance(doc, dict) and doc.get("file_id"):
        items.append((str(doc.get("file_id")), str(doc.get("file_name") or "document")))
    photos = message.get("photo")
    if isinstance(photos, list) and photos:
        best = photos[-1] if isinstance(photos[-1], dict) else {}
        if best.get("file_id"):
            items.append((str(best.get("file_id")), "photo.jpg"))
    for key, default in (
        ("video", "video.mp4"),
        ("audio", "audio"),
        ("voice", "voice.ogg"),
        ("animation", "animation.gif"),
    ):
        blob = message.get(key)
        if isinstance(blob, dict) and blob.get("file_id"):
            items.append((str(blob.get("file_id")), str(blob.get("file_name") or default)))
    if not items:
        return ""
    lines: List[str] = []
    for file_id, name in items[:_MAX_TG_ATTACH_COUNT]:
        saved = save_file_fn(file_id, name, session)
        if saved:
            lines.append(str(Path(saved).resolve()))
    if not lines:
        return ""
    joined = "\n".join(lines)
    return f"[Telegram attachment]\n{joined}"
