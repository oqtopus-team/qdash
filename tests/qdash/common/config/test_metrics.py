"""Tests for the metrics configuration models."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import pytest
import yaml
from pydantic import ValidationError

import qdash.common.plugins as plugins_module
from qdash.common.config.loader import ConfigLoader
from qdash.common.config.metrics import (
    ColorRange,
    MetricMetadata,
    MetricsConfig,
    ThresholdConfig,
    ThresholdRange,
    clear_metrics_config_cache,
    get_metric_storage_unit,
    load_metrics_config,
    metric_storage_units,
)
from qdash.common.units.metrics import resolve_metric_storage_unit
from qdash.plugin_sdk import PLUGIN_SDK_API_VERSION, BackendManifest, BackendSpec, PluginSpec, Unit

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

# The plugin metrics tests read ``plugins.yaml`` through the plugin registry; drop what a
# patched config directory cached so later tests on the worker see the real one.
pytestmark = pytest.mark.usefixtures("reset_topology_config_caches")


def _metric(**extra: object) -> dict[str, object]:
    return {
        "title": "T1",
        "unit": "μs",
        "scale": 1,
        "evaluation": {"mode": "maximize"},
        **extra,
    }


def _metadata(**extra: object) -> MetricMetadata:
    return MetricMetadata.model_validate(_metric(**extra))


def test_color_range_is_optional() -> None:
    metadata = _metadata()
    assert metadata.color_range is None


def test_color_range_parses_in_raw_units() -> None:
    metadata = _metadata(color_range={"min": 0.9, "max": 0.999})
    assert metadata.color_range == ColorRange(min=0.9, max=0.999)


@pytest.mark.parametrize("bounds", [{"min": 5, "max": 5}, {"min": 10, "max": 1}])
def test_color_range_rejects_non_increasing_bounds(bounds: dict[str, float]) -> None:
    with pytest.raises(ValidationError, match=r"color_range\.min"):
        _metadata(color_range=bounds)


def test_color_scale_requires_at_least_two_colors() -> None:
    with pytest.raises(ValidationError):
        MetricsConfig.model_validate(
            {"qubit_metrics": {}, "coupling_metrics": {}, "color_scale": {"colors": ["#000000"]}}
        )


@pytest.mark.parametrize(
    ("group", "key", "expected"),
    [
        (
            "qubit_metrics",
            "average_readout_fidelity",
            ThresholdConfig(value=0.99, range=ThresholdRange(min=0.9, max=1.0, step=0.001)),
        ),
        (
            "qubit_metrics",
            "average_gate_fidelity",
            ThresholdConfig(value=0.999, range=ThresholdRange(min=0.9, max=1.0, step=0.0001)),
        ),
        (
            "qubit_metrics",
            "x90_gate_fidelity",
            ThresholdConfig(value=0.999, range=ThresholdRange(min=0.9, max=1.0, step=0.0001)),
        ),
        (
            "qubit_metrics",
            "x180_gate_fidelity",
            ThresholdConfig(value=0.999, range=ThresholdRange(min=0.9, max=1.0, step=0.0001)),
        ),
        (
            "coupling_metrics",
            "zx90_gate_fidelity",
            ThresholdConfig(value=0.99, range=ThresholdRange(min=0.9, max=1.0, step=0.001)),
        ),
        (
            "coupling_metrics",
            "bell_state_fidelity",
            ThresholdConfig(value=0.95, range=ThresholdRange(min=0.8, max=1.0, step=0.001)),
        ),
    ],
)
def test_fidelity_threshold_range_reaches_one(
    monkeypatch: pytest.MonkeyPatch, group: str, key: str, expected: ThresholdConfig
) -> None:
    """The histogram threshold slider can select 100% fidelity (0% error), see issue #594."""
    monkeypatch.setattr(ConfigLoader, "_CONFIG_DIR", ConfigLoader.LOCAL_CONFIG_DIR)
    ConfigLoader.clear_cache()
    clear_metrics_config_cache()
    try:
        config = load_metrics_config()
    finally:
        ConfigLoader.clear_cache()
        clear_metrics_config_cache()

    metrics = config.qubit_metrics if group == "qubit_metrics" else config.coupling_metrics
    assert metrics[key].threshold == expected


def test_metric_metadata_accepts_a_custom_unit_label() -> None:
    assert _metadata(unit="dBm").unit == "dBm"
    assert _metadata(unit="us").unit is Unit.us
    with pytest.raises(ValidationError, match="non-printable"):
        _metadata(unit="dB\nm")


def test_a_custom_unit_has_no_storage_unit() -> None:
    assert resolve_metric_storage_unit("dBm", 1.0) is None
    assert resolve_metric_storage_unit("MHz/V", 1000) is None


CORE_METRICS = {
    "qubit_metrics": {"t1": _metric(title="Core T1")},
    "coupling_metrics": {"zx90_gate_fidelity": _metric(title="ZX90", unit="", scale=1)},
    "color_scale": {"colors": ["#000000", "#ffffff"]},
}


def _write_yaml(path: Path, data: object) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    return path


