"""Phase 3a unit tests for fleet core domain contracts."""

from __future__ import annotations

import dataclasses
import pytest

from router.fleet.core.contracts import FleetCommand, FleetEvent


def test_fleet_event_and_command_are_immutable():
    ev = FleetEvent(kind="turn_ready", session="demo", sha="abc123", text="done")
    assert ev.kind == "turn_ready"
    assert ev.session == "demo"
    assert ev.telemetry == {}

    cmd = FleetCommand(kind="kill_session", session="demo", thread_id=42)
    assert cmd.kind == "kill_session"
    assert cmd.thread_id == 42

    with pytest.raises(dataclasses.FrozenInstanceError):
        ev.session = "other"  # type: ignore[misc]
    with pytest.raises(dataclasses.FrozenInstanceError):
        cmd.kind = "list_sessions"  # type: ignore[misc]
