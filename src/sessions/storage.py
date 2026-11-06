import datetime
import os
import re
import glob
import json
import shutil
from pathlib import Path
from typing import List, Tuple, Optional, Dict, Any
from core.config import TRANSCRIPTS_GLOB

def get_unique_session_files() -> List[str]:
    all_files = sorted(glob.glob(TRANSCRIPTS_GLOB), key=os.path.getmtime, reverse=True)
    seen = {}
    for f in all_files:
        uid = Path(f).parent.name
        if uid not in seen or Path(f).name == "transcript.jsonl":
            seen[uid] = f
    return list(seen.values())

def _session_meta_dir() -> str:
    return os.environ.get("ATOOLS_SESSION_DIR") or os.path.expanduser("~/.atools/sessions")

def _first_user_query(fpath: str) -> str:
    from sessions.reader import clean_text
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
    run_path = Path(_session_meta_dir()) / f"{session_name}.run.sh"
    if not run_path.is_file():
        return ""
    try:
        text = run_path.read_text(encoding="utf-8", errors="ignore")
    except Exception:
        return ""
    patterns = (
        r"cursor-agent\.sh\s+\S+\s+'((?:\\'|[^'])*)'",
        r"cursor-agent\.sh\s+\S+\s+\"((?:\\\"|[^\"])*)\"",
        r"agent(?:\.sh)?\s+\S+\s+'((?:\\'|[^'])*)'",
    )
    for pat in patterns:
        m = re.search(pat, text)
        if m:
            return m.group(1).replace("\\'", "'").replace('\\"', '"').strip()
    return ""

def _match_transcript_for_record(rec: Dict[str, Any], files: List[str]) -> Tuple[Optional[str], Optional[str]]:
    from sessions.reader import get_session_meta, enrich_meta_from_transcript

    prompt = (rec.get("prompt") or "").strip()
    start_time = rec.get("start_time")

    if prompt:
        for p in files:
            query = _first_user_query(p)
            if query and (prompt.startswith(query[:30]) or query.startswith(prompt[:30])):
                return p, Path(p).parent.name

    if start_time:
        best = None
        best_delta = 30.0
        for p in files:
            uid = Path(p).parent.name[:8]
            meta = enrich_meta_from_transcript(get_session_meta(uid), p)
            created_ms = meta.get("created_ms")
            if not created_ms:
                continue
            delta = abs((created_ms / 1000.0) - float(start_time))
            if delta < best_delta:
                best_delta = delta
                best = p
        if best:
            return best, Path(best).parent.name

    return None, None

def resolve_session_by_name(name: str, files: Optional[List[str]] = None) -> Tuple[Optional[str], Optional[str]]:
    """Resolve an arouter -n session name to a Cursor transcript path."""
    from sessions.reader import load_all_session_names

    clean = (name or "").strip()
    if not clean:
        return None, None

    files = files if files is not None else get_unique_session_files()
    if not files:
        return None, None

    records = load_all_session_names()
    exact = [r for r in records if (r.get("session") or "") == clean]
    if exact:
        return _match_transcript_for_record(exact[0], files)

    prefix = [r for r in records if (r.get("session") or "").startswith(clean)]
    if len(prefix) == 1:
        return _match_transcript_for_record(prefix[0], files)

    # Leftover runner script after JSON cleanup still carries the prompt.
    run_prompt = _prompt_from_run_script(clean)
    if run_prompt:
        return _match_transcript_for_record(
            {"session": clean, "prompt": run_prompt, "start_time": None},
            files,
        )

    # Direct metadata file named after the session even if 'session' field differs.
    meta_path = Path(_session_meta_dir()) / f"{clean}.json"
    if meta_path.is_file():
        try:
            rec = json.loads(meta_path.read_text(encoding="utf-8"))
            return _match_transcript_for_record(rec, files)
        except Exception:
            pass

    return None, None

def resolve_session_path(target: str, name_only: bool = False) -> Tuple[Optional[str], Optional[str]]:
    files = get_unique_session_files()
    if not files:
        return None, None

    clean = target.strip()
    if name_only:
        return resolve_session_by_name(clean, files=files)

    if clean.isdigit():
        idx = int(clean)
        if 1 <= idx <= len(files):
            fpath = files[idx - 1]
            return fpath, Path(fpath).parent.name

    if clean.lower() in ("latest", "last"):
        fpath = files[0]
        return fpath, Path(fpath).parent.name

    target_lower = clean.lower()
    matches = [f for f in files if target_lower in Path(f).parent.name.lower()]
    if matches:
        return matches[0], Path(matches[0]).parent.name

    # No UUID collision — try arouter session name.
    return resolve_session_by_name(clean, files=files)

