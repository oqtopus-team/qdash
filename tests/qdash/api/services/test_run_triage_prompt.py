"""The triage opening starts from the Execution Tree and separates a missing qubit response."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from qdash.api.services import run_triage_prompt
from qdash.api.services.run_triage_gate import GateTaskResult, evaluate_triage_gate
from qdash.api.services.run_triage_prompt import (
    ExecutionTriageSubject,
    build_execution_triage_opening,
    build_triage_opening,
    catalog_evaluation_guidance,
)
from qdash.datamodel.run import RunAdmission, RunDispatchStatus, RunKind
from qdash.datamodel.run_triage import RunTriageConfig, RunTriageMode, RunTriageState
from qdash.datamodel.triage_report import TriageActionKind, TriageCause, TriageFindingStatus
from qdash.dbmodel.calibration.run import RunDocument
from tests.qdash.api.services.test_run_triage_gate import KEY_ERROR_TRACE, MUX_VALIDATION_TRACE

if TYPE_CHECKING:
    from collections.abc import Mapping

T0 = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)


def _run() -> RunDocument:
    return RunDocument(
        run_id="run-1",
        project_id="lab-a",
        chip_id="144Qv2",
        run_kind=RunKind.WORKFLOW,
        run_name="bringupv3",
        idempotency_key="key-run-1",
        request_hash="hash",
        requested_by="owner",
        status=RunDispatchStatus.DISPATCHED,
        dispatch_token="token",
        admission=RunAdmission.ADMITTED,
        flow_run_id="fr-1",
        triage=RunTriageState(config=RunTriageConfig(enabled=True)),
    )


def _opening(
    *results: GateTaskResult,
    mode: RunTriageMode = RunTriageMode.TRIAGE_ONLY,
    task_guidance: Mapping[str, str] | None = None,
) -> str:
    return build_triage_opening(
        run=_run(),
        gate=evaluate_triage_gate(list(results)),
        config=RunTriageConfig(enabled=True, mode=mode),
        agent_session_id=None,
        language_instruction="Answer in English.",
        task_guidance={} if task_guidance is None else task_guidance,
    )


def _q46_mapping(execution_id: str = "ex-7") -> GateTaskResult:
    return GateTaskResult(
        task_id="map-46",
        task_name="CheckResonatorQubitMapping",
        qid="46",
        status="failed",
        message="no resonator candidate left for qid=46",
        stack_trace=MUX_VALIDATION_TRACE,
        start_at=T0,
        execution_id=execution_id,
    )


def test_the_opening_names_each_flags_execution():
    drag = GateTaskResult(
        task_id="drag-14",
        task_name="CreateDRAGPIPulse",
        qid="14",
        status="failed",
        message="'fig'",
        stack_trace=KEY_ERROR_TRACE,
        start_at=T0 + timedelta(minutes=1),
        execution_id="ex-8",
    )

    opening = _opening(_q46_mapping(), drag)

    assert "- Executions with flags: `ex-7`, `ex-8`" in opening
    assert (
        "`TASK_FAILED_VALIDATION` CheckResonatorQubitMapping (task ID `map-46`, execution `ex-7`)"
        in opening
    )
    assert "(task ID `drag-14`, execution `ex-8`)" in opening


def test_the_opening_starts_from_the_execution_triage_context():
    opening = _opening(_q46_mapping())

    steps = opening[opening.index("## How to triage") :]
    assert steps.index("qdash_build_execution_triage_context") < steps.index("**Code bugs**")
    assert steps.index("**Code bugs**") < steps.index("**Visual check**")
    assert "upstream MUX task" in steps


def test_a_missing_response_defers_to_the_bringup_skill():
    steps = _opening(_q46_mapping())

    assert "`qdash-chip-bringup` skill with `read_skill`" in steps
    assert '"Qubit without a response"' in steps
    # The skill owns the punch-out physics; the prompt must not restate it.
    for rule in ("punch-out", "punches out", "bare resonator", "single-pair", "unclaimed"):
        assert rule not in steps
    no_response = steps[steps.index("4. **A qubit without a response**") :]
    no_response = no_response[: no_response.index("\n5. ")]
    for cause in ("device", "hardware", "inconclusive"):
        assert f"`{cause}`" in no_response


def test_a_flag_without_a_recorded_execution_is_listed_without_one():
    opening = _opening(_q46_mapping(execution_id=""))

    assert "- Executions with flags: not recorded" in opening
    assert "(task ID `map-46`):" in opening


def test_an_execution_diagnosis_asks_for_detailed_findings_after_the_summary():
    from qdash.api.services.run_triage_prompt import (
        ExecutionTriageSubject,
        build_execution_triage_opening,
    )

    opening = build_execution_triage_opening(
        execution=ExecutionTriageSubject(
            execution_id="ex-7", execution_name="bringupv3", chip_id="144Qv2", status="failed"
        ),
        gate=evaluate_triage_gate([_q46_mapping()]),
        language_instruction="",
    )

    report = opening[opening.index("## Finish with a diagnosis report") :]
    assert report.index("`## Triage Summary`") < report.index("`## Detailed Findings`")
    for part in (
        "### Qubit <qid>",
        "What failed and why",
        "What the figures show",
        "MUX siblings",
        "provenance history on this chip",
        "Why this cause and status",
        "Next steps",
        "full task ID",
    ):
        assert part in report
    # The run triage keeps its short summary-only ending.
    assert "## Detailed Findings" not in _opening(_q46_mapping())


def _execution_opening(
    evaluation_model: str | None,
    *,
    include_provenance: bool = True,
    results: tuple[GateTaskResult, ...] = (),
    task_guidance: Mapping[str, str] | None = None,
    from_catalog: bool = False,
) -> str:
    return build_execution_triage_opening(
        execution=ExecutionTriageSubject(
            execution_id="ex-7", execution_name="bringupv3", chip_id="144Qv2", status="failed"
        ),
        gate=evaluate_triage_gate(list(results) or [_q46_mapping()]),
        language_instruction="",
        evaluation_model=evaluation_model,
        include_provenance=include_provenance,
        task_guidance=None if from_catalog else (task_guidance or {}),
    )


def _failed(task_name: str, task_id: str, qid: str = "46", minutes: int = 0) -> GateTaskResult:
    return GateTaskResult(
        task_id=task_id,
        task_name=task_name,
        qid=qid,
        status="failed",
        message="fit failed",
        start_at=T0 + timedelta(minutes=minutes),
        execution_id="ex-7",
    )


def _guidance_section(opening: str) -> str:
    start = opening.index("## Task-specific evaluation guidance")
    return opening[start : opening.index("\n## ", start + 1)]


def test_an_execution_diagnosis_passes_its_evaluation_model_in_the_visual_check():
    opening = _execution_opening("google/gemini-4-pro")

    visual_check = opening[opening.index("**Visual check**") : opening.index("4. **A qubit")]
    assert 'Pass model: "google/gemini-4-pro" to qcal_evaluate.' in visual_check


def test_the_visual_check_targets_an_already_fetched_figure_instead_of_fetching_it_again():
    visual_check = _execution_opening(None)
    visual_check = visual_check[
        visual_check.index("**Visual check**") : visual_check.index("4. **A qubit")
    ]

    assert "pass its `task_id`" in visual_check
    assert "`figure_index`" in visual_check
    assert "instead of calling `qdash_get_task_figures` again" in visual_check


@pytest.fixture
def qubex_catalog(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DEFAULT_BACKEND", "qubex")


@pytest.mark.usefixtures("qubex_catalog")
def test_the_catalog_reads_the_evaluation_guidance_the_task_classes_declare():
    guidance = catalog_evaluation_guidance()

    for name in ("CheckResonatorSpectroscopy", "CheckQubitSpectroscopy"):
        assert "figure_indices: [1, 0]" in guidance[name]
        assert "figure_index: 0" in guidance[name]
    assert "f01" in guidance["CheckQubitSpectroscopy"]
    assert "5 dB" in guidance["CheckResonatorQubitMapping"]
    assert all(guidance.values())


@pytest.mark.usefixtures("qubex_catalog")
def test_flagged_2d_spectroscopy_pulls_its_figure_order_from_the_task_documentation():
    opening = _execution_opening(
        None,
        results=(
            _failed("CheckResonatorSpectroscopy", "rs-46"),
            _failed("CheckQubitSpectroscopy", "qs-46", minutes=1),
        ),
        from_catalog=True,
    )

    section = _guidance_section(opening)
    assert section.index("- `CheckResonatorSpectroscopy`:") < section.index(
        "- `CheckQubitSpectroscopy`:"
    )
    for name in ("CheckResonatorSpectroscopy", "CheckQubitSpectroscopy"):
        entry = section[section.index(f"- `{name}`:") :].split("\n", 1)[0]
        assert "figure_indices: [1, 0]" in entry
        assert entry.index("raw plot is read first") < entry.index("marked plot second")
        sole_figure = entry[entry.index("only one figure") :]
        assert "index 0 is the raw plot" in sole_figure
        assert "figure_index: 0" in sole_figure
        assert "do not ask for figure_indices: [1, 0]" in sole_figure
    assert opening.index("## Task-specific evaluation guidance") < opening.index("## How to triage")
    visual_check = opening[opening.index("**Visual check**") : opening.index("4. **A qubit")]
    assert "**Task-specific evaluation guidance**" in visual_check


@pytest.mark.usefixtures("qubex_catalog")
def test_mapping_guidance_reads_provenance_only_when_it_is_enabled():
    opening = _execution_opening(
        None,
        include_provenance=False,
        results=(_failed("CheckResonatorQubitMapping", "map-46"),),
        from_catalog=True,
    )

    entry = _guidance_section(opening)
    entry = entry[entry.index("- `CheckResonatorQubitMapping`:") :]
    assert "When provenance is enabled and available, compare" in entry
    assert "5 dB" in entry
    assert "## Provenance is off" in opening
    assert opening.index("## Task-specific evaluation guidance") < opening.index(
        "## Provenance is off"
    )


def test_guidance_is_listed_once_per_task_in_first_flagged_order_and_skips_empty_entries():
    opening = _opening(
        _failed("CheckQubitSpectroscopy", "qs-46"),
        _failed("CheckRabi", "rabi-46", minutes=1),
        _failed("CheckResonatorQubitMapping", "map-47", qid="47", minutes=2),
        _failed("CheckQubitSpectroscopy", "qs-47", qid="47", minutes=3),
        task_guidance={
            "CheckQubitSpectroscopy": "Raw first.",
            "CheckRabi": "",
            "CheckResonatorQubitMapping": "Lower the power.",
        },
    )

    assert _guidance_section(opening).splitlines()[2:] == [
        "- `CheckQubitSpectroscopy`: Raw first.",
        "- `CheckResonatorQubitMapping`: Lower the power.",
    ]


def test_tasks_without_guidance_add_no_section_and_no_pointer():
    for opening in (
        _opening(_q46_mapping(), task_guidance={"CheckRabi": "Unrelated."}),
        _execution_opening(None, task_guidance={"CheckResonatorQubitMapping": ""}),
    ):
        assert "Task-specific evaluation guidance" not in opening
        assert "Fetch each figure once" in opening


def test_an_unreadable_catalog_yields_no_guidance(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("DEFAULT_BACKEND", "missing-backend")

    assert catalog_evaluation_guidance() == {}


def test_the_prompt_names_no_task_specific_figure_rule():
    source = Path(run_triage_prompt.__file__).read_text(encoding="utf-8")

    for name in (
        "CheckResonatorSpectroscopy",
        "CheckQubitSpectroscopy",
        "figure_indices",
        "maxFigures",
    ):
        assert name not in source


def test_a_bedrock_evaluation_model_is_named_by_the_runtime_provider_id():
    opening = _execution_opening("bedrock/anthropic.claude-sonnet-5-5")

    assert 'Pass model: "amazon-bedrock/anthropic.claude-sonnet-5-5" to qcal_evaluate.' in opening


def test_without_an_evaluation_model_no_model_is_passed():
    assert "Pass model:" not in _execution_opening(None)
    # The run triage never names one.
    assert "Pass model:" not in _opening(_q46_mapping())


def test_an_execution_diagnosis_reads_provenance_by_default():
    opening = _execution_opening(None)

    assert "- Provenance: on" in opening
    assert "includeProvenance" not in opening
    assert "## Provenance is off" not in opening


def test_a_diagnosis_with_provenance_follows_the_failed_tasks_input_lineage():
    opening = _execution_opening(None)

    lineage = opening[
        opening.index("## Follow the input lineage") : opening.index("## How to triage")
    ]
    assert "`provenance.input_lineage`" in lineage
    assert "upstream producer `task_id`s" in lineage
    assert "earlier executions" in lineage
    assert "`[<task_name> (<task_id>)](/task-results/<task_id>)`" in lineage
    assert "Do not dig into unrelated past executions outside the input lineage" in lineage


def test_a_diagnosis_without_provenance_skips_the_input_lineage_section():
    opening = _execution_opening(None, include_provenance=False)

    assert "## Follow the input lineage" not in opening
    assert "`provenance_activity_lineage`" in opening


def test_a_diagnosis_without_provenance_reads_none_and_says_so_before_the_steps():
    opening = _execution_opening(None, include_provenance=False)

    assert "- Provenance: off" in opening
    off = opening[opening.index("## Provenance is off") : opening.index("## How to triage")]
    assert "`includeProvenance: false` to `qdash_build_execution_triage_context`" in off
    for tool in ("provenance_history", "provenance_lineage", "qubit_history"):
        assert f"`{tool}`" in off
    assert "Diagnose solely from this execution's task results" in off
    assert "provenance was not consulted" in off


def test_an_execution_diagnosis_links_task_results_executions_and_task_knowledge():
    opening = _execution_opening(None)

    links = opening[opening.index("### Links in the report") :]
    assert "`[<task_name> (<task_id>)](/task-results/<task_id>)`" in links
    assert "`[<execution_id>](/execution/144Qv2/<execution_id>)`" in links
    assert "`/knowledge/<TaskName>#<heading-slug>`" in links
    assert "`## Failure Modes` is `#failure-modes`" in links
    assert "`/knowledge/<TaskName>#example-<example_id>`" in links
    assert "never invent one" in links
    # The run triage keeps its short ending without report links.
    assert "/task-results/" not in _opening(_q46_mapping())


def test_an_execution_diagnosis_stops_at_the_current_executions_evidence():
    opening = _execution_opening(None)

    shortest = opening[
        opening.index("## Take the shortest path") : opening.index(
            "## Finish with a diagnosis report"
        )
    ]
    assert "`qdash_build_execution_triage_context` and `qcal_evaluate`" in shortest
    assert "Do not make extra tool calls to inspect older executions or past task results" in (
        " ".join(shortest.split())
    )
    assert opening.index("## How to triage") < opening.index("## Take the shortest path")
    # The run triage, which may retry, keeps its own steps.
    assert "## Take the shortest path" not in _opening(_q46_mapping())


def test_an_execution_diagnosis_forbids_spaces_inside_link_parentheses():
    links = _execution_opening(None)[_execution_opening(None).index("### Links in the report") :]

    assert "`[label](/task-results/<task_id>)`" in links
    assert "never `[label]( /task-results/<task_id>)`" in links


def _section(opening: str, heading: str) -> str:
    start = opening.index(heading)
    end = opening.find("\n## ", start + len(heading))
    return opening[start:] if end == -1 else opening[start:end]


def test_every_flagged_target_is_classified_on_the_two_closed_axes():
    for opening in (_opening(_q46_mapping()), _execution_opening(None)):
        classify = opening[opening.index("7. **Classify**") :]
        # Every value comes from the enums, so a new one reaches the prompt by itself.
        for value in (*TriageCause, *TriageFindingStatus, *TriageActionKind):
            assert f"`{value.value}`" in classify
        assert "from the evidence you gathered" in classify
        assert "Never invent another label" in classify
        assert "`device` needs positive evidence" in classify
        assert "A code bug is `software` with `needs_human`" in classify
        # The retired labels are gone.
        for retired in ("`RECOVERED`", "`REANALYZED`", "`DEAD`", "`DEAD_QUBIT`", "diagnosis`"):
            assert retired not in opening


def test_a_read_only_triage_proposes_retries_instead_of_resolving_by_one():
    for opening in (_opening(_q46_mapping()), _execution_opening(None)):
        assert "never use `resolved_by_retry`" in opening
        assert "`action_proposed` with a `run_task` proposed action" in opening
        assert 'mode: "triage_only"' in _section(opening, "## Submit structured findings")


def test_only_a_triage_with_a_recovery_session_submits_as_auto_recover():
    gate = evaluate_triage_gate([_q46_mapping()])
    config = RunTriageConfig(enabled=True, mode=RunTriageMode.AUTO_RECOVER)

    def opening(agent_session_id: str | None) -> str:
        return build_triage_opening(
            run=_run(),
            gate=gate,
            config=config,
            agent_session_id=agent_session_id,
            language_instruction="",
            task_guidance={},
        )

    recovering = opening("as-1")
    assert 'mode: "auto_recover"' in recovering
    assert "Use `resolved_by_retry` only for a target that a retry of this triage recovered" in (
        recovering
    )
    # auto_recover without a session opened no retry, so it reports as read-only.
    no_session = opening(None)
    assert 'mode: "triage_only"' in no_session
    assert "never use `resolved_by_retry`" in no_session


def test_the_agent_submits_structured_findings_before_its_written_report():
    run_opening = _opening(_q46_mapping())
    execution_opening = _execution_opening(None)
    for opening, report_heading in (
        (run_opening, "## Finish with a Triage Summary"),
        (execution_opening, "## Finish with a diagnosis report"),
    ):
        submit = _section(opening, "## Submit structured findings")
        assert "`qdash_submit_triage_report`" in submit
        assert "`expected_subject_ids`" in submit
        assert '`{"kind": "qubit", "id": "46"}`' in submit
        assert '`{"kind": "coupling", "id": "0-1"}`' in submit
        assert "a `proposed_action` exactly when the status is `action_proposed`" in submit
        assert "call the tool again" in submit
        assert opening.index("## Submit structured findings") < opening.index(report_heading)
    assert "`Qubit | Cause | Status | Evidence | Next step`" in run_opening
    assert "`Qubit | Cause | Status | Evidence | Next step`" in execution_opening


def test_a_task_without_guidance_is_classified_from_evidence_before_inconclusive():
    for opening in (_opening(_q46_mapping()), _execution_opening(None)):
        unprepared = _section(opening, "## Tasks without guidance")
        assert "Classify it from what you can observe all the same" in unprepared
        assert unprepared.index("from what you can observe") < unprepared.index("`inconclusive`")
        assert "`confidence: low`" in unprepared
        assert "`needs_human`" in unprepared
        assert "`evidence_gaps`" in unprepared
        assert "`reanalyze_result` only for a task with an offline reanalysis tool" in unprepared
