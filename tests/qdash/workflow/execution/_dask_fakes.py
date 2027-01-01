"""Fakes the Dask worker processes of the V2 tests build: imported there by reference.

The calibration state store keeps its records in a file, locked for each primitive, so
every process shares one store as they would share a database; the backend logs what it
does to a file, so the test process sees what each worker process did and when.
"""

from __future__ import annotations

import fcntl
import json
import os
import threading
import time
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar

from pymongo.errors import AutoReconnect
from typing_extensions import override

from qdash.plugin_sdk import (
    BackendCapability,
    BatchCapability,
    InputParameterSpec,
    OutputParameterSpec,
    RunParameterSpec,
)
from qdash.repository.calibration_state import InMemoryCalibrationStateStore
from qdash.repository.calibration_state.inmemory import (
    InMemoryCalibrationRecord,
    InMemoryHistoryEntry,
)
from qdash.repository.daily_history import SnapshotSource
from qdash.repository.inmemory.chip_history import InMemoryChipHistoryRepository
from qdash.repository.inmemory.task_result_history import InMemoryTaskResultHistoryRepository
from qdash.workflow.execution.dask_executor import WorkerResources
from qdash.workflow.execution.task.results.history_recorder import TaskHistoryRecorder

from ..core.fakes import FREQ, CheckAmplitude, CheckFreq, FakeBackend

if TYPE_CHECKING:
    from collections.abc import Generator, Mapping

    from qdash.plugin_sdk import BaseBackend, BaseTask, PostProcessResult, RunResult


class SharedCalibrationStateStore(InMemoryCalibrationStateStore):
    """An in-memory store whose records live in a file every process reads and writes.

    Each primitive the atomic store builds on runs under an exclusive file lock on fresh
    records, as each would be one database operation: a conditional update another process
    raced fails as it would on a database.
    """

    _PRIMITIVES: ClassVar[tuple[str, ...]] = ("_find", "_load")
    _WRITES: ClassVar[tuple[str, ...]] = ("_update", "_insert", "_record_history", "seed")

    def __init__(self, path: str) -> None:
        super().__init__()
        self._path = Path(path)
        self._guard = threading.RLock()
        self._depth = 0

    @contextmanager
    def _shared(self, *, write: bool) -> Generator[None]:
        with self._guard:
            if self._depth:
                yield
                return
            with Path(f"{self._path}.lock").open("a") as handle:
                fcntl.flock(handle, fcntl.LOCK_EX)
                self._depth += 1
                try:
                    if self._path.exists():
                        self._restore(json.loads(self._path.read_text(), object_hook=_decode))
                    yield
                    if write:
                        temporary = self._path.with_suffix(".tmp")
                        temporary.write_text(json.dumps(self._dump(), default=_encode))
                        temporary.replace(self._path)
                finally:
                    self._depth -= 1

    def _dump(self) -> dict[str, Any]:
        return {
            "records": [[key, asdict(record)] for key, record in self._records.items()],
            "next_key": self._next_key,
            "snapshots": [[list(key), asdict(entry)] for key, entry in self._snapshots.items()],
        }

    def _restore(self, state: dict[str, Any]) -> None:
        self._records = {
            key: InMemoryCalibrationRecord(**fields) for key, fields in state["records"]
        }
        self._next_key = state["next_key"]
        self._snapshots = {
            (key[0], key[1], key[2], key[3]): _history_entry(fields)
            for key, fields in state["snapshots"]
        }

    @override
    def _find(self, *args: Any, **kwargs: Any) -> Any:
        with self._shared(write=False):
            return super()._find(*args, **kwargs)

    @override
    def _load(self, *args: Any, **kwargs: Any) -> Any:
        with self._shared(write=False):
            return super()._load(*args, **kwargs)

    @override
    def _update(self, *args: Any, **kwargs: Any) -> Any:
        with self._shared(write=True):
            return super()._update(*args, **kwargs)

    @override
    def _insert(self, *args: Any, **kwargs: Any) -> Any:
        with self._shared(write=True):
            return super()._insert(*args, **kwargs)

    @override
    def _record_history(self, *args: Any, **kwargs: Any) -> Any:
        with self._shared(write=True):
            return super()._record_history(*args, **kwargs)

    @override
    def seed(self, *args: Any, **kwargs: Any) -> None:
        with self._shared(write=True):
            super().seed(*args, **kwargs)


def _history_entry(fields: dict[str, Any]) -> InMemoryHistoryEntry:
    fields = dict(fields)
    source = SnapshotSource(**fields.pop("source"))
    return InMemoryHistoryEntry(**fields, source=source)


def _encode(value: object) -> Any:
    if isinstance(value, datetime):
        return {"__datetime__": value.isoformat()}
    raise TypeError(f"{value!r} is not stored")


