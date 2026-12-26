from __future__ import annotations

import datetime, glob, json, os, re, sqlite3, sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import core.config as core_cfg

from sessions.storage.canonical import (
    execution_class_for_label,
    find_canonical_session,
    list_canonical_sessions,
)
from sessions.storage.primitives import (
    AmbiguousSessionError,
    StorageContractError,
    _GOOSE_ID_RE,
    _INITIAL_TRANSCRIPTS_GLOB,
    get_sessions_root,
    is_legacy_flat_test_mode,
    parse_utc_to_epoch,
)
from sessions.storage.transcripts import export_goose_sqlite_to_transcript_jsonl

def _storage_facade():
    mod = sys.modules.get("sessions.storage")
    if mod is None:
        import sessions.storage as mod
    return mod


def resolve_for_resume(
    target: str,
    *,
    name_only: bool = False,
) -> Dict[str, Any]:
    clean = (target or "").strip()
    if not clean:
        raise StorageContractError("Cannot resume: missing session id or label.")
    if clean.lower() in ("latest", "last"):
        raise StorageContractError("Resume refuses 'latest'/'last' wildcard; specify an explicit canonical ID or label.")

    c_match = _storage_facade().find_canonical_session(
        clean,
        name_only=name_only,
        allow_latest_for_label=False,
    )
    if c_match:
        cid = str(c_match["id"])
        label = str(c_match.get("label") or c_match.get("session") or cid)
        engine = str(c_match.get("engine") or "cursor").lower()
        native_id = str(c_match.get("engine_session_id") or "").strip()
        if native_id == cid:
            native_id = ""
        exec_class = str(c_match.get("execution_class") or execution_class_for_label(label, engine))
        sdir = Path(c_match["_canonical_dir"])

        if (c_match.get("artifacts") or {}).get("binding_state") == "failed_unverified":
            raise StorageContractError(
                f"Session '{cid}' (label '{label}') has unverified native ID binding and cannot be resumed."
            )

        if engine == "goose":
            if exec_class == "L2":
                pod_root = os.environ.get("ATOOLS_PODS_ROOT", "/var/lib/atools/pods")
                db_path = Path((c_match.get("artifacts") or {}).get("pod_db") or f"{pod_root}/{label}/home/.local/share/goose/sessions/sessions.db")
            else:
                custom_db = os.environ.get("GOOSE_SESSIONS_DB")
                db_path = Path(custom_db) if custom_db else (Path.home() / ".local" / "share" / "goose" / "sessions" / "sessions.db")

            if not native_id:
                raise StorageContractError(
                    f"Canonical Goose session '{cid}' (label '{label}') has no recorded engine_session_id; refusing to guess from SQLite."
                )
            if db_path.is_file() and os.access(db_path, os.R_OK):
                try:
                    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=2.0)
                    row = conn.execute(
                        "SELECT id, name, working_dir FROM sessions WHERE id = ? LIMIT 1",
                        (native_id,),
                    ).fetchone()
                    conn.close()
                except Exception as exc:
                    raise StorageContractError(f"Unreadable Goose SQLite database {db_path}: {exc}") from exc
                if not row:
                    raise StorageContractError(
                        f"Stale or missing native Goose session '{native_id}' in {db_path} for canonical session '{cid}'."
                    )
            else:
                raise StorageContractError(
                    f"Required Goose SQLite database {db_path} not found or unreadable for canonical session '{cid}' ({exec_class})."
                )
            tfile = sdir / "transcript.jsonl"
            fpath = str(tfile) if tfile.is_file() else f"goose:{native_id}"
            return {
                "canonical_id": cid,
                "canonical_dir": str(sdir),
                "label": label,
                "engine": "goose",
                "engine_session_id": native_id,
                "execution_class": exec_class,
                "db_path": str(db_path),
                "fpath": fpath,
                "meta": c_match,
            }

        if engine in ("grok", "grok-cli"):
            if not native_id:
                raise StorageContractError(
                    f"Canonical Grok session '{cid}' (label '{label}') has no bound native engine_session_id; refusing to pass canonical UUID to Grok CLI."
                )
            from sessions.storage.grok import find_grok_transcript_file
            tfile = sdir / "transcript.jsonl"
            native_tfile = find_grok_transcript_file(native_id)
            if not (tfile.is_file() or native_tfile is not None):
                raise StorageContractError(
                    f"Canonical Grok session '{cid}' (native '{native_id}') has no verified transcript."
                )
            fpath = str(tfile) if tfile.is_file() else str(native_tfile)
            return {
                "canonical_id": cid,
                "canonical_dir": str(sdir),
                "label": label,
                "engine": "grok",
                "engine_session_id": native_id,
                "execution_class": exec_class,
                "db_path": None,
                "fpath": fpath,
                "meta": c_match,
            }

        if engine in ("cursor", "cursor-agent"):
            if not native_id:
                raise StorageContractError(
                    f"Canonical Cursor session '{cid}' (label '{label}') has no bound native engine_session_id; refusing to pass canonical UUID to Cursor agent."
                )
            tfile = sdir / "transcript.jsonl"
            has_native_transcript = tfile.is_file() or any(
                Path(cf).parent.name.lower() == native_id.lower() for cf in _storage_facade().get_unique_session_files()
            )
            if not has_native_transcript:
                raise StorageContractError(
                    f"Canonical Cursor session '{cid}' native transcript for '{native_id}' not found on disk."
                )

        tfile = sdir / "transcript.jsonl"
        cfile = sdir / "console.log"
        fpath = str(tfile if tfile.is_file() else cfile)
        return {
            "canonical_id": cid,
            "canonical_dir": str(sdir),
            "label": label,
            "engine": engine,
            "engine_session_id": native_id,
            "execution_class": exec_class,
            "db_path": None,
            "fpath": fpath,
            "meta": c_match,
        }

    fpath, full_id = _storage_facade().resolve_session_path(clean, name_only=name_only, for_resume=True)
    if not full_id:
        raise StorageContractError(f"Session '{clean}' not found.")
    if (fpath and str(fpath).startswith("goose:")) or _GOOSE_ID_RE.fullmatch(full_id):
        eng = "goose"
    elif fpath and ("/.grok/sessions/" in str(fpath).replace("\\", "/") or "/.grok/agent-host/sessions/" in str(fpath).replace("\\", "/")):
        eng = "grok"
    else:
        eng = "cursor"
    return {
        "canonical_id": None,
        "canonical_dir": None,
        "label": clean if name_only else "",
        "engine": eng,
        "engine_session_id": full_id,
        "execution_class": execution_class_for_label(clean, eng),
        "db_path": None,
        "fpath": fpath,
        "meta": {},
    }

