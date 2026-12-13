from __future__ import annotations

from router.engines import pane as pane_mod


GROK_2021_UNIFIED_MODAL = """\
  /tmp/uat-grok-perm-PLIRaU                                               14k / 256k │ [Dashboard]
     ❯ Run shell command: echo grok_perm_ok > probe.txt && cat probe.txt                 7:40 PM
     ◆ Running write probe.txt and print contents
  ┃
  ┃  ›  Write probe.txt and print contents
  ┃  │ echo grok_perm_ok > probe.txt && cat probe.txt
  ┃  → narrow scope
  ┃
  ┃  2 (●) Yes, proceed
  ┃  3 (○) No, reject (type to add feedback)
  ┃  4 (○) Never allow: echo
  ┃    (○) Yes, and don't ask again for anything (always-approve mode)
  ┃
  2/4:select  │  Tab:next option  │  →:scope  │  Ctrl+c:cancel  │  Esc:scrollback        [unified]
"""


def test_grok_2021_unified_radio_modal_detected_with_command_snippet() -> None:
    assert pane_mod._followup_composer_visible(GROK_2021_UNIFIED_MODAL) is False
    assert pane_mod._approval_overlay_live(GROK_2021_UNIFIED_MODAL) is True
    snippet = pane_mod._approval_snippet(GROK_2021_UNIFIED_MODAL)
    assert "echo grok_perm_ok > probe.txt" in snippet
    assert "Yes, proceed" in snippet
