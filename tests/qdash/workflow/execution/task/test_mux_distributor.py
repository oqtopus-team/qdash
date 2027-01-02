"""MUX results fan out to the topology's MUX members."""

from __future__ import annotations

from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, ClassVar, cast
from unittest.mock import MagicMock, patch

import pytest
from typing_extensions import override

from qdash.common.mux_mapping import MuxMapping, MuxMappingError
from qdash.common.plugins import clear_event_bus, get_event_bus
from qdash.plugin_sdk import (
    BatchRunner,
    InputParameterSpec,
    OutputParameterSpec,
    PluginEvent,
    PostProcessResult,
    RunResult,
    TaskCompletedEvent,
    TaskFailedEvent,
)
from qdash.workflow.execution.task.results.mux_distributor import MuxDistributor
from qdash.workflow.execution.task.runner import TaskRunner
from tests.qdash.workflow.execution.task.batch_fakes import MethodBatchRunner

if TYPE_CHECKING:
    from collections.abc import Iterator

    from qdash.workflow.execution.record.record import ExecutionRecord


def _distributor(mux_mapping: MuxMapping | None = None) -> MuxDistributor:
    return MuxDistributor(
        state=MagicMock(),
        execution_id="exec-1",
        history_recorder=MagicMock(),
        mux_mapping=mux_mapping,
    )


def _task() -> Any:
    return SimpleNamespace(get_name=lambda: "MuxTask", get_task_type=lambda: "qubit")


def _fanout(distributor: MuxDistributor, representative_qid: str) -> list[str]:
    targets: list[str] = []
    execution_record = cast(
        "ExecutionRecord", SimpleNamespace(project_id="project-1", chip_id="chip-x")
    )
    with patch.object(
        distributor,
        "_distribute_to_qid",
        side_effect=lambda _task, _backend, _record, _run, result, **_kwargs: targets.append(
            result.qid
        ),
    ):
        distributor.distribute(
            _task(),
            MagicMock(),
            execution_record,
            MagicMock(),
            representative_qid,
            apply=MagicMock(),
        )
    return targets


def test_fans_out_to_explicit_noncontiguous_members() -> None:
    mapping = MuxMapping.from_groups({9: ["12", "3", "30", "7"]})

    assert _fanout(_distributor(mapping), "12") == ["3", "30", "7"]


def test_unknown_representative_raises_for_explicit_mapping() -> None:
    mapping = MuxMapping.from_groups({9: ["12", "3", "30", "7"]})

    with pytest.raises(MuxMappingError):
        _fanout(_distributor(mapping), "0")


def test_unpinned_mapping_fails_before_fanout_without_a_chip_lookup() -> None:
    """No pinned mapping: fan-out raises and never reads the chip topology.

    The resolver would succeed now (the topology was repaired after planning),
    but the execution did not plan or reserve that membership.
    """
    distributor = _distributor()
    state = cast("MagicMock", distributor._state)

    with (
        patch(
            "qdash.repository.chip_mux_mapping.resolve_chip_mux_mapping",
            return_value=MuxMapping.from_groups({2: ["40", "41"]}),
        ) as resolve,
        patch.object(distributor, "_distribute_to_qid") as distribute_to_qid,
        pytest.raises(MuxMappingError, match="no pinned MUX mapping"),
    ):
        distributor.distribute(
            MagicMock(), MagicMock(), MagicMock(), MagicMock(), "40", apply=MagicMock()
        )

    resolve.assert_not_called()
    distribute_to_qid.assert_not_called()
    state.ensure_task_exists.assert_not_called()
    assert distributor._mux_mapping is None


def test_pinned_mapping_ignores_a_changed_chip_topology() -> None:
    pinned = MuxMapping.from_groups({2: ["40", "41"]})
    distributor = _distributor(pinned)

    with patch(
        "qdash.repository.chip_mux_mapping.resolve_chip_mux_mapping",
        return_value=MuxMapping.from_groups({2: ["40", "41", "42", "43"]}),
    ) as resolve:
        assert _fanout(distributor, "40") == ["41"]

    resolve.assert_not_called()


def test_legacy_mapping_keeps_four_qubit_blocks() -> None:
    assert _fanout(_distributor(MuxMapping.legacy()), "8") == ["9", "10", "11"]
    assert _fanout(_distributor(MuxMapping.legacy()), "not-a-qid") == []