@pytest.fixture
def core_metrics(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[Path]:
    """Serve ``CORE_METRICS`` as the core ``metrics.yaml``, with no plugin backends."""
    config_dir = tmp_path / "config"
    _write_yaml(config_dir / "domain" / "metrics.yaml", CORE_METRICS)
    monkeypatch.setattr(ConfigLoader, "_CONFIG_DIR", config_dir)
    monkeypatch.setattr(plugins_module, "iter_backend_specs", tuple)
    ConfigLoader.clear_cache()
    clear_metrics_config_cache()
    yield config_dir
    ConfigLoader.clear_cache()
    clear_metrics_config_cache()


def _plugin_backends(monkeypatch: pytest.MonkeyPatch, *manifests: BackendManifest) -> None:
    """Make ``manifests`` the enabled plugin backends, one plugin each, in order."""
    specs = tuple(
        (
            PluginSpec(
                id=f"plugin-{manifest.name}",
                name=manifest.name,
                version="0.1.0",
                sdk_api_version=PLUGIN_SDK_API_VERSION,
                backends=(
                    BackendSpec(name=manifest.name, adapter="pkg:Backend", manifest=manifest),
                ),
            ),
            BackendSpec(name=manifest.name, adapter="pkg:Backend", manifest=manifest),
        )
        for manifest in manifests
    )
    monkeypatch.setattr(plugins_module, "iter_backend_specs", lambda: specs)
    clear_metrics_config_cache()


def _contributing(name: str, path: Path) -> BackendManifest:
    return BackendManifest(name=name, metrics_path_resolver=lambda: path)


@pytest.mark.usefixtures("core_metrics")
def test_plugin_metrics_are_added_after_the_core_metrics(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    metrics_file = _write_yaml(
        tmp_path / "lab" / "metrics.yaml",
        {
            "qubit_metrics": {
                "drive_power": _metric(title="Drive power", unit="dBm", scale=1),
                "flux_bias": _metric(title="Flux bias", unit=" mV ", scale=1),
                "lab_t2": _metric(title="Lab T2", unit="us", scale=1),
            },
            "coupling_metrics": {"lab_coupling": _metric(title="g", unit="MHz", scale=1000)},
        },
    )
    _plugin_backends(monkeypatch, _contributing("lab", metrics_file))

    config = load_metrics_config()

    assert list(config.qubit_metrics) == ["t1", "drive_power", "flux_bias", "lab_t2"]
    assert list(config.coupling_metrics) == ["zx90_gate_fidelity", "lab_coupling"]
    assert config.qubit_metrics["drive_power"].unit == "dBm"
    assert config.qubit_metrics["flux_bias"].unit == "mV"
    assert config.qubit_metrics["lab_t2"].unit is Unit.us
    assert config.color_scale.colors == ["#000000", "#ffffff"]
    assert metric_storage_units(config.qubit_metrics)["drive_power"] is None
    assert get_metric_storage_unit("drive_power") is None
    assert get_metric_storage_unit("lab_coupling") is Unit.GHz
    assert config.model_dump(mode="json")["qubit_metrics"]["drive_power"]["unit"] == "dBm"


@pytest.mark.usefixtures("core_metrics")
def test_core_metrics_win_over_plugin_metrics(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    metrics_file = _write_yaml(
        tmp_path / "lab" / "metrics.yaml",
        {"qubit_metrics": {"t1": _metric(title="Plugin T1", unit="dBm")}},
    )
    _plugin_backends(monkeypatch, _contributing("lab", metrics_file))

    with caplog.at_level(logging.WARNING, logger="qdash.common.config.metrics"):
        config = load_metrics_config()

    assert config.qubit_metrics["t1"].title == "Core T1"
    assert "a core metric has the same key" in caplog.text


@pytest.mark.usefixtures("core_metrics")
def test_the_backend_whose_name_sorts_first_wins_a_shared_key(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    alpha = _write_yaml(
        tmp_path / "alpha" / "metrics.yaml",
        {"coupling_metrics": {"shared": _metric(title="Alpha", unit="mW")}},
    )
    zeta = _write_yaml(
        tmp_path / "zeta" / "metrics.yaml",
        {"coupling_metrics": {"shared": _metric(title="Zeta", unit="V")}},
    )
    # Discovery order is plugin id order; the merge must not depend on it.
    _plugin_backends(monkeypatch, _contributing("zeta", zeta), _contributing("alpha", alpha))

    with caplog.at_level(logging.WARNING, logger="qdash.common.config.metrics"):
        config = load_metrics_config()

    assert config.coupling_metrics["shared"].title == "Alpha"
    assert "backend 'alpha' already declares it" in caplog.text


@pytest.mark.usefixtures("core_metrics")
def test_an_invalid_plugin_metric_skips_only_that_metric(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    metrics_file = _write_yaml(
        tmp_path / "lab" / "metrics.yaml",
        {
            "qubit_metrics": {
                "healthy": _metric(title="Healthy", unit="cycles"),
                "no_scale": {"title": "No scale", "unit": "V", "evaluation": {"mode": "none"}},
                "bad_unit": _metric(title="Bad unit", unit="x" * 40),
            },
            "coupling_metrics": ["not", "a", "mapping"],
            "color_scale": {"colors": ["#ff0000", "#00ff00"]},
        },
    )
    _plugin_backends(monkeypatch, _contributing("lab", metrics_file))

    with caplog.at_level(logging.WARNING, logger="qdash.common.config.metrics"):
        config = load_metrics_config()

    assert list(config.qubit_metrics) == ["t1", "healthy"]
    assert list(config.coupling_metrics) == ["zx90_gate_fidelity"]
    assert config.color_scale.colors == ["#000000", "#ffffff"]
    assert "Skipping invalid qubit_metrics 'no_scale'" in caplog.text
    assert "Skipping invalid qubit_metrics 'bad_unit'" in caplog.text
    assert "Skipping coupling_metrics of backend 'lab'" in caplog.text
    assert "Ignoring sections ['color_scale']" in caplog.text


def _broken_resolver() -> Path:
    raise RuntimeError("resolver failed")


def _unusable_plugin_files(tmp_path: Path) -> dict[str, BackendManifest]:
    """One manifest for each way a plugin metrics file can be unusable."""
    malformed = tmp_path / "malformed" / "metrics.yaml"
    malformed.parent.mkdir()
    malformed.write_text("qubit_metrics: [unclosed\n", encoding="utf-8")
    not_mapping = _write_yaml(tmp_path / "list" / "metrics.yaml", ["qubit_metrics"])
    directory = tmp_path / "directory" / "metrics.yaml"
    directory.mkdir(parents=True)
    loop = tmp_path / "loop" / "metrics.yaml"
    loop.parent.mkdir()
    loop.symlink_to(loop)
    dangling = tmp_path / "dangling" / "metrics.yaml"
    dangling.parent.mkdir()
    dangling.symlink_to(tmp_path / "dangling" / "gone.yaml")
    outside_target = _write_yaml(
        tmp_path / "secret.yaml", {"qubit_metrics": {"leaked": _metric(title="Leaked")}}
    )
    escaping = tmp_path / "escaping" / "metrics.yaml"
    escaping.parent.mkdir()
    escaping.symlink_to(outside_target)
    return {
        "malformed": _contributing("malformed", malformed),
        "not_mapping": _contributing("not_mapping", not_mapping),
        "directory": _contributing("directory", directory),
        "loop": _contributing("loop", loop),
        "dangling": _contributing("dangling", dangling),
        "missing": _contributing("missing", tmp_path / "missing" / "metrics.yaml"),
        "escaping": _contributing("escaping", escaping),
        "raising": BackendManifest(name="raising", metrics_path_resolver=_broken_resolver),
    }


@pytest.mark.usefixtures("core_metrics")
def test_unusable_plugin_files_never_hide_the_core_or_other_plugins(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    healthy = _write_yaml(
        tmp_path / "healthy" / "metrics.yaml",
        {"qubit_metrics": {"drive_power": _metric(title="Drive power", unit="dBm")}},
    )
    unusable = _unusable_plugin_files(tmp_path)
    _plugin_backends(monkeypatch, *unusable.values(), _contributing("healthy", healthy))

    with caplog.at_level(logging.WARNING, logger="qdash.common.config.metrics"):
        config = load_metrics_config()

    assert list(config.qubit_metrics) == ["t1", "drive_power"]
    warned = {record.args[0] for record in caplog.records if isinstance(record.args, tuple)}
    assert set(unusable) <= warned
    assert "resolves outside" in caplog.text


@pytest.mark.usefixtures("core_metrics")
def test_metrics_load_when_plugins_cannot_be_listed(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def broken_listing() -> tuple[()]:
        raise ValueError("plugins.yaml is invalid")

    monkeypatch.setattr(plugins_module, "iter_backend_specs", broken_listing)
    clear_metrics_config_cache()

    with caplog.at_level(logging.WARNING, logger="qdash.common.config.metrics"):
        config = load_metrics_config()

    assert list(config.qubit_metrics) == ["t1"]
    assert "plugins could not be listed" in caplog.text


@pytest.mark.usefixtures("core_metrics")
def test_clearing_the_cache_rereads_plugin_metrics(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    metrics_file = tmp_path / "lab" / "metrics.yaml"
    _plugin_backends(monkeypatch, _contributing("lab", metrics_file))
    assert "drive_power" not in load_metrics_config().qubit_metrics

    _write_yaml(metrics_file, {"qubit_metrics": {"drive_power": _metric(unit="dBm")}})
    assert "drive_power" not in load_metrics_config().qubit_metrics

    clear_metrics_config_cache()
    assert load_metrics_config().qubit_metrics["drive_power"].unit == "dBm"


def test_an_invalid_core_file_still_raises(
    monkeypatch: pytest.MonkeyPatch, core_metrics: Path
) -> None:
    _write_yaml(core_metrics / "domain" / "metrics.yaml", {"qubit_metrics": {}})
    ConfigLoader.clear_cache()
    clear_metrics_config_cache()

    with pytest.raises(ValueError, match="Invalid metrics configuration"):
        load_metrics_config()
