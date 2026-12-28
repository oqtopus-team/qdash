"""Made-up calibration data for the demo chip (``qdash server start --demo-seeded``).

The data fills the metrics, chip, execution, and task result pages of a new instance, so work on
them needs no calibration run. Nothing here was measured or simulated: every execution carries
the :data:`SEED_TAG` tag and says so in its message. The values follow from the qubit and metric
names alone, so each seeded instance shows the same numbers; only the dates follow the clock.

Calibration state is written through the calibration state store, like a workflow's results. The
executions are inserted last, each with its position in the seed (:data:`SEED_KEY`), so a seed is
complete once every position is stored. An interrupted one is replaced as a whole. A chip with
executions of its own and no trace of a seed is left as it is, and no measured value or execution
is ever replaced.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from qdash.common.utils.datetime import get_timezone, now
from qdash.datamodel.execution import ExecutionModel, ExecutionStatusModel
from qdash.datamodel.system_info import SystemInfoModel
from qdash.datamodel.task import CouplingTaskModel, QubitTaskModel, TaskStatusModel
from qdash.plugin_sdk import ParameterModel, Unit

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from qdash.repository.calibration_state import CalibrationTargetType

SEED_TAG = "demo-seed"
SEED_KEY = "demo_seed"
"""The note of a seeded execution or task result: the position of its execution in the seed."""
SEED_MESSAGE = "Made-up demo data; nothing was measured."
FALLBACK_QUBIT_FREQUENCY = 5.0
"""GHz, for a configuration preset that states no drive frequency."""


@dataclass(frozen=True)
class DemoChip:
    """The chip to seed: its owner, its targets, and its simulated qubit frequencies in GHz."""

    project_id: str
    username: str
    chip_id: str
    backend: str
    qids: tuple[str, ...]
    coupling_ids: tuple[str, ...]
    qubit_frequencies: Mapping[str, float]


@dataclass(frozen=True)
class _Metric:
    """One task output: the values lie within ``spread`` of ``center``."""

    name: str
    unit: Unit
    center: float
    spread: float
    error: float | None
    digits: int
    description: str


@dataclass(frozen=True)
class _Task:
    """A calibration task with the outputs the Qubex plugin declares for it."""

    name: str
    seconds: int
    metrics: tuple[_Metric, ...]


_FREQUENCY = "qubit_frequency"
_SPECTROSCOPY = (
    _Task(
        "CheckRamsey",
        25,
        (
            # The center is the frequency of the simulated qubit; see _value().
            _Metric(_FREQUENCY, Unit.GHz, 0.0, 2e-5, 5e-6, 6, "Qubit frequency"),
            _Metric("t2_star", Unit.us, 28.0, 12.0, 1.5, 2, "T2* time"),
        ),
    ),
    _Task(
        "CheckRabi",
        20,
        (
            _Metric("rabi_frequency", Unit.MHz, 12.5, 0.8, 0.05, 3, "Rabi oscillation frequency"),
            _Metric("rabi_r2", Unit.none, 0.97, 0.02, None, 4, "Rabi fit R²"),
        ),
    ),
    _Task(
        "CheckEFChevron",
        30,
        (_Metric("qubit_anharmonicity", Unit.MHz, -390.0, 35.0, 0.4, 2, "Qubit anharmonicity"),),
    ),
)
# The ranges keep T2 below 2 T1 on every qubit.
_COHERENCE = (
    _Task("CheckT1", 35, (_Metric("t1", Unit.us, 80.0, 25.0, 3.0, 2, "T1 time"),)),
    _Task("CheckT2Echo", 40, (_Metric("t2_echo", Unit.us, 75.0, 30.0, 4.5, 2, "T2 echo time"),)),
)
_FIDELITY = (
    _Task(
        "ReadoutClassification",
        15,
        (
            _Metric(
                "average_readout_fidelity", Unit.au, 0.972, 0.022, 0.002, 5,
                "Average readout fidelity",
            ),
        ),
    ),
    _Task(
        "RandomizedBenchmarking",
        50,
        (
            _Metric(
                "average_gate_fidelity", Unit.au, 0.9985, 0.0012, 0.0001, 6,
                "Average gate fidelity",
            ),
        ),
    ),
    _Task(
        "X90InterleavedRandomizedBenchmarking",
        55,
        (_Metric("x90_gate_fidelity", Unit.au, 0.9989, 0.0009, 0.0001, 6, "X90 gate fidelity"),),
    ),
)  # fmt: skip
_TWO_QUBIT = (
    _Task(
        "CheckBellStateTomography",
        45,
        (_Metric("bell_state_fidelity", Unit.au, 0.952, 0.032, 0.004, 5, "Bell state fidelity"),),
    ),
    _Task(
        "ZX90InterleavedRandomizedBenchmarking",
        70,
        (_Metric("zx90_gate_fidelity", Unit.au, 0.983, 0.012, 0.001, 5, "ZX90 gate fidelity"),),
    ),
)


@dataclass(frozen=True)
class _Execution:
    """One execution: it runs each task on every target and may fail at one of them."""

    name: str
    ago: timedelta
    target_type: CalibrationTargetType
    tasks: tuple[_Task, ...]
    fails_at: tuple[int, int] | None = None
    """The positions of the task and target that fail; what follows them is skipped."""
    failure: str = ""


_EXECUTIONS = (
    _Execution(
        "demo_one_qubit_calibration",
        timedelta(days=6),
        "qubit",
        (*_SPECTROSCOPY, *_COHERENCE, *_FIDELITY),
    ),
    _Execution("demo_coherence_check", timedelta(days=4), "qubit", _COHERENCE),
    _Execution(
        "demo_two_qubit_calibration",
        timedelta(days=3),
        "coupling",
        _TWO_QUBIT,
        fails_at=(0, 5),
        failure="Bell state fidelity 0.41 is below the acceptance limit 0.80",
    ),
    _Execution("demo_two_qubit_calibration", timedelta(days=2), "coupling", _TWO_QUBIT),
    _Execution("demo_one_qubit_recheck", timedelta(days=1), "qubit", (*_COHERENCE, _FIDELITY[0])),
    _Execution(
        "demo_coherence_check",
        timedelta(hours=3),
        "qubit",
        _COHERENCE,
        fails_at=(1, 9),
        failure="T2 echo fit did not converge: R² = 0.31 is below the threshold 0.60",
    ),
)


@dataclass
class _Seed:
    """The models to store, and the latest successful value of each target's parameters."""

    executions: list[ExecutionModel] = field(default_factory=list)
    tasks: list[tuple[QubitTaskModel | CouplingTaskModel, ExecutionModel]] = field(
        default_factory=list
    )
    state: dict[tuple[CalibrationTargetType, str], dict[str, Any]] = field(default_factory=dict)