def test_standalone_representative_never_fans_out() -> None:
    mapping = MuxMapping.from_groups({9: ["12", "3"]}, known_qids=["12", "3", "5"])

    # Qubit 5 is known but in no MUX: no MUX to fan out to, and no guessed one.
    with pytest.raises(MuxMappingError, match="standalone"):
        _fanout(_distributor(mapping), "5")
    # Partial MUXes fan out to their declared members only.
    assert _fanout(_distributor(mapping), "3") == ["12"]


def test_fanout_keeps_the_representative_invocation() -> None:
    mapping = MuxMapping.from_groups({9: ["12", "3"]})
    distributor = _distributor(mapping)
    invocation = object()
    state = cast("MagicMock", distributor._state)
    run_parameters = {"shots": {"value": 1024}}
    state.get_task.return_value = SimpleNamespace(
        invocation=invocation, run_parameters=run_parameters
    )
    execution_record = cast(
        "ExecutionRecord", SimpleNamespace(project_id="project-1", chip_id="chip-x")
    )

    with patch.object(distributor, "_distribute_to_qid") as distribute_to_qid:
        distributor.distribute(
            _task(), MagicMock(), execution_record, MagicMock(), "12", apply=MagicMock()
        )

    distribute_to_qid.assert_called_once()
    assert distribute_to_qid.call_args.args[4].qid == "3"
    assert distribute_to_qid.call_args.kwargs["invocation"] is invocation
    assert distribute_to_qid.call_args.kwargs["run_parameters"] is run_parameters


@pytest.mark.parametrize("representative", ["Q12", "012"])
def test_prefixed_representative_gets_no_second_result(representative: str) -> None:
    mapping = MuxMapping.from_groups({9: ["12", "3"]})

    assert _fanout(_distributor(mapping), representative) == ["3"]


def test_execution_mapping_reaches_the_distributor_without_a_chip_lookup() -> None:
    """The runner's mapping flows TaskRunContext -> TaskRunner -> MuxDistributor."""
    from qdash.workflow.execution.task.context import TaskRunContext

    mapping = MuxMapping.from_groups({9: ["12", "3"]})
    context = TaskRunContext(
        username="alice",
        execution_id="exec-1",
        qids=["12"],
        calib_dir="/tmp/x",
        state=MagicMock(),
        mux_mapping=mapping,
    )
    distributor = context.runner._mux_distributor

    with patch("qdash.repository.chip_mux_mapping.resolve_chip_mux_mapping") as resolve:
        assert _fanout(distributor, "12") == ["3"]

    resolve.assert_not_called()


# --------------------------------------------------------------------------- TaskRunner


class _ProbeTask:
    """Minimal task whose lifecycle calls are recorded."""

    input_spec: ClassVar[dict[str, InputParameterSpec]] = {}
    output_spec: ClassVar[dict[str, OutputParameterSpec]] = {}

    @property
    def batch_runner(self) -> BatchRunner | None:
        return MethodBatchRunner(self)

    def __init__(self, name: str, task_type: str = "qubit", *, is_mux_level: bool) -> None:
        self.name = name
        self._task_type = task_type
        self.is_mux_level = is_mux_level
        self.r2_threshold = 0.7
        self.backend = "qubex_emulator"
        self.input_parameters: dict[str, object] = {}
        self.input_parameters_from_snapshot = False
        self.input_overrides: dict[str, object] = {}
        self.run_overrides: dict[str, object] = {}
        self.run_parameters: dict[str, object] = {}
        self.calls: list[str] = []

    def get_name(self) -> str:
        return self.name

    def get_task_type(self) -> str:
        return self._task_type

    def is_qubit_task(self) -> bool:
        return self._task_type == "qubit"

    def is_coupling_task(self) -> bool:
        return self._task_type == "coupling"

    def resolve_run_parameters(self, _backend: object, _qid: str) -> None:
        self.calls.append("resolve_run_parameters")

    def resolve_inputs(self, _backend: object, _qid: str) -> None:
        self.calls.append("resolve_inputs")

    def prepare_run(self, _backend: object, _qid: str) -> None:
        self.calls.append("prepare_run")

    def run(self, _backend: object, _qid: str) -> RunResult:
        self.calls.append("run")
        return RunResult(raw_result={})

    def run_batch(self, _backend: object, qids: list[str]) -> RunResult:
        self.calls.append(f"run_batch:{','.join(qids)}")
        return RunResult(raw_result={})

    def extract_raw_data(self, _backend: object, _qid: str, _run_result: RunResult) -> list[object]:
        return []

    def postprocess(self, _backend: object, qid: str, _run_result: RunResult) -> PostProcessResult:
        self.calls.append(f"postprocess:{qid}")
        return PostProcessResult(output_parameters={})


