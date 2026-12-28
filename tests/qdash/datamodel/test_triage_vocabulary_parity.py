"""pi-qdash's triage report contract is exactly what the Python datamodel exports.

``src/qdash/datamodel/triage_report.py`` is the single source of the vocabularies, their
definitions, and the bounds; ``mise run generate`` writes them to the JSON file the submit tool
imports. A stale or hand-edited file fails here.
"""

from __future__ import annotations

import json
import re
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

# One lowercase word, or lowercase words joined by single underscores: run_task, not Run_Task,
# run__task, run_task_, or run-task.
_LOWER_SNAKE_CASE = re.compile(r"^[a-z][a-z0-9]*(?:_[a-z0-9]+)*\Z")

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
            assert _LOWER_SNAKE_CASE.match(member.value), member


def test_the_lower_snake_case_rule_rejects_near_misses() -> None:
    for good in ("run_task", "qubit", "false_alarm", "t1_fit"):
        assert _LOWER_SNAKE_CASE.match(good), good
    for bad in (
        "Run_Task",
        "run-task",
        "run__task",
        "run_task_",
        "_run",
        "1st",
        "run task",
        "run\n",
    ):
        assert not _LOWER_SNAKE_CASE.match(bad), bad
