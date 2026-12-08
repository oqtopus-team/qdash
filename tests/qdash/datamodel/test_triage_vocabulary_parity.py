"""pi-qdash's triage report contract is exactly what the Python datamodel exports.

``src/qdash/datamodel/triage_report.py`` is the single source of the vocabularies, their
definitions, and the bounds; ``task generate`` writes them to the JSON file the submit tool
imports. A stale or hand-edited file fails here.
"""

from __future__ import annotations

import json
from pathlib import Path

from qdash.datamodel.triage_report import (
    ACTION_KIND_DEFINITIONS,
    CAUSE_DEFINITIONS,
    CONFIDENCE_DEFINITIONS,
    STATUS_DEFINITIONS,
    SUBJECT_KIND_DEFINITIONS,
    TriageActionKind,
    TriageCause,
    TriageConfidence,
    TriageFindingStatus,
    TriageSubjectKind,
    triage_report_contract_payload,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
CONTRACT = (
    REPO_ROOT / "packages" / "pi-qdash" / "extensions" / "tools" / "triage-report-contract.json"
)


def test_the_checked_in_contract_is_the_generated_one() -> None:
    assert json.loads(CONTRACT.read_text(encoding="utf-8")) == triage_report_contract_payload()


def test_every_value_has_a_one_line_definition() -> None:
    for enum, definitions in (
        (TriageSubjectKind, SUBJECT_KIND_DEFINITIONS),
        (TriageCause, CAUSE_DEFINITIONS),
        (TriageFindingStatus, STATUS_DEFINITIONS),
        (TriageConfidence, CONFIDENCE_DEFINITIONS),
        (TriageActionKind, ACTION_KIND_DEFINITIONS),
    ):
        assert set(definitions) == set(enum)
        for member, definition in definitions.items():
            assert definition.strip() == definition, member
            assert definition and "\n" not in definition, member


def test_wire_values_are_lower_snake_case() -> None:
    for enum in (
        TriageSubjectKind,
        TriageCause,
        TriageFindingStatus,
        TriageConfidence,
        TriageActionKind,
    ):
        for member in enum:
            assert member.value == member.value.lower(), member
            assert " " not in member.value and "-" not in member.value, member
