//! Hermetic `asessions rm` (canonical artifacts, isolated Cursor roots, Goose DB).

use std::fs;
use std::path::{Path, PathBuf};
use std::time::Duration;

use rusqlite::Connection;

use crate::out::out_println;
use crate::storage::primitives::{get_sessions_root, is_legacy_flat_test_mode};

struct Plan {
    artifacts: Vec<PathBuf>,
    cursor: Vec<(String, PathBuf, u64)>,
    keys: Vec<String>,
}

pub fn delete_sessions(targets: &[String], dry_run: bool, force: bool) -> i32 {
    let plan = collect(targets);
    let goose_hit = plan.keys.iter().any(|k| goose_has(k));
    let has_work = !plan.artifacts.is_empty() || !plan.cursor.is_empty() || goose_hit;
    if !dry_run && !force {
        if has_work {
            out_println("Refusing delete without --force (non-interactive).");
            return 1;
        }
        out_println("⚠️ No matching session directories found for the specified IDs.");
        return 0;
    }
    if dry_run {
        preview(&plan);
        return 0;
    }
    delete_goose(&plan.keys);
    let mut removed = 0_i64;
    for path in &plan.artifacts {
        if remove_path(path) {
            removed += 1;
            out_println(&format!("🗑️  Deleted: {}", path.display()));
        }
    }
    let mut bytes = 0_u64;
    let mut dirs = 0_i64;
    for (_short, dir, size) in &plan.cursor {
        bytes += size;
        if remove_path(dir) {
            dirs += 1;
            out_println(&format!("🗑️  Deleted: {}", dir.display()));
        }
    }
    if removed > 0 && plan.cursor.is_empty() {
        out_println(&format!("✅ Removed {removed} session artifact(s)."));
    }
    if !plan.cursor.is_empty() {
        out_println(&format!(
            "\n✅ Cleaned {dirs} directories ({:.2} MB freed).",
            mb(bytes)
        ));
    }
    0
}

fn preview(plan: &Plan) {
    if !plan.artifacts.is_empty() {
        out_println(&format!("Artifacts to delete ({}):", plan.artifacts.len()));
        for path in &plan.artifacts {
            out_println(&format!("  {}", path.display()));
            out_println(&format!("[DRY-RUN] Would remove: {}", path.display()));
        }
    }
    if plan.cursor.is_empty() && plan.artifacts.is_empty() {
        out_println("⚠️ No matching session directories found for the specified IDs.");
        return;
    }
    if !plan.cursor.is_empty() {
        let bytes: u64 = plan.cursor.iter().map(|(_, _, n)| n).sum();
        out_println(&format!(
            "\nFound {} directories across session target(s):",
            plan.cursor.len()
        ));
        for (short, dir, size) in &plan.cursor {
            out_println(&format!("  [{short}] {} ({:.1} KB)", dir.display(), *size as f64 / 1024.0));
        }
        out_println(&format!("\nTotal reclaimable space: {:.2} MB", mb(bytes)));
        out_println("\n[DRY RUN] No directories were deleted.");
    }
}

fn mb(bytes: u64) -> f64 {
    bytes as f64 / (1024.0 * 1024.0)
}

