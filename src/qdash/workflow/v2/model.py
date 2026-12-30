"""The QDash-layer vocabulary of Workflow Core V2: sites, resources, devices, profiles, ops.

Everything here is immutable data plus small pure helpers. A :class:`Device` says which
physical resources each site claims (fixed wiring); a :class:`HardwareProfile` says what a
backend can do at the QDash layer (batch size, host memory per target, stage costs). Neither
knows about pulses, sequencers, or controller memory: the backend keeps those.

Resource kinds
--------------
``exclusive``  capacity 1, one holder at a time (a drive line, a readout module).
``count``      integer capacity ``k`` shared by summed amounts (AWG slots, analysis workers).
``budget``     float capacity shared by summed amounts (host waveform memory in MiB).
``mode``       a shared setting: concurrent holders must claim the same value (an LO band).

A :class:`Batch` holds its claims as one holder, so ops fused into one hardware call share an
``exclusive`` resource such as a MUX readout module; separate batches never do.
"""

from __future__ import annotations

import datetime as dt
import enum
import hashlib
import json
import math
import numbers
import re
from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Literal, cast

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from qdash.plugin_sdk.wiring import WiringIR

__all__ = [
    "ANY_ROLE",
    "BARRIER_TASK",
    "CHIP_SCOPE",
    "HARDWARE_STAGES",
    "HOST_ACQUIRE",
    "HOST_ANALYSIS",
    "HOST_LAYOUT",
    "HOST_MEMORY",
    "SHARED_SCOPE",
    "STAGES",
    "Batch",
    "Claim",
    "Device",
    "FeasibilityReport",
    "HardwareProfile",
    "ParamKey",
    "ResourceKind",
    "ResourceSpec",
    "Stage",
    "TargetId",
    "TaskRun",
    "analyze_feasibility",
    "canonical_json",
    "check_limit",
    "check_measurement",
    "check_ttl",
    "content_key",
    "freeze_value",
    "measurement_problem",
]

ParamKey = tuple[str, str]
"""``(site_id, param_name)``, e.g. ``("0", "qubit_frequency")``."""

ResourceKind = Literal["exclusive", "count", "budget", "mode"]
Stage = Literal["prepare", "upload", "arm_acquire", "drain", "analyze", "commit"]
STAGES: tuple[Stage, ...] = ("prepare", "upload", "arm_acquire", "drain", "analyze", "commit")
HARDWARE_STAGES: tuple[Stage, ...] = ("prepare", "upload", "arm_acquire", "drain")
"""Phase 1 runs these four atomically as the ``hardware`` macro-phase."""

ANY_ROLE = "*"
"""Wiring role that matches every role of a site."""
CHIP_SCOPE = "chip:scope"
"""``mode`` resource every op claims: ``shared`` normally, a private value when unmapped."""
SHARED_SCOPE = "shared"
BARRIER_TASK = "__barrier__"
"""Task name of a barrier op: no sites, no hardware, done once everything before it is."""

HOST_MEMORY = "host:memory"
HOST_ACQUIRE = "host:acquire_targets"
HOST_ANALYSIS = "host:analysis"
HOST_LAYOUT = "host:layout"


_COUPLING = re.compile(r"(\d+)-(\d+)")


@dataclass(frozen=True, slots=True)
class TargetId:
    """Immutable target identity: qubit ``"0"``, coupling ``"0-1"``, or MUX ``"mux:0"``.

    A coupling is directed, control first, and names two distinct numeric qubits, as the
    plugin SDK's ``resolve_qid`` reads them; ``"3-"``, ``"3-3"`` or ``"q3-q2"`` raise.
    """

    id: str

    def __post_init__(self) -> None:
        if not self.id:
            raise ValueError("a target id cannot be empty")
        if ":" not in self.id and "-" in self.id:
            match = _COUPLING.fullmatch(self.id)
            if match is None or int(match.group(1)) == int(match.group(2)):
                raise ValueError(
                    f"coupling target {self.id!r} must be two distinct qubit numbers, "
                    "control first, such as '0-1'"
                )

    @classmethod
    def qubit(cls, qid: str | int) -> TargetId:
        return cls(str(qid))

    @classmethod
    def coupling(cls, control: str | int, target: str | int) -> TargetId:
        return cls(f"{control}-{target}")

    @classmethod
    def mux(cls, mux_id: int) -> TargetId:
        return cls(f"mux:{mux_id}")

    @property
    def kind(self) -> Literal["qubit", "coupling", "mux", "other"]:
        if self.id.startswith("mux:"):
            return "mux"
        if ":" in self.id:
            return "other"
        return "coupling" if "-" in self.id else "qubit"

    @property
    def qubits(self) -> tuple[str, ...]:
        """Qubits the site touches; a MUX or other group site names none by itself."""
        if self.kind == "qubit":
            return (self.id,)
        if self.kind == "coupling":
            return tuple(self.id.split("-"))
        return ()


