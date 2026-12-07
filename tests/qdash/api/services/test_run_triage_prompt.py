"""The triage opening starts from the Execution Tree and separates a missing qubit response."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from qdash.api.services.run_triage_gate import GateTaskResult, evaluate_triage_gate
from qdash.api.services.run_triage_prompt import build_triage_opening
from qdash.datamodel.run import RunAdmission, RunDispatchStatus, RunKind
from qdash.datamodel.run_triage import RunTriageConfig, RunTriageMode, RunTriageState
from qdash.dbmodel.run import RunDocument
from tests.qdash.api.services.test_run_triage_gate import KEY_ERROR_TRACE, MUX_VALIDATION_TRACE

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


def _opening(*results: GateTaskResult, mode: RunTriageMode = RunTriageMode.TRIAGE_ONLY) -> str:
    return build_triage_opening(
        run=_run(),
        gate=evaluate_triage_gate(list(results)),
        config=RunTriageConfig(enabled=True, mode=mode),
        agent_session_id=None,
        language_instruction="Answer in English.",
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


def test_a_missing_response_is_separated_in_order_before_dead():
    steps = _opening(_q46_mapping())

    order = [
        "Resonator punch-out",
        "Mapping crosstalk or control line",
        "Chip-scoped provenance history",
        "Multiplexed or single pair",
        "`DEAD` needs no punch-out",
    ]
    positions = [steps.index(marker) for marker in order]
    assert positions == sorted(positions)
    assert "Never use another chip's history of the same qid" in steps
    for classification in ("RECOVERED", "REANALYZED", "CODE_BUG", "NEEDS_HUMAN"):
        assert f"`{classification}`" in steps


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
        "Why this classification",
        "Next steps",
        "full task ID",
    ):
        assert part in report
    # The run triage keeps its short summary-only ending.
    assert "## Detailed Findings" not in _opening(_q46_mapping())


def _execution_opening(evaluation_model: str | None, *, include_provenance: bool = True) -> str:
    from qdash.api.services.run_triage_prompt import (
        ExecutionTriageSubject,
        build_execution_triage_opening,
    )

    return build_execution_triage_opening(
        execution=ExecutionTriageSubject(
            execution_id="ex-7", execution_name="bringupv3", chip_id="144Qv2", status="failed"
        ),
        gate=evaluate_triage_gate([_q46_mapping()]),
        language_instruction="",
        evaluation_model=evaluation_model,
        include_provenance=include_provenance,
    )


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


def test_the_visual_check_sends_raw_then_marked_figures_for_2d_spectroscopy_when_both_exist():
    visual_check = _execution_opening(None)
    visual_check = visual_check[
        visual_check.index("**Visual check**") : visual_check.index("4. **A qubit")
    ]

    assert "`CheckResonatorSpectroscopy`" in visual_check
    assert "`CheckQubitSpectroscopy`" in visual_check
    assert "`maxFigures: 2`" in visual_check
    assert "`figure_indices: [1, 0]`" in visual_check
    assert visual_check.index("raw plot first") < visual_check.index("marked plot second")
    assert "When the result lists two figures" in visual_check
    assert "When the result lists only one figure" in visual_check
    sole_figure = visual_check[visual_check.index("When the result lists only one figure") :]
    assert "index 0 is the raw plot" in sole_figure
    assert "`figure_index: 0`" in sole_figure
    assert "do not ask for `figure_indices: [1, 0]`" in sole_figure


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