fn collect(targets: &[String]) -> Plan {
    let mut artifacts = Vec::new();
    let mut keys = Vec::new();
    for t in targets {
        let clean = t.trim();
        if !clean.is_empty() && !keys.iter().any(|k: &String| k == clean) {
            keys.push(clean.to_string());
        }
    }
    if !is_legacy_flat_test_mode() {
        if let Ok(root) = get_sessions_root() {
            if root.is_dir() {
                if let Ok(rd) = fs::read_dir(&root) {
                    let mut ents: Vec<_> = rd.flatten().collect();
                    ents.sort_by_key(|e| e.file_name());
                    for ent in ents {
                        let path = ent.path();
                        let Ok(meta) = fs::symlink_metadata(&path) else { continue };
                        if meta.file_type().is_symlink() || !meta.is_dir() {
                            continue;
                        }
                        let name = ent.file_name().to_string_lossy().into_owned();
                        let (sid, label, extra) = meta_ids(&path.join("meta.json"), &name);
                        if targets.iter().any(|t| id_hit(t, &name, &sid, &label, &extra)) {
                            push_unique(&mut artifacts, path);
                            for item in [label, sid].into_iter().chain(extra) {
                                if !item.is_empty() {
                                    push_key(&mut keys, item);
                                }
                            }
                        }
                    }
                }
            }
        }
    }
    for key in keys.clone() {
        for dir in legacy_dirs() {
            if !dir.is_dir() {
                continue;
            }
            if let Ok(rd) = fs::read_dir(&dir) {
                for ent in rd.flatten() {
                    let name = ent.file_name().to_string_lossy().into_owned();
                    if matches!(name.as_str(), "topics.json" | "arouter-fleet.topics.json" | "tg_ephemeral.json") {
                        continue;
                    }
                    if name.starts_with(&key) {
                        push_unique(&mut artifacts, ent.path());
                    }
                }
            }
        }
    }
    let mut cursor = Vec::new();
    for key in &keys {
        let short: String = key.chars().take(8).collect();
        if short.is_empty() {
            continue;
        }
        for root in cursor_roots() {
            collect_cursor(&root.join("projects"), &short, 4, &mut cursor);
            collect_cursor(&root.join("chats"), &short, 3, &mut cursor);
        }
    }
    Plan { artifacts, cursor, keys }
}

fn id_hit(target: &str, dir_name: &str, sid: &str, label: &str, extra: &[String]) -> bool {
    let ct = target.trim();
    if ct.is_empty() {
        return false;
    }
    ct == dir_name
        || ct == sid
        || ct == label
        || extra.iter().any(|e| e == ct)
        || dir_name.starts_with(ct)
        || (!sid.is_empty() && sid.starts_with(ct))
}

fn meta_ids(path: &Path, dir_name: &str) -> (String, String, Vec<String>) {
    let mut extra = Vec::new();
    let Ok(raw) = fs::read_to_string(path) else {
        return (dir_name.to_string(), String::new(), extra);
    };
    let Ok(serde_json::Value::Object(obj)) = serde_json::from_str::<serde_json::Value>(&raw) else {
        return (dir_name.to_string(), String::new(), extra);
    };
    let pick = |k: &str| obj.get(k).and_then(|v| v.as_str()).unwrap_or("").trim().to_string();
    let sid = {
        let id = pick("id");
        if id.is_empty() { dir_name.to_string() } else { id }
    };
    let label = {
        let l = pick("label");
        if l.is_empty() { pick("session") } else { l }
    };
    for key in ["engine_session_id", "session_id", "chat_id"] {
        let v = pick(key);
        if !v.is_empty() {
            extra.push(v);
        }
    }
    (sid, label, extra)
}

fn legacy_dirs() -> Vec<PathBuf> {
    if let Ok(dir) = std::env::var("ATOOLS_SESSION_DIR") {
        let t = dir.trim();
        if !t.is_empty() {
            return vec![PathBuf::from(t)];
        }
    }
    if let Ok(custom) = std::env::var("ATOOLS_LEGACY_META_DIRS") {
        let t = custom.trim();
        if !t.is_empty() {
            return std::env::split_paths(t).collect();
        }
    }
    Vec::new()
}

fn cursor_roots() -> Vec<PathBuf> {
    if let Ok(raw) = std::env::var("ATOOLS_CURSOR_HOME") {
        let t = raw.trim();
        if !t.is_empty() {
            return vec![PathBuf::from(t)];
        }
    }
    let home = std::env::var("HOME").unwrap_or_default();
    let norm = home.trim().trim_end_matches('/').to_string();
    if norm.is_empty() {
        return Vec::new();
    }
    vec![PathBuf::from(norm).join(".cursor")]
}