def site_qubits(site_id: str) -> tuple[str, ...]:
    return TargetId(site_id).qubits


@dataclass(frozen=True, slots=True)
class ResourceSpec:
    """A resource and its capacity. ``mode`` resources ignore capacity."""

    name: str
    kind: ResourceKind = "exclusive"
    capacity: float = 1.0

    def __post_init__(self) -> None:
        if not math.isfinite(self.capacity):
            raise ValueError(f"resource {self.name!r} needs a finite capacity")
        if self.kind == "exclusive" and self.capacity != 1.0:
            raise ValueError(f"exclusive resource {self.name!r} has capacity 1")
        if self.kind == "count" and (self.capacity < 1 or self.capacity != int(self.capacity)):
            raise ValueError(f"count resource {self.name!r} needs an integer capacity >= 1")
        if self.capacity <= 0:
            raise ValueError(f"resource {self.name!r} needs a positive capacity")


@dataclass(frozen=True, slots=True)
class Claim:
    """A request on one resource: ``amount`` for count and budget, ``mode`` for mode.

    A ``mode`` claim with ``mode=None`` takes the value of the batch that holds it
    (:attr:`Batch.mode`), so a device can say "this box's LO" without knowing the task.
    """

    resource: str
    amount: float = 1.0
    mode: str | None = None

    def __post_init__(self) -> None:
        if not math.isfinite(self.amount) or self.amount < 0:
            raise ValueError(f"claim on {self.resource!r} needs a finite amount >= 0")


_IMMUTABLE_SCALARS = (str, bytes, numbers.Number, enum.Enum, dt.date, dt.time, dt.timedelta)


def _is_numpy(value: object, kind: str) -> bool:
    """Whether ``value`` is a NumPy array (``kind="ndarray"``) or scalar (``"generic"``),
    told apart without importing NumPy."""
    cls = type(value)
    if not cls.__module__.startswith("numpy"):
        return False
    is_array = cls.__name__ == "ndarray" and hasattr(value, "setflags")
    return is_array if kind == "ndarray" else not is_array and hasattr(value, "dtype")


def freeze_value(value: Any) -> Any:
    """A deeply immutable copy of ``value``.

    Mappings become read-only mappings with sorted string keys, lists and tuples become
    tuples, sets become frozensets, ``bytearray`` becomes ``bytes``, and a NumPy array
    becomes a copy backed by immutable ``bytes`` (``setflags(write=True)`` fails on it).
    Immutable scalars (``None``, numbers, strings, bytes, enums, dates, NumPy scalars) pass
    through. Anything else, such as a custom mutable object or an array whose dtype holds
    Python objects, raises :class:`TypeError`, so a stored fact can never change in place.
    """
    if value is None or isinstance(value, _IMMUTABLE_SCALARS):
        return value
    if isinstance(value, Mapping):
        return MappingProxyType({str(k): freeze_value(value[k]) for k in sorted(value, key=str)})
    if isinstance(value, list | tuple):
        return tuple(freeze_value(item) for item in value)
    if isinstance(value, set | frozenset):
        return frozenset(freeze_value(item) for item in value)
    if isinstance(value, bytearray):
        return bytes(value)
    if _is_numpy(value, "ndarray"):
        if value.dtype.hasobject:
            raise TypeError("arrays holding Python objects cannot be frozen")
        # Backed by an immutable bytes copy, so even setflags(write=True) cannot unfreeze it.
        return type(value)(value.shape, dtype=value.dtype, buffer=value.tobytes())
    if _is_numpy(value, "generic"):
        return value
    raise TypeError(f"cannot freeze a value of type {type(value).__name__}")


def canonical_json(value: Any) -> Any:
    """A JSON-ready form of a frozen value with a deterministic order; arrays carry their
    dtype, shape and contents."""
    if isinstance(value, Mapping):
        return {str(k): canonical_json(value[k]) for k in sorted(value, key=str)}
    if isinstance(value, tuple):
        return [canonical_json(item) for item in value]
    if isinstance(value, frozenset):
        return sorted((canonical_json(item) for item in value), key=repr)
    if isinstance(value, bytes):
        return {"__bytes__": value.hex()}
    if _is_numpy(value, "ndarray"):
        return {
            "__ndarray__": {
                "dtype": str(value.dtype),
                "shape": list(value.shape),
                "data": value.tolist(),
            }
        }
    if _is_numpy(value, "generic"):
        return value.item()
    return value