def _task_runner(mux_mapping: MuxMapping | None) -> TaskRunner:
    task_runner = TaskRunner(
        state=MagicMock(),
        calib_dir="/tmp/calib",
        execution_id="exec-1",
        task_manager_id="tm-1",
        result_processor=MagicMock(),
        history_recorder=MagicMock(),
        data_saver=MagicMock(),
        mux_mapping=mux_mapping,
    )
    result_saver = MagicMock()
    task_runner._result_saver = result_saver
    return task_runner


def _execute(task_runner: TaskRunner, task: _ProbeTask, qid: str) -> Any:
    # The probe implements only what execute() calls; the backend is never used.
    return task_runner.execute(
        cast("Any", task), cast("Any", SimpleNamespace()), qid, execution_record=MagicMock()
    )


def test_unpinned_mux_task_fails_before_running_without_a_chip_lookup() -> None:
    task_runner = _task_runner(None)
    task = _ProbeTask("CheckResonatorSpectroscopy", is_mux_level=True)
    state = cast("MagicMock", task_runner.state)

    with (
        patch(
            "qdash.repository.chip_mux_mapping.resolve_chip_mux_mapping",
            return_value=MuxMapping.legacy(),
        ) as resolve,
        pytest.raises(MuxMappingError, match="no pinned MUX mapping"),
    ):
        _execute(task_runner, task, "0")

    resolve.assert_not_called()
    # Rejected before any hardware work, postprocess or save; recorded once as failed.
    assert task.calls == []
    cast("MagicMock", task_runner._result_saver).save.assert_not_called()
    state.update_task_status_to_failed.assert_called_once()
    assert state.update_task_status_to_failed.call_args.args[2:4] == ("qubit", "0")


@pytest.mark.parametrize("task_type", ["system", "global", "qubit"])
def test_unpinned_execution_still_runs_tasks_that_do_not_fan_out(task_type: str) -> None:
    task_runner = _task_runner(None)
    task = _ProbeTask("SystemProbe", task_type, is_mux_level=False)

    with patch("qdash.repository.chip_mux_mapping.resolve_chip_mux_mapping") as resolve:
        _, result = _execute(task_runner, task, "0")

    assert result.success
    assert task.calls[-2:] == ["run", "postprocess:0"]
    resolve.assert_not_called()


def test_legacy_pinned_mux_task_fans_out_through_the_task_runner() -> None:
    task_runner = _task_runner(MuxMapping.legacy())
    task = _ProbeTask("CheckResonatorSpectroscopy", is_mux_level=True)

    with patch("qdash.repository.chip_mux_mapping.resolve_chip_mux_mapping") as resolve:
        _, result = _execute(task_runner, task, "4")

    assert result.success
    assert [call for call in task.calls if call.startswith("postprocess")] == [
        "postprocess:4",
        "postprocess:5",
        "postprocess:6",
        "postprocess:7",
    ]
    resolve.assert_not_called()


def test_a_replaced_history_recorder_records_the_mux_members_too() -> None:
    task_runner = _task_runner(MuxMapping.legacy())
    original = cast("MagicMock", task_runner.history_recorder)
    replacement = MagicMock()
    task_runner.history_recorder = replacement
    state = cast("MagicMock", task_runner.state)
    task = _ProbeTask("CheckResonatorSpectroscopy", is_mux_level=True)

    with patch("qdash.repository.chip_mux_mapping.resolve_chip_mux_mapping"):
        _, result = _execute(task_runner, task, "4")

    assert result.success
    ended = {call.args[2] for call in state.end_task.call_args_list}
    assert ended == {"4", "5", "6", "7"}
    original.record_task_result.assert_not_called()
    # Start, refresh and end of the representative, then one record per member.
    assert replacement.record_task_result.call_count == 3 + 3


