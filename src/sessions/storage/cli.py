from __future__ import annotations

import argparse
import datetime
import glob
import json
import os
import re
import shutil
import sqlite3
import stat
import sys
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import core.config as core_cfg

from sessions.storage.canonical import (
    get_or_create_canonical_session_for_spawn,
    list_canonical_sessions,
    read_canonical_metadata,
    record_canonical_exit,
    write_canonical_metadata,
)
from sessions.storage.primitives import (
    _scrub_sensitive_text,
    atomic_write_text,
    parse_utc_to_epoch,
    resolve_canonical_dir,
    utc_now_iso,
)
from sessions.storage.transcripts import (
    export_goose_sqlite_to_transcript_jsonl,
    sync_session_transcript_artifact,
)

def _storage_facade():
    mod = sys.modules.get("sessions.storage")
    if mod is None:
        import sessions.storage as mod
    return mod


def _cli_main(argv: Optional[List[str]] = None) -> int:
    if argv is None:
        argv = sys.argv[1:]
    parser = argparse.ArgumentParser(prog="python3 -m sessions.storage")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_init = sub.add_parser("init-session")
    p_init.add_argument("--label", required=True)
    p_init.add_argument("--engine", default="goose")
    p_init.add_argument("--tier", default="")
    p_init.add_argument("--model", default="gemini-3.8-flash")
    p_init.add_argument("--cwd", default="")
    p_init.add_argument("--canonical-id", default="")
    p_init.add_argument("--parent-id", default="")
    p_init.add_argument("--engine-session-id", default="")
    p_init.add_argument("--resume", action="store_true")

    p_bind = sub.add_parser("bind-native-id")
    p_bind.add_argument("--canonical-id", required=True)
    p_bind.add_argument("--engine-session-id", required=True)
    p_bind.add_argument("--db-path", default="")

    p_poll = sub.add_parser("poll-l1-native-id")
    p_poll.add_argument("--canonical-id", required=True)
    p_poll.add_argument("--db-path", required=True)
    p_poll.add_argument("--cwd", required=True)
    p_poll.add_argument("--spawn-epoch", required=True, type=float)
    p_poll.add_argument("--explicit-sid", default="")

    p_vbound = sub.add_parser("verify-native-bound")
    p_vbound.add_argument("--canonical-id", required=True)

    p_bincomp = sub.add_parser("record-binding-incomplete")
    p_bincomp.add_argument("--canonical-id", required=True)
    p_bincomp.add_argument("--exit-code", type=int, default=78)

    p_pod = sub.add_parser("resolve-pod-sid")
    p_pod.add_argument("--db-path", required=True)
    p_pod.add_argument("--label", required=True)
    p_pod.add_argument("--explicit-sid", default="")
    p_pod.add_argument("--canonical-id", default="")

    p_l2 = sub.add_parser("publish-l2")
    p_l2.add_argument("--canonical-id", required=True)
    p_l2.add_argument("--label", required=True)
    p_l2.add_argument("--runner-exit", required=True, type=int)
    p_l2.add_argument("--verifier-exit", required=True, type=int)
    p_l2.add_argument("--final-exit", required=True, type=int)
    p_l2.add_argument("--digest-file", required=True)
    p_l2.add_argument("--runner-log", required=True)
    p_l2.add_argument("--verify-log", required=True)
    p_l2.add_argument("--pod-db", default="")
    p_l2.add_argument("--allow-mock-unmapped", action="store_true")

    p_exit = sub.add_parser("record-exit")
    p_exit.add_argument("--canonical-id", required=True)
    p_exit.add_argument("--exit-code", required=True, type=int)

    args = parser.parse_args(argv)

    if args.cmd == "init-session":
        cwd = args.cwd or os.getcwd()
        extra: Dict[str, Any] = {}
        if args.canonical_id:
            extra["canonical_id"] = args.canonical_id
        if args.parent_id:
            extra["parent_id"] = args.parent_id
        if args.engine_session_id:
            extra["engine_session_id"] = args.engine_session_id
        cid, sdir, _meta = _storage_facade().get_or_create_canonical_session_for_spawn(
            session_name=args.label,
            tier=args.tier,
            model=args.model,
            engine=args.engine,
            cwd=cwd,
            keep_log=bool(args.resume),
            extra=extra,
        )
        clog = sdir / "console.log"
        if not clog.exists():
            atomic_write_text(clog, "", mode=0o600)
        print(cid)
        return 0

    if args.cmd == "bind-native-id":
        sdir = _storage_facade().resolve_canonical_dir(args.canonical_id, create=False)
        meta = _storage_facade().read_canonical_metadata(sdir, strict=False)
        meta["engine_session_id"] = args.engine_session_id
        meta["chat_id"] = args.engine_session_id
        meta["session_id"] = args.engine_session_id
        meta["updated_at"] = utc_now_iso()
        meta.setdefault("artifacts", {})["binding_state"] = "verified"
        if args.db_path and Path(args.db_path).is_file():
            _storage_facade().export_goose_sqlite_to_transcript_jsonl(
                Path(args.db_path),
                args.engine_session_id,
                sdir / "transcript.jsonl",
                canonical_id=args.canonical_id,
                provenance_source=args.db_path,
            )
            meta["artifacts"]["transcript_state"] = "exported"
            meta["artifacts"]["transcript_source"] = f"sqlite://{args.db_path}#session_id={args.engine_session_id}"
        _storage_facade().write_canonical_metadata(args.canonical_id, meta)
        return 0

    if args.cmd == "verify-native-bound":
        try:
            meta = _storage_facade().read_canonical_metadata(args.canonical_id, strict=False)
        except Exception:
            return 1
        nid = str(meta.get("engine_session_id") or "").strip()
        if nid and nid != args.canonical_id:
            print(nid)
            return 0
        return 1

    if args.cmd == "record-binding-incomplete":
        _storage_facade().record_canonical_exit(
            args.canonical_id,
            args.exit_code,
            status="failed",
            overwrite=True,
            extra_updates={
                "artifacts": {
                    "binding_state": "failed_unverified",
                    "transcript_state": "unavailable_unverified_binding",
                }
            },
        )
        return 0

    if args.cmd == "poll-l1-native-id":
        dbp = Path(args.db_path)
        if not dbp.is_file() or not os.access(dbp, os.R_OK):
            return 1
        try:
            conn = sqlite3.connect(f"file:{dbp}?mode=ro", uri=True, timeout=1.0)
            if args.explicit_sid:
                row = conn.execute("SELECT id FROM sessions WHERE id = ? LIMIT 1", (args.explicit_sid,)).fetchone()
                conn.close()
                if row and row[0]:
                    _cli_main([
                        "bind-native-id",
                        "--canonical-id", args.canonical_id,
                        "--engine-session-id", str(row[0]),
                        "--db-path", str(dbp),
                    ])
                    print(row[0])
                    return 0
                return 2
            exact_rows = conn.execute(
                "SELECT id FROM sessions WHERE name = ? OR id = ?",
                (args.canonical_id, args.canonical_id),
            ).fetchall()
            if len(exact_rows) == 1 and exact_rows[0][0]:
                conn.close()
                gid = str(exact_rows[0][0])
                _cli_main([
                    "bind-native-id",
                    "--canonical-id", args.canonical_id,
                    "--engine-session-id", gid,
                    "--db-path", str(dbp),
                ])
                print(gid)
                return 0
            other_sessions = [
                s for s in _storage_facade().list_canonical_sessions()
                if s.get("id") != args.canonical_id
            ]
            already_bound = {
                str(s.get("engine_session_id") or "")
                for s in other_sessions
                if s.get("engine_session_id")
            }
            other_names = {
                str(s.get("id") or "") for s in other_sessions if s.get("id")
            } | {
                str(s.get("label") or "") for s in other_sessions if s.get("label")
            }
            rows = conn.execute(
                "SELECT id, name, created_at FROM sessions WHERE session_type = 'user' AND working_dir = ? ORDER BY created_at DESC LIMIT 10",
                (args.cwd,),
            ).fetchall()
            conn.close()
            candidates: List[str] = []
            for r_id, r_name, c_at in rows:
                sid_s = str(r_id or "")
                nm_s = str(r_name or "").strip()
                if not sid_s or sid_s in already_bound:
                    continue
                if nm_s and (nm_s in other_names or (re.fullmatch(r"[0-9a-f]{32}", nm_s) and nm_s != args.canonical_id)):
                    continue
                c_ts = parse_utc_to_epoch(c_at)
                if c_ts is not None and (args.spawn_epoch - 2.0) <= c_ts <= (args.spawn_epoch + 30.0):
                    candidates.append(sid_s)
            if len(candidates) == 1:
                _cli_main([
                    "bind-native-id",
                    "--canonical-id", args.canonical_id,
                    "--engine-session-id", candidates[0],
                    "--db-path", str(dbp),
                ])
                print(candidates[0])
                return 0
            if len(candidates) > 1:
                return 3
        except Exception:
            return 1
        return 1

    if args.cmd == "resolve-pod-sid":
        dbp = Path(args.db_path)
        if not dbp.is_file() or not os.access(dbp, os.R_OK):
            return 1
        explicit = (args.explicit_sid or "").strip()
        if not explicit and args.canonical_id:
            try:
                cmeta = _storage_facade().read_canonical_metadata(args.canonical_id, strict=False)
                explicit = str(cmeta.get("engine_session_id") or "").strip()
                if explicit == args.canonical_id:
                    explicit = ""
            except Exception:
                explicit = ""
        try:
            conn = sqlite3.connect(f"file:{dbp}?mode=ro", uri=True, timeout=1.0)
            if explicit and explicit != args.label:
                row = conn.execute(
                    "SELECT id FROM sessions WHERE id = ? LIMIT 1",
                    (explicit,),
                ).fetchone()
                conn.close()
                if row and row[0]:
                    print(row[0])
                    return 0
                return 2
            if args.canonical_id:
                rows_cid = conn.execute(
                    "SELECT id FROM sessions WHERE id = ? OR name = ?",
                    (args.canonical_id, args.canonical_id),
                ).fetchall()
                if len(rows_cid) == 1 and rows_cid[0][0]:
                    conn.close()
                    print(rows_cid[0][0])
                    return 0
                if len(rows_cid) > 1:
                    conn.close()
                    return 3
            rows = conn.execute(
                "SELECT id FROM sessions WHERE id = ? OR name = ?",
                (args.label, args.label),
            ).fetchall()
            conn.close()
            if len(rows) == 1 and rows[0][0]:
                print(rows[0][0])
                return 0
            if len(rows) > 1:
                return 3
            return 1
        except Exception:
            return 1

    if args.cmd == "publish-l2":
        sdir = _storage_facade().resolve_canonical_dir(args.canonical_id, create=True)
        dfile = Path(args.digest_file)
        rlog = Path(args.runner_log)
        vlog = Path(args.verify_log)

        missing_inputs: List[str] = []
        if not dfile.is_file() or dfile.is_symlink() or dfile.stat().st_size == 0:
            missing_inputs.append(f"digest_file:{dfile}")
        if not rlog.is_file() or rlog.is_symlink():
            missing_inputs.append(f"runner_log:{rlog}")

        if dfile.is_file() and not dfile.is_symlink():
            atomic_write_text(sdir / "digest.txt", _scrub_sensitive_text(dfile.read_text(encoding="utf-8", errors="replace")), mode=0o600)
        combined = ""
        if rlog.is_file() and not rlog.is_symlink():
            combined = _scrub_sensitive_text(rlog.read_text(encoding="utf-8", errors="replace"))
        if vlog.is_file() and not vlog.is_symlink() and vlog.stat().st_size > 0:
            combined += "\n--- VERIFIER LOG ---\n" + _scrub_sensitive_text(vlog.read_text(encoding="utf-8", errors="replace"))
        if combined or rlog.is_file():
            atomic_write_text(sdir / "authoritative.log", combined, mode=0o600)
        clog = sdir / "console.log"
        if not clog.exists():
            atomic_write_text(clog, combined, mode=0o600)

        existing = _storage_facade().read_canonical_metadata(sdir, strict=False) if (sdir / "meta.json").is_file() else {}
        native_sid = str(existing.get("engine_session_id") or "").strip() or None
        if native_sid == args.canonical_id:
            native_sid = None

        tx_state = "unavailable_in_sqlite"
        tx_src = args.pod_db or None
        if args.pod_db and Path(args.pod_db).is_file():
            try:
                conn = sqlite3.connect(f"file:{args.pod_db}?mode=ro", uri=True, timeout=1.0)
                if native_sid:
                    row = conn.execute("SELECT id FROM sessions WHERE id = ? LIMIT 1", (native_sid,)).fetchone()
                    if not row:
                        native_sid = None
                if not native_sid:
                    rows = conn.execute(
                        "SELECT id FROM sessions WHERE name = ? OR id = ?",
                        (args.canonical_id, args.canonical_id),
                    ).fetchall()
                    if not rows:
                        rows_lbl = conn.execute(
                            "SELECT id FROM sessions WHERE name = ? OR id = ?",
                            (args.label, args.label),
                        ).fetchall()
                        if len(rows_lbl) == 1:
                            rows = rows_lbl
                    if len(rows) == 1 and rows[0][0]:
                        native_sid = str(rows[0][0])
                conn.close()
                if native_sid:
                    if _storage_facade().export_goose_sqlite_to_transcript_jsonl(
                        Path(args.pod_db),
                        native_sid,
                        sdir / "transcript.jsonl",
                        canonical_id=args.canonical_id,
                        provenance_source=args.pod_db,
                    ):
                        tx_state = "exported"
                        tx_src = f"sqlite://{args.pod_db}#session_id={native_sid}"
            except Exception:
                pass

        pub_incomplete = bool(missing_inputs) or (args.runner_exit == 0 and not native_sid and not args.allow_mock_unmapped)
        pub_state = "incomplete_missing_evidence_or_native_id" if pub_incomplete else "verified"

        extra_updates: Dict[str, Any] = {
            "runner_exit": args.runner_exit,
            "verifier_exit": args.verifier_exit,
            "artifacts": {
                "authoritative_log": str(sdir / "authoritative.log"),
                "digest_txt": str(sdir / "digest.txt"),
                "pod_db": args.pod_db or None,
                "transcript_state": tx_state,
                "transcript_source": tx_src,
                "publication_state": pub_state,
            },
        }
        if missing_inputs:
            extra_updates["artifacts"]["missing_inputs"] = missing_inputs
        if native_sid:
            extra_updates["engine_session_id"] = native_sid
            extra_updates["chat_id"] = native_sid
            extra_updates["session_id"] = native_sid

        if pub_incomplete:
            fail_ec = args.final_exit if args.final_exit != 0 else 78
            _storage_facade().record_canonical_exit(
                args.canonical_id,
                fail_ec,
                status="failed",
                overwrite=True,
                extra_updates=extra_updates,
            )
            return 78

        _storage_facade().record_canonical_exit(
            args.canonical_id,
            args.final_exit,
            overwrite=True,
            extra_updates=extra_updates,
        )
        return 0

    if args.cmd == "record-exit":
        _storage_facade().record_canonical_exit(args.canonical_id, args.exit_code, overwrite=True)
        _storage_facade().sync_session_transcript_artifact(args.canonical_id)
        return 0

    return 1
