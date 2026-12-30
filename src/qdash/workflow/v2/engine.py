"""The admission engine: the only place that decides what may touch the hardware now.

A policy proposes batches; the engine admits a batch only when every check passes:

* every op is the one submitted under its ID and is ready: its read/write predecessors are
  done;
* every input is valid in the store from now through the batch's estimated end of
  acquisition;
* every resource claim fits (``exclusive``, ``count``, ``budget``, ``mode``), none is
  quarantined, and the batch respects the profile's size and compatibility;
* the crosstalk rule admits each op next to everything already on the hardware.

Work then moves through three macro-phases. ``hardware`` (prepare through drain) holds the
physical and host claims and releases them all at once; ``analyze`` holds only an analysis
slot, so the hardware already serves the next batch; ``commit`` writes the store after
re-checking that every input the op was bound to is still the current, non-invalidated
version.

A hardware failure whose effect is unknown (``ambiguous``) quarantines the physical
resources it held: nothing is replayed on them until an operator releases them, because a
measurement may have left the device in an unknown state. While anything is quarantined, an
op that would run alone on the whole chip (an unmapped site or role) is not admitted either.

Resources are held by internal holder IDs (``#h<n>`` for batches, ``#a<n>`` for analyses),
never by caller-visible batch IDs, so no batch ID a caller chooses can release or reuse
another batch's claims. Every placement is tentative until :meth:`Engine.admit`
commits it, and every failure path rolls it back.

The engine never reads a clock: callers pass ``now``. The simulator and a live executor
drive the same engine.
"""

from __future__ import annotations

import hashlib
import json
from collections import deque
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Literal

from qdash.workflow.v2.crosstalk import ActiveSet, CrosstalkRule, NoCrosstalk
from qdash.workflow.v2.model import (
    CHIP_SCOPE,
    HOST_ANALYSIS,
    SHARED_SCOPE,
    Batch,
    Claim,
    Device,
    HardwareProfile,
    ParamKey,
    ResourceSpec,
    TaskRun,
    check_limit,
)
from qdash.workflow.v2.policy import Context
from qdash.workflow.v2.state import DependencyTracker, ParamStore

if TYPE_CHECKING:
    from collections.abc import Callable, Container, Iterable, Iterator, Mapping

    from qdash.workflow.v2.policy import Policy

__all__ = [
    "UNSUCCESSFUL",
    "Admission",
    "AdmissionError",
    "Engine",
    "Event",
    "EventLog",
    "OpStatus",
    "PolicyStallError",
    "ResourceTracker",
]

OpStatus = Literal[
    "pending",
    "ready",
    "hardware",
    "awaiting_analysis",
    "analyzing",
    "awaiting_commit",
    "committed",
    "failed",
    "blocked",
    "ambiguous",
]
TERMINAL: frozenset[str] = frozenset({"committed", "failed", "blocked", "ambiguous"})
UNSUCCESSFUL: frozenset[str] = frozenset({"failed", "blocked", "ambiguous"})
IN_FLIGHT: frozenset[str] = frozenset(
    {"hardware", "awaiting_analysis", "analyzing", "awaiting_commit"}
)
QUARANTINE = "quarantine"
"""Blocker name of an op waiting on a quarantine, woken by an operator release."""
_NEW_HOLDER = "#new"
"""Holder used to check a claim set for a slot not created yet; never generated."""
_EPS = 1e-9


@dataclass(frozen=True)
class _RefreshOrder:
    """The engine's view of submitted ops that a refresh writer orders itself against."""

    engine: Engine

    def unstarted(self, op_id: str) -> bool:
        return self.engine.status(op_id) in ("pending", "ready")

    def running(self, op_id: str) -> bool:
        return self.engine.status(op_id) in IN_FLIGHT

    def ancestors(self, op_id: str) -> set[str]:
        return self.engine.ancestors(op_id)


class AdmissionError(RuntimeError):
    """A batch was submitted that the engine cannot admit now."""


class PolicyStallError(RuntimeError):
    """The policy chose nothing although an op was admissible and nothing was running."""


@dataclass(frozen=True, slots=True)
class Admission:
    ok: bool
    reason: str = ""

    def __bool__(self) -> bool:
        return self.ok


@dataclass(frozen=True, slots=True)
class Event:
    seq: int
    time: float
    kind: str
    op_ids: tuple[str, ...] = ()
    batch_id: str | None = None
    detail: str = ""


class EventLog:
    """Append-only record of every engine decision, for replay and profiling.

    ``max_events`` bounds memory on long runs: only the most recent events are kept, while
    ``seq`` keeps counting every event ever appended (:attr:`total`). ``None`` keeps all.
    """

    def __init__(self, *, max_events: int | None = None) -> None:
        check_limit("max_events", max_events)
        self.max_events = max_events
        self._events: deque[Event] = deque(maxlen=max_events)
        self._seq = 0

    @property
    def total(self) -> int:
        """How many events were ever appended, dropped ones included."""
        return self._seq

    def append(
        self,
        time: float,
        kind: str,
        op_ids: Iterable[str] = (),
        batch_id: str | None = None,
        detail: str = "",
    ) -> Event:
        event = Event(self._seq, time, kind, tuple(op_ids), batch_id, detail)
        self._seq += 1
        self._events.append(event)
        return event

    def __iter__(self) -> Iterator[Event]:
        return iter(self._events)

    def __len__(self) -> int:
        """How many events are retained."""
        return len(self._events)

    def of_kind(self, kind: str) -> tuple[Event, ...]:
        return tuple(e for e in self._events if e.kind == kind)

    def digest(self) -> str:
        rows = [
            (e.seq, round(e.time, 9), e.kind, e.op_ids, e.batch_id, e.detail) for e in self._events
        ]
        return hashlib.sha256(json.dumps(rows, separators=(",", ":")).encode()).hexdigest()


def _whole_chip(claim: Claim) -> bool:
    return claim.resource == CHIP_SCOPE and claim.mode != SHARED_SCOPE