def content_key(value: Any) -> str:
    """Canonical JSON text of a frozen value, for content equality and hashing."""
    return json.dumps(canonical_json(value), sort_keys=True, separators=(",", ":"), default=repr)


def _is_bool(value: object) -> bool:
    cls = type(value)
    return isinstance(value, bool) or (
        cls.__module__.startswith("numpy") and cls.__name__ in ("bool", "bool_")
    )


def measurement_problem(value: object) -> str | None:
    """Why a measured scalar is unacceptable, or ``None``.

    Bools (Python or NumPy), non-finite numbers of any numeric type (``float``,
    ``np.floating``, ``Decimal``), numbers that are not real, and strings that parse to a
    non-finite number are refused, as the SDK's ``ParameterModel`` refuses them.
    """
    if value is None:
        return None
    if _is_bool(value):
        return "a bool"
    if isinstance(value, str):
        try:
            parsed = float(value)
        except ValueError:
            return None
        return None if math.isfinite(parsed) else "a string that parses to a non-finite number"
    complex_type = type(value).__module__.startswith("numpy") and "complex" in type(value).__name__
    if complex_type or (isinstance(value, numbers.Complex) and not isinstance(value, numbers.Real)):
        return "not a real number"
    if isinstance(value, numbers.Number | Decimal) or type(value).__module__.startswith("numpy"):
        try:
            numeric = float(cast("Any", value))
        except (TypeError, ValueError, OverflowError):
            return "not a real number"
        return None if math.isfinite(numeric) else "not finite"
    return None


def check_measurement(value: Any, where: str) -> None:
    """Raise if a frozen value holds an unacceptable scalar anywhere: a bool, a non-finite
    or non-real number, or a string parsing to a non-finite number, at any depth."""
    if isinstance(value, Mapping):
        for name in value:
            check_measurement(value[name], f"{where}[{name!r}]")
        return
    if isinstance(value, tuple | frozenset):
        for item in value:
            check_measurement(item, where)
        return
    if _is_numpy(value, "ndarray"):
        check_measurement(freeze_value(value.tolist()), where)
        return
    problem = measurement_problem(value)
    if problem is not None:
        raise ValueError(f"{where} is {problem}: {value!r}")


def check_limit(name: str, limit: object) -> None:
    """Refuse a size bound that is not ``None`` or an ``int`` of at least 1 (a bool, a float
    such as ``1.5``, NaN or infinity, and a string are refused too)."""
    if limit is not None and (isinstance(limit, bool) or not isinstance(limit, int) or limit < 1):
        raise ValueError(f"{name} must be an int of at least 1, not {limit!r}")


def check_ttl(ttl_s: float | None, owner: str) -> None:
    if ttl_s is not None and not (math.isfinite(ttl_s) and ttl_s > 0):
        raise ValueError(f"{owner}: a TTL must be finite and > 0, got {ttl_s!r}")


def _freeze_params(params: Mapping[str, Any]) -> tuple[MappingProxyType[str, Any], str]:
    frozen = freeze_value(params)
    return frozen, content_key(frozen)