def _variation(*key: str) -> float:
    """A fixed number in [-1, 1] for ``key``."""
    digest = hashlib.sha256("/".join(key).encode()).digest()
    return int.from_bytes(digest[:8], "big") / (2**63) - 1.0


def _value(metric: _Metric, chip: DemoChip, qid: str, run: str) -> float:
    """The value of ``metric`` on ``qid``, which drifts a little from run to run."""
    center = metric.center
    if metric.name == _FREQUENCY:
        # The simulator's own frequency: tasks that read the stored one stay on resonance.
        center = chip.qubit_frequencies.get(qid, FALLBACK_QUBIT_FREQUENCY)
    offset = 0.85 * _variation(metric.name, qid) + 0.15 * _variation(metric.name, qid, run)
    return round(center + metric.spread * offset, metric.digits)


def _task_result(
    task: _Task,
    chip: DemoChip,
    execution: _Execution,
    execution_id: str,
    qid: str,
    status: TaskStatusModel,
    start_at: datetime,
    note: dict[str, Any],
) -> QubitTaskModel | CouplingTaskModel:
    skipped = status == TaskStatusModel.SKIPPED
    end_at = start_at if skipped else start_at + timedelta(seconds=task.seconds)
    task_id = f"{SEED_TAG}-{execution_id}-{task.name}-{qid}"
    outputs: dict[str, Any] = {}
    if status == TaskStatusModel.COMPLETED:
        outputs = {
            metric.name: ParameterModel(
                value=_value(metric, chip, qid, execution_id.partition("-")[2]),
                error=metric.error,
                unit=str(metric.unit),
                description=metric.description,
                calibrated_at=end_at,
                execution_id=execution_id,
                task_id=task_id,
            ).model_dump()
            for metric in task.metrics
        }
    message = {
        TaskStatusModel.COMPLETED: f"{task.name} is completed",
        TaskStatusModel.FAILED: execution.failure,
        TaskStatusModel.SKIPPED: "Skipped because an earlier task failed",
    }[status]
    model = QubitTaskModel if execution.target_type == "qubit" else CouplingTaskModel
    return model(
        project_id=chip.project_id,
        task_id=task_id,
        name=task.name,
        qid=qid,
        status=status,
        message=message,
        output_parameters=outputs,
        output_parameter_names=list(outputs),
        note=note,
        start_at=start_at,
        end_at=end_at,
        elapsed_time=end_at - start_at,
        system_info=SystemInfoModel(created_at=start_at, updated_at=end_at),
    )