fn collect_cursor(root: &Path, short: &str, depth: usize, out: &mut Vec<(String, PathBuf, u64)>) {
    if depth == 0 || !root.is_dir() {
        return;
    }
    let Ok(rd) = fs::read_dir(root) else { return };
    for ent in rd.flatten() {
        let path = ent.path();
        let name = ent.file_name().to_string_lossy().into_owned();
        if name.contains(short) && path.is_dir() {
            let size = dir_bytes(&path);
            if out.iter().all(|(_, p, _)| p != &path) {
                out.push((short.to_string(), path, size));
            }
        } else if path.is_dir() {
            collect_cursor(&path, short, depth - 1, out);
        }
    }
}

fn dir_bytes(path: &Path) -> u64 {
    let mut total = 0_u64;
    let Ok(rd) = fs::read_dir(path) else { return 0 };
    for ent in rd.flatten() {
        let p = ent.path();
        if p.is_dir() {
            total = total.saturating_add(dir_bytes(&p));
        } else if let Ok(meta) = fs::metadata(&p) {
            total = total.saturating_add(meta.len());
        }
    }
    total
}

fn goose_dbs() -> Vec<PathBuf> {
    if let Ok(custom) = std::env::var("GOOSE_SESSIONS_DB") {
        let t = custom.trim();
        if !t.is_empty() {
            return vec![PathBuf::from(t)];
        }
    }
    let home = std::env::var("HOME").unwrap_or_default();
    let norm = home.trim().trim_end_matches('/').to_string();
    let isolated = !norm.is_empty() && norm != "/root";
    let mut out = Vec::new();
    if let Ok(xdg) = std::env::var("XDG_DATA_HOME") {
        let t = xdg.trim();
        if !t.is_empty() {
            out.push(PathBuf::from(t).join("goose/sessions/sessions.db"));
        }
    }
    if !norm.is_empty() {
        out.push(PathBuf::from(&norm).join(".local/share/goose/sessions/sessions.db"));
        out.push(PathBuf::from(&norm).join(".local/share/goose/sessions.db"));
    }
    if !isolated {
        out.push(PathBuf::from("/root/.local/share/goose/sessions/sessions.db"));
        out.push(PathBuf::from("/root/.local/share/goose/sessions.db"));
    }
    out
}

fn each_db(mut body: impl FnMut(&Connection)) {
    for db in goose_dbs() {
        if !db.is_file() {
            continue;
        }
        let Ok(conn) = Connection::open(&db) else { continue };
        let _ = conn.busy_timeout(Duration::from_millis(5000));
        body(&conn);
    }
}

fn goose_has(key: &str) -> bool {
    let mut found = false;
    each_db(|conn| {
        if found {
            return;
        }
        let Ok(mut stmt) = conn.prepare("SELECT 1 FROM sessions WHERE id = ?1 OR name = ?1 LIMIT 1") else {
            return;
        };
        if stmt.query_row([key], |_| Ok(())).is_ok() {
            found = true;
        }
    });
    found
}

fn delete_goose(keys: &[String]) {
    each_db(|conn| {
        for key in keys {
            let _ = conn.execute("DELETE FROM sessions WHERE id = ?1 OR name = ?1", [key]);
            let _ = conn.execute("DELETE FROM messages WHERE session_id = ?1", [key]);
        }
    });
}

fn push_unique(out: &mut Vec<PathBuf>, path: PathBuf) {
    if out.iter().all(|p| p != &path) {
        out.push(path);
    }
}

fn push_key(keys: &mut Vec<String>, key: String) {
    if !keys.iter().any(|k| k == &key) {
        keys.push(key);
    }
}

fn remove_path(path: &Path) -> bool {
    let Ok(meta) = fs::symlink_metadata(path) else { return false };
    let res = if meta.file_type().is_symlink() || meta.is_file() {
        fs::remove_file(path)
    } else if meta.is_dir() {
        fs::remove_dir_all(path)
    } else {
        return false;
    };
    res.is_ok()
}
