"""What ``freeze`` copies, and when a frozen snapshot is handed out as it is."""

from __future__ import annotations

import copy
from datetime import UTC, datetime, time, timedelta, timezone, tzinfo
from types import MappingProxyType
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

import pytest
from typing_extensions import override

from qdash.plugin_sdk import ParameterModel, TargetPlanRequest
from qdash.plugin_sdk._freeze import FrozenSnapshot, freeze

if TYPE_CHECKING:
    from collections.abc import Callable


def planned_on(state: Any) -> Any:
    return TargetPlanRequest("chip", "one_qubit", calibration_state=state).calibration_state


def test_an_immutable_scalar_is_never_deep_copied(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(value: object) -> object:
        raise AssertionError(f"deep-copied {value!r}")

    monkeypatch.setattr(copy, "deepcopy", refuse)
    scalars = [None, True, 1, 2.5, 1j, "text", b"raw", datetime(2027, 1, 2, tzinfo=UTC)]

    frozen = freeze({"scalars": scalars}, copy_leaves=True)

    assert frozen == {"scalars": tuple(scalars)}


def test_requests_made_from_a_snapshot_share_its_one_copy() -> None:
    values = {"value": 5.0, "fit": [1, 2], "tags": {"a"}}
    snapshot = FrozenSnapshot({"0": {"freq": values}})

    first, second = planned_on(snapshot), planned_on(snapshot)

    assert first is second and isinstance(first, MappingProxyType)
    values["value"] = 6.0
    assert first["0"]["freq"] == {"value": 5.0, "fit": (1, 2), "tags": frozenset({"a"})}


def test_a_read_only_view_of_the_caller_s_dict_is_still_copied() -> None:
    values = {"value": 5.0}
    seen = planned_on(MappingProxyType({"0": MappingProxyType(values)}))

    values["value"] = 6.0

    assert seen["0"]["value"] == 5.0


@pytest.mark.parametrize("wrap", [lambda model: model, lambda model: [model]], ids=["leaf", "list"])
def test_a_snapshot_with_a_mutable_leaf_is_copied_for_each_request(wrap: Any) -> None:
    snapshot = FrozenSnapshot({"0": {"freq": wrap(ParameterModel(value=5.0))}})

    def model(state: Any) -> ParameterModel:
        found = state["0"]["freq"]
        leaf = found[0] if isinstance(found, tuple) else found
        assert isinstance(leaf, ParameterModel)
        return leaf

    first, second = planned_on(snapshot), planned_on(snapshot)
    model(first).value = 7.0

    assert not snapshot.shareable
    assert (model(second).value, model(planned_on(snapshot)).value) == (5.0, 5.0)


class Zone(tzinfo):
    """A time zone whose offset its owner can change."""

    def __init__(self, hours: int = 0) -> None:
        self.hours = hours

    @override
    def utcoffset(self, dt: datetime | None) -> timedelta:
        return timedelta(hours=self.hours)

    @override
    def dst(self, dt: datetime | None) -> timedelta:
        return timedelta(0)

    @override
    def tzname(self, dt: datetime | None) -> str:
        return "zone"


@pytest.mark.parametrize(
    "make",
    [lambda zone: datetime(2027, 1, 2, tzinfo=zone), lambda zone: time(tzinfo=zone)],
    ids=["datetime", "time"],
)
def test_a_time_in_a_mutable_zone_is_never_shared(make: Callable[[tzinfo | None], Any]) -> None:
    zone = Zone(1)
    snapshot = FrozenSnapshot({"0": {"at": make(zone)}})
    assert not snapshot.shareable

    first, second = planned_on(snapshot), planned_on(snapshot)
    zone.hours = 5
    first["0"]["at"].tzinfo.hours = 7

    assert second["0"]["at"].utcoffset() == timedelta(hours=1)
    assert planned_on(snapshot)["0"]["at"].utcoffset() == timedelta(hours=1)
    for standard in (None, UTC, timezone(timedelta(hours=9)), ZoneInfo("Asia/Tokyo")):
        assert FrozenSnapshot({"at": make(standard)}).shareable
