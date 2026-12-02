import json

from fleet.transports.telegram import api
from fleet.transports.telegram.taxonomy import (
    CATEGORY_POLICIES,
    MessageCategory,
    policy_for,
    resolve_category,
)


def test_all_seven_categories_have_policies():
    assert len(MessageCategory) == 7
    assert set(CATEGORY_POLICIES.keys()) == set(MessageCategory)
    assert policy_for(MessageCategory.TRANSCRIPT).track_in_tg_msgs is True
    assert policy_for(MessageCategory.COGNITION).track_in_tg_msgs is True
    assert policy_for(MessageCategory.ERROR_APPROVAL).persistence == "persistent_editable"
    assert policy_for(MessageCategory.LIFECYCLE_CONTROLS).ephemeral_kind == "countdown"
    assert policy_for(MessageCategory.SESSION_PANEL).default_ttl_s == 40.0
    assert policy_for(MessageCategory.MICRO_SIGNAL).track_in_tg_msgs is False
    assert policy_for(MessageCategory.TOPIC_MUTATION).persistence == "stateful"


def test_resolve_category_from_modes_explicit_and_methods():
    assert resolve_category("user_turn") == MessageCategory.TRANSCRIPT
    assert resolve_category("thought") == MessageCategory.COGNITION
    assert resolve_category("approval") == MessageCategory.ERROR_APPROVAL
    assert resolve_category("question") == MessageCategory.ERROR_APPROVAL
    assert resolve_category("spawn") == MessageCategory.LIFECYCLE_CONTROLS
    assert resolve_category("ps") == MessageCategory.SESSION_PANEL
    assert resolve_category("system", explicit="session_panel") == MessageCategory.SESSION_PANEL
    assert resolve_category(method="setMessageReaction") == MessageCategory.MICRO_SIGNAL
    assert resolve_category(method="createForumTopic") == MessageCategory.TOPIC_MUTATION


def test_send_telegram_honors_category_ttl_and_tracking():
    remembered = []
    scheduled = []

    def fake_post(url, body, headers, timeout=8.0):
        return json.dumps({"ok": True, "result": {"message_id": 555}}).encode("utf-8")

    mid = api.send_telegram(
        "arouter-fleet",
        "-",
        "Sessions panel",
        extra={"mode": "system", "category": "session_panel"},
        cfg_loader=lambda: {"telegram": {"bot_token": "tok", "chat_id": "-1001"}},
        creds_fn=api.telegram_creds,
        transmit_allowed_fn=lambda s: True,
        get_or_create_topic_fn=lambda s, cfg=None: 10,
        notify_fail_fn=lambda m: None,
        strip_legacy_fn=lambda s: s,
        chunk_text_fn=lambda s, max_chars=3600: [s],
        build_keyboard_fn=lambda *a, **k: [],
        format_turn_fn=lambda c, f, header="": c,
        md_to_html_fn=lambda s: s,
        utf16_len_fn=len,
        post_fn=fake_post,
        message_id_fn=api.telegram_message_id,
        remember_topic_message_fn=lambda s, m, thread_id=None: remembered.append((s, m, thread_id)),
        acknowledge_fn=lambda *a, **k: None,
        schedule_delete_fn=lambda m, ttl, kind="panel": scheduled.append((m, ttl, kind)),
    )

    assert mid == 555
    assert remembered == [("arouter-fleet", 555, None)]
    assert scheduled == [(555, 40.0, "panel")]


def test_notify_send_telegram_wires_schedule_delete_for_countdowns(monkeypatch):
    from fleet import notify

    scheduled = []
    monkeypatch.setattr(notify, "_load_notify_cfg", lambda: {"telegram": {"bot_token": "tok", "chat_id": "-1001"}})
    monkeypatch.setattr(notify, "telegram_transmit_allowed", lambda s: True)
    monkeypatch.setattr(notify, "get_or_create_forum_topic", lambda s, cfg=None: 77)
    monkeypatch.setattr(notify, "remember_topic_message", lambda *a, **k: None)
    monkeypatch.setattr(
        notify,
        "_post",
        lambda url, body, headers, timeout=8.0: json.dumps({"ok": True, "result": {"message_id": 888}}).encode("utf-8"),
    )
    monkeypatch.setattr(
        notify,
        "schedule_telegram_message_delete",
        lambda mid, delay, kind="panel", now=None: scheduled.append((mid, delay, kind)),
    )

    mid = notify.send_telegram(
        "demo-sess",
        "abc12345",
        "Letting go in 8s",
        extra={"mode": "status", "category": "lifecycle_controls", "ttl_s": 8.0},
    )
    assert mid == 888
    assert scheduled == [(888, 8.0, "countdown")]


def test_begin_let_go_and_kill_attach_countdown_ttl(monkeypatch):
    from fleet import notify

    captured = []
    monkeypatch.setattr(notify, "get_topic_record", lambda s: {"state": "closed", "sha": "abc12345"})
    monkeypatch.setattr(notify, "upsert_topic_record", lambda *a, **k: {})
    monkeypatch.setattr(notify, "mark_session_killed", lambda s: None)
    monkeypatch.setattr(notify, "update_forum_topic_status", lambda *a, **k: True)
    monkeypatch.setattr(
        notify,
        "send_telegram",
        lambda sess, sha, text, extra=None: captured.append((sess, extra)) or 901,
    )

    assert notify.begin_telegram_let_go("demo-letgo", sha="abc12345") is True
    assert notify.begin_telegram_kill("demo-kill", sha="abc12345") is True
    assert captured[0][1]["category"] == "lifecycle_controls"
    assert "ttl_s" not in captured[0][1]
    assert captured[1][1]["category"] == "lifecycle_controls"
    assert "ttl_s" not in captured[1][1]


def test_invalid_explicit_category_raises():
    import pytest

    with pytest.raises(ValueError, match="Unknown Telegram MessageCategory"):
        resolve_category("system", explicit="not_a_real_category")


def test_static_ast_all_fleet_send_telegram_calls_use_valid_taxonomy():
    import ast
    from pathlib import Path
    from fleet.transports.telegram.taxonomy import _MODE_TO_CATEGORY

    valid_cats = {c.value for c in MessageCategory}
    valid_modes = set(_MODE_TO_CATEGORY.keys())
    violations = []

    for py_file in sorted(Path("src/fleet").rglob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            fn_name = ""
            if isinstance(node.func, ast.Name):
                fn_name = node.func.id
            elif isinstance(node.func, ast.Attribute):
                fn_name = node.func.attr
            if fn_name not in ("send_telegram", "_send_telegram"):
                continue
            for kw in node.keywords:
                if kw.arg != "extra" or not isinstance(kw.value, ast.Dict):
                    continue
                for k_node, v_node in zip(kw.value.keys, kw.value.values):
                    if not (isinstance(k_node, ast.Constant) and isinstance(k_node.value, str)):
                        continue
                    if k_node.value == "category" and isinstance(v_node, ast.Constant) and isinstance(v_node.value, str):
                        if v_node.value not in valid_cats:
                            violations.append(f"{py_file}:{node.lineno} invalid category={v_node.value!r}")
                    if k_node.value == "mode" and isinstance(v_node, ast.Constant) and isinstance(v_node.value, str):
                        if v_node.value not in valid_modes:
                            violations.append(f"{py_file}:{node.lineno} unknown mode={v_node.value!r}")

    assert violations == [], f"Taxonomy violations found: {violations}"
