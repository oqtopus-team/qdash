"""``python -m qdash.common.plugins list|doctor`` reports the plugin setup and its problems."""

from __future__ import annotations

import importlib
import json
import sys
import textwrap
import zipfile
from importlib.metadata import EntryPoint, EntryPoints
from typing import TYPE_CHECKING, Any

import pytest

from qdash.common.config.loader import ConfigLoader
from qdash.common.config.plugins import clear_cache as clear_plugins_config_cache
from qdash.common.plugins import (
    clear_plugin_registry_cache,
    collect_plugin_diagnostics,
    register_plugin,
)
from qdash.common.plugins import registry as plugin_registry
from qdash.common.plugins.__main__ import main
from qdash.plugin_sdk import (
    PLUGIN_SDK_API_VERSION,
    BackendContribution,
    BackendManifest,
    PluginSpec,
    SchedulerContribution,
    TaskContribution,
)

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

PACKAGE = "qdash_test_diagnostics_plugin"

_SPECS = """
from qdash.plugin_sdk import (
    PLUGIN_SDK_API_VERSION,
    BackendContribution,
    BackendManifest,
    HookContribution,
    PluginSpec,
    SchedulerContribution,
)

HEALTHY = PluginSpec(
    id="lab-one",
    name="Lab One",
    version="0.1.0",
    sdk_api_version=PLUGIN_SDK_API_VERSION,
    backends=(
        BackendContribution(
            name="lab_one",
            adapter="qdash_test_diagnostics_plugin.backend:LabBackend",
            manifest=BackendManifest(name="lab_one"),
            task_modules=("qdash_test_diagnostics_plugin.tasks",),
        ),
    ),
    schedulers=(
        SchedulerContribution(
            name="lab-one-1q", target="qdash_test_diagnostics_plugin.scheduling:Scheduler"
        ),
    ),
    hooks=(HookContribution(name="notify", target="qdash_test_diagnostics_plugin.hooks:notify"),),
)
"""


@pytest.fixture
def setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    """Give each test a plugin package, its own plugins.yaml, and replaceable entry points."""
    package = tmp_path / "site" / PACKAGE
    package.mkdir(parents=True)
    for module in ("__init__", "backend", "tasks", "scheduling", "hooks"):
        (package / f"{module}.py").write_text("", encoding="utf-8")
    (package / "specs.py").write_text(_SPECS, encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path / "site"))
    importlib.invalidate_caches()
    config_dir = tmp_path / "config"
    (config_dir / "app").mkdir(parents=True)
    monkeypatch.setattr(ConfigLoader, "_CONFIG_DIR", config_dir)
    monkeypatch.delenv("DEFAULT_BACKEND", raising=False)

    def write_plugins_yaml(content: str) -> None:
        (config_dir / "app" / "plugins.yaml").write_text(textwrap.dedent(content))
        ConfigLoader.clear_cache()
        clear_plugins_config_cache()

    def install(*installed: EntryPoint) -> None:
        select = EntryPoints(installed).select
        monkeypatch.setattr(plugin_registry, "entry_points", select)
        clear_plugin_registry_cache()

    write_plugins_yaml(
        """
        default_backend: lab_one
        backends:
          lab_one:
            description: Lab
        """
    )
    install(_plugin_entry_point("lab-one", "HEALTHY"))
    yield type("Setup", (), {"write_plugins_yaml": write_plugins_yaml, "install": install})
    clear_plugin_registry_cache()
    ConfigLoader.clear_cache()
    clear_plugins_config_cache()
    for name in [name for name in sys.modules if name.split(".")[0] == PACKAGE]:
        del sys.modules[name]


def _plugin_entry_point(plugin_id: str, attribute: str) -> EntryPoint:
    return EntryPoint(name=plugin_id, value=f"{PACKAGE}.specs:{attribute}", group="qdash.plugins")


def _task_plugin(plugin_id: str, backend: str, *modules: str) -> PluginSpec:
    return PluginSpec(
        id=plugin_id,
        name=plugin_id,
        version="1",
        sdk_api_version=PLUGIN_SDK_API_VERSION,
        tasks=(TaskContribution(backend=backend, modules=modules),),
    )


def _run(capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, str]:
    code = main(list(args))
    return code, capsys.readouterr().out


def _doctor_json(capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, dict[str, Any]]:
    code, out = _run(capsys, "doctor", "--json", *args)
    return code, json.loads(out)


def _codes(report: dict[str, Any]) -> list[tuple[str, str]]:
    return [(issue["severity"], issue["code"]) for issue in report["issues"]]


@pytest.mark.usefixtures("setup")
def test_list_prints_the_plugin_setup(capsys: pytest.CaptureFixture[str]) -> None:
    code, out = _run(capsys, "list")

    assert code == 0
    assert f"Plugin SDK API: {PLUGIN_SDK_API_VERSION}\n" in out
    assert "default backend: lab_one" in out
    assert f"lab-one 0.1.0 (Lab One), SDK API {PLUGIN_SDK_API_VERSION}" in out
    assert f"origin: qdash.plugins entry point '{PACKAGE}.specs:HEALTHY'" in out
    assert "schedulers: lab-one-1q" in out
    assert "hooks: notify" in out