def delete_sessions(targets: List[str], dry_run: bool = False, force: bool = False) -> int:
    # First check for standalone multi-engine artifacts in ~/.atools and legacy ~/.cursor
    meta_dirs = [
        Path(_session_meta_dir()),
        Path.home() / ".atools" / "sessions",
        Path.home() / ".cursor" / "sessions",
    ]
    log_dirs = [
        Path.home() / ".atools" / "logs",
        Path.home() / ".cursor" / "logs",
    ]

    matched_artifacts = []
    for t in targets:
        clean_t = str(t).strip()
        if not clean_t:
            continue
        for md in meta_dirs:
            if not md.is_dir():
                continue
            for f in md.glob(f"{clean_t}*"):
                if f.name != "topics.json" and f not in matched_artifacts:
                    matched_artifacts.append(f)
        for ld in log_dirs:
            if not ld.is_dir():
                continue
            for f in ld.glob(f"{clean_t}*"):
                if f not in matched_artifacts:
                    matched_artifacts.append(f)

    # If targets correspond to multi-engine session artifacts, delete them directly
    if matched_artifacts:
        if not force:
            print(f"Artifacts to delete ({len(matched_artifacts)}):")
            for a in matched_artifacts:
                print(f"  {a}")
            try:
                ans = input("Proceed? [y/N]: ").strip().lower()
                if ans not in ("y", "yes"):
                    print("Aborted.")
                    return 0
            except (KeyboardInterrupt, EOFError):
                print("\nAborted.")
                return 0
        deleted_cnt = 0
        for a in matched_artifacts:
            if dry_run:
                print(f"[DRY-RUN] Would remove: {a}")
                deleted_cnt += 1
            else:
                try:
                    if a.is_file() or a.is_symlink():
                        a.unlink()
                    elif a.is_dir():
                        shutil.rmtree(a)
                    deleted_cnt += 1
                except Exception as e:
                    print(f"Error deleting {a}: {e}")
        print(f"✅ Removed {deleted_cnt} multi-engine session artifact(s).")

    """
    Deletes sessions matched by UUID prefix or row index.
    Removes transcript dirs, chat dirs, and store.db instances.
    """
    files = get_unique_session_files()
    resolved_ids = set()

    for t in targets:
        clean = t.strip()
        if clean.isdigit():
            idx = int(clean)
            if 1 <= idx <= len(files):
                resolved_ids.add(Path(files[idx - 1]).parent.name)
                continue
        matches = [Path(f).parent.name for f in files if clean.lower() in Path(f).parent.name.lower()]
        if matches:
            resolved_ids.add(matches[0])
        else:
            resolved_ids.add(clean)

    all_target_dirs = []
    total_bytes = 0

    for uid in sorted(resolved_ids):
        short = uid[:8]
        t_dirs = glob.glob(f"/root/.cursor/projects/*/agent-transcripts/*{short}*")
        c_dirs = glob.glob(f"/root/.cursor/chats/*/*{short}*")
        found = sorted(set(t_dirs + c_dirs))
        for d in found:
            size = sum(f.stat().st_size for f in Path(d).rglob('*') if f.is_file())
            total_bytes += size
            all_target_dirs.append((short, d, size))

    if not all_target_dirs:
        print("⚠️ No matching session directories found for the specified IDs.")
        return 0

    print(f"\nFound {len(all_target_dirs)} directories across {len(resolved_ids)} session target(s):")
    for short, d, size in all_target_dirs:
        print(f"  [{short}] {d} ({size / 1024:.1f} KB)")
    print(f"\nTotal reclaimable space: {total_bytes / (1024 * 1024):.2f} MB")

    if dry_run:
        print("\n[DRY RUN] No directories were deleted.")
        return 0

    if not force:
        try:
            confirm = input(f"\nPermanently delete {len(all_target_dirs)} session directories? [y/N]: ").strip().lower()
        except (KeyboardInterrupt, EOFError):
            print("\nAborted.")
            return 0
        if confirm not in ('y', 'yes'):
            print("Aborted.")
            return 0

    # Resolve arouter names before transcripts disappear so preserved <.json> can be removed.
    names_to_drop = _arouter_names_for_uuids(resolved_ids)

    deleted = 0
    for short, d, _ in all_target_dirs:
        try:
            if os.path.isdir(d):
                shutil.rmtree(d, ignore_errors=True)
                print(f"🗑️  Deleted: {d}")
                deleted += 1
        except Exception as e:
            print(f"⚠️ Error deleting {d}: {e}")

    meta_deleted = _delete_arouter_metadata_names(names_to_drop)
    if meta_deleted:
        print(f"🗑️  Removed {meta_deleted} arouter metadata artifact(s).")

    print(f"\n✅ Cleaned {deleted} directories ({total_bytes / (1024 * 1024):.2f} MB freed).")
    return deleted