def resolve_cursor_home() -> Path:
    """HOME-aware Cursor root; honors ATOOLS_CURSOR_HOME (S1-R10.4)."""
    return core_cfg.get_cursor_home()

def get_unique_session_files() -> List[str]:
    override_glob = os.environ.get("ATOOLS_TRANSCRIPTS_GLOB")
    if override_glob:
        all_files = sorted(_storage_facade().glob.glob(override_glob), key=os.path.getmtime, reverse=True)
    else:
        home = resolve_cursor_home()
        transcripts_glob = str(home / "projects" / "*" / "agent-transcripts" / "*" / "*.jsonl")
        all_files = sorted(_storage_facade().glob.glob(transcripts_glob), key=os.path.getmtime, reverse=True)
        if not all_files:
            fallback_glob = _storage_facade().TRANSCRIPTS_GLOB if _storage_facade().TRANSCRIPTS_GLOB != _storage_facade()._INITIAL_TRANSCRIPTS_GLOB else core_cfg.TRANSCRIPTS_GLOB
            all_files = sorted(_storage_facade().glob.glob(fallback_glob), key=os.path.getmtime, reverse=True)
    seen = {}
    for f in all_files:
        uid = Path(f).parent.name
        if uid not in seen or Path(f).name == "transcript.jsonl":
            seen[uid] = f
    return list(seen.values())