@pytest.mark.usefixtures("setup")
def test_list_json_reports_the_plugins_and_their_task_contributions(
    capsys: pytest.CaptureFixture[str],
) -> None:
    register_plugin(_task_plugin("lab-extra", "lab_one", "lab_extra.tasks"))

    code, out = _run(capsys, "list", "--json")
    report = json.loads(out)

    assert code == 0
    assert report["sdk_api_version"] == PLUGIN_SDK_API_VERSION
    assert report["config"] == {
        "default_backend": "lab_one",
        "configured_backends": ["lab_one"],
        "load_error": None,
    }
    plugins = {plugin["id"]: plugin for plugin in report["plugins"]}
    assert sorted(plugins) == ["lab-extra", "lab-one"]
    assert plugins["lab-one"]["backends"] == ["lab_one"]
    assert plugins["lab-one"]["tasks"] == []
    assert plugins["lab-extra"]["tasks"] == ["lab_one"]
    assert "legacy_entry_points" not in report
    code, out = _run(capsys, "list")
    assert "tasks for: lab_one" in out


@pytest.mark.usefixtures("setup")
def test_doctor_passes_a_healthy_setup(capsys: pytest.CaptureFixture[str]) -> None:
    code, out = _run(capsys, "doctor", "--check-modules")

    assert code == 0
    assert out.endswith("OK: 0 error(s), 0 warning(s)\n")
    expected = json.loads(json.dumps(collect_plugin_diagnostics(check_modules=True).to_dict()))
    assert _doctor_json(capsys, "--check-modules") == (0, expected)
    assert expected["ok"] is True