def _execute_batch(
    task_runner: TaskRunner,
    task: _ProbeTask,
    qids: list[str],
    mux_fanout: dict[str, list[str]] | None = None,
) -> Any:
    # The probe implements only what execute_batch() calls; the backend is never used.
    return task_runner.execute_batch(
        cast("Any", task),
        cast("Any", SimpleNamespace()),
        qids,
        execution_record=MagicMock(),
        mux_fanout=mux_fanout,
    )


def test_unpinned_mux_batch_fails_before_batch_run_without_a_chip_lookup() -> None:
    """execute_batch() holds the same invariant as execute() for MUX-level tasks."""
    task_runner = _task_runner(None)
    task = _ProbeTask("CheckResonatorSpectroscopy", is_mux_level=True)
    state = cast("MagicMock", task_runner.state)

    with (
        patch(
            "qdash.repository.chip_mux_mapping.resolve_chip_mux_mapping",
            return_value=MuxMapping.legacy(),
        ) as resolve,
        pytest.raises(MuxMappingError, match="no pinned MUX mapping"),
    ):
        _execute_batch(task_runner, task, ["4", "5"])

    resolve.assert_not_called()
    # Rejected before parameter resolution, run_batch, postprocess or any save.
    assert task.calls == []
    cast("MagicMock", task_runner._result_saver).save.assert_not_called()
    cast("MagicMock", task_runner.data_saver).save_raw_data.assert_not_called()
    state.put_output_parameters.assert_not_called()
    # Every qid of the batch is recorded as failed exactly once and its run ended.
    failed = [call.args[2:4] for call in state.update_task_status_to_failed.call_args_list]
    assert failed == [("qubit", "4"), ("qubit", "5")]
    ended = [call.args[2] for call in state.end_task.call_args_list]
    assert ended == ["4", "5"]


@pytest.mark.parametrize("task_type", ["system", "global", "qubit"])
def test_unpinned_execution_still_runs_batches_that_do_not_fan_out(task_type: str) -> None:
    task_runner = _task_runner(None)
    task = _ProbeTask("BatchProbe", task_type, is_mux_level=False)

    with patch("qdash.repository.chip_mux_mapping.resolve_chip_mux_mapping") as resolve:
        _, results = _execute_batch(task_runner, task, ["0", "4"])

    assert all(result.success for result in results.values())
    assert task.calls[-3:] == ["run_batch:0,4", "postprocess:0", "postprocess:4"]
    resolve.assert_not_called()


def test_pinned_mux_batch_runs_once_and_postprocesses_each_qid() -> None:
    mapping = MuxMapping.from_groups({9: ["12", "3"]})
    task_runner = _task_runner(mapping)
    task = _ProbeTask("CheckResonatorSpectroscopy", is_mux_level=True)

    with patch("qdash.repository.chip_mux_mapping.resolve_chip_mux_mapping") as resolve:
        _, results = _execute_batch(task_runner, task, ["12", "3"])

    assert all(result.success for result in results.values())
    assert [call for call in task.calls if not call.startswith("resolve")] == [
        "run_batch:12,3",
        "postprocess:12",
        "postprocess:3",
    ]
    cast("MagicMock", task_runner.state).update_task_status_to_failed.assert_not_called()
    resolve.assert_not_called()


def _postprocessed(task: _ProbeTask) -> list[str]:
    return [call.split(":", 1)[1] for call in task.calls if call.startswith("postprocess")]


@pytest.mark.parametrize("qids", [["0"], ["0", "4"]])
def test_mux_batch_without_fanout_publishes_only_its_own_qids(qids: list[str]) -> None:
    """A simultaneous_spectroscopy batch never publishes members it did not select.

    Regression: qubit 1 stopped after an earlier call, so the next MUX-level batch
    runs over representative 0 alone. Qubit 1 and the unselected members 2 and 3
    must not be postprocessed or published from it.
    """
    task_runner = _task_runner(MuxMapping.legacy())
    task = _ProbeTask("CheckResonatorSpectroscopy", is_mux_level=True)
    state = cast("MagicMock", task_runner.state)

    _, results = _execute_batch(task_runner, task, qids)

    assert all(result.success for result in results.values())
    assert _postprocessed(task) == qids
    started = {call.args[2] for call in state.start_task.call_args_list}
    assert started == set(qids)