def _task_status(position: tuple[int, int], fails_at: tuple[int, int] | None) -> TaskStatusModel:
    if fails_at is None or position < fails_at:
        return TaskStatusModel.COMPLETED
    return TaskStatusModel.FAILED if position == fails_at else TaskStatusModel.SKIPPED


def build_seed(chip: DemoChip, *, at: datetime, allocate_id: Callable[[datetime], str]) -> _Seed:
    """The executions and task results that end before ``at``, oldest first.

    ``allocate_id`` returns the ID of an execution that started at the given time.
    """
    seed = _Seed()
    for position, execution in enumerate(_EXECUTIONS):
        note = {SEED_KEY: position}
        start_at = at - execution.ago
        execution_id = allocate_id(start_at)
        targets = chip.qids if execution.target_type == "qubit" else chip.coupling_ids
        results = []
        clock = start_at
        for task_index, task in enumerate(execution.tasks):
            # The targets run in parallel, as a MUX-parallel workflow does.
            for target_index, qid in enumerate(targets):
                status = _task_status((task_index, target_index), execution.fails_at)
                results.append(
                    _task_result(task, chip, execution, execution_id, qid, status, clock, note)
                )
            clock = max(clock, *(result.end_at for result in results if result.end_at))
        failed = execution.fails_at is not None
        model = ExecutionModel(
            project_id=chip.project_id,
            username=chip.username,
            name=execution.name,
            execution_id=execution_id,
            calib_data_path="",
            note=note,
            status=ExecutionStatusModel.FAILED if failed else ExecutionStatusModel.COMPLETED,
            tags=[SEED_TAG, execution.name],
            chip_id=chip.chip_id,
            start_at=start_at,
            end_at=clock,
            elapsed_time=clock - start_at,
            message=f"{execution.failure}. {SEED_MESSAGE}" if failed else SEED_MESSAGE,
            system_info=SystemInfoModel(created_at=start_at, updated_at=clock),
            backend=chip.backend,
        )
        seed.executions.append(model)
        for result in results:
            seed.tasks.append((result, model))
            if result.output_parameters:
                target = (execution.target_type, result.qid)
                seed.state.setdefault(target, {}).update(result.output_parameters)
    return seed


