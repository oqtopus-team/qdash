"""A hardware-neutral model of the resources each qubit and MUX claims.

Every backend keeps its wiring in its own format: Qubex reads a QuEL-1 ``wiring.yaml``,
Qibolab describes channels on a ``Platform``. A backend converts that native wiring into a
:class:`WiringIR` in memory, so a scheduler can tell which qubits may run at the same time
without knowing the backend.

A resource is an opaque string such as ``"ctrl:ch0"`` or ``"module:read_out:R21B"``. Two
claims conflict when they name the same resource; the string carries no other meaning, so
a backend picks whatever namespace keeps its claims distinct.

QDash's own wiring format is a ``wiring.yaml`` of MUX rows, each naming a MUX and the
channels of its ``read_out``, ``read_in``, ``pump`` and ``ctrl`` modules, such as
``{"mux": 0, "ctrl": ["Q73A-1"], "read_out": "R21B-5"}``. A backend whose wiring file uses
these rows reads it with :func:`wiring_rows` and converts it with :func:`wiring_rows_to_ir`,
so its claims match the ones QDash's schedulers and execution locks derive from the file.
"""

from __future__ import annotations

import itertools
import re
from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Final, TypeVar, cast

from qdash.plugin_sdk._freeze import freeze

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

__all__ = [
    "BOX_A",
    "BOX_B",
    "WIRING_ROWS_SOURCE_FORMAT",
    "WiringIR",
    "channel_box_type",
    "channel_module_id",
    "mux_box_types",
    "mux_module_resources",
    "wiring_rows",
    "wiring_rows_to_ir",
]

_K = TypeVar("_K")


_EMPTY: frozenset[str] = frozenset()
_CHANNEL: Final = re.compile(r"^([A-Za-z0-9]+)(?:-\d+)?$")

BOX_A: Final = "A"
"""Box type of a module whose ID ends in ``A``."""
BOX_B: Final = "B"
"""Box type of a module whose ID ends in ``B``."""
WIRING_ROWS_SOURCE_FORMAT: Final = "wiring-rows"
"""``source_format`` of an IR whose caller names no more specific format."""


def _freeze(mapping: Mapping[_K, Iterable[str]] | None) -> Mapping[_K, frozenset[str]]:
    items = mapping.items() if mapping is not None else ()
    return MappingProxyType({key: frozenset(values) for key, values in items})


def _conflicts(claims: Mapping[_K, frozenset[str]]) -> dict[_K, set[_K]]:
    """Pairs of keys whose claims share a resource, through an index of claimants."""
    claimants: dict[str, list[_K]] = {}
    for key, resources in claims.items():
        for resource in resources:
            claimants.setdefault(resource, []).append(key)
    conflicts: dict[_K, set[_K]] = {}
    for keys in claimants.values():
        for left, right in itertools.combinations(keys, 2):
            conflicts.setdefault(left, set()).add(right)
            conflicts.setdefault(right, set()).add(left)
    return conflicts


@dataclass(frozen=True, init=False)
class WiringIR:
    """Hardware resources claimed per qubit and per MUX, independent of any wiring format.

    The constructor accepts any iterable of resource IDs per key and copies each mapping
    into a read-only one whose values are frozensets, so a plan built from an instance
    cannot be changed through the caller's dictionaries.

    Attributes:
        qubit_resources: Resources a qubit claims on its own, such as its drive channel.
        mux_resources: Resources every qubit of a MUX claims, such as a shared readout
            module. A qubit's effective claim adds its MUX's resources.
        mux_tags: Backend-specific labels per MUX, such as the QuEL-1 box types ``{"A"}``.
            Tags group MUXes for a scheduler; they never cause a conflict.
        qubit_tags: Backend-specific labels per qubit, such as its controller name.
        metadata: Free-form details about the source, such as its format.
    """

    qubit_resources: Mapping[str, frozenset[str]]
    mux_resources: Mapping[int, frozenset[str]]
    mux_tags: Mapping[int, frozenset[str]]
    qubit_tags: Mapping[str, frozenset[str]]
    metadata: Mapping[str, Any]

    def __init__(
        self,
        qubit_resources: Mapping[str, Iterable[str]] | None = None,
        mux_resources: Mapping[int, Iterable[str]] | None = None,
        mux_tags: Mapping[int, Iterable[str]] | None = None,
        qubit_tags: Mapping[str, Iterable[str]] | None = None,
        metadata: Mapping[str, Any] | None = None,
    ) -> None:
        object.__setattr__(self, "qubit_resources", _freeze(qubit_resources))
        object.__setattr__(self, "mux_resources", _freeze(mux_resources))
        object.__setattr__(self, "mux_tags", _freeze(mux_tags))
        object.__setattr__(self, "qubit_tags", _freeze(qubit_tags))
        # Deeply, so a nested list or mapping of the caller's never changes the wiring.
        object.__setattr__(self, "metadata", freeze(dict(metadata or {})))

    def resources_for_qubit(self, qid: str, mux_id: int | None = None) -> frozenset[str]:
        """Resources qubit ``qid`` claims, plus those of MUX ``mux_id`` when given."""
        own = self.qubit_resources.get(qid, _EMPTY)
        if mux_id is None:
            return own
        return own | self.mux_resources.get(mux_id, _EMPTY)

    def mux_conflict_map(self) -> dict[int, set[int]]:
        """MUX ID -> the other MUXes that share a resource with it.

        A MUX that shares nothing has no entry.
        """
        return _conflicts(self.mux_resources)

    def qubit_conflict_map(
        self, qids: Iterable[str], qid_to_mux: Mapping[str, int] | None = None
    ) -> dict[str, set[str]]:
        """Qubit ID -> the other qubits of ``qids`` whose effective resources overlap it.

        Every qubit of ``qids`` has an entry, empty when it conflicts with none.
        ``qid_to_mux`` adds each qubit's MUX resources to its own; a qubit missing from it
        claims only its own resources.
        """
        mux_of = qid_to_mux or {}
        ordered = list(dict.fromkeys(qids))
        claims = {qid: self.resources_for_qubit(qid, mux_of.get(qid)) for qid in ordered}
        found = _conflicts(claims)
        return {qid: found.get(qid, set()) for qid in ordered}

    def qubits_conflict(
        self, qid_a: str, qid_b: str, qid_to_mux: Mapping[str, int] | None = None
    ) -> bool:
        """Whether two distinct qubits claim a common resource."""
        if qid_a == qid_b:
            return False
        mux_of = qid_to_mux or {}
        resources_a = self.resources_for_qubit(qid_a, mux_of.get(qid_a))
        return not resources_a.isdisjoint(self.resources_for_qubit(qid_b, mux_of.get(qid_b)))