def _session_meta_dir() -> str:
    return os.environ.get("ATOOLS_SESSION_DIR") or str(_storage_facade().get_sessions_root())

def _first_user_query(fpath: str) -> str:
    from sessions.reader import clean_text
    if not fpath or str(fpath).startswith("goose:"):
        return ""
    try:
        with open(fpath, "r", encoding="utf-8") as f:
            for line in f:
                try:
                    entry = json.loads(line)
                except Exception:
                    continue
                if entry.get("role") in ("user", "human"):
                    cleaned = clean_text(entry.get("message", entry.get("content", {})))
                    if cleaned:
                        return cleaned.replace("\n", " ").strip()
    except Exception:
        pass
    return ""

def _prompt_from_run_script(session_name: str) -> str:
    run_path = Path(_storage_facade()._session_meta_dir()) / f"{session_name}.run.sh"
    if not run_path.is_file():
        return ""
    try:
        text = run_path.read_text(encoding="utf-8", errors="ignore")
    except Exception:
        return ""
    patterns = (
        r"grok\.sh\s+\S+\s+'((?:\\'|[^'])*)'",
        r"grok\.sh\s+\S+\s+\"((?:\\\"|[^\"])*)\"",
        r"cursor-agent\.sh\s+\S+\s+'((?:\\'|[^'])*)'",
        r"cursor-agent\.sh\s+\S+\s+\"((?:\\\"|[^\"])*)\"",
        r"agent(?:\.sh)?\s+\S+\s+'((?:\\'|[^'])*)'",
    )
    for pat in patterns:
        m = re.search(pat, text)
        if m:
            return m.group(1).replace("\\'", "'").replace('\\"', '"').strip()
    return ""

def _match_transcript_for_record(rec: Dict[str, Any], files: List[str], *, strict: bool = False) -> Tuple[Optional[str], Optional[str]]:
    from sessions.reader import get_session_meta, enrich_meta_from_transcript

    cid = str(rec.get("engine_session_id") or rec.get("chat_id") or "").strip()
    if cid:
        exact = [p for p in files if Path(p).parent.name == cid]
        if len(exact) == 1:
            return exact[0], Path(exact[0]).parent.name
        pref = [p for p in files if Path(p).parent.name.startswith(cid[:8])]
        if len(pref) == 1:
            return pref[0], Path(pref[0]).parent.name
        if strict and len(pref) > 1:
            raise AmbiguousSessionError(f"Ambiguous transcript prefix '{cid}' matches {len(pref)} transcripts")

    if strict:
        return None, None

    prompt = (rec.get("prompt") or "").strip()
    start_time = parse_utc_to_epoch(rec.get("start_time") or rec.get("created_at"))

    if prompt:
        exact_p: List[str] = []
        prefix_p: List[str] = []
        for p in files:
            query = _storage_facade()._first_user_query(p)
            if not query:
                continue
            if query == prompt:
                exact_p.append(p)
            elif prompt.startswith(query[:30]) or query.startswith(prompt[:30]):
                prefix_p.append(p)
        p_hits = exact_p if exact_p else prefix_p
        if len(p_hits) > 1:
            raise AmbiguousSessionError(f"Ambiguous legacy prompt match across {len(p_hits)} transcripts")
        if len(p_hits) == 1:
            return p_hits[0], Path(p_hits[0]).parent.name

    if start_time:
        t_hits: List[Tuple[float, str]] = []
        for p in files:
            uid = Path(p).parent.name[:8]
            meta = enrich_meta_from_transcript(get_session_meta(uid), p)
            created_ms = meta.get("created_ms")
            if not created_ms:
                continue
            delta = abs((created_ms / 1000.0) - float(start_time))
            if delta < 30.0:
                t_hits.append((delta, p))
        if len(t_hits) > 1:
            raise AmbiguousSessionError(f"Ambiguous legacy timestamp match across {len(t_hits)} transcripts")
        if len(t_hits) == 1:
            return t_hits[0][1], Path(t_hits[0][1]).parent.name

    return None, None