class ResourceTracker:
    """Who holds what, per resource kind, with per-holder contributions.

    Claims of one holder (a batch) are acquired atomically and released together in
    ``O(|claims|)``. An ``exclusive`` resource may be re-claimed by the holder that has it,
    so ops fused into one batch share it. ``peak`` changes only through :meth:`note_peak`,
    which the engine calls for committed holders, so tentative placements never show up.
    """

    def __init__(self, specs: Mapping[str, ResourceSpec]) -> None:
        self._specs = dict(specs)
        self._used: dict[str, float] = {}
        self._holders: dict[str, dict[str, float]] = {}
        self._modes: dict[str, str] = {}
        self._held: dict[str, dict[str, float]] = {}
        self.quarantined: set[str] = set()
        self.peak: dict[str, float] = {}

    def spec(self, resource: str) -> ResourceSpec:
        found = self._specs.get(resource)
        return found if found is not None else ResourceSpec(resource)

    def used(self, resource: str) -> float:
        return self._used.get(resource, 0.0)

    def mode(self, resource: str) -> str | None:
        return self._modes.get(resource)

    def holders(self, resource: str) -> dict[str, float]:
        """``holder -> amount`` currently holding ``resource`` (a copy)."""
        return dict(self._holders.get(resource, {}))

    @property
    def holder_count(self) -> int:
        """How many holders hold anything; zero once all work has released its claims."""
        return len(self._held)

    def held_by(self, holder: str) -> dict[str, float]:
        """``resource -> amount`` that ``holder`` holds (a copy)."""
        return dict(self._held.get(holder, {}))

    def _quarantine_reason(self, claim: Claim) -> str | None:
        if claim.resource in self.quarantined:
            return f"quarantined:{claim.resource}"
        if self.quarantined and _whole_chip(claim):
            return f"quarantined:{min(self.quarantined)}"
        return None

    def check(self, holder: str, claims: Iterable[Claim]) -> str | None:
        """Why ``claims`` cannot be acquired by ``holder`` now, or ``None`` if they can."""
        extra: dict[str, float] = {}
        modes: dict[str, str] = {}
        for claim in claims:
            name = claim.resource
            quarantined = self._quarantine_reason(claim)
            if quarantined is not None:
                return quarantined
            kind = self.spec(name).kind
            if kind == "exclusive":
                holders = self._holders.get(name, {})
                if holders and holder not in holders:
                    return f"busy:{name}"
            elif kind == "mode":
                if claim.mode is None:
                    raise ValueError(f"mode claim on {name!r} has no value")
                if modes.setdefault(name, claim.mode) != claim.mode:
                    return f"mode:{name}"
                current = self._modes.get(name)
                if current is not None and current != claim.mode:
                    return f"mode:{name}"
            else:
                if kind == "count" and claim.amount != int(claim.amount):
                    raise ValueError(f"count claim on {name!r} needs an integral amount")
                extra[name] = extra.get(name, 0.0) + claim.amount
        for name, amount in extra.items():
            if self.used(name) + amount > self.spec(name).capacity + _EPS:
                return f"capacity:{name}"
        return None

    def acquire(self, holder: str, claims: Iterable[Claim]) -> None:
        """Acquire every claim for ``holder`` or none of them."""
        claims = tuple(claims)
        reason = self.check(holder, claims)
        if reason is not None:
            raise AdmissionError(reason)
        self._apply(holder, claims)

    def _apply(self, holder: str, claims: Iterable[Claim]) -> None:
        held = self._held.setdefault(holder, {})
        for claim in claims:
            name = claim.resource
            kind = self.spec(name).kind
            holders = self._holders.setdefault(name, {})
            if kind == "exclusive":
                holders[holder] = 1.0
                held[name] = 1.0
            elif kind == "mode":
                self._modes[name] = claim.mode or ""
                holders.setdefault(holder, 0.0)
                held.setdefault(name, 0.0)
            else:
                holders[holder] = holders.get(holder, 0.0) + claim.amount
                held[name] = held.get(name, 0.0) + claim.amount
                self._used[name] = self._used.get(name, 0.0) + claim.amount

    def note_peak(self, holder: str) -> None:
        """Record peak usage of the count and budget resources ``holder`` holds."""
        for name in self._held.get(holder, {}):
            if self.spec(name).kind in ("count", "budget"):
                self.peak[name] = max(self.peak.get(name, 0.0), self.used(name))

    def release(self, holder: str) -> dict[str, float]:
        """Release everything ``holder`` holds; returns ``resource -> amount`` released."""
        held = self._held.pop(holder, {})
        for name, amount in held.items():
            holders = self._holders.get(name, {})
            holders.pop(holder, None)
            if name in self._used:
                self._used[name] = max(0.0, self._used[name] - amount)
            if not holders:
                self._holders.pop(name, None)
                self._modes.pop(name, None)
                self._used.pop(name, None)
        return held

    def blockers(self, claims: Iterable[Claim], running: Container[str]) -> tuple[str, ...]:
        """Running holders that alone keep ``claims`` from fitting, until one releases.

        Empty when tentative (not yet running) holders share the blame, so the caller never
        memoizes a conflict that a rollback would remove. :data:`QUARANTINE` names a
        quarantine, which only an operator release lifts.
        """
        for claim in claims:
            if self._quarantine_reason(claim) is not None:
                return (QUARANTINE,)
            name = claim.resource
            holders = self._holders.get(name, {})
            if not holders:
                continue
            active = tuple(h for h in holders if h in running)
            if not active:
                continue
            kind = self.spec(name).kind
            if kind == "exclusive":
                return active
            if kind == "mode":
                if len(active) == len(holders) and self._modes.get(name) != claim.mode:
                    return active
            elif sum(holders[h] for h in active) + claim.amount > self.spec(name).capacity + _EPS:
                return active
        return ()


@dataclass(frozen=True)
class _OpInfo:
    """Per-op constants, computed once at submit from the canonical op and never again."""

    device_claims: frozenset[Claim]
    claims: tuple[Claim, ...]
    """Device and host claims, unbound modes set to the op's own mode (the only one it runs in)."""
    key: str
    targets: int
    acquire_s: float


@dataclass
class _OpState:
    op: TaskRun
    index: int
    info: _OpInfo
    preds: frozenset[str] = frozenset()
    status: OpStatus = "pending"
    waiting: int = 0
    attempts: int = 0
    batch_id: str | None = None
    analysis_holder: str | None = None
    analysis_started: float = 0.0
    reason: str = ""
    """Why the op ended unsuccessfully (failed, blocked, ambiguous), when known."""
    bound: dict[ParamKey, int] = field(default_factory=dict)
    bound_values: dict[ParamKey, Any] = field(default_factory=dict)
    outputs: dict[ParamKey, Any] = field(default_factory=dict)
    persist_failed: bool = False
    """The result was refused by mandatory persistence: dependents never proceed."""


@dataclass
class _Running:
    batch: Batch
    started: float
    holder: str


@dataclass
class _Slot:
    batch_id: str
    holder: str
    key: str
    mode: str
    ops: list[TaskRun] = field(default_factory=list)
    qubits: set[str] = field(default_factory=set)
    targets: int = 0
    acquire_s: float = 0.0
    expires_at: float = float("inf")