@dataclass(frozen=True, slots=True)
class TaskRun:
    """One immutable unit of calibration work: one task call on one site.

    ``reads`` and ``writes`` are the store keys the op depends on and produces; the engine
    derives every ordering constraint from them. ``binds_at`` names the stage at which the
    backend consumes the inputs (Phase 1 checks validity through the end of acquisition
    either way). ``intentional_couplings`` lists qubit pairs the op deliberately engages, such
    as a crosstalk measurement, so crosstalk rules do not forbid them. ``mode`` is the
    shared-setting value the op needs on ``mode`` resources (an LO band, a layout).
    ``tolerance`` is the largest change of a written value that keeps dependents valid;
    ``None`` invalidates them on every overwrite. ``run_params`` are frozen deeply (see
    :func:`freeze_value`) and are part of the op's identity and of its batch compatibility:
    two calls with different settings never share a call. ``input_params`` are explicit
    calibration-input overrides, frozen and compared the same way. ``run_defaults`` are shared
    run fallbacks (a workflow's ``default_run_parameters``): below ``run_params``, applied only
    to run parameters the task declares, and frozen and compared the same way.

    ``after`` names ops that must finish first even without a data dependency (the earlier
    calls on the same target within a step), so ``on_failure="stop"`` skips them in order.
    ``fusable=False`` keeps the op in a hardware call of its own (a task without a batch
    runner). ``optional_writes`` are declared writes a successful analysis may leave out.
    ``update_params=False`` marks a measurement-only call: it writes nothing (``writes`` must
    be empty), and its results are reported without being stored.

    Every op except a barrier needs at least one site and one role, so that the device model
    can tell what it touches.
    """

    op_id: str
    step_id: str
    call_id: str
    task_name: str
    sites: tuple[str, ...]
    reads: frozenset[ParamKey] = frozenset()
    writes: frozenset[ParamKey] = frozenset()
    roles: tuple[str, ...] = ("drive", "readout")
    binds_at: Literal["prepare", "upload", "arm_acquire"] = "prepare"
    intentional_couplings: frozenset[tuple[str, str]] = frozenset()
    on_failure: Literal["stop", "continue"] = "stop"
    validity_ttl_s: float | None = None
    tolerance: float | None = None
    mode: str = "default"
    run_params: Mapping[str, Any] = field(
        default_factory=lambda: MappingProxyType({}), hash=False, compare=False
    )
    input_params: Mapping[str, Any] = field(
        default_factory=lambda: MappingProxyType({}), hash=False, compare=False
    )
    after: frozenset[str] = frozenset()
    fusable: bool = True
    optional_writes: frozenset[ParamKey] = frozenset()
    alternatives: tuple[tuple[ParamKey, ...], ...] = ()
    """Groups of reads that stand for one input looked up in order (a stored name, then its
    aliases): only the first key that has a value counts for validity."""
    update_params: bool = True
    output_writes: tuple[tuple[str, tuple[ParamKey, ...]], ...] = ()
    """Which keys each output writes, as planned (empty: not recorded). A runner refuses a
    result whose outputs would write anything else, so a declaration changed after
    planning fails instead of moving or dropping a write."""
    # Keyword-only and last, so positional ops written before it bind as they did.
    run_defaults: Mapping[str, Any] = field(
        default_factory=lambda: MappingProxyType({}), hash=False, compare=False, kw_only=True
    )
    qubits: tuple[str, ...] = field(init=False, repr=False, hash=False, compare=False)
    """Distinct qubits of every site, in order (derived from ``sites``)."""
    run_key: str = field(init=False, repr=False)
    """Canonical JSON of ``run_params``, ``input_params`` and ``run_defaults``: equality,
    hashing and batch compatibility compare them by content through it (array contents
    included)."""

    def __post_init__(self) -> None:
        if not self.is_barrier and not (self.sites and self.roles):
            raise ValueError(f"op {self.op_id!r} needs at least one site and one role")
        check_ttl(self.validity_ttl_s, f"op {self.op_id!r}")
        if self.tolerance is not None and (math.isnan(self.tolerance) or self.tolerance < 0):
            raise ValueError(f"op {self.op_id!r}: tolerance must be >= 0")
        qubits = tuple(dict.fromkeys(q for site in self.sites for q in site_qubits(site)))
        object.__setattr__(self, "qubits", qubits)
        if not self.update_params and (self.writes or self.output_writes):
            raise ValueError(f"op {self.op_id!r}: a measurement-only op cannot write")
        if not {key for _name, keys in self.output_writes for key in keys} <= self.writes:
            raise ValueError(f"op {self.op_id!r}: output writes must be declared writes")
        if not self.optional_writes <= self.writes:
            raise ValueError(f"op {self.op_id!r}: optional writes must be declared writes")
        if not {key for group in self.alternatives for key in group} <= self.reads:
            raise ValueError(f"op {self.op_id!r}: alternatives must be declared reads")
        run, _ = _freeze_params(self.run_params)
        inputs, _ = _freeze_params(self.input_params)
        # A plain fallback means its value, as in a workflow's default_run_parameters.
        defaults, _ = _freeze_params(
            {
                name: value if isinstance(value, Mapping) else {"value": value}
                for name, value in self.run_defaults.items()
            }
        )
        object.__setattr__(self, "run_params", run)
        object.__setattr__(self, "input_params", inputs)
        object.__setattr__(self, "run_defaults", defaults)
        # Without shared fallbacks the key is what it was before they existed.
        keyed: dict[str, Any] = {"run": run, "input": inputs}
        if defaults:
            keyed["defaults"] = defaults
        object.__setattr__(self, "run_key", content_key(keyed))

    @property
    def is_barrier(self) -> bool:
        return self.task_name == BARRIER_TASK

    def task_params(self, *, inputs: bool = True) -> dict[str, Any]:
        """The ``params`` a ``BaseTask`` of this op is built with: shared run fallbacks, then
        the op's run values, then (unless ``inputs`` is False) its input overrides."""
        params: dict[str, Any] = {"run": dict(self.run_params)}
        if self.run_defaults:
            params["run_parameters"] = dict(self.run_defaults)
        if inputs:
            params["input"] = dict(self.input_params)
        return params

    def run_value(self, name: str) -> Any:
        """Run parameter ``name`` as the op sets it, else as its shared fallbacks do, or None."""
        if name in self.run_params:
            return self.run_params[name]
        return self.run_defaults.get(name)

    def is_intentional(self, a: str, b: str) -> bool:
        pairs = self.intentional_couplings
        return (a, b) in pairs or (b, a) in pairs

    def to_json(self) -> dict[str, Any]:
        """Canonical JSON form, used for plan digests."""
        return {
            "op_id": self.op_id,
            "step_id": self.step_id,
            "call_id": self.call_id,
            "task_name": self.task_name,
            "sites": list(self.sites),
            "reads": sorted(self.reads),
            "writes": sorted(self.writes),
            "roles": list(self.roles),
            "binds_at": self.binds_at,
            "intentional_couplings": sorted(self.intentional_couplings),
            "on_failure": self.on_failure,
            "validity_ttl_s": self.validity_ttl_s,
            "tolerance": self.tolerance,
            "mode": self.mode,
            "run_params": canonical_json(self.run_params),
            "input_params": canonical_json(self.input_params),
            **({"run_defaults": canonical_json(self.run_defaults)} if self.run_defaults else {}),
            "after": sorted(self.after),
            "fusable": self.fusable,
            "optional_writes": sorted(self.optional_writes),
            "alternatives": [list(group) for group in self.alternatives],
            "update_params": self.update_params,
            "output_writes": [[name, list(keys)] for name, keys in self.output_writes],
        }


