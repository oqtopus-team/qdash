"""V1 publication semantics (``publish_targets``, fidelity range), result IDs, lazy task
result lookups, and mandatory persistence through a ``CommitSink``."""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any, ClassVar

import pytest
from typing_extensions import override

from qdash.plugin_sdk import BaseBackend, OutputParameterSpec, PostProcessResult, RunResult
from qdash.workflow.v2 import (
    ParamStore,
    Runner,
    RunObserver,
    TaskCall,
    device_from_backend,
    plan_from_calls,
    task_id_of,
    task_spec_from_base_task,
)
from qdash.workflow.v2.runner import _SnapshotProvider

from .test_runner import FREQ, QID_TO_MUX, REGISTRY, CheckCR, CheckFreq, FakeBackend, seeded_store

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from qdash.plugin_sdk import BaseTask
    from qdash.plugin_sdk.backend import TaskResultParameters
    from qdash.workflow.v2 import TaskRun
    from qdash.workflow.v2.model import ParamKey

CW = "qubit_frequency_cw"


class Publishing(CheckFreq):
    """One output published under two calibration parameter names, as Qubex's Chevron."""

    name = "Publishing"
    output_spec: ClassVar[Mapping[str, OutputParameterSpec]] = {
        FREQ: OutputParameterSpec(publish_targets=(FREQ, CW))
    }


class PublishingCR(CheckCR):
    name = "PublishingCR"
    output_spec: ClassVar[Mapping[str, OutputParameterSpec]] = {
        "cr_amplitude": OutputParameterSpec(),
        "control_shift": OutputParameterSpec(
            qid_role="control", publish_targets=("control_shift", "drive_shift")
        ),
    }


class Colliding(CheckFreq):
    name = "Colliding"
    output_spec: ClassVar[Mapping[str, OutputParameterSpec]] = {
        FREQ: OutputParameterSpec(publish_targets=("shared",)),
        "other": OutputParameterSpec(qid_role="control", publish_targets=("shared",)),
    }


def runner_for(registry: Mapping[str, type[BaseTask]], **kwargs: Any) -> Runner:
    backend = FakeBackend()
    device = device_from_backend(backend, QID_TO_MUX, chip_id="chip")
    kwargs.setdefault("store", seeded_store(q0=5.0, q1=6.0))
    return Runner(device, backend, registry, **kwargs)


class Recorder(RunObserver):
    def __init__(self) -> None:
        self.results: list[tuple[str, dict[ParamKey, Any]]] = []
        self.errors: list[tuple[str, str]] = []

    @override
    def on_task_result(
        self,
        op: TaskRun,
        target: str,
        result: PostProcessResult,
        committed: Mapping[ParamKey, Any],
        now: float,
    ) -> None:
        self.results.append((op.op_id, dict(committed)))

    @override
    def on_task_error(
        self, op: TaskRun, target: str, error: str, *, ambiguous: bool, now: float
    ) -> None:
        self.errors.append((op.op_id, error))


def test_an_output_is_stored_under_every_name_it_publishes():
    spec = task_spec_from_base_task(Publishing)
    assert spec.writes == (FREQ, CW)
    coupling = task_spec_from_base_task(PublishingCR)
    assert coupling.writes == ("cr_amplitude", "control.control_shift", "control.drive_shift")
    registry = {**REGISTRY, "Publishing": Publishing}
    recorder = Recorder()
    runner = runner_for(registry, observers=[recorder])
    plan = plan_from_calls(["0"], [TaskCall("Publishing", run={"detuning": 0.5})], registry)
    summary = runner.run(plan)
    assert summary.status_counts == {"committed": 1}
    assert summary.final_values[("0", FREQ)] == summary.final_values[("0", CW)] == 5.5
    assert summary.measured["step:Publishing@0"] == {FREQ: 5.5, CW: 5.5}
    assert recorder.results == [("step:Publishing@0", {("0", FREQ): 5.5, ("0", CW): 5.5})]