def _may_fuse(first: TaskRun, other: TaskRun) -> bool:
    """Fusion rules no profile can relax: both ops fusable, same task and call id, mode,
    run parameters, input overrides, and publication: one hardware call either publishes
    every result or none, so a measurement-only op never shares it with a publishing one.
    A profile's batch key can only add restrictions."""
    return (
        first.fusable
        and other.fusable
        and first.task_name == other.task_name
        and first.call_id == other.call_id
        and first.mode == other.mode
        and first.run_key == other.run_key
        and first.update_params == other.update_params
    )


SLOT_INDEPENDENT = frozenset(
    {"not_ready", "mismatch", "duplicate", "blocked", "crosstalk", "future_input"}
)
"""Rejections that no other batch slot would avoid."""


class _Tx:
    """Tentative placements on the live tracker and active set, undone by :meth:`rollback`.

    A closed transaction (rolled back, superseded, or committed by ``admit``) refuses every
    further placement, so a stale handle can never take claims.
    """

    def __init__(self, engine: Engine, now: float) -> None:
        self.engine = engine
        self.now = now
        self.store = engine.store.view(now)
        self.slots: list[_Slot] = []
        self.placed: set[str] = set()
        self.open = True

    def try_place(self, op: TaskRun, slot: _Slot | None, batch_id: str | None = None) -> str | None:
        """Place ``op`` in ``slot`` (a new one when ``None``) if every check passes.

        Returns ``None`` on success, the new slot being ``self.slots[-1]``; otherwise why not.
        Nothing is mutated before the last check passes, so an exception raised by a check
        (a crosstalk rule, say) leaves this placement undone.
        """
        if not self.open:
            raise RuntimeError("selection transaction is closed")
        engine = self.engine
        profile = engine.profile
        state = engine.state(op.op_id)
        if state is None or state.status != "ready":
            return "not_ready"
        if state.op is not op and state.op != op:
            return "mismatch"
        op = state.op
        if op.op_id in self.placed:
            return "duplicate"
        if engine.is_memo_blocked(op.op_id):
            return "blocked"
        info = state.info
        if slot is not None:
            if len(slot.ops) >= profile.max_batch_size:
                return "batch_full"
            if info.key != slot.key or op.mode != slot.mode:
                return "incompatible"
            if not _may_fuse(slot.ops[0], op):
                return "not_fusable"
            if not slot.qubits.isdisjoint(op.qubits):
                return "same_qubit"
            holder, targets, acquire_s = slot.holder, slot.targets, slot.acquire_s
            expires_at = slot.expires_at
        else:
            if engine.serial_mode_conflict(op.mode, self):
                return "serial_mode"
            holder, targets, acquire_s, expires_at = _NEW_HOLDER, 0, 0.0, float("inf")
        reason = engine.tracker.check(holder, info.claims)
        if reason is not None:
            engine.remember_blockers(op.op_id, info.claims)
            return reason
        valid_from, input_until = engine.input_window(op)
        if valid_from > self.now:
            return "future_input"
        targets += info.targets
        acquire_s = max(acquire_s, info.acquire_s)
        expires_at = min(expires_at, input_until)
        if expires_at <= self.now + profile.acquire_end_s(targets, acquire_s):
            return "stale_input"
        if not engine.crosstalk.admissible(op, engine.active, self.store):
            return "crosstalk"
        if slot is None:
            slot = _Slot(
                batch_id or engine.new_batch_id(), engine.new_holder("h"), info.key, op.mode
            )
            self.slots.append(slot)
        engine.tracker._apply(slot.holder, info.claims)
        engine.active.add(op)
        slot.ops.append(op)
        slot.qubits.update(op.qubits)
        slot.targets, slot.acquire_s, slot.expires_at = targets, acquire_s, expires_at
        self.placed.add(op.op_id)
        return None

    def is_saturated(self) -> bool:
        """Whether a host resource every hardware op claims is too full for even the
        smallest such op, so no further op can be placed in this transaction."""
        tracker = self.engine.tracker
        return any(
            tracker.used(name) + amount > tracker.spec(name).capacity + _EPS
            for name, amount in self.engine.host_floor
        )

    @staticmethod
    def slot_independent(reason: str) -> bool:
        """Whether no other batch slot could avoid this rejection."""
        return reason in SLOT_INDEPENDENT

    def rollback(self) -> None:
        if not self.open:
            return
        self.open = False
        for slot in self.slots:
            self.engine.tracker.release(slot.holder)
            for op in slot.ops:
                self.engine.active.remove(op.op_id)
        self.slots.clear()
        self.placed.clear()