def _decode(found: dict[str, Any]) -> Any:
    if set(found) == {"__datetime__"}:
        return datetime.fromisoformat(found["__datetime__"])
    return found


class FileEvents(list[Any]):
    """A backend's event list that also appends each event, with the process ID and the
    time, to a file every process writes to."""

    def __init__(self, path: str) -> None:
        super().__init__()
        self.path = path

    @override
    def append(self, event: Any) -> None:
        super().append(event)
        line = json.dumps([os.getpid(), time.time(), *event])
        with Path(self.path).open("a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            handle.write(line + "\n")


class LoggingBackend(FakeBackend):
    """The fake backend, logging its sessions (by its ID) and measurements to ``log_path``.

    It takes ``connect_delay`` seconds to set a session up, and with ``fail_disconnect``
    its sessions fail to close."""

    def __init__(
        self,
        log_path: str,
        *,
        connect_delay: float = 0.0,
        fail_disconnect: bool = False,
        max_one_qubit_batch: int | None = None,
    ) -> None:
        super().__init__()
        self.events = FileEvents(log_path)
        self.connect_delay, self.fail_disconnect = connect_delay, fail_disconnect
        self.max_one_qubit_batch = max_one_qubit_batch

    @override
    def get_capabilities(self) -> tuple[BackendCapability, ...]:
        """The fake's capabilities, its qubit batch bound replaced when it was given one."""
        found = super().get_capabilities()
        if self.max_one_qubit_batch is None:
            return found
        bound = BatchCapability(
            max_one_qubit_batch=self.max_one_qubit_batch, max_two_qubit_batch=64
        )
        return (*(c for c in found if not isinstance(c, BatchCapability)), bound)

    @override
    def connect(self) -> None:
        self.events.append(("connect", id(self)))
        time.sleep(self.connect_delay)

    @override
    def disconnect(self) -> None:
        self.events.append(("disconnect", id(self)))
        if self.fail_disconnect:
            raise ConnectionError("the session did not close")


class DyingStore(SharedCalibrationStateStore):
    """The shared store, in a worker process that dies right after its first write landed."""

    @override
    def _update(self, *args: Any, **kwargs: Any) -> Any:
        found = super()._update(*args, **kwargs)
        os._exit(1)
        return found


class LosesTheFirstAck(SharedCalibrationStateStore):
    """The shared store, which loses the acknowledgment of the first write any process made."""

    @override
    def _update(self, *args: Any, **kwargs: Any) -> Any:
        found = super()._update(*args, **kwargs)
        try:
            self._path.with_suffix(".lost").touch(exist_ok=False)
        except FileExistsError:
            return found
        raise AutoReconnect("acknowledgment lost")


class SlowWritingStore(SharedCalibrationStateStore):
    """The shared store, whose writes take ``WRITE_S`` seconds, logged as they begin."""

    WRITE_S: ClassVar[float] = 1.0

    def __init__(self, path: str, log_path: str) -> None:
        super().__init__(path)
        self._events = FileEvents(log_path)

    @override
    def _update(self, *args: Any, **kwargs: Any) -> Any:
        self._events.append(("write", "store", 0.0))
        time.sleep(self.WRITE_S)
        return super()._update(*args, **kwargs)


class UnreadableStore(SharedCalibrationStateStore):
    """The shared store, which a worker process cannot read."""

    @override
    def _find(self, *args: Any, **kwargs: Any) -> Any:
        raise OSError("the calibration database is unreachable")


class Measured(CheckFreq):
    """CheckFreq that measures for ``delay`` seconds and logs when it started and ended."""

    name = "Measured"
    run_spec: ClassVar[Mapping[str, RunParameterSpec]] = {
        **CheckFreq.run_spec,
        "delay": RunParameterSpec(value_type="float", default=0.0),
    }

    @override
    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        assert isinstance(backend, FakeBackend)
        delay = self.run_float("delay") or 0.0
        backend.events.append(("start", qid, delay))
        time.sleep(delay)
        backend.events.append(("end", qid, delay))
        return super().run(backend, qid)


class MeasuredInCr(Measured):
    """Measured, in another session mode of the backend (a test maps it to one)."""

    name = "MeasuredInCr"


class Crash(CheckFreq):
    """A measurement during which its worker process dies."""

    name = "Crash"

    @override
    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        assert isinstance(backend, FakeBackend)
        backend.events.append(("start", qid, -1.0))
        time.sleep(0.3)
        os._exit(1)


class WorkerHistory(InMemoryTaskResultHistoryRepository):
    """A worker process's own task history."""

    def set_source_task_id(
        self, *, project_id: str | None, task_id: str, source_task_id: str
    ) -> None:
        """Not used by V2 runs."""


class ChangesOutputs(CheckFreq):
    """A frequency check whose task code starts publishing one more output while it
    measures (as a plugin upgraded under a running worker might)."""

    name = "ChangesOutputs"

    @override
    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        type(self).output_spec = {**CheckFreq.output_spec, "extra": OutputParameterSpec()}
        return super().run(backend, qid)


class RejectsNegative(CheckFreq):
    """A frequency check whose fit fails on a frequency below zero."""

    name = "RejectsNegative"

    @override
    def postprocess(
        self, backend: BaseBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        if run_result.raw_result < 0:
            return self.reject("no resonance found")
        return super().postprocess(backend, qid, run_result)


class TunePulse(CheckFreq):
    """Calibrates the pulse again from the stored one. A new readout point voids it; a
    refined frequency does not."""

    name = "TunePulse"
    input_spec: ClassVar[Mapping[str, InputParameterSpec]] = {
        FREQ: InputParameterSpec.database_or_default(default=5.0, invalidates_outputs=False),
        "readout": InputParameterSpec.database_or_default(default=1.0),
        "pulse": InputParameterSpec.database_or_default(default=0.5),
    }
    output_spec: ClassVar[Mapping[str, OutputParameterSpec]] = {"pulse": OutputParameterSpec()}

    @override
    def postprocess(
        self, backend: BaseBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        return self.accept(outputs={"pulse": (self.input_float("pulse") or 0.0) + 0.1})


class TuneReadout(CheckFreq):
    """Moves the readout point."""

    name = "TuneReadout"
    output_spec: ClassVar[Mapping[str, OutputParameterSpec]] = {"readout": OutputParameterSpec()}

    @override
    def postprocess(
        self, backend: BaseBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        return self.accept(outputs={"readout": run_result.raw_result})


class UsePulse(CheckFreq):
    """Measures with the stored pulse."""

    name = "UsePulse"
    input_spec: ClassVar[Mapping[str, InputParameterSpec]] = {
        **CheckFreq.input_spec,
        "pulse": InputParameterSpec.database_or_default(default=0.5),
    }
    output_spec: ClassVar[Mapping[str, OutputParameterSpec]] = {"echo": OutputParameterSpec()}

    @override
    def postprocess(
        self, backend: BaseBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        return self.accept(outputs={"echo": self.input_float("pulse") or 0.0})


REGISTRY: dict[str, type[BaseTask]] = {
    task.name: task
    for task in (
        CheckFreq,
        CheckAmplitude,
        Measured,
        MeasuredInCr,
        Crash,
        ChangesOutputs,
        RejectsNegative,
        TunePulse,
        TuneReadout,
        UsePulse,
    )
}


@dataclass(frozen=True)
class FakeWorkerFactory:
    """Builds a worker process's resources on the shared store and the shared log, with
    the failures its flags ask for."""

    store_path: str
    log_path: str
    connect_delay: float = 0.0
    fail_disconnect: bool = False
    die_after_write: bool = False
    lose_first_ack: bool = False
    fail_reads: bool = False
    slow_writes: bool = False
    max_one_qubit_batch: int | None = None

    def __call__(self) -> WorkerResources:
        store_class = (
            DyingStore
            if self.die_after_write
            else LosesTheFirstAck
            if self.lose_first_ack
            else UnreadableStore
            if self.fail_reads
            else SharedCalibrationStateStore
        )
        store = (
            SlowWritingStore(self.store_path, self.log_path)
            if self.slow_writes
            else store_class(self.store_path)
        )
        backend = LoggingBackend(
            self.log_path,
            connect_delay=self.connect_delay,
            fail_disconnect=self.fail_disconnect,
            max_one_qubit_batch=self.max_one_qubit_batch,
        )
        return WorkerResources(
            backend=backend,
            state_store=store,
            history=TaskHistoryRecorder(WorkerHistory(), InMemoryChipHistoryRepository(), None),
            task_registry=REGISTRY,
        )


class Unpicklable:
    """A value that refuses to be sent to another process."""

    @override
    def __reduce__(self) -> Any:
        raise TypeError("this factory cannot be sent to a worker process")


@dataclass(frozen=True)
class UnsendableWorkerFactory(FakeWorkerFactory):
    """A worker factory that cannot be pickled, so its batches are never sent."""

    poison: Unpicklable = field(default_factory=Unpicklable)


def read_log(path: str) -> list[list[Any]]:
    """Every logged event as ``[pid, time, kind, ...]``, in the order written."""
    if not Path(path).exists():
        return []
    return [json.loads(line) for line in Path(path).read_text().splitlines() if line]