@dataclass(frozen=True, slots=True)
class Batch:
    """One or more ops fused into a single backend hardware call."""

    batch_id: str
    ops: tuple[TaskRun, ...]
    mode: str = "default"

    @property
    def op_ids(self) -> tuple[str, ...]:
        return tuple(op.op_id for op in self.ops)

    @property
    def target_count(self) -> int:
        return sum(max(1, len(op.qubits)) for op in self.ops)


def _digest(payload: object) -> str:
    text = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(text.encode()).hexdigest()


@dataclass(frozen=True)
class Device:
    """Fixed physical wiring of one chip at the QDash layer.

    ``wiring`` maps ``(site_id, role)`` to the claims that role of that site makes;
    ``(site_id, "*")`` matches every role. A coupling without its own entry claims the union of
    its qubits' claims. An op touching a site or role the wiring does not map claims
    :data:`CHIP_SCOPE` with a private value, so it runs alone on the whole chip.
    """

    name: str
    resources: Mapping[str, ResourceSpec]
    wiring: Mapping[tuple[str, str], frozenset[Claim]]
    adjacency: Mapping[str, frozenset[str]] = field(default_factory=dict)
    _balls: dict[tuple[str, int], frozenset[str]] = field(
        default_factory=dict, init=False, repr=False, compare=False
    )

    def __post_init__(self) -> None:
        resources = dict(self.resources)
        resources.setdefault(CHIP_SCOPE, ResourceSpec(CHIP_SCOPE, "mode"))
        object.__setattr__(self, "resources", MappingProxyType(resources))
        object.__setattr__(self, "wiring", MappingProxyType(dict(self.wiring)))
        object.__setattr__(
            self,
            "adjacency",
            MappingProxyType({q: frozenset(n) for q, n in self.adjacency.items()}),
        )

    @property
    def qubits(self) -> tuple[str, ...]:
        found = dict.fromkeys(self.adjacency)
        for site, _role in self.wiring:
            found.update(dict.fromkeys(site_qubits(site)))
        return tuple(found)

    def claims_for(self, site: str, role: str) -> frozenset[Claim] | None:
        """Claims of ``role`` on ``site``, or ``None`` when the wiring does not map it.

        An entry with no claims counts as unmapped: claiming nothing would let the op run
        unprotected and leave nothing to quarantine.
        """
        for key in ((site, role), (site, ANY_ROLE)):
            direct = self.wiring.get(key)
            if direct is not None and len(direct) > 0:
                return direct
        qubits = site_qubits(site)
        if len(qubits) < 2:
            return None
        merged: set[Claim] = set()
        for qid in qubits:
            claims = self.claims_for(qid, role)
            if claims is None:
                return None
            merged |= claims
        return frozenset(merged)

    def op_claims(self, op: TaskRun) -> frozenset[Claim]:
        """Every physical claim of ``op``: role claims, one lock per qubit, the chip scope.

        An op with any unmapped site or role keeps every claim that is known (so a quarantine
        on them still applies) and takes the chip scope exclusively, running alone.
        """
        if op.is_barrier:
            return frozenset()
        claims: set[Claim] = {Claim(f"qubit:{qid}") for qid in op.qubits}
        mapped = True
        for site in op.sites:
            for role in op.roles:
                found = self.claims_for(site, role)
                if found is None:
                    mapped = False
                else:
                    claims |= found
        scope = SHARED_SCOPE if mapped and claims else f"exclusive:{op.op_id}"
        claims.add(Claim(CHIP_SCOPE, mode=scope))
        return frozenset(claims)

    def spec(self, resource: str) -> ResourceSpec:
        """The spec of ``resource``; an unknown resource is treated as exclusive."""
        found = self.resources.get(resource)
        return found if found is not None else ResourceSpec(resource)

    def ball(self, qid: str, radius: int) -> frozenset[str]:
        """Qubits within ``radius`` hops of ``qid`` (including it), cached."""
        key = (qid, radius)
        cached = self._balls.get(key)
        if cached is not None:
            return cached
        seen = {qid}
        frontier = deque([(qid, 0)])
        while frontier:
            node, depth = frontier.popleft()
            if depth == radius:
                continue
            for nxt in self.adjacency.get(node, ()):
                if nxt not in seen:
                    seen.add(nxt)
                    frontier.append((nxt, depth + 1))
        result = frozenset(seen)
        self._balls[key] = result
        return result

    def distance(self, a: str, b: str, limit: int = 64) -> float:
        """Hop distance between two qubits, ``inf`` beyond ``limit`` or when disconnected."""
        for radius in range(limit + 1):
            if b in self.ball(a, radius):
                return float(radius)
        return math.inf

    def digest(self) -> str:
        return _digest(
            {
                "name": self.name,
                "resources": sorted((s.name, s.kind, s.capacity) for s in self.resources.values()),
                "wiring": sorted(
                    (site, role, sorted((c.resource, c.amount, c.mode or "") for c in claims))
                    for (site, role), claims in self.wiring.items()
                ),
                "adjacency": sorted((q, sorted(n)) for q, n in self.adjacency.items()),
            }
        )

    @classmethod
    def from_wiring_ir(
        cls,
        wiring_ir: WiringIR,
        qid_to_mux: Mapping[str, int],
        *,
        adjacency: Mapping[str, Iterable[str]] | None = None,
        name: str = "wiring-ir",
        drive_role: str = "drive",
        readout_role: str = "readout",
    ) -> Device:
        """Bridge a plugin :class:`~qdash.plugin_sdk.wiring.WiringIR` into a device model.

        ``module:read_out:*`` resources go to the readout role, ``module:ctrl:*`` to the drive
        role, and any other resource of a qubit or its MUX to both. Every resource is
        exclusive. Each MUX also gets a ``mux:<id>`` site claiming all its resources.

        A qubit whose MUX the IR does not describe, or a role that gets no resource, stays
        unmapped, so ops on it run alone on the chip instead of claiming nothing.
        """
        wiring: dict[tuple[str, str], frozenset[Claim]] = {}
        names: set[str] = set()
        for qid, mux_id in qid_to_mux.items():
            if mux_id not in wiring_ir.mux_resources:
                continue
            drive: set[Claim] = set()
            readout: set[Claim] = set()
            for resource in wiring_ir.resources_for_qubit(qid, mux_id):
                names.add(resource)
                claim = Claim(resource)
                if resource.startswith("module:read_out:"):
                    readout.add(claim)
                elif resource.startswith("module:ctrl:"):
                    drive.add(claim)
                else:
                    drive.add(claim)
                    readout.add(claim)
            if drive:
                wiring[(qid, drive_role)] = frozenset(drive)
            if readout:
                wiring[(qid, readout_role)] = frozenset(readout)
        for mux_id, resources in wiring_ir.mux_resources.items():
            if not resources:
                continue
            names.update(resources)
            wiring[(f"mux:{mux_id}", ANY_ROLE)] = frozenset(Claim(r) for r in resources)
        return cls(
            name=name,
            resources={n: ResourceSpec(n) for n in sorted(names)},
            wiring=wiring,
            adjacency={q: frozenset(n) for q, n in (adjacency or {}).items()},
        )