class Engine:
    """Authoritative admission, phase tracking, and store commits for one run.

    ``fast_paths`` enables two exact shortcuts: skipping ops a running batch is known to
    block until it finishes, and stopping a scan once a host resource every op needs is
    full. Turning it off gives the reference behavior the shortcuts must reproduce.
    ``max_events`` bounds the :class:`EventLog`.

    ``serial_modes`` is for a backend whose session serves one mode for the whole chip, so
    switching modes means waiting for every running batch and setting the session up again.
    Admission refuses a batch whose mode differs from a running batch's or from one the
    open selection placed (``serial_mode``), and each dispatch offers its policy one mode
    at a time: while a batch runs, its mode; with nothing running, the last mode first,
    and another mode only when none of its ops can start (see :meth:`_mode_phases`).
    """

    def __init__(
        self,
        device: Device,
        profile: HardwareProfile,
        *,
        store: ParamStore | None = None,
        crosstalk: CrosstalkRule | None = None,
        max_attempts: int = 3,
        fast_paths: bool = True,
        max_events: int | None = None,
        serial_modes: bool = False,
    ) -> None:
        self.device = device
        self.profile = profile
        self.store = store if store is not None else ParamStore()
        self.crosstalk: CrosstalkRule = crosstalk if crosstalk is not None else NoCrosstalk()
        self.max_attempts = max_attempts
        self.fast_paths = fast_paths
        self.serial_modes = serial_modes
        self._last_mode: str | None = None
        self.events = EventLog(max_events=max_events)
        self.tracker = ResourceTracker({**device.resources, **profile.resource_specs()})
        self.active = ActiveSet()
        self.busy_s: dict[str, float] = {}
        self.revision = 0
        self._deps = DependencyTracker()
        self._ops: dict[str, _OpState] = {}
        self._succ: dict[str, list[str]] = {}
        self._ready: dict[str, None] = {}
        self._flying: set[str] = set()
        self._running: dict[str, _Running] = {}
        self._running_holders: dict[str, str] = {}
        self._used_batch_ids: set[str] = set()
        self._analysis_queue: deque[str] = deque()
        self._unsuccessful: deque[str] = deque()
        self._blocked: dict[str, tuple[str, ...]] = {}
        self._waiters: dict[str, set[str]] = {}
        self._step_rank: dict[str, int] = {}
        self._open_in_step: dict[int, int] = {}
        self._chain: dict[str, float] | None = None
        self._estimates: dict[str, float] = {}
        self._batch_seq = 0
        self._holder_seq = 0
        self._tx: _Tx | None = None
        floor = profile.min_host_claims() if fast_paths else None
        self.host_floor: tuple[tuple[str, float], ...] = tuple(
            (claim.resource, claim.amount)
            for claim in floor or ()
            if self.tracker.spec(claim.resource).kind in ("count", "budget") and claim.amount > 0
        )
        """Host claims every hardware op makes at least; empty disables the saturation stop."""

    def submit(self, ops: Iterable[TaskRun], now: float = 0.0, *, refresh: bool = False) -> None:
        """Append ops to the canonical order; dependencies follow from their reads/writes.

        Claims, batch key and costs are evaluated here, once, from the op as submitted; the
        engine never re-evaluates them, and only this exact op is admitted under its ID.

        ``refresh`` submits replacement producers for expired or invalidated keys: each is
        placed ahead of the readers of its keys that have not started yet (instead of
        waiting for them), and those readers wait for it, unless that would close a cycle.
        """
        staged: list[tuple[TaskRun, _OpInfo]] = []
        seen: set[str] = set()
        for op in ops:
            if op.op_id in self._ops or op.op_id in seen:
                raise ValueError(f"op {op.op_id!r} was already submitted")
            unknown = sorted(p for p in op.after if p not in self._ops and p not in seen)
            if unknown:
                raise ValueError(f"op {op.op_id!r} runs after unknown ops {unknown}")
            seen.add(op.op_id)
            staged.append((op, self._info(op)))
        for op, info in staged:
            if refresh:
                preds, moved = self._deps.add_refresh(op, _RefreshOrder(self))
            else:
                preds, moved = self._deps.add(op), ()
            state = _OpState(op, len(self._ops), info, preds)
            self._ops[op.op_id] = state
            rank = self._step_rank.setdefault(op.step_id, len(self._step_rank))
            self._open_in_step[rank] = self._open_in_step.get(rank, 0) + 1
            self.events.append(now, "submit", (op.op_id,), detail=",".join(sorted(preds)))
            blocked = False
            for pred_id in sorted(preds, key=lambda p: self._ops[p].index):
                pred = self._ops[pred_id]
                if pred.status in TERMINAL:
                    blocked = blocked or not self._satisfies(pred)
                    continue
                state.waiting += 1
                self._succ.setdefault(pred_id, []).append(op.op_id)
            for reader in moved:
                self._order_after(state, self._ops[reader])
            if blocked:
                self._block([op.op_id], now, cause="upstream")
            elif state.waiting == 0:
                self._make_ready(state, now)
        self._chain = None
        self.revision += 1

    def _order_after(self, writer: _OpState, reader: _OpState) -> None:
        """Make an unstarted ``reader`` wait for refresh ``writer``, or, if the reader is
        already among the writer's ancestors, keep the writer waiting for the reader."""
        if self._is_ancestor(reader.op.op_id, writer.preds):
            writer.preds |= {reader.op.op_id}
            writer.waiting += 1
            self._succ.setdefault(reader.op.op_id, []).append(writer.op.op_id)
            return
        reader.preds |= {writer.op.op_id}
        reader.waiting += 1
        self._succ.setdefault(writer.op.op_id, []).append(reader.op.op_id)
        if reader.status == "ready":
            self._set(reader, "pending")

    def ancestors(self, op_id: str) -> set[str]:
        """Every unfinished op ``op_id`` transitively waits for."""
        return self._unfinished_ancestors(self._ops[op_id].preds)

    def _unfinished_ancestors(self, preds: Iterable[str]) -> set[str]:
        stack = [p for p in preds if self._ops[p].status not in TERMINAL]
        seen: set[str] = set()
        while stack:
            current = stack.pop()
            if current in seen:
                continue
            seen.add(current)
            stack.extend(p for p in self._ops[current].preds if self._ops[p].status not in TERMINAL)
        return seen

    def _is_ancestor(self, target: str, preds: Iterable[str]) -> bool:
        return target in self._unfinished_ancestors(preds)

    def _info(self, op: TaskRun) -> _OpInfo:
        device_claims = self.device.op_claims(op)
        claims: list[Claim] = []
        for raw in sorted(
            (*device_claims, *self.profile.host_claims(op)),
            key=lambda c: (c.resource, c.mode or "", c.amount),
        ):
            unbound = raw.mode is None and self.tracker.spec(raw.resource).kind == "mode"
            claims.append(Claim(raw.resource, raw.amount, op.mode) if unbound else raw)
        return _OpInfo(
            device_claims=device_claims,
            claims=tuple(claims),
            key=self.profile.batch_compatibility_key(op),
            targets=max(1, len(op.qubits)),
            acquire_s=self.profile.acquire_s(op),
        )

    def state(self, op_id: str) -> _OpState | None:
        return self._ops.get(op_id)

    def status(self, op_id: str) -> OpStatus:
        return self._ops[op_id].status

    def ops(self) -> tuple[TaskRun, ...]:
        return tuple(s.op for s in self._ops.values())

    def index(self, op_id: str) -> int:
        return self._ops[op_id].index

    def step_rank(self, op_id: str) -> int:
        return self._step_rank[self._ops[op_id].op.step_id]

    def earliest_open_step(self) -> int | None:
        open_ranks = [rank for rank, count in self._open_in_step.items() if count > 0]
        return min(open_ranks) if open_ranks else None

    def writer_op(self, key: ParamKey) -> TaskRun | None:
        """The op that writes ``key`` last in the logical (serial) order; a refresh writer
        placed ahead of a read-modify-write op is not it."""
        writer = self._deps.writer_of(key)
        return self._ops[writer].op if writer is not None else None

    def bound_inputs(self, op_id: str) -> dict[ParamKey, Any]:
        """Input values ``op_id`` was bound to at admission."""
        return dict(self._ops[op_id].bound_values)

    def bound_versions(self, op_id: str) -> dict[ParamKey, int]:
        """Store versions ``op_id`` was bound to at admission (0 for a missing input)."""
        return dict(self._ops[op_id].bound)

    def outputs(self, op_id: str) -> dict[ParamKey, Any]:
        return dict(self._ops[op_id].outputs)

    def ready_ops(self) -> tuple[TaskRun, ...]:
        """Ops whose predecessors are done, in canonical order."""
        states = sorted((self._ops[i] for i in self._ready), key=lambda s: s.index)
        return tuple(s.op for s in states)

    def startable_ops(self) -> tuple[TaskRun, ...]:
        """Ready ops not known to be blocked by a running batch, in canonical order."""
        blocked = self._blocked
        states = sorted(
            (self._ops[i] for i in self._ready if i not in blocked), key=lambda s: s.index
        )
        return tuple(s.op for s in states)

    @property
    def in_flight(self) -> int:
        return len(self._flying)

    @property
    def hardware_in_flight(self) -> int:
        return len(self._running)

    @property
    def is_done(self) -> bool:
        return all(s.status in TERMINAL for s in self._ops.values())

    def counts(self) -> dict[str, int]:
        found: dict[str, int] = {}
        for state in self._ops.values():
            found[state.status] = found.get(state.status, 0) + 1
        return found

    def estimate_s(self, op: TaskRun) -> float:
        cached = self._estimates.get(op.op_id)
        if cached is None:
            if op.is_barrier:
                cached = 0.0
            else:
                cached = self.profile.estimate_hardware_duration(
                    (op,)
                ) + self.profile.estimate_analyze_duration(op)
            self._estimates[op.op_id] = cached
        return cached

    def remaining_chain_s(self, op_id: str) -> float:
        """Estimated seconds from starting ``op_id`` to the end of its longest descendant chain."""
        if self._chain is None:
            self._chain = {}
        chain = self._chain
        stack = [op_id]
        while stack:
            current = stack[-1]
            if current in chain:
                stack.pop()
                continue
            pending = [s for s in self._succ.get(current, ()) if s not in chain]
            if pending:
                stack.extend(pending)
                continue
            tail = max((chain[s] for s in self._succ.get(current, ())), default=0.0)
            chain[current] = self.estimate_s(self._ops[current].op) + tail
            stack.pop()
        return chain[op_id]

    def relevant_reads(self, op: TaskRun, present: Callable[[ParamKey], bool]) -> list[ParamKey]:
        """The reads that decide ``op``'s inputs, given which keys ``present`` says hold a
        value: every plain read, and in each alternatives group the keys up to and
        including the first present one. Lower-priority alternatives are shadowed, as the
        SDK's input lookup ignores them."""
        grouped = {key for group in op.alternatives for key in group}
        relevant = {key for key in op.reads if key not in grouped}
        for group in op.alternatives:
            for key in group:
                relevant.add(key)
                if present(key):
                    break
        return sorted(relevant)

    def _present(self, key: ParamKey) -> bool:
        return self.store.value(key) is not None

    def input_window(self, op: TaskRun) -> tuple[float, float]:
        """``(latest valid_from, earliest expires_at)`` of the op's recorded inputs.

        An invalidated input makes the window end at ``-inf``; a missing input (never
        written) is an external value and does not narrow it; a shadowed lower-priority
        alternative does not count.
        """
        start, until = float("-inf"), float("inf")
        for key in self.relevant_reads(op, self._present):
            record = self.store.current(key)
            if record is None:
                continue
            if record.invalidated_by is not None:
                return start, float("-inf")
            start = max(start, record.valid_from)
            if record.expires_at is not None:
                until = min(until, record.expires_at)
        return start, until

    def _bound_relevant(self, state: _OpState) -> list[ParamKey]:
        """The reads that decided ``state``'s inputs when it was bound at admission."""
        bound = state.bound_values
        return self.relevant_reads(state.op, lambda key: bound.get(key) is not None)

    def batch_inputs_changed(self, batch_id: str) -> bool:
        """Whether an input a running batch was bound to has a newer version or was
        invalidated since admission."""
        return any(
            self._stale_inputs(self._ops[op.op_id]) for op in self._running[batch_id].batch.ops
        )

    def batch_bound_inputs_valid(self, batch_id: str, now: float) -> bool:
        """Whether a running batch may still be measured at ``now`` with what it was bound to.

        Every bound input must still be the current, non-invalidated version and must stay
        valid from ``now`` through the end of the fused batch's acquisition, the same horizon
        admission checks, so a caller that rechecks right after admitting never cancels.
        """
        if self.batch_inputs_changed(batch_id):
            return False
        batch = self._running[batch_id].batch
        infos = [self._ops[op.op_id].info for op in batch.ops]
        horizon = now + self.profile.acquire_end_s(
            sum(info.targets for info in infos), max(info.acquire_s for info in infos)
        )
        for op in batch.ops:
            for key in self._bound_relevant(self._ops[op.op_id]):
                record = self.store.current(key)
                if record is None:
                    continue
                if record.valid_from > now:
                    return False
                if record.expires_at is not None and record.expires_at <= horizon:
                    return False
        return True

    def batch_relevant_reads(self, batch_id: str) -> tuple[ParamKey, ...]:
        """The reads that decided a running batch's inputs when it was bound (shadowed
        alternatives excluded)."""
        batch = self._running[batch_id].batch
        return tuple(
            dict.fromkeys(
                key for op in batch.ops for key in self._bound_relevant(self._ops[op.op_id])
            )
        )

    def batch_latest_start(self, batch_id: str) -> float | None:
        """The time from which a running batch may no longer start measuring: at or after
        it, :meth:`batch_bound_inputs_valid` fails, since a bound input expires before the
        batch's acquisition would end. ``None`` when no bound input expires."""
        batch = self._running[batch_id].batch
        infos = [self._ops[op.op_id].info for op in batch.ops]
        acquisition = self.profile.acquire_end_s(
            sum(info.targets for info in infos), max(info.acquire_s for info in infos)
        )
        ends = [
            record.expires_at
            for key in self.batch_relevant_reads(batch_id)
            if (record := self.store.current(key)) is not None and record.expires_at is not None
        ]
        return min(ends) - acquisition if ends else None

    def expiring_inputs(self, op: TaskRun, now: float) -> tuple[ParamKey, ...]:
        """Recorded inputs of ``op`` that are invalidated, or that expire before ``op`` run
        alone from ``now`` would finish acquiring: what a refresh must renew first."""
        state = self._ops[op.op_id]
        horizon = now + self.profile.acquire_end_s(state.info.targets, state.info.acquire_s)
        found: list[ParamKey] = []
        for key in self.relevant_reads(op, self._present):
            record = self.store.current(key)
            if record is None:
                continue
            expiring = record.expires_at is not None and record.expires_at <= horizon
            if record.invalidated_by is not None or expiring:
                found.append(key)
        return tuple(found)

    def new_batch_id(self) -> str:
        """A batch ID no admitted batch has used."""
        while True:
            self._batch_seq += 1
            batch_id = f"b{self._batch_seq}"
            if batch_id not in self._used_batch_ids:
                return batch_id

    def new_holder(self, kind: str) -> str:
        self._holder_seq += 1
        return f"#{kind}{self._holder_seq}"

    def is_memo_blocked(self, op_id: str) -> bool:
        """Whether a running batch is known to block ``op_id`` until it finishes."""
        return op_id in self._blocked

    def remember_blockers(self, op_id: str, claims: Iterable[Claim]) -> None:
        """Skip ``op_id`` until one of the running batches that block it finishes.

        Only conflicts with running batches (or a quarantine) are remembered, and those last
        until a release, so skipping never changes an admission decision.
        """
        if not self.fast_paths:
            return
        blockers = self.tracker.blockers(claims, self._running_holders)
        if blockers:
            self._unblock(op_id)
            self._blocked[op_id] = blockers
            for blocker in blockers:
                self._waiters.setdefault(blocker, set()).add(op_id)

    def _unblock(self, op_id: str) -> None:
        for blocker in self._blocked.pop(op_id, ()):
            waiting = self._waiters.get(blocker)
            if waiting is not None:
                waiting.discard(op_id)
                if not waiting:
                    del self._waiters[blocker]

    def _wake(self, blocker: str) -> None:
        for op_id in sorted(self._waiters.get(blocker, ())):
            self._unblock(op_id)
        self._waiters.pop(blocker, None)

    def begin(self, now: float) -> _Tx:
        """Open the selection transaction a :class:`Context` places ops in; any
        previous one is rolled back and closed."""
        self.rollback()
        self._tx = _Tx(self, now)
        return self._tx

    def rollback(self) -> None:
        if self._tx is not None:
            self._tx.rollback()
            self._tx = None

    def _place_batch(
        self, batch: Batch, now: float, modes: frozenset[str] | None = None
    ) -> tuple[_Tx, str | None]:
        """Place every op of ``batch`` in one slot; on any rejection or exception the
        transaction is rolled back before returning or re-raising. ``modes``, when given,
        are the only modes the batch may have."""
        tx = _Tx(self, now)
        if modes is not None and batch.mode not in modes:
            reason = "mode_not_offered"
        elif not batch.batch_id:
            reason = "empty_batch_id"
        elif batch.batch_id in self._used_batch_ids:
            reason = "duplicate_batch"
        elif not batch.ops:
            reason = "empty"
        else:
            reason = None
            try:
                for op in batch.ops:
                    if op.mode != batch.mode:
                        reason = f"{op.op_id}: mode_mismatch"
                        break
                    found = tx.try_place(op, tx.slots[0] if tx.slots else None, batch.batch_id)
                    if found is not None:
                        reason = f"{op.op_id}: {found}"
                        break
            except BaseException:
                tx.rollback()
                raise
        if reason is not None:
            tx.rollback()
        return tx, reason

    def can_admit(
        self, batch: Batch, now: float, *, modes: frozenset[str] | None = None
    ) -> Admission:
        """Whether ``batch`` could start now, without changing any state.

        While a policy's selection is open, the answer counts what it has already placed.
        ``modes``, when given, refuses a batch of any other mode (``mode_not_offered``).
        """
        tx, reason = self._place_batch(batch, now, modes)
        tx.rollback()
        return Admission(reason is None, reason or "")

    def admit(self, batch: Batch, now: float) -> float:
        """Start the hardware phase of ``batch``; returns its estimated duration.

        Every call that can fail (placement, the profile's estimate, input binding) runs while
        the placement can still be rolled back; engine state changes only after all succeed.
        """
        self.rollback()
        tx, reason = self._place_batch(batch, now)
        if reason is not None:
            self.events.append(now, "reject", batch.op_ids, batch.batch_id or None, reason)
            raise AdmissionError(reason)
        slot = tx.slots[0]
        canonical = Batch(batch.batch_id, tuple(slot.ops), batch.mode)
        try:
            estimate = float(self.profile.estimate_hardware_duration(canonical))
            bindings = {
                op.op_id: (
                    {key: self.store.version(key) for key in sorted(op.reads)},
                    {key: self.store.value(key) for key in sorted(op.reads)},
                )
                for op in canonical.ops
            }
        except BaseException:
            tx.rollback()
            raise
        tx.open = False
        self.tracker.note_peak(slot.holder)
        self._used_batch_ids.add(batch.batch_id)
        self._running[batch.batch_id] = _Running(canonical, now, slot.holder)
        self._last_mode = canonical.mode
        self._running_holders[slot.holder] = batch.batch_id
        for op in canonical.ops:
            state = self._ops[op.op_id]
            self._set(state, "hardware")
            state.batch_id = batch.batch_id
            state.attempts += 1
            state.bound, state.bound_values = bindings[op.op_id]
        self.events.append(now, "admit", canonical.op_ids, batch.batch_id, f"{estimate:.6f}")
        self.revision += 1
        return estimate

    def has_admissible(self, now: float) -> bool:
        """Whether some ready op could start alone right now."""
        for op in self.ready_ops():
            probe = Batch(self.new_batch_id(), (op,), op.mode)
            if self.can_admit(probe, now):
                return True
        return False

    def dispatch(
        self, policy: Policy, now: float, *, max_batches: int | None = None
    ) -> list[Batch]:
        """Ask ``policy`` for batches, admit the admissible ones, and detect stalls.

        ``max_batches`` stops after that many batches were admitted (proposals the engine
        rejects do not count), for a caller that executes one batch at a time. The policy is
        told the limit, so it stops placing ops once that many batches are full instead of
        planning batches the caller would discard.
        """
        if max_batches is not None and max_batches < 1:
            raise ValueError("max_batches must be at least 1")
        admitted: list[Batch] = []
        for modes in self._mode_phases():
            view = Context(self, now, max_batches=max_batches, modes=modes)
            try:
                proposed = list(policy.select(view))
            finally:
                self.rollback()
            for batch in proposed:
                if max_batches is not None and len(admitted) >= max_batches:
                    break
                if modes is not None and batch.mode not in modes:
                    continue
                try:
                    self.admit(batch, now)
                except AdmissionError:
                    continue
                admitted.append(self._running[batch.batch_id].batch)
            if admitted:
                break
        if not admitted and self.in_flight == 0 and self._ready and self.has_admissible(now):
            raise PolicyStallError(
                f"policy {type(policy).__name__} chose nothing at t={now} while "
                f"{len(self._ready)} ops were ready and nothing was running"
            )
        return admitted

    def running_modes(self) -> frozenset[str]:
        """Modes of the batches in their hardware phase."""
        return frozenset(running.batch.mode for running in self._running.values())

    def serial_mode_conflict(self, mode: str, tx: _Tx) -> bool:
        """Whether ``serial_modes`` keeps a new batch of ``mode`` from starting: a running
        batch, one the open selection placed, or one ``tx`` placed has another mode."""
        if not self.serial_modes:
            return False
        if any(running.batch.mode != mode for running in self._running.values()):
            return True
        selection = self._tx.slots if self._tx is not None and self._tx is not tx else ()
        return any(slot.mode != mode for slot in (*tx.slots, *selection))

    def _mode_phases(self) -> list[frozenset[str] | None]:
        """The modes a dispatch offers the policy, in turn, until one admits a batch
        (``None``: every mode). Without ``serial_modes``, every mode at once.

        With ``serial_modes`` each phase offers one mode: the running one while a batch
        runs (another would wait for it anyway, holding capacity it could use); else the
        last mode, then every other mode with startable ops in plan order. A mode is left
        only when none of its ops can start, so a chain of modes never waits on a mode with
        nothing left to run.
        """
        if not self.serial_modes:
            return [None]
        running = self.running_modes()
        if running:
            # One mode at most: admission refuses a second next to a running one.
            return [frozenset({mode}) for mode in sorted(running)]
        modes = list(dict.fromkeys(op.mode for op in self.startable_ops()))
        if self._last_mode in modes:
            modes.remove(self._last_mode)
            modes.insert(0, self._last_mode)
        return [frozenset({mode}) for mode in modes] or [None]

    def _release(self, holder: str, started: float, now: float) -> None:
        for name, amount in self.tracker.release(holder).items():
            spec = self.tracker.spec(name)
            if spec.kind == "mode":
                continue
            share = 1.0 if spec.kind == "exclusive" else amount / spec.capacity
            self.busy_s[name] = self.busy_s.get(name, 0.0) + share * (now - started)

    def finish_hardware(
        self,
        batch_id: str,
        now: float,
        *,
        failed: Iterable[str] = (),
        ambiguous: bool = False,
    ) -> None:
        """End the hardware phase: release its claims, or quarantine them when ambiguous.

        ``failed`` names ops that failed cleanly (nothing reached the device, or the backend
        reports a known state); ``ambiguous`` means the device state is unknown.
        """
        running = self._running.pop(batch_id)
        del self._running_holders[running.holder]
        batch = running.batch
        self._wake(running.holder)
        for op in batch.ops:
            self.active.remove(op.op_id)
        self._release(running.holder, running.started, now)
        if ambiguous:
            physical = sorted(
                {
                    claim.resource
                    for op in batch.ops
                    for claim in self._ops[op.op_id].info.device_claims
                    if not (claim.resource == CHIP_SCOPE and claim.mode == SHARED_SCOPE)
                }
            )
            self.tracker.quarantined.update(physical)
            self.events.append(now, "quarantine", batch.op_ids, batch_id, ",".join(physical))
            for op in batch.ops:
                self._finish(op.op_id, "ambiguous", now)
            self.revision += 1
            return
        failed_ids = set(failed)
        self.events.append(now, "hardware_done", batch.op_ids, batch_id)
        for op in batch.ops:
            if op.op_id in failed_ids:
                self._finish(op.op_id, "failed", now)
            else:
                self._set(self._ops[op.op_id], "awaiting_analysis")
                self._analysis_queue.append(op.op_id)
        self.revision += 1

    def start_analyses(self, now: float) -> list[TaskRun]:
        """Start queued analyses while analysis slots are free; returns the started ops."""
        started: list[TaskRun] = []
        claim = (Claim(HOST_ANALYSIS),)
        while self._analysis_queue:
            if self.tracker.check(_NEW_HOLDER, claim) is not None:
                break
            op_id = self._analysis_queue.popleft()
            state = self._ops[op_id]
            holder = self.new_holder("a")
            self.tracker.acquire(holder, claim)
            self.tracker.note_peak(holder)
            state.analysis_holder = holder
            state.analysis_started = now
            self._set(state, "analyzing")
            self.events.append(now, "analyze_start", (op_id,))
            started.append(state.op)
        return started

    def finish_analyze(
        self,
        op_id: str,
        now: float,
        *,
        outcome: Literal["ok", "retry", "failed"] = "ok",
        outputs: Mapping[ParamKey, Any] | None = None,
    ) -> None:
        """End analysis. ``retry`` re-queues the op for another measurement (adaptive).

        An ``ok`` outcome must supply the op's declared writes (``optional_writes`` may be
        left out) and nothing else. A malformed result
        raises before anything changes, so the op stays ``analyzing`` and the caller can
        finish it again with valid outputs or another outcome.
        """
        state = self._ops[op_id]
        if state.status != "analyzing" or state.analysis_holder is None:
            raise ValueError(f"{op_id} is {state.status}, not analyzing")
        values = dict(outputs or {})
        if outcome == "ok":
            undeclared = sorted(set(values) - state.op.writes)
            missing = sorted(state.op.writes - state.op.optional_writes - set(values))
            if undeclared or missing:
                raise ValueError(f"{op_id} outputs: undeclared {undeclared}, missing {missing}")
        self._release(state.analysis_holder, state.analysis_started, now)
        state.analysis_holder = None
        if outcome == "ok":
            state.outputs = values
            self._set(state, "awaiting_commit")
            self.events.append(now, "analyze_done", (op_id,))
        elif outcome == "retry" and state.attempts < self.max_attempts:
            self._set(state, "ready")
            self.events.append(now, "retry", (op_id,), detail=str(state.attempts))
            self.revision += 1
        else:
            self._finish(op_id, "failed", now)

    def _stale_inputs(self, state: _OpState) -> list[ParamKey]:
        stale: list[ParamKey] = []
        for key in self._bound_relevant(state):
            version = state.bound.get(key, 0)
            record = self.store.current(key)
            current = record.version if record is not None else 0
            if current != version or (record is not None and record.invalidated_by is not None):
                stale.append(key)
        return stale

    def commit(
        self,
        op_id: str,
        now: float,
        *,
        persist: Callable[[Mapping[ParamKey, Any]], None] | None = None,
        task_id: str = "",
    ) -> bool:
        """Write the op's outputs if every bound input is still the current, non-invalidated
        version; otherwise re-queue it for another measurement, or fail it once it has been
        measured ``max_attempts`` times.

        An input that merely expired after acquisition does not void the result: it was
        valid when the backend consumed it, which admission already guaranteed.

        ``persist`` is the mandatory persistence of the result. The commit is prepared
        first: outputs the store refuses raise ``ValueError`` before ``persist`` is called
        and leave the op awaiting commit. ``persist`` then receives the frozen values
        exactly as they will be stored, so it cannot change them, and only after it returns
        are they published. If it raises, nothing is stored and the op fails as
        unpersisted: its dependents are blocked whatever its ``on_failure``, so no op ever
        reads a value that was not persisted; an interrupt then propagates. If the store
        changed while ``persist`` ran (so the prepared commit no longer holds), the persisted
        result cannot be stored: the op ends ``ambiguous`` with its dependents blocked, and
        is never retried, so it is never persisted twice. ``task_id`` is recorded on every
        stored value.
        """
        state = self._ops[op_id]
        if state.status != "awaiting_commit":
            raise ValueError(f"{op_id} is {state.status}, not awaiting commit")
        stale = self._stale_inputs(state)
        if stale:
            self.events.append(now, "stale_commit", (op_id,), detail=repr(sorted(stale)))
            if state.attempts >= self.max_attempts:
                self._finish(op_id, "failed", now, f"inputs kept changing: {sorted(stale)}")
            else:
                self._set(state, "ready")
                self.revision += 1
            return False
        # Only the inputs that decided the result: a shadowed alias it never read must not
        # invalidate it later. The outputs are written together, so none depends on, or is
        # invalidated by, the old version of a sibling this commit replaces.
        dependencies = {key: state.bound.get(key, 0) for key in self._bound_relevant(state)}
        prepared = (
            self.store.prepare_commit_many(
                state.outputs,
                at=now,
                source_op_id=op_id,
                ttl_s=state.op.validity_ttl_s,
                dependency_versions=dependencies,
                tolerance=state.op.tolerance,
                task_id=task_id,
            )
            if state.outputs
            else None
        )
        if persist is not None:
            try:
                persist(prepared.values if prepared is not None else MappingProxyType({}))
            except BaseException as err:
                state.persist_failed = True
                self.events.append(now, "persist_failed", (op_id,), detail=repr(err))
                self._finish(op_id, "failed", now, f"persistence failed: {err!r}")
                if not isinstance(err, Exception):
                    raise
                return False
        invalidated: tuple[ParamKey, ...] = ()
        if prepared is not None:
            try:
                _records, invalidated = self.store.apply_commit(prepared)
            except ValueError as err:
                if persist is None:
                    raise
                # Persisted, then the store changed under it (``persist`` itself wrote or
                # invalidated something): the result exists outside but cannot be
                # published. Never retry it, which would persist it twice.
                state.persist_failed = True
                self.events.append(now, "apply_failed", (op_id,), detail=repr(err))
                self._finish(op_id, "ambiguous", now, f"persisted but not stored: {err}")
                return False
        detail = repr(sorted(invalidated)) if invalidated else ""
        self._finish(op_id, "committed", now, detail)
        return True

    def failure_reason(self, op_id: str) -> str:
        """Why ``op_id`` failed, was blocked, or became ambiguous; empty otherwise."""
        return self._ops[op_id].reason

    def cancel(self, batch_id: str, now: float, *, spend_attempt: bool = False) -> None:
        """Withdraw an admitted batch before anything touched the hardware.

        Its claims are released and its ops return to ``ready`` without spending an
        attempt, so the engine re-checks them like any other ready op. With
        ``spend_attempt`` (the inputs changed under the batch), the attempt counts, and an
        op that has used ``max_attempts`` fails instead, so a value that keeps changing
        cannot keep a batch cycling.
        """
        running = self._running.pop(batch_id)
        del self._running_holders[running.holder]
        self._wake(running.holder)
        for op in running.batch.ops:
            self.active.remove(op.op_id)
        self.tracker.release(running.holder)
        self.events.append(now, "cancel", running.batch.op_ids, batch_id)
        for op in running.batch.ops:
            state = self._ops[op.op_id]
            if not spend_attempt:
                state.attempts -= 1
                self._set(state, "ready")
            elif state.attempts >= self.max_attempts:
                self._finish(op.op_id, "failed", now, "inputs kept changing before measuring")
            else:
                self._set(state, "ready")
        self.revision += 1

    def release_quarantine(self, resource: str, now: float) -> None:
        """Operator action: the device behind ``resource`` was checked and may be used again."""
        self.tracker.quarantined.discard(resource)
        self._wake(QUARANTINE)
        self.events.append(now, "release_quarantine", detail=resource)
        self.revision += 1

    def _set(self, state: _OpState, status: OpStatus) -> None:
        state.status = status
        op_id = state.op.op_id
        if status in IN_FLIGHT:
            self._flying.add(op_id)
        else:
            self._flying.discard(op_id)
        if status == "ready":
            self._ready[op_id] = None
        else:
            self._ready.pop(op_id, None)
            self._unblock(op_id)

    def _satisfies(self, pred: _OpState) -> bool:
        if pred.persist_failed:
            return False
        if pred.status == "committed":
            return True
        return pred.status in {"failed", "ambiguous"} and pred.op.on_failure == "continue"

    def _make_ready(self, state: _OpState, now: float) -> None:
        if state.op.is_barrier:
            self._finish(state.op.op_id, "committed", now, "barrier")
            return
        self._set(state, "ready")

    def _close(self, state: _OpState, status: OpStatus) -> None:
        self._set(state, status)
        rank = self._step_rank[state.op.step_id]
        self._open_in_step[rank] -= 1
        if status in UNSUCCESSFUL:
            self._unsuccessful.append(state.op.op_id)

    def drain_unsuccessful(self) -> list[str]:
        """Ops that ended failed, blocked, or ambiguous since the last drain, in the order
        they ended: what a caller must report, without scanning every op."""
        drained = list(self._unsuccessful)
        self._unsuccessful.clear()
        return drained

    def _finish(self, op_id: str, status: OpStatus, now: float, detail: str = "") -> None:
        work = [(op_id, status, detail)]
        while work:
            current, outcome, note = work.pop()
            state = self._ops[current]
            self._close(state, outcome)
            if outcome != "committed":
                state.reason = note or outcome
            self.events.append(now, outcome, (current,), state.batch_id, note)
            for succ_id in self._succ.get(current, ()):
                succ = self._ops[succ_id]
                if succ.status != "pending":
                    continue
                if not self._satisfies(state):
                    self._block([succ_id], now, cause=current)
                    continue
                succ.waiting -= 1
                if succ.waiting == 0:
                    if succ.op.is_barrier:
                        work.append((succ_id, "committed", "barrier"))
                    else:
                        self._set(succ, "ready")
        self.revision += 1

    def _block(self, op_ids: list[str], now: float, cause: str) -> None:
        stack = list(op_ids)
        while stack:
            op_id = stack.pop()
            state = self._ops[op_id]
            if state.status in TERMINAL:
                continue
            self._close(state, "blocked")
            state.reason = f"blocked by {cause}"
            self.events.append(now, "blocked", (op_id,), detail=cause)
            stack.extend(s for s in self._succ.get(op_id, ()) if self._ops[s].status == "pending")
