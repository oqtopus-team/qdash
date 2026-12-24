"""Backend manifests and the task helpers of qdash.plugin_sdk."""

from __future__ import annotations

import logging
import sys
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest

from qdash.plugin_sdk import (
    BackendManifest,
    ConfigTreeSpec,
    MuxLayoutSpec,
    TaskWarning,
    run_logger,
    set_figure_role,
)
from qdash.plugin_sdk.figures import FIGURE_ROLE_META_KEY, figure_role_suffix
from qdash.plugin_sdk.quality_warnings import FREQUENCY_NEAR_WINDOW_EDGE, frequency_edge_warning

if TYPE_CHECKING:
    from collections.abc import Iterable

FALLBACK = logging.getLogger("tests.plugin_sdk.fallback")


@dataclass(frozen=True)
class _EmptyMuxMapping:
    """The smallest value that satisfies ``MuxMappingProtocol``."""

    unbounded: bool = True
    source: str = "legacy"
    mux_ids: tuple[int, ...] = ()
    standalone_qids: tuple[str, ...] = ()

    def qids_of(self, mux_id: int) -> tuple[str, ...]:
        return ()

    def mux_of(self, qid: str | int) -> int:
        return int(qid) // 4

    def find_mux(self, qid: str | int) -> int | None:
        return None

    def slot_of(self, qid: str | int) -> int:
        return 0

    def check_mux_ids(self, mux_ids: Iterable[Any]) -> list[int]:
        return [int(mux_id) for mux_id in mux_ids]

    def label(self) -> str:
        return "the MUX mapping"


def test_manifest_default_to_a_database_only_backend() -> None:
    manifest = BackendManifest(name="my_lab")

    assert manifest.display_name == "my_lab"
    assert manifest.config_tree is None
    assert manifest.parameter_yaml_sync is None
    assert manifest.session_run_policy is None
    assert manifest.source_dependencies == ()
    assert manifest.mux_layout_requirement == ""
    assert manifest.validate_mux_mapping(_EmptyMuxMapping()) == []
    assert manifest.config_tree_base() is None
    assert manifest.wiring_path("chip-1") is None


def test_manifest_label_names_the_backend_in_messages() -> None:
    assert BackendManifest(name="my_lab", label="My Lab").display_name == "My Lab"


def test_manifest_report_what_the_mux_validator_returns() -> None:
    seen: list[object] = []

    def validator(mapping: Any) -> list[str]:
        seen.append(mapping)
        return ["MUX 0 is out of order"]

    mapping = _EmptyMuxMapping()
    manifest = BackendManifest(name="my_lab", capabilities=(MuxLayoutSpec(validator=validator),))

    assert manifest.validate_mux_mapping(mapping) == ["MUX 0 is out of order"]
    assert seen == [mapping]


def test_manifest_resolve_the_tree_and_wiring_with_a_config_tree() -> None:
    root = Path("/srv/config")
    manifest = BackendManifest(
        name="my_lab",
        capabilities=(
            ConfigTreeSpec(
                root_resolver=lambda: root,
                wiring_path_resolver=lambda chip_id: root / chip_id / "config/wiring.yaml",
            ),
        ),
    )

    assert manifest.config_tree_base() == root
    assert manifest.wiring_path("chip-1") == root / "chip-1/config/wiring.yaml"


def test_manifest_without_resolvers_have_no_tree_paths() -> None:
    manifest = BackendManifest(name="my_lab", capabilities=(ConfigTreeSpec(),))

    assert manifest.config_tree_base() is None
    assert manifest.wiring_path("chip-1") is None


class _MissingContextError(Exception):
    pass


def _install_fake_prefect(monkeypatch: pytest.MonkeyPatch, get_run_logger: Any) -> None:
    # The import system accepts any object in sys.modules, so namespaces stand in for both.
    prefect = SimpleNamespace(get_run_logger=get_run_logger)
    exceptions = SimpleNamespace(MissingContextError=_MissingContextError)
    monkeypatch.setitem(sys.modules, "prefect", prefect)
    monkeypatch.setitem(sys.modules, "prefect.exceptions", exceptions)


def test_run_logger_returns_the_prefect_run_logger_inside_a_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run_log = logging.getLogger("prefect.flow_runs")
    _install_fake_prefect(monkeypatch, lambda: run_log)

    assert run_logger(FALLBACK) is run_log


def test_run_logger_falls_back_outside_a_prefect_run(monkeypatch: pytest.MonkeyPatch) -> None:
    def outside_a_run() -> logging.Logger:
        raise _MissingContextError

    _install_fake_prefect(monkeypatch, outside_a_run)

    assert run_logger(FALLBACK) is FALLBACK


def test_run_logger_falls_back_without_prefect(monkeypatch: pytest.MonkeyPatch) -> None:
    # A None entry makes the import raise ImportError, as if Prefect were not installed.
    monkeypatch.setitem(sys.modules, "prefect", None)

    assert run_logger(FALLBACK) is FALLBACK