def wiring_rows(
    document: object, chip_id: str, *, source: str = "wiring config"
) -> list[dict[str, Any]]:
    """The MUX rows of a parsed ``wiring.yaml`` in the chip-keyed or group-keyed format.

    A document keyed by ``chip_id`` yields that chip's rows; otherwise the rows of every
    group are returned in order. ``source`` names the file in error messages.

    Raises:
        ValueError: The document is not a mapping of lists of rows with an integer ``mux``.
    """
    if not isinstance(document, dict):
        msg = f"Wiring config {source} is not a mapping"
        raise ValueError(msg)  # noqa: TRY004 - invalid wiring data; documented ValueError contract
    groups = [document[chip_id]] if chip_id in document else list(document.values())
    rows: list[dict[str, Any]] = []
    for group in groups:
        if not isinstance(group, list):
            msg = f"Wiring config {source} has a group that is not a list"
            raise ValueError(msg)  # noqa: TRY004 - invalid wiring data; documented ValueError contract
        for row in group:
            if not isinstance(row, dict) or type(row.get("mux")) is not int:
                msg = f"Wiring config {source} has an entry without an integer mux"
                raise ValueError(msg)
            rows.append(row)
    return rows


def mux_module_resources(entry: Mapping[str, Any]) -> set[str]:
    """Return the readout and control module claims of a MUX row.

    Channels on the same module conflict. Readout and control namespaces stay separate.
    ``:`` is the preferred channel separator so module names can contain hyphens; the legacy
    first-hyphen separator applies when ``:`` is absent.
    """
    resources: set[str] = set()
    read_out = entry.get("read_out")
    if read_out:
        separator = ":" if ":" in read_out else "-"
        resources.add(f"module:read_out:{read_out.split(separator, 1)[0]}")
    for ctrl in entry.get("ctrl", []):
        separator = ":" if ":" in ctrl else "-"
        resources.add(f"module:ctrl:{ctrl.split(separator, 1)[0]}")
    return resources


def channel_module_id(channel: str) -> str | None:
    """``R21B-5`` -> ``R21B``; ``None`` when the ID is not in that form."""
    match = _CHANNEL.match(channel)
    return cast("str", match.group(1)) if match else None


def channel_box_type(channel: str) -> str | None:
    """:data:`BOX_A` or :data:`BOX_B` from the last character of the module ID, else ``None``."""
    module_id = channel_module_id(channel)
    if module_id is None:
        return None
    if module_id.endswith("A"):
        return BOX_A
    if module_id.endswith("B"):
        return BOX_B
    return None


def mux_box_types(entry: Mapping[str, Any]) -> set[str]:
    """Box types of every recognized ``ctrl``, ``read_out``, ``read_in`` and ``pump`` channel."""
    channels: list[Any] = list(entry.get("ctrl") or [])
    channels.extend(entry.get(key) for key in ("read_out", "read_in", "pump"))
    return {
        box
        for channel in channels
        if isinstance(channel, str) and (box := channel_box_type(channel)) is not None
    }


def wiring_rows_to_ir(
    wiring_config: Sequence[Mapping[str, Any]],
    *,
    source_format: str = WIRING_ROWS_SOURCE_FORMAT,
    controller_family: str | None = None,
) -> WiringIR:
    """The ``WiringIR`` of the MUX rows of a wiring file.

    MUX resources come from each row's ``read_out`` and ``ctrl`` modules, so the conflicts
    match QDash's schedulers and execution admission, and each MUX carries the box types of
    its ports as tags. A MUX listed twice merges its claims. The rows describe no per-qubit
    resources. ``source_format`` and ``controller_family`` (when given) are recorded in the
    IR's metadata.
    """
    mux_resources: dict[int, set[str]] = {}
    mux_tags: dict[int, set[str]] = {}
    for entry in wiring_config:
        mux_id = int(entry["mux"])
        mux_resources.setdefault(mux_id, set()).update(mux_module_resources(entry))
        mux_tags.setdefault(mux_id, set()).update(mux_box_types(entry))
    metadata: dict[str, Any] = {"source_format": source_format}
    if controller_family is not None:
        metadata["controller_family"] = controller_family
    return WiringIR(mux_resources=mux_resources, mux_tags=mux_tags, metadata=metadata)