@dataclass(frozen=True)
class HardwareProfile:
    """What a backend can do at the QDash layer, and what its stages cost.

    Durations are per hardware call: ``stage_fixed_s`` is paid once per batch,
    ``stage_per_target_s`` once per target qubit in it. Acquisition of a fused batch runs its
    ops in parallel, so ``arm_acquire`` adds the slowest op's ``acquire_s_by_task`` entry.
    """

    name: str
    max_batch_size: int = 1
    memory_mib_per_target: float = 0.0
    memory_budget_mib: float | None = None
    max_acquire_targets: int | None = None
    analysis_workers: int = 4
    shared_layout: bool = False
    stage_fixed_s: Mapping[str, float] = field(default_factory=dict)
    stage_per_target_s: Mapping[str, float] = field(default_factory=dict)
    acquire_s_by_task: Mapping[str, float] = field(default_factory=dict)
    default_acquire_s: float = 1.0
    analyze_s_by_task: Mapping[str, float] = field(default_factory=dict)
    default_analyze_s: float = 0.5
    commit_s: float = 0.01

    def __post_init__(self) -> None:
        for name in (
            "stage_fixed_s",
            "stage_per_target_s",
            "acquire_s_by_task",
            "analyze_s_by_task",
        ):
            object.__setattr__(self, name, MappingProxyType(dict(getattr(self, name))))
        if self.max_batch_size < 1:
            raise ValueError("max_batch_size must be at least 1")
        unknown = (set(self.stage_fixed_s) | set(self.stage_per_target_s)) - set(STAGES)
        if unknown:
            raise ValueError(f"unknown stages: {sorted(unknown)}")
        if self.analysis_workers < 1:
            raise ValueError("analysis_workers must be at least 1")
        if self.max_acquire_targets is not None and self.max_acquire_targets < 1:
            raise ValueError("max_acquire_targets must be at least 1")
        if self.memory_budget_mib is not None and not (
            math.isfinite(self.memory_budget_mib) and self.memory_budget_mib > 0
        ):
            raise ValueError("memory_budget_mib must be finite and positive")
        durations = [
            self.memory_mib_per_target,
            self.default_acquire_s,
            self.default_analyze_s,
            self.commit_s,
            *self.stage_fixed_s.values(),
            *self.stage_per_target_s.values(),
            *self.acquire_s_by_task.values(),
            *self.analyze_s_by_task.values(),
        ]
        if any(not math.isfinite(v) or v < 0 for v in durations):
            raise ValueError("profile costs and durations must be finite and >= 0")

    @property
    def supports_batching(self) -> bool:
        return self.max_batch_size > 1

    def batch_compatibility_key(self, op: TaskRun) -> str:
        """Ops with equal keys may share one hardware call: same task call, same mode, same
        parameters, same publication. An op that is not ``fusable`` gets a key of its own."""
        if not op.fusable:
            return f"solo:{op.op_id}"
        publishes = "publish" if op.update_params else "measure"
        return f"{op.task_name}/{op.call_id}|{op.mode}|{op.run_key}|{publishes}"

    def resource_specs(self) -> dict[str, ResourceSpec]:
        """Host resources this profile adds to the device's."""
        specs = {HOST_ANALYSIS: ResourceSpec(HOST_ANALYSIS, "count", self.analysis_workers)}
        if self.memory_budget_mib is not None:
            specs[HOST_MEMORY] = ResourceSpec(HOST_MEMORY, "budget", self.memory_budget_mib)
        if self.max_acquire_targets is not None:
            specs[HOST_ACQUIRE] = ResourceSpec(HOST_ACQUIRE, "count", self.max_acquire_targets)
        if self.shared_layout:
            specs[HOST_LAYOUT] = ResourceSpec(HOST_LAYOUT, "mode")
        return specs

    def host_claims(self, op: TaskRun) -> tuple[Claim, ...]:
        """Host claims one op adds to its batch during the hardware phase."""
        targets = float(max(1, len(op.qubits)))
        claims: list[Claim] = []
        if self.memory_budget_mib is not None:
            claims.append(Claim(HOST_MEMORY, amount=self.memory_mib_per_target * targets))
        if self.max_acquire_targets is not None:
            claims.append(Claim(HOST_ACQUIRE, amount=targets))
        if self.shared_layout:
            claims.append(Claim(HOST_LAYOUT, mode=None))
        return tuple(claims)

    def min_host_claims(self) -> tuple[Claim, ...] | None:
        """Host claims that *every* hardware op makes at least, or ``None`` if unknown.

        The engine stops scanning candidates once one of these no longer fits. The default
        :meth:`host_claims` charges per target, so one target is a true floor; a subclass that
        overrides :meth:`host_claims` gets ``None`` until it declares its own floor here.
        """
        overridden = any(
            "host_claims" in vars(cls) for cls in type(self).__mro__ if cls is not HardwareProfile
        )
        if overridden:
            return None
        return self.host_claims(TaskRun("floor", "floor", "floor", "floor", ("0",)))

    def _stage(self, stage: str, targets: int) -> float:
        return self.stage_fixed_s.get(stage, 0.0) + targets * self.stage_per_target_s.get(
            stage, 0.0
        )

    def acquire_s(self, op: TaskRun) -> float:
        return self.acquire_s_by_task.get(op.task_name, self.default_acquire_s)

    def stage_durations(self, targets: int, acquire_s: float) -> dict[str, float]:
        """Seconds per hardware stage of one call with ``targets`` targets whose slowest
        acquisition takes ``acquire_s``."""
        durations: dict[str, float] = {s: self._stage(s, targets) for s in HARDWARE_STAGES}
        durations["arm_acquire"] += acquire_s
        return durations

    def acquire_end_s(self, targets: int, acquire_s: float) -> float:
        """Seconds from admission to the end of acquisition."""
        return (
            self._stage("prepare", targets)
            + self._stage("upload", targets)
            + self._stage("arm_acquire", targets)
            + acquire_s
        )

    def estimate_stage_durations(self, ops: Sequence[TaskRun]) -> dict[str, float]:
        """Seconds per hardware stage for one call running ``ops`` together."""
        targets = sum(max(1, len(op.qubits)) for op in ops)
        return self.stage_durations(targets, max((self.acquire_s(op) for op in ops), default=0.0))

    def estimate_hardware_duration(self, batch: Batch | Sequence[TaskRun]) -> float:
        ops = batch.ops if isinstance(batch, Batch) else batch
        return sum(self.estimate_stage_durations(ops).values())

    def estimate_analyze_duration(self, op: TaskRun) -> float:
        return self.analyze_s_by_task.get(op.task_name, self.default_analyze_s) + self._stage(
            "analyze", 0
        )