class _Figure:
    def __init__(self, meta: object = None) -> None:
        self.layout = SimpleNamespace(meta=meta)

    def update_layout(self, *, meta: dict[str, object]) -> None:
        self.layout.meta = meta


def test_set_figure_role_keeps_other_metadata() -> None:
    fig = _Figure(meta={"source": "qubex"})

    assert set_figure_role(fig, "marked") is fig
    assert fig.layout.meta == {"source": "qubex", FIGURE_ROLE_META_KEY: "marked"}


def test_set_figure_role_replaces_metadata_that_is_not_a_mapping() -> None:
    fig = set_figure_role(_Figure(meta="legacy"), "raw")

    assert fig.layout.meta == {FIGURE_ROLE_META_KEY: "raw"}


@pytest.mark.parametrize(
    ("meta", "suffix"),
    [
        ({FIGURE_ROLE_META_KEY: "raw"}, "raw"),
        ({FIGURE_ROLE_META_KEY: " Marked "}, "marked"),
        ({FIGURE_ROLE_META_KEY: "overview"}, ""),
        ({FIGURE_ROLE_META_KEY: 1}, ""),
        ({}, ""),
        (None, ""),
    ],
)
def test_figure_role_suffix_accepts_only_known_roles(meta: object, suffix: str) -> None:
    assert figure_role_suffix(_Figure(meta=meta)) == suffix


def test_figure_role_suffix_tolerates_objects_without_a_layout() -> None:
    assert figure_role_suffix(object()) == ""


def test_frequency_edge_warning_flags_a_frequency_within_5_mhz_of_a_bound() -> None:
    warning = frequency_edge_warning(7.004, 7.0, 7.5, range_name="window")

    assert isinstance(warning, TaskWarning)
    assert warning.code == FREQUENCY_NEAR_WINDOW_EDGE
    assert warning.message == (
        "coarse_qubit_frequency=7.004 GHz is 4.0 MHz from the window [7, 7.5] GHz"
    )


def test_frequency_edge_warning_includes_a_bound_exactly_5_mhz_away() -> None:
    assert frequency_edge_warning(7.495, 7.0, 7.5, range_name="sweep") is not None


@pytest.mark.parametrize(
    ("frequency", "low", "high"),
    [
        (7.25, 7.0, 7.5),
        (7.006, 7.0, 7.5),
        (float("nan"), 7.0, 7.5),
        (7.0, 7.0, float("inf")),
        (7.0, 7.5, 7.0),
        (7.0, 7.0, 7.0),
    ],
)
def test_frequency_edge_warning_ignores_interior_or_invalid_ranges(
    frequency: float, low: float, high: float
) -> None:
    assert frequency_edge_warning(frequency, low, high, range_name="window") is None


def test_frequency_edge_warning_names_a_custom_parameter() -> None:
    warning = frequency_edge_warning(
        7.499, 7.0, 7.5, range_name="sweep", parameter_name="qubit_frequency"
    )

    assert warning is not None
    assert warning.message == "qubit_frequency=7.499 GHz is 1.0 MHz from the sweep [7, 7.5] GHz"


def test_frequency_edge_warning_uses_a_custom_margin() -> None:
    assert frequency_edge_warning(7.008, 7.0, 7.5, range_name="window") is None

    warning = frequency_edge_warning(7.008, 7.0, 7.5, range_name="window", margin_ghz=0.01)

    assert warning is not None
    assert "8.0 MHz" in warning.message


def test_frequency_edge_warning_with_zero_margin_flags_only_a_bound() -> None:
    assert frequency_edge_warning(7.0, 7.0, 7.5, range_name="window", margin_ghz=0) is not None
    assert frequency_edge_warning(7.001, 7.0, 7.5, range_name="window", margin_ghz=0) is None


@pytest.mark.parametrize("margin_ghz", [-0.001, float("nan"), float("inf"), float("-inf")])
def test_frequency_edge_warning_ignores_an_invalid_margin(margin_ghz: float) -> None:
    assert frequency_edge_warning(7.0, 7.0, 7.5, range_name="window", margin_ghz=margin_ghz) is None


@pytest.mark.parametrize("flag", [True, False])
@pytest.mark.parametrize("argument", ["frequency", "low", "high", "margin_ghz"])
def test_frequency_edge_warning_ignores_a_bool(argument: str, flag: bool) -> None:
    values: dict[str, Any] = {"frequency": 1.0, "low": 0.0, "high": 2.0, "margin_ghz": 1.0}
    values[argument] = flag

    assert frequency_edge_warning(range_name="window", **values) is None


@pytest.mark.parametrize("argument", ["frequency", "low", "high", "margin_ghz"])
def test_frequency_edge_warning_ignores_a_numpy_bool(argument: str) -> None:
    np = pytest.importorskip("numpy")
    values: dict[str, Any] = {"frequency": 1.0, "low": 0.0, "high": 2.0, "margin_ghz": 1.0}
    values[argument] = np.bool_(True)

    assert frequency_edge_warning(range_name="window", **values) is None