def test_doctor_reports_a_broken_plugin_and_lists_the_healthy_one(
    setup: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    setup.install(
        _plugin_entry_point("lab-one", "HEALTHY"),
        EntryPoint(name="broken", value="missing_package.plugin:P", group="qdash.plugins"),
    )

    code, report = _doctor_json(capsys)

    assert code == 1
    assert report["ok"] is False
    assert _codes(report) == [("error", "plugin_load_error")]
    assert "missing_package.plugin:P" in report["issues"][0]["source"]
    assert [plugin["id"] for plugin in report["plugins"]] == ["lab-one"]
    code, out = _run(capsys, "doctor")
    assert code == 1
    assert "ERROR [plugin_load_error] Plugin 'broken' cannot be loaded" in out
    assert out.endswith("FAILED: 1 error(s), 0 warning(s)\n")


@pytest.mark.usefixtures("setup")
def test_doctor_reports_names_two_plugins_share(capsys: pytest.CaptureFixture[str]) -> None:
    register_plugin(
        PluginSpec(
            id="copycat",
            name="Copycat",
            version="1",
            sdk_api_version=PLUGIN_SDK_API_VERSION,
            backends=(BackendContribution(name="lab_one", adapter="a.b:C"),),
            schedulers=(SchedulerContribution(name="lab-one-1q", target="a.b:S"),),
        )
    )

    code, report = _doctor_json(capsys)

    assert code == 1
    assert _codes(report) == [("error", "duplicate_backend"), ("error", "duplicate_scheduler")]
    plugins = {plugin["id"]: plugin["origin"] for plugin in report["plugins"]}
    assert plugins["copycat"] == "register_plugin()"


@pytest.mark.usefixtures("setup")
def test_doctor_reports_a_plugin_claiming_a_built_in_scheduler(
    capsys: pytest.CaptureFixture[str],
) -> None:
    register_plugin(
        PluginSpec(
            id="greedy",
            name="Greedy",
            version="1",
            sdk_api_version=PLUGIN_SDK_API_VERSION,
            schedulers=(SchedulerContribution(name="resource-conflict-1q", target="a.b:S"),),
        )
    )

    code, report = _doctor_json(capsys)

    assert code == 1
    assert _codes(report) == [("error", "duplicate_scheduler")]
    assert "built-in scheduler" in report["issues"][0]["message"]


def test_doctor_warns_about_unprovided_and_unconfigured_backends(
    setup: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    setup.write_plugins_yaml(
        """
        default_backend: missing_default
        backends:
          lab_one:
            description: Lab
          orphan:
            description: Nobody provides this backend
          adapted:
            adapter: "lab_adapted.backend:Backend"
        """
    )

    code, report = _doctor_json(capsys)

    assert code == 0
    assert report["ok"] is True
    assert _codes(report) == [
        ("warning", "default_backend_unconfigured"),
        ("warning", "backend_provider_missing"),
    ]
    assert "'orphan'" in report["issues"][1]["message"]


def test_doctor_reports_an_unreadable_plugins_yaml(
    setup: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    setup.write_plugins_yaml("backends: [not, a, mapping]\n")

    code, report = _doctor_json(capsys)

    assert code == 1
    assert _codes(report) == [("error", "plugins_config_error")]
    assert report["config"]["load_error"]
    code, out = _run(capsys, "list")
    assert code == 0
    assert "plugins.yaml:\n  cannot be loaded:" in out


def test_check_modules_reports_paths_that_cannot_be_found(
    setup: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    setup.write_plugins_yaml(
        f"""
        default_backend: lab_one
        backends:
          lab_one:
            task_modules:
              - {PACKAGE}.missing_tasks
          adapted:
            adapter: "{PACKAGE}.nowhere.deep:Backend"
        """
    )
    register_plugin(
        PluginSpec(
            id="sloppy",
            name="Sloppy",
            version="1",
            sdk_api_version=PLUGIN_SDK_API_VERSION,
            backends=(
                BackendContribution(
                    name="sloppy_lab",
                    adapter="no_such_package.backend:B",
                    manifest=BackendManifest(name="sloppy_lab"),
                ),
            ),
        )
    )

    assert _doctor_json(capsys)[0] == 0
    code, report = _doctor_json(capsys, "--check-modules")

    assert code == 1
    missing = [issue["message"] for issue in report["issues"]]
    assert [code for _, code in _codes(report)] == ["module_not_found"] * 3
    assert any("'no_such_package.backend'" in message for message in missing)
    assert any(f"'{PACKAGE}.missing_tasks'" in message for message in missing)
    assert any(f"'{PACKAGE}.nowhere.deep'" in message for message in missing)
    assert f"{PACKAGE}.backend" not in sys.modules, "checking modules imports none of them"


def test_doctor_requires_a_command(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as info:
        main([])

    assert info.value.code == 2
    assert "required" in capsys.readouterr().err


def test_check_modules_rejects_malformed_module_paths_and_references(
    setup: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    setup.write_plugins_yaml(
        """
        default_backend: lab_one
        backends:
          lab_one:
            task_modules:
              - json..decoder
              - json.
              - json.decoder
          adapted:
            adapter: "json"
        """
    )

    code, report = _doctor_json(capsys, "--check-modules")

    assert code == 1
    assert [(issue["code"], issue["source"]) for issue in report["issues"]] == [
        ("invalid_reference", "plugins.yaml backend 'lab_one' task module"),
        ("invalid_reference", "plugins.yaml backend 'lab_one' task module"),
        ("invalid_reference", "plugins.yaml backend 'adapted' adapter"),
    ]
    messages = [issue["message"] for issue in report["issues"]]
    assert "'json..decoder'" in messages[0]
    assert "'json.'" in messages[1]
    assert "'<module.path>:<attribute>'" in messages[2]


@pytest.mark.usefixtures("setup")
def test_check_modules_covers_task_contributions(capsys: pytest.CaptureFixture[str]) -> None:
    register_plugin(_task_plugin("lab-extra", "lab_one", f"{PACKAGE}.tasks", f"{PACKAGE}.absent"))

    assert _doctor_json(capsys)[0] == 0
    code, report = _doctor_json(capsys, "--check-modules")

    assert code == 1
    assert [(issue["code"], issue["source"]) for issue in report["issues"]] == [
        ("module_not_found", "qdash.plugins plugin 'lab-extra' tasks for backend 'lab_one'"),
    ]
    assert f"'{PACKAGE}.absent'" in report["issues"][0]["message"]


@pytest.mark.usefixtures("setup")
def test_doctor_warns_about_tasks_for_a_backend_nobody_provides(
    capsys: pytest.CaptureFixture[str],
) -> None:
    register_plugin(_task_plugin("stray", "nowhere", f"{PACKAGE}.tasks"))

    code, report = _doctor_json(capsys)

    assert code == 0
    assert _codes(report) == [("warning", "task_backend_missing")]
    assert report["issues"][0]["source"] == "qdash.plugins plugin 'stray'"
    assert "'nowhere'" in report["issues"][0]["message"]


def test_check_modules_reads_packages_inside_a_zip_archive(
    setup: Any,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    archive = tmp_path / "zipped_plugin.zip"
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr("qdash_test_zipped/__init__.py", "")
        bundle.writestr("qdash_test_zipped/present.py", "raise RuntimeError('imported')\n")
        bundle.writestr("qdash_test_zipped/sub/__init__.py", "raise RuntimeError('imported')\n")
        bundle.writestr("qdash_test_zipped/sub/leaf.py", "raise RuntimeError('imported')\n")
    monkeypatch.syspath_prepend(str(archive))
    importlib.invalidate_caches()
    setup.write_plugins_yaml(
        """
        default_backend: lab_one
        backends:
          lab_one:
            task_modules:
              - qdash_test_zipped.present
              - qdash_test_zipped.sub
              - qdash_test_zipped.sub.leaf
              - qdash_test_zipped.absent
              - qdash_test_zipped.sub.absent
        """
    )

    code, report = _doctor_json(capsys, "--check-modules")

    assert code == 1
    assert [issue["code"] for issue in report["issues"]] == ["module_not_found"] * 2
    assert "'qdash_test_zipped.absent'" in report["issues"][0]["message"]
    assert "'qdash_test_zipped.sub.absent'" in report["issues"][1]["message"]
    assert not [name for name in sys.modules if name.startswith("qdash_test_zipped")]