@dataclass(frozen=True)
class FeasibilityReport:
    """Refresh load per resource against its capacity.

    ``loads[r]`` is :math:`\\rho_r = \\sum_{o \\ni r} a_o d_o / L_o`: each op ``o`` that
    claims ``r`` with amount ``a_o``, runs ``d_o`` seconds and stays valid ``L_o`` seconds
    must be re-run that often to stay valid. ``rho_r > cap_r`` means no schedule keeps every
    output valid at once. The bound assumes unbatched calls, so batching can only help.
    """

    loads: Mapping[str, float]
    capacities: Mapping[str, float]
    infeasible: tuple[str, ...]
    bottlenecks: tuple[tuple[str, float], ...]

    @property
    def feasible(self) -> bool:
        return not self.infeasible


def analyze_feasibility(
    ops: Iterable[TaskRun], device: Device, profile: HardwareProfile, *, top: int = 5
) -> FeasibilityReport:
    """Flag resources whose refresh load exceeds capacity, and the top bottlenecks."""
    specs = {**device.resources, **profile.resource_specs()}
    loads: dict[str, float] = {}
    for op in ops:
        ttl = op.validity_ttl_s
        if ttl is None or op.is_barrier:
            continue
        rate = profile.estimate_hardware_duration((op,)) / ttl
        for claim in (*device.op_claims(op), *profile.host_claims(op)):
            spec = specs.get(claim.resource) or ResourceSpec(claim.resource)
            if spec.kind == "mode":
                continue
            amount = 1.0 if spec.kind == "exclusive" else claim.amount
            loads[claim.resource] = loads.get(claim.resource, 0.0) + amount * rate
    capacities = {r: (specs[r].capacity if r in specs else 1.0) for r in sorted(loads, key=str)}
    ratio = {r: loads[r] / capacities[r] for r in capacities}
    infeasible = tuple(r for r in capacities if ratio[r] > 1.0 + 1e-12)
    ranked = sorted(ratio.items(), key=lambda item: (-item[1], item[0]))[:top]
    return FeasibilityReport(
        loads=MappingProxyType(dict(loads)),
        capacities=MappingProxyType(capacities),
        infeasible=infeasible,
        bottlenecks=tuple(ranked),
    )