def resolve_session_by_name(
    name: str,
    files: Optional[List[str]] = None,
    *,
    for_resume: bool = False,
) -> Tuple[Optional[str], Optional[str]]:
    from sessions.reader import load_all_session_names

    clean = (name or "").strip()
    if not clean:
        return None, None

    c_match = _storage_facade().find_canonical_session(
        clean,
        name_only=True,
        allow_latest_for_label=False,
    )
    if c_match:
        sdir = Path(c_match["_canonical_dir"])
        for fname in ("transcript.jsonl", "authoritative.log", "console.log", "digest.txt", "meta.json"):
            cand = sdir / fname
            if cand.is_file():
                return str(cand), str(c_match["id"])

    files = files if files is not None else _storage_facade().get_unique_session_files()
    if not files:
        return None, None

    records = load_all_session_names()
    exact = [r for r in records if (r.get("session") or r.get("label") or "") == clean]
    if len(exact) > 1:
        raise AmbiguousSessionError(f"Ambiguous legacy session label '{clean}' matches {len(exact)} records")
    if exact:
        return _storage_facade()._match_transcript_for_record(exact[0], files, strict=for_resume)

    if not for_resume:
        prefix = [r for r in records if (r.get("session") or r.get("label") or "").startswith(clean)]
        if len(prefix) > 1:
            raise AmbiguousSessionError(f"Ambiguous legacy session label prefix '{clean}' matches {len(prefix)} records")
        if len(prefix) == 1:
            return _storage_facade()._match_transcript_for_record(prefix[0], files, strict=False)

        run_prompt = _prompt_from_run_script(clean)
        if run_prompt:
            return _storage_facade()._match_transcript_for_record(
                {"session": clean, "prompt": run_prompt, "start_time": None},
                files,
                strict=False,
            )

    meta_path = Path(_storage_facade()._session_meta_dir()) / f"{clean}.json"
    if meta_path.is_file():
        try:
            rec = json.loads(meta_path.read_text(encoding="utf-8"))
            return _storage_facade()._match_transcript_for_record(rec, files, strict=for_resume)
        except AmbiguousSessionError:
            raise
        except Exception:
            pass

    return None, None

def _base_resolve_session_path(
    target: str,
    name_only: bool = False,
    *,
    for_resume: bool = False,
) -> Tuple[Optional[str], Optional[str]]:
    files = _storage_facade().get_unique_session_files()
    if not files:
        return None, None

    clean = target.strip()
    if name_only:
        return _storage_facade().resolve_session_by_name(clean, files=files, for_resume=for_resume)

    if clean.isdigit() and not for_resume:
        idx = int(clean)
        if 1 <= idx <= len(files):
            fpath = files[idx - 1]
            return fpath, Path(fpath).parent.name

    if clean.lower() in ("latest", "last") and not for_resume:
        fpath = files[0]
        return fpath, Path(fpath).parent.name

    target_lower = clean.lower()
    exact_matches = [f for f in files if Path(f).parent.name.lower() == target_lower]
    if len(exact_matches) == 1:
        return exact_matches[0], Path(exact_matches[0]).parent.name

    prefix_matches = [f for f in files if Path(f).parent.name.lower().startswith(target_lower)]
    if len(prefix_matches) == 1:
        return prefix_matches[0], Path(prefix_matches[0]).parent.name
    if len(prefix_matches) > 1:
        raise AmbiguousSessionError(
            f"Ambiguous transcript prefix '{clean}' matches {len(prefix_matches)} transcripts"
        )
    if not for_resume:
        matches = [f for f in files if target_lower in Path(f).parent.name.lower()]
        if len(matches) == 1:
            return matches[0], Path(matches[0]).parent.name
        if len(matches) > 1:
            raise AmbiguousSessionError(
                f"Ambiguous transcript substring '{clean}' matches {len(matches)} transcripts"
            )

    return _storage_facade().resolve_session_by_name(clean, files=files, for_resume=for_resume)

