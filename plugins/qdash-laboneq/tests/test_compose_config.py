"""The Compose overlay keeps the deployment's configuration overrides."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from qdash_laboneq.compose_config import ComposeConfigError, combine, main

PLUGIN_DIR = Path(__file__).resolve().parents[1]
LABONEQ_PLUGINS = {
    "backends": {
        "laboneq": {"work_pool": "laboneq-pool", "options": {"mode": "emulation"}},
        "qubex": {"tasks": {"One Qubit": ["CheckRabi"]}},
    }
}


def _write(path: Path, data: object) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return path


@pytest.fixture
def laboneq_plugins(tmp_path: Path) -> Path:
    return _write(tmp_path / "laboneq" / "plugins.yaml", LABONEQ_PLUGINS)


def test_the_deployment_s_overrides_stay_in_effect(tmp_path: Path, laboneq_plugins: Path) -> None:
    source = tmp_path / "config"
    _write(source / "app" / "settings.yaml", {"ui": {"title": "Lab"}})
    _write(source / "agent" / "config.yaml", {"enabled": True})
    _write(
        source / "app" / "plugins.yaml",
        {
            "backends": {
                "qubex": {"enabled": True, "tasks": {"One Qubit": ["CheckT1", "CheckT2"]}},
            },
            "notifications": {"slack": {"channel": "#lab"}},
        },
    )
    target = tmp_path / "combined"

    combined = combine(source, laboneq_plugins, target)

    assert yaml.safe_load((target / "app" / "settings.yaml").read_text()) == {
        "ui": {"title": "Lab"}
    }
    assert yaml.safe_load((target / "agent" / "config.yaml").read_text()) == {"enabled": True}
    assert yaml.safe_load(combined.read_text()) == {
        "backends": {
            # Mappings merge by key; the LabOne Q list replaces the deployment's.
            "qubex": {"enabled": True, "tasks": {"One Qubit": ["CheckRabi"]}},
            "laboneq": {"work_pool": "laboneq-pool", "options": {"mode": "emulation"}},
        },
        "notifications": {"slack": {"channel": "#lab"}},
    }
    assert yaml.safe_load((source / "app" / "plugins.yaml").read_text())["backends"].keys() == {
        "qubex"
    }


def test_a_deployment_without_overrides_gets_the_laboneq_file(
    tmp_path: Path, laboneq_plugins: Path
) -> None:
    combined = combine(tmp_path / "missing", laboneq_plugins, tmp_path / "combined")

    assert yaml.safe_load(combined.read_text()) == LABONEQ_PLUGINS
    assert sorted(p.name for p in (tmp_path / "combined").rglob("*")) == ["app", "plugins.yaml"]


def test_overrides_removed_from_the_deployment_do_not_linger(
    tmp_path: Path, laboneq_plugins: Path
) -> None:
    source = tmp_path / "config"
    _write(source / "app" / "settings.yaml", {"ui": {"title": "Lab"}})
    target = tmp_path / "combined"
    combine(source, laboneq_plugins, target)

    (source / "app" / "settings.yaml").unlink()
    combine(source, laboneq_plugins, target)

    assert target.is_dir()
    assert not (target / "app" / "settings.yaml").exists()
    assert (target / "app" / "plugins.yaml").is_file()


def test_a_legacy_backend_file_is_refused_as_qdash_refuses_it(
    tmp_path: Path, laboneq_plugins: Path
) -> None:
    source = tmp_path / "config"
    _write(source / "app" / "backend.yaml", {"backends": {}})

    with pytest.raises(ComposeConfigError, match="rename it"):
        combine(source, laboneq_plugins, tmp_path / "combined")


@pytest.mark.parametrize("which", ["deployment", "laboneq"])
def test_a_plugins_file_that_is_not_a_mapping_is_refused(
    tmp_path: Path, laboneq_plugins: Path, which: str
) -> None:
    source = tmp_path / "config"
    _write(source / "app" / "plugins.yaml", {"backends": {}})
    _write(laboneq_plugins if which == "laboneq" else source / "app" / "plugins.yaml", ["x"])

    with pytest.raises(ComposeConfigError, match="must hold a mapping"):
        combine(source, laboneq_plugins, tmp_path / "combined")


def test_the_command_reports_failures_with_its_exit_status(
    tmp_path: Path, laboneq_plugins: Path
) -> None:
    target = tmp_path / "combined"

    assert main([str(tmp_path / "missing"), str(laboneq_plugins), str(target)]) == 0
    assert (target / "app" / "plugins.yaml").is_file()
    assert main([str(tmp_path), str(tmp_path / "absent.yaml"), str(target)]) == 1
    assert main([str(tmp_path)]) == 2


def test_the_overlay_points_every_qdash_service_at_the_combined_tree() -> None:
    overlay = yaml.safe_load((PLUGIN_DIR / "compose.laboneq.yaml").read_text(encoding="utf-8"))
    services = overlay["services"]
    init = services["laboneq-config"]

    assert init["entrypoint"][1:] == [
        "-m",
        "qdash_laboneq.compose_config",
        "/app/config.d",
        "/laboneq/plugins.yaml",
        "/app/laboneq-config",
    ]
    # The deployment's own override tree is the source, read-only.
    assert (
        "${QDASH_CONFIG_OVERRIDE_DIR:-${QDASH_CONFIG_OVERRIDE_PATH:-./config.d}}:/app/config.d:ro"
        in init["volumes"]
    )
    assert "laboneq-config:/app/laboneq-config" in init["volumes"]
    assert init["configs"] == [{"source": "laboneq-plugins", "target": "/laboneq/plugins.yaml"}]
    for name in ("api", "user-flow-worker", "laboneq-worker"):
        service = services[name]
        assert service["environment"]["QDASH_CONFIG_OVERRIDE_DIR"] == "/app/laboneq-config"
        assert "laboneq-config:/app/laboneq-config:ro" in service["volumes"]
        assert service["depends_on"]["laboneq-config"] == {
            "condition": "service_completed_successfully"
        }
        # Nothing mounts a lone plugins file over the combined tree.
        assert "configs" not in service