def _arouter_names_for_uuids(resolved_ids: set) -> set:
    from sessions.reader import (
        load_all_session_names,
        find_session_name,
        get_session_meta,
        enrich_meta_from_transcript,
    )

    wanted = {uid.lower() for uid in resolved_ids}
    wanted_shorts = {uid[:8].lower() for uid in resolved_ids}
    names_to_drop = set()

    records = load_all_session_names()
    for p in get_unique_session_files():
        full_id = Path(p).parent.name
        short = full_id[:8].lower()
        if short not in wanted_shorts and full_id.lower() not in wanted:
            continue
        meta = enrich_meta_from_transcript(get_session_meta(short), p)
        query = _first_user_query(p)
        name = find_session_name(meta, query, records)
        if name:
            names_to_drop.add(name)

    # Direct name targets (asessions rm <arouter-name>).
    for uid in resolved_ids:
        clean = uid.strip()
        if (Path(_session_meta_dir()) / f"{clean}.json").is_file():
            names_to_drop.add(clean)

    return names_to_drop


def _delete_arouter_metadata_names(names_to_drop: set) -> int:
    removed = 0
    meta_dir = Path(_session_meta_dir())
    for name in sorted(names_to_drop):
        for suffix in (".json", ".exit", ".exit.tmp", ".run.sh", ".boot.sh"):
            path = meta_dir / f"{name}{suffix}"
            try:
                if path.exists():
                    path.unlink()
                    removed += 1
                    print(f"🗑️  Deleted: {path}")
            except Exception as e:
                print(f"⚠️ Error deleting {path}: {e}")
    return removed


# --- Engine-agnostic resolver wrapper ---
_base_resolve_session_path = resolve_session_path

def resolve_session_path(clean: str, name_only: bool = False) -> Tuple[Optional[str], Optional[str]]:
    from sessions.reader import match_goose_session_for_arouter, get_goose_sessions
    target = (clean or "").strip()
    if not target:
        return None, None

    all_files = get_all_engine_session_files()
    if not name_only and target.isdigit():
        idx = int(target)
        if 1 <= idx <= len(all_files):
            chosen = all_files[idx - 1]
            if chosen.startswith("goose:"):
                gid = chosen.split(":", 1)[1]
                return chosen, gid
            return chosen, Path(chosen).parent.name

    if not name_only and target.lower() in ("latest", "last") and all_files:
        chosen = all_files[0]
        if chosen.startswith("goose:"):
            return chosen, chosen.split(":", 1)[1]
        return chosen, Path(chosen).parent.name

    # Check direct, yearless (e.g. 1106_7), or label-matched Goose session
    g_target = target
    if re.fullmatch(r"\d{4}_\d+", target):
        # yearless MMDD_N format: prefix current year
        current_year = datetime.datetime.now(datetime.timezone.utc).strftime("%Y")
        g_target = f"{current_year}{target}"
    g_match = match_goose_session_for_arouter(g_target) or match_goose_session_for_arouter(target)
    if g_match:
        return f"goose:{g_match['id']}", g_match["id"]
    res = _base_resolve_session_path(clean, name_only=name_only)
    if res and res[0] is not None:
        return res

    target = (clean or "").strip()
    if not target:
        return None, None

    meta_dir = Path(_session_meta_dir())
    candidate_dirs = [
        meta_dir,
        Path.home() / ".atools" / "sessions",
        Path.home() / ".cursor" / "sessions",
    ]
    for cd in candidate_dirs:
        if not cd.is_dir():
            continue
        for jf in cd.glob("*.json"):
            if jf.name == "topics.json":
                continue
            stem = jf.stem
            if stem == target or stem.startswith(target) or target.startswith(stem):
                try:
                    data = json.loads(jf.read_text(encoding="utf-8"))
                    lpath = data.get("log_file") or str(cd.parent / "logs" / f"{stem}.log")
                    if Path(lpath).is_file():
                        return str(lpath), stem
                    alt = Path.home() / ".atools" / "logs" / f"{stem}.log"
                    if alt.is_file():
                        return str(alt), stem
                except Exception:
                    pass
        log_file = cd.parent / "logs" / f"{target}.log"
        if log_file.is_file():
            return str(log_file), target

    return None, None


def get_all_engine_session_files() -> List[str]:
    """Return combined list of Cursor transcript paths and Goose virtual paths ('goose:<id>'), sorted newest first."""
    from sessions.reader import get_goose_sessions
    cursor_files = get_unique_session_files()
    items: List[Tuple[float, str]] = []
    for cf in cursor_files:
        try:
            items.append((os.path.getmtime(cf), cf))
        except Exception:
            items.append((0.0, cf))
    for gs in get_goose_sessions():
        ts = (gs.get("updated_ms") or gs.get("created_ms") or 0) / 1000.0
        items.append((ts, f"goose:{gs['id']}"))
    items.sort(key=lambda x: x[0], reverse=True)
    return [x[1] for x in items]