def _legacy_candidate_dirs() -> List[Path]:
    if _storage_facade().is_legacy_flat_test_mode():
        return [Path(os.environ["ATOOLS_SESSION_DIR"])]
    custom = (os.environ.get("ATOOLS_LEGACY_META_DIRS") or "").strip()
    if custom:
        return [Path(p) for p in custom.split(os.pathsep) if p.strip()]
    return [_storage_facade().get_sessions_root()]

def resolve_session_path(
    clean: str,
    name_only: bool = False,
    *,
    for_resume: bool = False,
) -> Tuple[Optional[str], Optional[str]]:
    from sessions.reader import match_goose_session_for_arouter

    target = (clean or "").strip()
    if not target:
        return None, None

    if not name_only and target.isdigit() and not for_resume and (
        _storage_facade().get_unique_session_files is get_unique_session_files
    ):
        try:
            from sessions.cli import get_all_history_records
            recs = get_all_history_records()
            idx = int(target)
            if 1 <= idx <= len(recs):
                chosen_id = recs[idx - 1].get("full_id") or recs[idx - 1].get("uuid")
                if chosen_id and chosen_id != target:
                    hist_res = _storage_facade().resolve_session_path(str(chosen_id), name_only=False)
                    if hist_res and hist_res[0] is not None:
                        return hist_res
        except Exception:
            pass

    c_match = _storage_facade().find_canonical_session(
        target,
        name_only=name_only,
        allow_latest_for_label=False,
    )

    if c_match:
        sdir = Path(c_match["_canonical_dir"])
        cid = str(c_match["id"])
        eng = str(c_match.get("engine") or "").lower()
        native_id = str(c_match.get("engine_session_id") or "").strip()
        if (sdir / "transcript.jsonl").is_file():
            return str(sdir / "transcript.jsonl"), cid
        if eng == "goose" and native_id:
            exec_class = str(c_match.get("execution_class") or execution_class_for_label(str(c_match.get("label") or ""), eng))
            if exec_class == "L2":
                pod_root = os.environ.get("ATOOLS_PODS_ROOT", "/var/lib/atools/pods")
                pod_db = (c_match.get("artifacts") or {}).get("pod_db") or f"{pod_root}/{c_match.get('label')}/home/.local/share/goose/sessions/sessions.db"
                try:
                    _pod_ok = Path(pod_db).is_file()
                except OSError:
                    _pod_ok = False
                if _pod_ok:
                    _storage_facade().export_goose_sqlite_to_transcript_jsonl(
                        Path(pod_db), native_id, sdir / "transcript.jsonl", canonical_id=cid, provenance_source=str(pod_db)
                    )
                    if (sdir / "transcript.jsonl").is_file():
                        return str(sdir / "transcript.jsonl"), cid
            else:
                g_match = match_goose_session_for_arouter(native_id, strict=True)
                if g_match:
                    return f"goose:{native_id}", cid
        for fname in ("authoritative.log", "console.log", "digest.txt", "meta.json"):
            fpath = sdir / fname
            if fpath.is_file():
                return str(fpath), cid

    if not name_only:
        g_target = target
        if re.fullmatch(r"\d{4}_\d+", target):
            current_year = datetime.datetime.now(datetime.timezone.utc).strftime("%Y")
            g_target = f"{current_year}{target}"
        g_match = match_goose_session_for_arouter(g_target, strict=True) or match_goose_session_for_arouter(target, strict=True)
        if g_match:
            return f"goose:{g_match['id']}", g_match["id"]

    res = _storage_facade()._base_resolve_session_path(target, name_only=name_only, for_resume=for_resume)
    if res and res[0] is not None:
        return res

    if not name_only:
        from sessions.storage.grok import find_grok_transcript_file
        gf = find_grok_transcript_file(target)
        if gf is not None and gf.is_file():
            return str(gf), gf.parent.name

    legacy_hits: List[Tuple[str, str]] = []
    seen_stems = set()
    for cd in _storage_facade()._legacy_candidate_dirs():
        if not cd.is_dir():
            continue
        for jf in cd.glob("*.json"):
            if jf.name in ("topics.json", "arouter-fleet.topics.json", "tg_ephemeral.json"):
                continue
            stem = jf.stem
            if stem in seen_stems:
                continue
            matched = (stem == target) if for_resume else (stem == target or stem.startswith(target) or target.startswith(stem))
            if matched:
                try:
                    data = json.loads(jf.read_text(encoding="utf-8"))
                    cid = str(data.get("engine_session_id") or data.get("chat_id") or stem)
                    lpath = data.get("log_file") or str(cd.parent / "logs" / f"{stem}.log")
                    if Path(lpath).is_file():
                        legacy_hits.append((str(lpath), cid if for_resume else stem))
                        seen_stems.add(stem)
                        continue
                    alt = Path.home() / ".atools" / "logs" / f"{stem}.log"
                    if alt.is_file():
                        legacy_hits.append((str(alt), cid if for_resume else stem))
                        seen_stems.add(stem)
                        continue
                    if for_resume and cid:
                        legacy_hits.append((str(jf), cid))
                        seen_stems.add(stem)
                except Exception:
                    pass
        if not for_resume:
            log_file = cd.parent / "logs" / f"{target}.log"
            if log_file.is_file() and target not in seen_stems:
                legacy_hits.append((str(log_file), target))
                seen_stems.add(target)

    if len(legacy_hits) > 1:
        raise AmbiguousSessionError(f"Ambiguous legacy session '{target}' matches {len(legacy_hits)} records")
    if len(legacy_hits) == 1:
        return legacy_hits[0]

    return None, None

