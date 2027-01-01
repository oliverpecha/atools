"""clinical.agraph typed domain skeleton."""
from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional, TypedDict

GRAPH_ID = "clinical.agraph"
SCHEMA_VER = 1

EncounterStatus = Literal["planned", "in_progress", "finished", "cancelled"]
ObservationStatus = Literal["preliminary", "final", "amended"]


class ClinicalPatient(TypedDict):
    patient_id: str
    display_name: str
    birth_date: Optional[str]


class ClinicalEncounter(TypedDict):
    encounter_id: str
    patient_id: str
    status: EncounterStatus
    reason: Optional[str]


class ClinicalObservation(TypedDict):
    observation_id: str
    encounter_id: str
    code: str
    value: str
    status: ObservationStatus


class ClinicalDomainState(TypedDict):
    schema_ver: int
    patient: Optional[ClinicalPatient]
    encounters: List[ClinicalEncounter]
    observations: List[ClinicalObservation]


DOMAIN_SCHEMA: Dict[str, Any] = {
    "id": GRAPH_ID,
    "schema_ver": SCHEMA_VER,
    "title": "clinical.agraph",
    "type": "object",
    "required": ["schema_ver", "encounters", "observations"],
    "properties": {
        "schema_ver": {"type": "integer", "const": SCHEMA_VER},
        "patient": {
            "type": ["object", "null"],
            "required": ["patient_id", "display_name"],
            "properties": {
                "patient_id": {"type": "string"},
                "display_name": {"type": "string"},
                "birth_date": {"type": ["string", "null"]},
            },
        },
        "encounters": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["encounter_id", "patient_id", "status"],
                "properties": {
                    "encounter_id": {"type": "string"},
                    "patient_id": {"type": "string"},
                    "status": {
                        "type": "string",
                        "enum": ["planned", "in_progress", "finished", "cancelled"],
                    },
                    "reason": {"type": ["string", "null"]},
                },
            },
        },
        "observations": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["observation_id", "encounter_id", "code", "value", "status"],
                "properties": {
                    "observation_id": {"type": "string"},
                    "encounter_id": {"type": "string"},
                    "code": {"type": "string"},
                    "value": {"type": "string"},
                    "status": {
                        "type": "string",
                        "enum": ["preliminary", "final", "amended"],
                    },
                },
            },
        },
    },
}


def empty_state() -> ClinicalDomainState:
    return {
        "schema_ver": SCHEMA_VER,
        "patient": None,
        "encounters": [],
        "observations": [],
    }


__all__ = [
    "GRAPH_ID",
    "SCHEMA_VER",
    "ClinicalPatient",
    "ClinicalEncounter",
    "ClinicalObservation",
    "ClinicalDomainState",
    "DOMAIN_SCHEMA",
    "empty_state",
]
