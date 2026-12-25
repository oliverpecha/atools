"""Side-effect-free Stage 4 routing (actl_Design.md §6.3 + DOC-22)."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Mapping

STAGES = ("oracle", "implementer", "live", "curator", "architect", "actl")
ATTEMPT_ROLES = ("oracle", "implementer", "live", "curator")
SESSION_CAP_ACTIONS = ("grant_attempts", "escalate_owner")
HALT_REASONS = ("integrity_mismatch", "wrapper_rejected", "unsupported_cap", "architect_unavailable")
RESOLUTION_ACTIONS = (
    "resolution", "grant_attempts", "waive_mutant", "update_scope", "reopen_oracle",
    "retry_live", "escalate_owner", "abort", "resume",
)
EPOCH_ACTIONS = ("update_scope", "reopen_oracle")


@dataclass(frozen=True)
class CounterDelta:
    attempts: Mapping[str, int]
    closures_submitted: int = 0
    hard_caps_tripped: int = 0
    epoch: int = 0

    def as_dict(self) -> dict[str, Any]:
        return {
            "attempts": dict(self.attempts),
            "closures_submitted": self.closures_submitted,
            "hard_caps_tripped": self.hard_caps_tripped,
            "epoch": self.epoch,
        }


@dataclass(frozen=True)
class RouteDecision:
    trigger: str
    stage: str
    to: str
    status: str
    active_stage: str | None
    legal_actions: tuple[str, ...]
    deltas: CounterDelta
    owner_alert: bool = False
    owner_review_required: bool = False
    reason: str = ""

    @property
    def attempts_delta(self) -> Mapping[str, int]:
        return self.deltas.attempts

    @property
    def closures_submitted_delta(self) -> int:
        return self.deltas.closures_submitted

    @property
    def hard_caps_tripped_delta(self) -> int:
        return self.deltas.hard_caps_tripped

    @property
    def epoch_delta(self) -> int:
        return self.deltas.epoch


def _as_int(value: Any, default: int = 0) -> int:
    if isinstance(value, bool) or value is None:
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _map(obj: Any) -> dict[str, Any]:
    return obj if isinstance(obj, dict) else {}


def _roles(raw: Any, default: int = 0) -> dict[str, int]:
    src = _map(raw)
    return {role: _as_int(src.get(role), default) for role in ATTEMPT_ROLES}


def _delta(attempts: Mapping[str, int] | None = None, closures: int = 0, caps: int = 0, epoch: int = 0) -> CounterDelta:
    merged = {role: 0 for role in ATTEMPT_ROLES}
    if attempts:
        for role, value in attempts.items():
            if role in merged:
                merged[role] = int(value)
    return CounterDelta(MappingProxyType(merged), int(closures), int(caps), int(epoch))


def _limit(sprint: Mapping[str, Any], state: Mapping[str, Any], role: str) -> int:
    defaults = {"oracle": 3, "implementer": 2, "live": 2, "curator": 2}
    base = max(1, _as_int(_map(sprint.get("max_attempts")).get(role), defaults[role]))
    return base + _roles(state.get("grants"))[role]


def _epoch(state: Mapping[str, Any]) -> int:
    return max(1, _as_int(state.get("epoch"), 1))


def _can_open_epoch(sprint: Mapping[str, Any], state: Mapping[str, Any]) -> bool:
    return _epoch(state) < max(1, _as_int(sprint.get("max_epochs"), 3))


def _owner_triggers(sprint: Mapping[str, Any]) -> frozenset[str]:
    raw = sprint.get("owner_review_triggers") or []
    return frozenset(str(x) for x in raw) if isinstance(raw, (list, tuple)) else frozenset()


def _failing_checks(state: Mapping[str, Any]) -> list[Any]:
    checks = _map(state.get("oracle_review")).get("failing_checks", state.get("failing_checks"))
    if checks is None:
        return []
    return list(checks) if isinstance(checks, (list, tuple)) else [checks]


def _diagnostic(state: Mapping[str, Any]) -> str | None:
    for src in (state, _map(state.get("qualification")), _map(state.get("oracle_review"))):
        val = src.get("diagnostic_case") if isinstance(src, Mapping) else None
        if isinstance(val, str):
            return val
    return None


def _active(state: Mapping[str, Any], default: str | None) -> str | None:
    val = state.get("active_stage")
    return default if val is None else str(val)


def _decision(trigger: str, stage: str, to: str, status: str, active_stage: str | None,
              legal: tuple[str, ...] | list[str], deltas: CounterDelta | None = None,
              owner_alert: bool = False, owner_review: bool = False, reason: str = "") -> RouteDecision:
    return RouteDecision(trigger, stage, to, status, active_stage, tuple(legal),
                         deltas or _delta(), owner_alert, owner_review, reason)


def _strip_epoch(actions: list[str], sprint: Mapping[str, Any], state: Mapping[str, Any]) -> list[str]:
    return actions if _can_open_epoch(sprint, state) else [a for a in actions if a not in EPOCH_ACTIONS]


def _epoch_reset(state: Mapping[str, Any]) -> CounterDelta:
    used = _roles(state.get("attempts"))
    return _delta(
        {"oracle": -used["oracle"], "implementer": -used["implementer"], "live": 0, "curator": -used["curator"]},
        closures=-_as_int(state.get("closures_submitted"), 0),
        epoch=1,
    )


def _exhausted(stage: str, sprint: Mapping[str, Any], state: Mapping[str, Any]) -> RouteDecision:
    if stage == "oracle":
        actions = ["grant_attempts"] + ([] if _failing_checks(state) else ["waive_mutant"]) + ["escalate_owner"]
        return _decision("attempts_exhausted", stage, "architect", "hold", "oracle", actions,
                         reason="oracle attempts exhausted after revise_oracle")
    if stage == "implementer":
        actions = _strip_epoch(["grant_attempts", "reopen_oracle", "escalate_owner"], sprint, state)
        to = "architect" if _can_open_epoch(sprint, state) else "owner"
        return _decision("attempts_exhausted", stage, to, "hold", "implementer", actions,
                         reason="implementer attempts exhausted")
    if stage == "curator":
        return _decision("attempts_exhausted", stage, "owner", "hold", "curator",
                         ("grant_attempts", "abort"), reason="curator attempts exhausted")
    if stage == "live":
        return _live_failed(sprint, state, already=True)
    raise ValueError(f"attempts_exhausted is not defined for stage {stage!r}")


def _blocked(stage: str, sprint: Mapping[str, Any], state: Mapping[str, Any]) -> RouteDecision:
    if stage != "implementer":
        raise ValueError("blocked is only defined for stage 'implementer'")
    needed = max(1, _as_int(sprint.get("min_attempts_before_block"), 2))
    if _as_int(state.get("closures_submitted"), 0) < needed:
        return _decision("blocked", stage, "implementer", "running", "implementer", (),
                         reason="blocked claim rejected: closures_submitted < min_attempts_before_block")
    actions = _strip_epoch(["update_scope", "reopen_oracle", "grant_attempts", "escalate_owner"], sprint, state)
    to = "architect" if _can_open_epoch(sprint, state) else "owner"
    return _decision("blocked", stage, to, "hold", "implementer", actions, reason="blocked claim accepted")


def _session_cap(stage: str, state: Mapping[str, Any]) -> RouteDecision:
    role = stage if stage in ATTEMPT_ROLES else None
    deltas = _delta({role: 1} if role else None, caps=1)
    if stage in ("oracle", "implementer", "live"):
        to, active = "architect", stage
        reason = "session hard cap; legal_actions restricted (DOC-22 #5)"
    elif stage in ("architect", "curator"):
        to = "owner"
        active = "curator" if stage == "curator" else _active(state, "oracle")
        reason = "session_cap at architect or curator routes to owner"
    else:
        raise ValueError(f"session_cap is not defined for stage {stage!r}")
    return _decision("session_cap", stage, to, "hold", active, SESSION_CAP_ACTIONS, deltas, reason=reason)


def _live_failed(sprint: Mapping[str, Any], state: Mapping[str, Any], *, already: bool = False) -> RouteDecision:
    used = _roles(state.get("attempts"))["live"]
    delta_live = 0 if already else 1
    deltas = _delta({"live": delta_live})
    if used + delta_live >= _limit(sprint, state, "live"):
        actions = _strip_epoch(["grant_attempts", "retry_live", "reopen_oracle", "abort"], sprint, state)
        return _decision("live_failed", "live", "owner", "hold", "live", actions, deltas,
                         owner_alert=True, reason="live budget exhausted")
    actions = _strip_epoch(["grant_attempts", "reopen_oracle", "retry_live"], sprint, state)
    return _decision("live_failed", "live", "architect", "hold", "live", actions, deltas,
                     owner_alert=True, reason="live_failed with remaining live budget")


def _halt(stage: str, state: Mapping[str, Any]) -> RouteDecision:
    reason = state.get("halt_reason") or state.get("reason") or "halt"
    return _decision("halt", stage if stage in STAGES else "actl", "owner", "hold",
                     _active(state, None), ("resume", "abort"), reason=f"halt:{reason}")


def _lock_oracle(stage: str, state: Mapping[str, Any]) -> RouteDecision:
    if _diagnostic(state) == "none":
        return _decision("lock_oracle", stage or "oracle", "implementer", "running", "implementer", (),
                         reason="lock_oracle re-qualification passed")
    return _decision("lock_oracle", stage or "oracle", "architect", "running", "oracle",
                     ("lock_oracle", "revise_oracle"),
                     reason="lock_oracle re-qualification failed; architect_review")


def _revise_oracle(stage: str, sprint: Mapping[str, Any], state: Mapping[str, Any]) -> RouteDecision:
    if _roles(state.get("attempts"))["oracle"] < _limit(sprint, state, "oracle"):
        return _decision("revise_oracle", stage or "oracle", "oracle", "running", "oracle", (),
                         _delta({"oracle": 1}), reason="revise_oracle; dispatch challenger")
    return _exhausted("oracle", sprint, state)


def _resolution_doc(state: Mapping[str, Any], trigger: str) -> dict[str, Any]:
    raw = _map(state.get("resolution"))
    if raw:
        return raw
    if trigger in RESOLUTION_ACTIONS and trigger != "resolution":
        return {"action": trigger, "owner_countersign": state.get("owner_countersign")}
    return {}


def _resolution(trigger: str, stage: str, sprint: Mapping[str, Any], state: Mapping[str, Any]) -> RouteDecision:
    resolution = _resolution_doc(state, trigger)
    action = str(resolution.get("action") or trigger)
    active = _active(state, stage if stage in STAGES else None)
    if action in _owner_triggers(sprint) and not resolution.get("owner_countersign"):
        return _decision(trigger, stage, "owner", "hold", active, (action, "escalate_owner"),
                         owner_review=True, reason=f"{action} listed in owner_review_triggers")
    if action == "escalate_owner":
        return _decision(trigger, stage, "owner", "hold", active, ("resume", "abort"),
                         reason="architect escalate_owner")
    if action == "abort":
        return _decision(trigger, stage, "owner", "aborted", _active(state, None), (), reason="abort")
    if action == "resume":
        return _decision(trigger, stage, stage if stage in STAGES else "architect", "running", active, (),
                         reason="resume after halt")
    if action in EPOCH_ACTIONS:
        if not _can_open_epoch(sprint, state):
            return _decision(trigger, stage, "owner", "hold", active, ("grant_attempts", "escalate_owner"),
                             reason="max_epochs reached; epoch actions illegal")
        nxt = "oracle" if action == "reopen_oracle" else "implementer"
        return _decision(trigger, stage, nxt, "running", nxt, (), _epoch_reset(state),
                         reason=f"{action} opens a new epoch")
    if action == "grant_attempts":
        granted = resolution.get("attempts_granted")
        target = str(resolution.get("stage") or stage or "implementer")
        n = 0
        if isinstance(granted, dict):
            n = _as_int(granted.get("n"), 0)
            if granted.get("stage") in ATTEMPT_ROLES:
                target = str(granted["stage"])
        elif granted is not None:
            n = _as_int(granted, 0)
        if target not in ATTEMPT_ROLES:
            target = "implementer"
        return _decision(trigger, stage, target, "running", target, (),
                         reason=f"grant_attempts n={n} stage={target}")
    if action == "waive_mutant":
        if _failing_checks(state):
            return _decision(trigger, stage, "architect", "hold", "oracle",
                             ("grant_attempts", "escalate_owner"),
                             reason="waive_mutant rejected: failing_checks not empty")
        return _decision(trigger, stage, "implementer", "running", "implementer", (),
                         reason="waive_mutant accepted")
    if action == "retry_live":
        return _decision(trigger, stage, "live", "running", "live", (), reason="retry_live")
    raise ValueError(f"unsupported resolution action {action!r}")


def route(trigger: str, stage: str, sprint: Mapping[str, Any], state: Mapping[str, Any]) -> RouteDecision:
    """Pure routing function. Never mutates ``sprint`` or ``state`` and never touches disk."""
    if not isinstance(trigger, str) or not trigger:
        raise ValueError("trigger must be a non-empty string")
    if not isinstance(stage, str) or not stage:
        raise ValueError("stage must be a non-empty string")
    sprint_view = sprint if isinstance(sprint, Mapping) else {}
    state_view = state if isinstance(state, Mapping) else {}
    if trigger == "lock_oracle":
        return _lock_oracle(stage, state_view)
    if trigger == "revise_oracle":
        return _revise_oracle(stage, sprint_view, state_view)
    if trigger == "attempts_exhausted":
        return _exhausted(stage, sprint_view, state_view)
    if trigger == "blocked":
        return _blocked(stage, sprint_view, state_view)
    if trigger == "session_cap":
        return _session_cap(stage, state_view)
    if trigger == "live_failed":
        return _live_failed(sprint_view, state_view)
    if trigger == "halt":
        return _halt(stage, state_view)
    if trigger in RESOLUTION_ACTIONS:
        return _resolution(trigger, stage, sprint_view, state_view)
    raise ValueError(f"unknown trigger {trigger!r}")


def project_state(state: Mapping[str, Any], decision: RouteDecision) -> dict[str, Any]:
    """Return a deep-copied state with decision deltas and next status/stage applied."""
    nxt = deepcopy(dict(state))
    attempts = _roles(nxt.get("attempts"))
    for role, delta in decision.deltas.attempts.items():
        attempts[role] = max(0, attempts.get(role, 0) + int(delta))
    nxt["attempts"] = attempts
    nxt["closures_submitted"] = max(0, _as_int(nxt.get("closures_submitted"), 0) + decision.deltas.closures_submitted)
    nxt["hard_caps_tripped"] = max(0, _as_int(nxt.get("hard_caps_tripped"), 0) + decision.deltas.hard_caps_tripped)
    nxt["epoch"] = max(1, _epoch(nxt) + decision.deltas.epoch)
    nxt["status"] = decision.status
    nxt["active_stage"] = decision.active_stage
    return nxt