def test_mux_batch_fans_out_only_to_the_members_it_lists() -> None:
    task_runner = _task_runner(MuxMapping.legacy())
    task = _ProbeTask("CheckResonatorSpectroscopy", is_mux_level=True)

    _, results = _execute_batch(
        task_runner, task, ["0", "4"], mux_fanout={"0": ["2", "3"], "4": []}
    )

    assert all(result.success for result in results.values())
    # Member 1 (stopped) and MUX 1's members (none listed) receive nothing.
    assert _postprocessed(task) == ["0", "2", "3", "4"]


def test_mux_fanout_is_ignored_for_qids_that_cannot_represent_their_mux() -> None:
    task_runner = _task_runner(MuxMapping.legacy())
    task = _ProbeTask("CheckResonatorSpectroscopy", is_mux_level=True)

    _execute_batch(
        task_runner,
        task,
        ["0", "1", "5"],
        mux_fanout={"0": ["2", "3"], "1": ["2"], "5": ["6"]},
    )

    # MUX 0 already has member 1 in the batch and 5 is no representative.
    assert _postprocessed(task) == ["0", "1", "5"]


def test_mux_fanout_skips_members_outside_the_representatives_mux() -> None:
    task_runner = _task_runner(MuxMapping.legacy())
    task = _ProbeTask("CheckResonatorSpectroscopy", is_mux_level=True)

    _execute_batch(task_runner, task, ["0", "4"], mux_fanout={"0": ["1", "5"]})

    assert _postprocessed(task) == ["0", "1", "4"]


def test_non_mux_batch_never_fans_out() -> None:
    task_runner = _task_runner(MuxMapping.legacy())
    task = _ProbeTask("CheckQubitSpectroscopy", is_mux_level=False)

    _execute_batch(task_runner, task, ["0", "4"], mux_fanout={"0": ["1"], "4": ["5"]})

    assert [call for call in task.calls if call.startswith("postprocess")] == [
        "postprocess:0",
        "postprocess:4",
    ]


class _ParticipantProbeTask(_ProbeTask):
    """Opts into the optional ``prepare_batch_mux_participants`` hook."""

    def __init__(self, name: str, *, is_mux_level: bool) -> None:
        super().__init__(name, is_mux_level=is_mux_level)
        self.participants: list[dict[str, list[str]]] = []

    def prepare_batch_mux_participants(self, participants_by_rep: dict[str, list[str]]) -> None:
        self.participants.append(dict(participants_by_rep))
        self.calls.append("prepare_batch_mux_participants")


def test_a_fanned_out_batch_tells_the_task_which_members_still_run() -> None:
    task_runner = _task_runner(MuxMapping.legacy())
    task = _ParticipantProbeTask("CheckResonatorQubitMapping", is_mux_level=True)

    _execute_batch(task_runner, task, ["0", "4"], mux_fanout={"0": ["2", "3"], "4": []})

    # Member 1 stopped earlier, so MUX 0 offers only 0, 2 and 3 to drive.
    assert task.participants == [{"0": ["0", "2", "3"], "4": ["4"]}]
    assert task.calls.index("prepare_batch_mux_participants") < task.calls.index("run_batch:0,4")


def test_a_batch_without_fanout_clears_the_participants() -> None:
    task_runner = _task_runner(MuxMapping.legacy())
    task = _ParticipantProbeTask("CheckResonatorQubitMapping", is_mux_level=True)

    _execute_batch(task_runner, task, ["0", "4"])

    assert task.participants == [{}]


def test_a_task_without_the_hook_runs_unchanged() -> None:
    task_runner = _task_runner(MuxMapping.legacy())
    task = _ProbeTask("CheckResonatorSpectroscopy", is_mux_level=True)

    _, results = _execute_batch(task_runner, task, ["0"], mux_fanout={"0": ["2"]})

    assert all(result.success for result in results.values())
    assert not hasattr(task, "prepare_batch_mux_participants")


