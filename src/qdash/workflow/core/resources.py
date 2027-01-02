"""Physical and host resources, what an op claims of them, and who holds them now.

Resource kinds
--------------
``exclusive``  capacity 1, one holder at a time (a drive line, a readout module).
``count``      integer capacity ``k`` shared by summed amounts (AWG slots, acquisition targets).
``budget``     float capacity shared by summed amounts (host waveform memory in MiB).
``mode``       a shared setting: concurrent holders must claim the same value (an LO band).

A batch holds its claims as one holder, so ops fused into one hardware call share an
``exclusive`` resource such as a MUX readout module; separate batches never do. The
:class:`ResourceTracker` is the scheduler's record of who holds what.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

__all__ = [
    "CHIP_SCOPE",
    "SHARED_SCOPE",
    "AdmissionError",
    "Claim",
    "ResourceKind",
    "ResourceSpec",
    "ResourceTracker",
]

ResourceKind = Literal["exclusive", "count", "budget", "mode"]

CHIP_SCOPE = "chip:scope"
"""``mode`` resource every op claims: ``shared`` normally, a private value when unmapped."""
SHARED_SCOPE = "shared"

_EPS = 1e-9


class AdmissionError(RuntimeError):
    """A batch was submitted that the scheduler cannot admit now."""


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


def _whole_chip(claim: Claim) -> bool:
    return claim.resource == CHIP_SCOPE and claim.mode != SHARED_SCOPE


class ResourceTracker:
    """Who holds what, per resource kind, with per-holder contributions.

    Claims are checked without changing anything (:meth:`check`) and then held, all of a
    holder's at once (:meth:`hold`); they are released together in ``O(|claims|)``. An
    ``exclusive`` resource may be re-claimed by the holder that has it, so ops fused into
    one batch share it. ``peak`` changes only through :meth:`note_peak`.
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

    def is_held(self, resource: str) -> bool:
        """Whether some holder holds ``resource``: only its release frees what it blocks."""
        return bool(self._holders.get(resource))

    def holders(self, resource: str) -> dict[str, float]:
        """``holder -> amount`` currently holding ``resource`` (a copy)."""
        return dict(self._holders.get(resource, {}))

    @property
    def holder_count(self) -> int:
        """How many holders hold anything; zero once all work has released its claims."""
        return len(self._held)

    def _quarantine_reason(self, claim: Claim) -> str | None:
        if claim.resource in self.quarantined:
            return f"quarantined:{claim.resource}"
        if self.quarantined and _whole_chip(claim):
            return f"quarantined:{min(self.quarantined)}"
        return None

    def quarantined_by(self, claims: Iterable[Claim]) -> list[str]:
        """The quarantined resources that keep ``claims`` from ever being acquired."""
        reasons = {self._quarantine_reason(claim) for claim in claims}
        return sorted(reason.partition(":")[2] for reason in reasons if reason is not None)

    def check(
        self,
        holder: str,
        claims: Iterable[Claim],
        *,
        pending: Mapping[str, float] | None = None,
        pending_modes: Mapping[str, str] | None = None,
    ) -> str | None:
        """Why ``claims`` cannot be acquired by ``holder`` now, or ``None`` if they can.

        ``pending`` amounts and ``pending_modes`` are what a batch being built already
        claims besides: they count as held. Nothing changes either way.

        Raises:
            ValueError: A mode claim has no mode, or a count claim is not integral.
        """
        extra: dict[str, float] = {}
        modes: dict[str, str] = dict(pending_modes or {})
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
            held = self.used(name) + (pending or {}).get(name, 0.0)
            if held + amount > self.spec(name).capacity + _EPS:
                return f"capacity:{name}"
        return None

    def room(self, resource: str) -> float:
        """The most of a count or budget ``resource`` that :meth:`check` still grants."""
        return self.spec(resource).capacity + _EPS - self.used(resource)

    def acquire(self, holder: str, claims: Iterable[Claim]) -> None:
        """Acquire every claim for ``holder`` or none of them."""
        claims = tuple(claims)
        reason = self.check(holder, claims)
        if reason is not None:
            raise AdmissionError(reason)
        self.hold(holder, claims)

    def hold(self, holder: str, claims: Iterable[Claim]) -> None:
        """Take ``claims`` for ``holder``; :meth:`check` must have passed for them."""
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