def get_all_engine_session_files() -> List[str]:
    from sessions.reader import get_goose_sessions

    items: List[Tuple[float, str]] = []
    seen_ids = set()
    seen_native = set()

    for cmeta in _storage_facade().list_canonical_sessions():
        cid = str(cmeta.get("id") or "")
        native = str(cmeta.get("engine_session_id") or "")
        sdir = Path(cmeta["_canonical_dir"])
        ts = (
            parse_utc_to_epoch(cmeta.get("updated_at"))
            or parse_utc_to_epoch(cmeta.get("created_at"))
            or parse_utc_to_epoch(cmeta.get("start_time"))
            or 0.0
        )
        tfile = sdir / "transcript.jsonl"
        mfile = sdir / "meta.json"
        chosen = str(tfile if tfile.is_file() else mfile)
        items.append((float(ts), chosen))
        seen_ids.add(cid)
        if native:
            seen_native.add(native)

    for cf in _storage_facade().get_unique_session_files():
        uid = Path(cf).parent.name
        if uid in seen_ids or uid in seen_native:
            continue
        try:
            items.append((os.path.getmtime(cf), cf))
            seen_ids.add(uid)
        except Exception:
            items.append((0.0, cf))

    for gs in get_goose_sessions():
        gid = gs["id"]
        if gid in seen_ids or gid in seen_native:
            continue
        ts = (gs.get("updated_ms") or gs.get("created_ms") or 0) / 1000.0
        items.append((ts, f"goose:{gid}"))
        seen_ids.add(gid)

    items.sort(key=lambda x: x[0], reverse=True)
    return [x[1] for x in items]