def test_batch_representatives_need_slot_zero_and_a_mux_of_their_own() -> None:
    mapping = MuxMapping.from_groups(
        {0: ["0", "1"], 1: ["4", "5"], 2: ["8", "9"]},
        known_qids=["0", "1", "4", "5", "8", "9", "20"],
    )
    distributor = _distributor(mapping)

    assert distributor.batch_representatives(["0", "4", "8"]) == {"0", "4", "8"}
    assert distributor.batch_representatives(["0", "1", "4", "9", "20", "x"]) == {"4"}
    assert _distributor(None).batch_representatives(["0", "4"]) == set()


# ------------------------------------------------------------- per-qid validation


class _PerQidProbeTask(_ProbeTask):
    """MUX probe whose postprocess rejects some qids and publishes for the rest."""

    def __init__(self, rejected: set[str]) -> None:
        super().__init__("CheckResonatorQubitMapping", is_mux_level=True)
        self.rejected = rejected

    @override
    def postprocess(self, _backend: object, qid: str, _run_result: RunResult) -> PostProcessResult:
        import plotly.graph_objects as go

        from qdash.plugin_sdk import OutputParameterModel

        self.calls.append(f"postprocess:{qid}")
        figure = go.Figure(layout={"title": {"text": f"figure:{qid}"}})
        if qid in self.rejected:
            return PostProcessResult(
                output_parameters={},
                figures=[figure],
                validation_error=f"mapping is ambiguous for qid={qid}",
            )
        return PostProcessResult(
            output_parameters={"resonator_frequency": OutputParameterModel(value=10.0 + int(qid))},
            figures=[figure],
        )


def _per_qid_task_runner() -> TaskRunner:
    task_runner = _task_runner(MuxMapping.legacy())
    cast("MagicMock", task_runner.data_saver).save_figures.return_value = ([], [])
    cast("MagicMock", task_runner.result_processor).attach_metadata.side_effect = (
        lambda params, *_args: params
    )
    return task_runner


def _status_calls(task_runner: TaskRunner, method: str) -> dict[str, str]:
    """qid -> message for a task state status update method."""
    calls = getattr(cast("MagicMock", task_runner.state), method).call_args_list
    return {call.args[3]: call.args[1] for call in calls}


def _published_qids(task_runner: TaskRunner) -> list[str]:
    calls = cast("MagicMock", task_runner.state).put_output_parameters.call_args_list
    return [call.args[3] for call in calls]


def _saved_or_noted(task_runner: TaskRunner) -> dict[str, bool]:
    """Each qid that reached the result saver: saved (``True``) or only noted as rejected."""
    saver = cast("MagicMock", task_runner._result_saver)
    reached: dict[str, bool] = {call.args[2]: True for call in saver.save.call_args_list}
    reached |= {call.args[2]: False for call in saver.record_rejected_note.call_args_list}
    return reached


def test_rejected_sibling_is_failed_while_other_siblings_publish() -> None:
    task_runner = _per_qid_task_runner()
    task = _PerQidProbeTask(rejected={"6"})

    _, result = _execute(task_runner, task, "4")

    assert result.success
    failed = _status_calls(task_runner, "update_task_status_to_failed")
    completed = _status_calls(task_runner, "update_task_status_to_completed")
    assert failed == {"6": "mapping is ambiguous for qid=6"}
    assert set(completed) == {"4", "5", "7"}
    assert _published_qids(task_runner) == ["4", "5", "7"]
    # Every member reaches the result saver; only accepted ones are saved.
    assert _saved_or_noted(task_runner) == {
        "4": True,
        "5": True,
        "6": False,
        "7": True,
    }
    # The rejected sibling still keeps its figure for review.
    figures = cast("MagicMock", task_runner.data_saver).save_figures.call_args_list
    saved = {call.args[3]: call.args[0][0].layout.title.text for call in figures}
    assert saved["6"] == "figure:6"


def _failed_stack_traces(task_runner: TaskRunner) -> dict[str, str]:
    """qid -> recorded stack trace for each failed status update."""
    calls = cast("MagicMock", task_runner.state).update_task_status_to_failed.call_args_list
    return {call.args[3]: call.args[4] for call in calls}


def test_rejected_sibling_records_the_task_runner_validation_contract() -> None:
    """A distributed rejection is recorded like a TaskRunner rejection, so triage sees it."""
    task_runner = _per_qid_task_runner()
    task = _PerQidProbeTask(rejected={"6"})

    _execute(task_runner, task, "4")

    [stack_trace] = _failed_stack_traces(task_runner).values()
    assert stack_trace.rstrip().splitlines()[-1] == (
        "qdash.workflow.execution.task.types.PostprocessValidationError: "
        "mapping is ambiguous for qid=6"
    )


