from fleet.transports.telegram import attachments


def test_attach_allow_any_path_flag_controls_outside_workspace(tmp_path, monkeypatch):
    meta = tmp_path / "meta"
    meta.mkdir()
    work = tmp_path / "work"
    work.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("hello\n", encoding="utf-8")
    (meta / "s1.json").write_text(f'{{"cwd": "{work}"}}', encoding="utf-8")

    # Default (True): explicit .tg_attach outside workspace is allowed
    monkeypatch.delenv("ATOOLS_TG_ATTACH_ALLOW_ANY_PATH", raising=False)
    (meta / "s1.tg_attach").write_text(f"{outside}\n", encoding="utf-8")
    got_allowed = attachments.collect_turn_attachments("s1", "Here is the file.", meta_dir_fn=lambda: meta)
    assert [p.resolve() for p in got_allowed] == [outside.resolve()]

    # Flag set to False: outside workspace is blocked
    monkeypatch.setenv("ATOOLS_TG_ATTACH_ALLOW_ANY_PATH", "0")
    (meta / "s1.tg_attach").write_text(f"{outside}\n", encoding="utf-8")
    got_blocked = attachments.collect_turn_attachments("s1", "Here is the file.", meta_dir_fn=lambda: meta)
    assert got_blocked == []
