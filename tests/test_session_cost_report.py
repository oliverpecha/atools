import json
import sqlite3
from pathlib import Path
from router import session_cost_report as scr


def test_goose_catalog_flex_half_price_and_dynamic_cache_miss_table(tmp_path: Path):
    cat = tmp_path / "models_dev_api.json"
    cat.write_text(
        json.dumps(
            {
                "google": {
                    "models": {
                        "gemini-4-hydrogen": {
                            "id": "gemini-4-hydrogen",
                            "cost": {"input": 1.5, "output": 7.5, "cache_read": 0.075},
                        }
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    hdr_std = scr.format_pricing_header("google:gemini-4-hydrogen", catalog_path=cat)
    hdr_flx = scr.format_pricing_header("google_flex:gemini-4-hydrogen", catalog_path=cat)
    assert hdr_std == "$1.5/M in, $0.075/M cache, $7.5/M out"
    assert hdr_flx == "$0.75/M in, $0.0375/M cache, $3.75/M out [50% Flex]"
    db = tmp_path / "sessions.db"
    con = sqlite3.connect(db)
    con.execute(
        "CREATE TABLE sessions (id TEXT, provider_name TEXT, accumulated_input_tokens INT, "
        "accumulated_output_tokens INT, accumulated_cache_read_tokens INT, accumulated_cost REAL, "
        "model_config_json TEXT, working_dir TEXT, created_at TEXT)"
    )
    con.execute(
        "CREATE TABLE messages (id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, role TEXT, content_json TEXT, metadata_json TEXT)"
    )
    con.execute(
        "INSERT INTO sessions VALUES ('s1', 'google', 60000, 3000, 10000, 0.09825, ? , '/tmp', '2026-12-06 00:00:00')",
        (json.dumps({"model_name": "gemini-4-hydrogen"}),),
    )
    for inp, cac, out in [(10000, 0, 1000), (20000, 10000, 1000), (30000, 0, 1000)]:
        con.execute(
            "INSERT INTO messages (session_id, role, content_json, metadata_json) VALUES (?, 'assistant', '[]', ?)",
            ("s1", json.dumps({"usage": {"inputTokens": inp, "cacheReadTokens": cac, "outputTokens": out}})),
        )
    con.commit()
    con.close()
    rep = scr.analyze_goose_session("s1", "google_flex:gemini-4-hydrogen", db_path=db, catalog_path=cat)
    assert rep is not None
    assert rep["is_flex"] is True
    assert rep["effective_usd"] == round(0.09825 * 0.5, 6)
    assert rep["missed_prefix_tokens"] == 20000
    assert rep["turns"][2]["cache_Drop"] is True
    tbl = scr.render_turn_table(rep)
    assert "CACHE_MISS" in tbl
    assert "FLEX 0.5x" in tbl
    assert "SAVED" in tbl
    con2 = sqlite3.connect(db)
    con2.execute("INSERT INTO sessions VALUES ('s2', 'google', 930000, 500, 10000, 1.3845, ?, '/tmp', '2026-12-06 00:05:00')", (json.dumps({"model_name": "gemini-4-hydrogen"}),))
    for inp, cac, out in [(10000, 0, 100), (20000, 10000, 100), (300000, 0, 100), (300000, 0, 100), (300000, 0, 100)]:
        con2.execute("INSERT INTO messages (session_id, role, content_json, metadata_json) VALUES (?, 'assistant', '[]', ?)", ('s2', json.dumps({"usage": {"inputTokens": inp, "cacheReadTokens": cac, "outputTokens": out}})))
    con2.commit()
    con2.close()
    rep2 = scr.analyze_goose_session('s2', 'google_flex:gemini-4-hydrogen', db_path=db, catalog_path=cat)
    tbl2 = scr.render_turn_table(rep2)
    assert "LOSS" in tbl2