def test_rejected_representative_and_sibling_share_the_validation_contract() -> None:
    task_runner = _per_qid_task_runner()
    task = _PerQidProbeTask(rejected={"4", "6"})

    with pytest.raises(ValueError, match="mapping is ambiguous for qid=4"):
        _execute(task_runner, task, "4")

    traces = _failed_stack_traces(task_runner)
    assert set(traces) == {"4", "6"}
    for qid, trace in traces.items():
        assert f"PostprocessValidationError: mapping is ambiguous for qid={qid}" in trace


def test_sibling_code_error_records_its_traceback() -> None:
    task_runner = _per_qid_task_runner()
    task = _PerQidProbeTask(rejected=set())
    original = task.postprocess

    def postprocess(backend: object, qid: str, run_result: RunResult) -> PostProcessResult:
        if qid == "5":
            raise KeyError("fig")
        return original(backend, qid, run_result)

    task.postprocess = postprocess  # ty: ignore[invalid-assignment]

    _execute(task_runner, task, "4")

    traces = _failed_stack_traces(task_runner)
    assert set(traces) == {"5"}
    assert traces["5"].rstrip().splitlines()[-1] == "KeyError: 'fig'"
    assert "PostprocessValidationError" not in traces["5"]


def test_rejected_representative_still_fans_out_and_then_fails() -> None:
    task_runner = _per_qid_task_runner()
    task = _PerQidProbeTask(rejected={"4"})

    with pytest.raises(ValueError, match="mapping is ambiguous for qid=4"):
        _execute(task_runner, task, "4")

    assert [call for call in task.calls if call.startswith("postprocess")] == [
        "postprocess:4",
        "postprocess:5",
        "postprocess:6",
        "postprocess:7",
    ]
    failed = _status_calls(task_runner, "update_task_status_to_failed")
    completed = _status_calls(task_runner, "update_task_status_to_completed")
    assert set(failed) == {"4"}
    assert set(completed) == {"5", "6", "7"}
    assert _published_qids(task_runner) == ["5", "6", "7"]
    assert _saved_or_noted(task_runner) == {
        "4": False,
        "5": True,
        "6": True,
        "7": True,
    }


def test_rejected_non_mux_task_does_not_fan_out() -> None:
    task_runner = _per_qid_task_runner()
    task = _PerQidProbeTask(rejected={"4"})
    task.is_mux_level = False

    with pytest.raises(ValueError, match="mapping is ambiguous for qid=4"):
        _execute(task_runner, task, "4")

    assert [call for call in task.calls if call.startswith("postprocess")] == ["postprocess:4"]


class _WarningProbeTask(_ProbeTask):
    """MUX probe whose postprocess warns on every qid but 5, each with its own message."""

    def __init__(self) -> None:
        super().__init__("CheckResonatorQubitMapping", is_mux_level=True)

    @override
    def postprocess(self, _backend: object, qid: str, _run_result: RunResult) -> PostProcessResult:
        from qdash.plugin_sdk import TaskWarning

        self.calls.append(f"postprocess:{qid}")
        warnings = [] if qid == "5" else [TaskWarning(code="weak_dip", message=f"qid={qid}")]
        return PostProcessResult(output_parameters={}, warnings=warnings)


def test_each_mux_member_keeps_its_own_warnings() -> None:
    from qdash.datamodel.task import QubitTaskModel

    task_runner = _per_qid_task_runner()
    models: dict[str, QubitTaskModel] = {}
    cast("MagicMock", task_runner.state).get_task.side_effect = lambda name, _task_type, qid: (
        models.setdefault(qid, QubitTaskModel(name=name, qid=qid))
    )

    _, result = _execute(task_runner, _WarningProbeTask(), "4")

    assert result.success
    assert {qid: [w.message for w in model.warnings] for qid, model in models.items()} == {
        "4": ["qid=4"],
        "5": [],
        "6": ["qid=6"],
        "7": ["qid=7"],
    }


@pytest.fixture
def task_events() -> Iterator[list[PluginEvent]]:
    """Record the task events emitted through the process-wide bus."""
    received: list[PluginEvent] = []
    clear_event_bus()
    get_event_bus().register_hook(
        "record", received.append, events=("task.completed", "task.failed")
    )
    yield received
    clear_event_bus()