def _writable(parameters: Mapping[str, Any], stored: Mapping[str, Any]) -> dict[str, Any]:
    """The seeded ``parameters`` a target may get.

    A target without measured values gets all. Another keeps what it has, except for values of an
    interrupted seed, whose task results are gone.
    """
    seeded = {
        name
        for name, value in stored.items()
        if isinstance(value, dict) and str(value.get("task_id", "")).startswith(f"{SEED_TAG}-")
    }
    if len(seeded) == len(stored):
        return dict(parameters)
    return {name: value for name, value in parameters.items() if name in seeded}


def _allocator(chip: DemoChip) -> Callable[[datetime], str]:
    """Execution IDs from the project's counters, so no later execution gets the same one."""
    from zoneinfo import ZoneInfo

    from qdash.repository.execution_counter import MongoExecutionCounterRepository

    counters = MongoExecutionCounterRepository()
    zone = ZoneInfo(get_timezone())

    def allocate(start_at: datetime) -> str:
        date = start_at.astimezone(zone).strftime("%Y%m%d")
        index = counters.get_next_index(date, chip.username, chip.chip_id, chip.project_id)
        return f"{date}-{index:03d}"

    return allocate


def seed_demo_chip(chip: DemoChip, *, at: datetime | None = None) -> str:
    """Store the seed of ``chip``, or complete an interrupted one; return what was done."""
    from qdash.dbmodel.execution.execution_history import ExecutionHistoryDocument
    from qdash.dbmodel.execution.task_result_history import TaskResultHistoryDocument
    from qdash.repository.calibration_state import (
        CalibrationTarget,
        CalibrationWriteOptions,
        MongoCalibrationStateStore,
    )
    from qdash.repository.lookups import current_cooldown_id, user_id_for_username

    scope = {"project_id": chip.project_id, "chip_id": chip.chip_id}
    seeded = {**scope, "tags": SEED_TAG, f"note.{SEED_KEY}": {"$exists": True}}
    positions = {doc.note[SEED_KEY] for doc in ExecutionHistoryDocument.find(seeded).run()}
    if positions >= set(range(len(_EXECUTIONS))):
        return f"chip {chip.chip_id} already has the demo data"
    interrupted = positions or TaskResultHistoryDocument.find_one(seeded).run() is not None
    if not interrupted and ExecutionHistoryDocument.find_one(scope).run() is not None:
        return f"chip {chip.chip_id} already has executions; no demo data added"

    seed = build_seed(chip, at=at or now(), allocate_id=_allocator(chip))
    # What an interrupted seed left goes only after its replacement is stored, so a second
    # interruption still leaves a trace of it.
    stale = {**seeded, "execution_id": {"$nin": [model.execution_id for model in seed.executions]}}
    user_id = user_id_for_username(chip.username)
    cooldown_id = current_cooldown_id(project_id=chip.project_id, chip_id=chip.chip_id)
    TaskResultHistoryDocument.insert_many(
        [
            TaskResultHistoryDocument.from_datamodel(
                task, model, user_id=user_id, cooldown_id=cooldown_id
            )
            for task, model in seed.tasks
        ]
    )
    TaskResultHistoryDocument.find(stale).delete().run()
    store = MongoCalibrationStateStore()
    options = CalibrationWriteOptions(username=chip.username, source="seed_import")
    for (target_type, qid), parameters in seed.state.items():
        target = CalibrationTarget(chip.project_id, chip.chip_id, qid, target_type)
        stored = store.read_parameters(target)
        writable = {} if stored is None else _writable(parameters, stored)
        if writable:
            store.apply_parameters(target, writable, options)
    ExecutionHistoryDocument.find(stale).delete().run()
    ExecutionHistoryDocument.insert_many(
        [
            ExecutionHistoryDocument.from_execution_model(model, user_id=user_id)
            for model in seed.executions
        ]
    )
    return f"added made-up data: {len(seed.executions)} executions, {len(seed.tasks)} task results"