def test_two_outputs_publishing_one_name_are_refused():
    with pytest.raises(ValueError, match="Multiple outputs publish to 'shared'"):
        task_spec_from_base_task(Colliding)


class LaterColliding(CheckFreq):
    """Declares distinct names when planned, colliding ones by the time it runs."""

    name = "LaterColliding"
    output_spec: ClassVar[Mapping[str, OutputParameterSpec]] = {
        FREQ: OutputParameterSpec(),
        "other": OutputParameterSpec(),
    }

    @override
    def postprocess(
        self, backend: BaseBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        return self.accept(outputs={FREQ: run_result.raw_result, "other": 1.0})


def test_the_runner_refuses_a_collision_at_acceptance(monkeypatch: pytest.MonkeyPatch):
    registry = {**REGISTRY, "LaterColliding": LaterColliding}
    runner = runner_for(registry)
    plan = plan_from_calls(["0"], [TaskCall("LaterColliding")], registry)
    colliding = {
        FREQ: OutputParameterSpec(publish_targets=("shared",)),
        "other": OutputParameterSpec(publish_targets=("shared",)),
    }
    monkeypatch.setattr(LaterColliding, "output_spec", colliding)
    summary = runner.run(plan)
    assert summary.status_counts == {"failed": 1}
    assert "Multiple outputs publish to 'shared'" in summary.errors["step:LaterColliding@0"]
    assert runner.store.value(("0", FREQ)) == 5.0


def fidelity_task(value: Any, output: str, published: tuple[str, ...] = ()) -> type[BaseTask]:
    class Fidelity(CheckFreq):
        name = "Fidelity"
        output_spec: ClassVar[Mapping[str, OutputParameterSpec]] = {
            output: OutputParameterSpec(publish_targets=published)
        }

        @override
        def postprocess(
            self, backend: BaseBackend, qid: str, run_result: RunResult
        ) -> PostProcessResult:
            return self.accept(outputs={output: value})

    return Fidelity


@pytest.mark.parametrize(
    ("value", "output", "published", "accepted"),
    [
        (0.0, "x90_gate_fidelity", (), True),
        (0.5, "x90_gate_fidelity", (), True),
        (1.0, "Readout_Fidelity", (), True),
        (-0.01, "x90_gate_fidelity", (), False),
        (1.01, "x90_gate_fidelity", (), False),
        (math.nan, "x90_gate_fidelity", (), False),
        (1.5, "score", ("readout_fidelity",), False),
        (1.5, "score", (), True),
    ],
)
def test_fidelity_outside_zero_to_one_fails_the_op(value, output, published, accepted):
    task = fidelity_task(value, output, published)
    registry = {**REGISTRY, "Fidelity": task}
    runner = runner_for(registry)
    summary = runner.run(plan_from_calls(["0"], [TaskCall("Fidelity")], registry))
    if accepted:
        assert summary.status_counts == {"committed": 1}, summary.errors
        return
    assert summary.status_counts == {"failed": 1}
    assert runner.store.keys() == (("0", FREQ), ("1", FREQ))


def test_a_task_id_factory_names_stored_values_and_task_results():
    ids = iter(["5e0c0a4e-0001", "5e0c0a4e-0002"])
    runner = runner_for(REGISTRY, task_id_factory=lambda: next(ids))
    runner.run(plan_from_calls(["0", "1"], [TaskCall("CheckFreq")], REGISTRY))
    named = {}
    for qid in ("0", "1"):
        record = runner.store.current((qid, FREQ))
        assert record is not None
        assert task_id_of(record) == record.task_id
        named[qid] = record.task_id
    assert set(named.values()) == {"5e0c0a4e-0001", "5e0c0a4e-0002"}
    assert set(runner.task_results) == set(named.values())
    assert runner.task_result(named["0"]) == runner.task_results[named["0"]]


def test_without_a_factory_the_id_is_derived_from_the_op():
    store = ParamStore()
    record, _ = store.commit(("0", FREQ), 5.0, at=0.0, source_op_id="seed")
    assert record.task_id == "" and task_id_of(record) == "seed#1"
    runner = runner_for(REGISTRY)
    runner.run(plan_from_calls(["0"], [TaskCall("CheckFreq")], REGISTRY))
    runner.run(plan_from_calls(["0"], [TaskCall("CheckFreq")], REGISTRY))
    ids = [task_id_of(r) for r in runner.store.history(("0", FREQ))[1:]]
    assert ids == ["step:CheckFreq@0#m1", "step:CheckFreq@0#m2"]


def test_an_empty_task_id_fails_the_op_before_anything_is_stored():
    runner = runner_for(REGISTRY, task_id_factory=lambda: "")
    summary = runner.run(plan_from_calls(["0"], [TaskCall("CheckFreq")], REGISTRY))
    assert summary.status_counts == {"failed": 1}
    assert "task_id_factory" in summary.errors["step:CheckFreq@0"]


class CountingProvider:
    def __init__(self, results: Mapping[str, TaskResultParameters]) -> None:
        self.results = dict(results)
        self.calls: list[str] = []

    def get_task_result_parameters(self, task_id: str) -> TaskResultParameters | None:
        self.calls.append(task_id)
        return self.results.get(task_id)


def provenance(value: float) -> TaskResultParameters:
    return {"input_parameters": {}, "run_parameters": {"shots": {"value": value, "unit": ""}}}


def test_task_results_are_looked_up_lazily_one_at_a_time():
    local = {"local": provenance(1)}
    external = CountingProvider({"external": provenance(2), "local": provenance(9)})
    provider = _SnapshotProvider({}, local, external)
    found = provider.get_task_result_parameters("local")
    assert found == provenance(1) and external.calls == []
    # The cache is referenced, not copied: a result recorded later is served too.
    local["later"] = provenance(3)
    assert provider.get_task_result_parameters("later") == provenance(3)
    served = provider.get_task_result_parameters("external")
    assert served == provenance(2) and external.calls == ["external"]
    assert served is not None
    served["run_parameters"]["shots"]["value"] = -1
    assert external.results["external"] == provenance(2)
    assert provider.get_task_result_parameters("missing") is None
    assert external.calls == ["external", "missing"]


class ChecksProvenance(CheckFreq):
    """Reads where its input came from, as Qubex tasks check a Rabi fit's conditions."""

    name = "ChecksProvenance"
    seen: ClassVar[list[Any]] = []

    @override
    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        record = backend.get_qubit_calibration_data(qid)[FREQ]
        type(self).seen.append(backend.get_task_result_parameters(record["task_id"]))
        return super().run(backend, qid)


def test_the_runner_asks_the_provider_only_for_what_a_task_looks_up():
    store = ParamStore()
    store.commit(("0", FREQ), 5.0, at=-1.0, source_op_id="db", task_id="db-task")
    store.commit(("1", FREQ), 6.0, at=-1.0, source_op_id="db", task_id="db-other")
    external = CountingProvider({"db-task": provenance(7)})
    registry = {**REGISTRY, "ChecksProvenance": ChecksProvenance}
    ChecksProvenance.seen.clear()
    runner = runner_for(registry, store=store, task_result_provider=external)
    calls = [TaskCall("ChecksProvenance", call_id="first"), TaskCall("CheckFreq")]
    summary = runner.run(plan_from_calls(["0"], calls, registry))
    assert summary.status_counts == {"committed": 2}
    assert external.calls == ["db-task"]
    assert ChecksProvenance.seen == [provenance(7)]
    assert runner.task_result("db-task") == provenance(7)


class Sink:
    def __init__(self, store: ParamStore, fail: Callable[[TaskRun], bool]) -> None:
        self.store = store
        self.fail = fail
        self.calls: list[dict[str, Any]] = []

    def persist_commit(
        self,
        op: TaskRun,
        target: str,
        result: PostProcessResult,
        committed: Mapping[ParamKey, Any],
        *,
        task_id: str,
        task_result: TaskResultParameters,
        now: float,
    ) -> None:
        self.calls.append(
            {
                "op": op.op_id,
                "committed": dict(committed),
                "task_id": task_id,
                "stored_before": {key: self.store.value(key) for key in committed},
                "outputs": sorted(result.output_parameters),
                "inputs": task_result["input_parameters"],
            }
        )
        if self.fail(op):
            raise ConnectionError("history database is down")


def test_a_commit_is_persisted_before_it_is_stored():
    store = seeded_store(q0=5.0)
    sink = Sink(store, fail=lambda op: False)
    ids = iter(["uuid-1", "uuid-2"])
    runner = runner_for(REGISTRY, store=store, commit_sink=sink, task_id_factory=lambda: next(ids))
    calls = [
        TaskCall("CheckFreq", run={"detuning": 1.0}),
        TaskCall("CheckFreq", call_id="probe", update_params=False),
    ]
    summary = runner.run(plan_from_calls(["0"], calls, REGISTRY))
    assert summary.status_counts == {"committed": 2}
    first, probe = sink.calls
    assert first["committed"] == {("0", FREQ): 6.0}
    assert first["stored_before"] == {("0", FREQ): 5.0}
    assert first["inputs"][FREQ]["value"] == 5.0
    record = store.current(("0", FREQ))
    assert record is not None and record.task_id == first["task_id"] == "uuid-1"
    assert probe["committed"] == {} and probe["task_id"] == "uuid-2"


def test_a_failed_persist_stores_nothing_and_blocks_dependents():
    store = seeded_store(q0=5.0, q1=6.0)
    sink = Sink(store, fail=lambda op: op.sites == ("0",))
    recorder = Recorder()
    runner = runner_for(REGISTRY, store=store, commit_sink=sink, observers=[recorder])
    calls = [TaskCall("CheckFreq", run={"detuning": 1.0}), TaskCall("CheckFreq", call_id="again")]
    summary = runner.run(plan_from_calls(["0", "1"], calls, REGISTRY))
    assert store.value(("0", FREQ)) == 5.0 and len(store.history(("0", FREQ))) == 1
    assert store.value(("1", FREQ)) == 6.0 + 1.0
    engine = runner.engine
    assert engine is not None
    assert engine.status("step:CheckFreq@0") == "failed"
    assert engine.status("step:again@0") == "blocked"
    assert "persistence failed" in summary.errors["step:CheckFreq@0"]
    assert "history database is down" in summary.errors["step:CheckFreq@0"]
    assert [op for op, _ in recorder.results] == ["step:CheckFreq@1", "step:again@1"]
    assert [op for op, _ in recorder.errors] == ["step:CheckFreq@0", "step:again@0"]
    assert summary.observer_errors == ()
    assert runner.task_results.keys() == {
        task_id_of(r) for r in store.history(("1", FREQ)) if r.source_op_id != "seed"
    }


def test_an_observer_error_never_fails_a_persisted_commit():
    class Broken(RunObserver):
        @override
        def on_task_result(
            self,
            op: TaskRun,
            target: str,
            result: PostProcessResult,
            committed: Mapping[ParamKey, Any],
            now: float,
        ) -> None:
            raise RuntimeError("display is down")

    store = seeded_store(q0=5.0)
    sink = Sink(store, fail=lambda op: False)
    runner = runner_for(REGISTRY, store=store, commit_sink=sink, observers=[Broken()])
    summary = runner.run(plan_from_calls(["0"], [TaskCall("CheckFreq")], REGISTRY))
    assert summary.status_counts == {"committed": 1}
    assert len(sink.calls) == 1 and len(summary.observer_errors) == 1