def _outcomes(events: list[PluginEvent]) -> dict[str, str | None]:
    """qid -> ``None`` for a completed task, or the error of a failed one."""
    return {
        event.qid: event.error if isinstance(event, TaskFailedEvent) else None
        for event in events
        if isinstance(event, (TaskCompletedEvent, TaskFailedEvent))
    }


def test_each_distributed_sibling_emits_its_own_task_event(
    task_events: list[PluginEvent],
) -> None:
    task_runner = _per_qid_task_runner()
    task = _PerQidProbeTask(rejected={"6"})
    original = task.postprocess

    def postprocess(backend: object, qid: str, run_result: RunResult) -> PostProcessResult:
        if qid == "7":
            raise KeyError("fig")
        return original(backend, qid, run_result)

    task.postprocess = postprocess  # ty: ignore[invalid-assignment]
    record = MagicMock(chip_id="chip-x")
    record.state.project_id = "project-1"

    task_runner.execute(
        cast("Any", task), cast("Any", SimpleNamespace(name="lab")), "4", execution_record=record
    )

    assert _outcomes(task_events) == {
        "5": None,
        "6": "mapping is ambiguous for qid=6",
        "7": "'fig'",
        "4": None,
    }
    outcomes = [e for e in task_events if isinstance(e, (TaskCompletedEvent, TaskFailedEvent))]
    assert len(outcomes) == len(task_events)
    assert {(event.backend, event.task_name) for event in outcomes} == {
        ("lab", "CheckResonatorQubitMapping")
    }


def _member_history_failure(kind: str) -> Exception:
    from bson.errors import InvalidDocument
    from pymongo.errors import AutoReconnect, DocumentTooLarge

    if kind == "too_large":
        return DocumentTooLarge("BSON document too large (16777217 bytes)")
    if kind == "invalid":
        return InvalidDocument("cannot encode object: <object object>")
    return ExceptionGroup("history write failed", [AutoReconnect("connection lost")])


@pytest.mark.parametrize("kind", ["too_large", "invalid", "group"])
def test_a_member_history_failure_after_the_batch_measured_is_never_retried(kind: str) -> None:
    from qdash.workflow.execution.task.errors import aborts_batch_retry
    from qdash.workflow.execution.task.types import TaskPersistenceError

    task_runner = _task_runner(MuxMapping.legacy())
    tasks: dict[str, MagicMock] = {}

    def task_of(_name: str, _kind: str, qid: str) -> MagicMock:
        return tasks.setdefault(qid, MagicMock(qid=qid, warnings=[], invocation=None))

    state = cast("MagicMock", task_runner.state)
    state.get_task.side_effect = task_of
    state.ensure_task_exists.side_effect = task_of
    error = _member_history_failure(kind)
    saved: list[str] = []

    def record(task: Any, _model: Any) -> None:
        saved.append(task.qid)
        if task.qid == "1":
            raise error

    cast("MagicMock", task_runner.history_recorder).record_task_result.side_effect = record
    task = _ProbeTask("CheckResonatorSpectroscopy", is_mux_level=True)

    with pytest.raises(TaskPersistenceError, match="recording its") as raised:
        _execute_batch(
            task_runner, task, ["0", "4"], mux_fanout={"0": ["1", "2", "3"], "4": ["5", "6", "7"]}
        )

    assert [call for call in task.calls if call.startswith("run_batch")] == ["run_batch:0,4"]
    assert "1" in saved
    # The representatives' own history is still written after the member failure.
    assert {"0", "4"} <= set(saved)
    assert raised.value.abort_batch_retry is True
    assert aborts_batch_retry(raised.value)
    cause = raised.value.__cause__
    assert cause is not None
    assert error in {cause, cause.__cause__}


@pytest.mark.parametrize("kind", ["too_large", "invalid", "group"])
def test_bson_and_grouped_database_errors_are_persistence_failures(kind: str) -> None:
    from qdash.workflow.execution.task.errors import is_persistence_failure

    assert is_persistence_failure(_member_history_failure(kind))
    assert not is_persistence_failure(ExceptionGroup("other", [ValueError("bad fit")]))
