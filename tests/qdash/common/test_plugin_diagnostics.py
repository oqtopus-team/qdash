"""``python -m qdash.common.plugins list|doctor`` reports the plugin setup and its problems."""

from __future__ import annotations

import importlib
import importlib.machinery
import importlib.util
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
    _module_resolver,
    clear_plugin_registry_cache,
    collect_plugin_diagnostics,
    register_plugin,
)
from qdash.common.plugins import registry as plugin_registry
from qdash.common.plugins.__main__ import main
from qdash.plugin_sdk import (
    PLUGIN_SDK_API_VERSION,
    BackendManifest,
    BackendSpec,
    PluginSpec,
    SchedulingPolicySpec,
    TargetPlannerSpec,
    TaskSpec,
)

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

PACKAGE = "qdash_test_diagnostics_plugin"

_SPECS = """
from qdash.plugin_sdk import (
    PLUGIN_SDK_API_VERSION,
    BackendSpec,
    BackendManifest,
    HookSpec,
    PluginSpec,
    TargetPlannerSpec,
)

HEALTHY = PluginSpec(
    id="lab-one",
    name="Lab One",
    version="0.1.0",
    sdk_api_version=PLUGIN_SDK_API_VERSION,
    backends=(
        BackendSpec(
            name="lab_one",
            adapter="qdash_test_diagnostics_plugin.backend:LabBackend",
            manifest=BackendManifest(name="lab_one", sdk_api_version=PLUGIN_SDK_API_VERSION),
            task_modules=("qdash_test_diagnostics_plugin.tasks",),
        ),
    ),
    target_planners=(
        TargetPlannerSpec(
            name="lab-one-1q", target="qdash_test_diagnostics_plugin.scheduling:Scheduler"
        ),
    ),
    hooks=(HookSpec(name="notify", target="qdash_test_diagnostics_plugin.hooks:notify"),),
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
        tasks=(TaskSpec(backend=backend, modules=modules),),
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
    assert "target planners: lab-one-1q" in out
    assert "hooks: notify" in out


@pytest.mark.usefixtures("setup")
def test_list_json_reports_the_plugins_and_their_task_specs(
    capsys: pytest.CaptureFixture[str],
) -> None:
    register_plugin(_task_plugin("lab-extra", "lab_one", "lab_extra.tasks"))

    code, out = _run(capsys, "list", "--json")
    report = json.loads(out)

    assert code == 0
    assert report["installed_sdk_api_version"] == PLUGIN_SDK_API_VERSION
    assert report["config"] == {
        "default_backend": "lab_one",
        "configured_backends": ["lab_one"],
        "backend_work_pools": {"lab_one": "user-flows-pool"},
        "default_work_pool": "user-flows-pool",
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
    broken, healthy = report["plugins"]
    assert (healthy["id"], healthy["status"], healthy["version"]) == ("lab-one", "enabled", "0.1.0")
    assert (broken["id"], broken["status"], broken["version"]) == ("broken", "unavailable", None)
    assert "enabled" not in healthy
    assert broken["compatibility_status"] == "unknown"
    assert broken["missing_dependencies"] == ["missing_package"]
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
            backends=(BackendSpec(name="lab_one", adapter="a.b:C"),),
            target_planners=(TargetPlannerSpec(name="lab-one-1q", target="a.b:S"),),
        )
    )

    code, report = _doctor_json(capsys)

    assert code == 1
    assert _codes(report) == [("error", "duplicate_backend"), ("error", "duplicate_target_planner")]
    plugins = {plugin["id"]: plugin["origin"] for plugin in report["plugins"]}
    assert plugins["copycat"] == "register_plugin()"


@pytest.mark.usefixtures("setup")
def test_doctor_reports_a_plugin_claiming_the_built_in_planner(
    capsys: pytest.CaptureFixture[str],
) -> None:
    register_plugin(
        PluginSpec(
            id="greedy",
            name="Greedy",
            version="1",
            sdk_api_version=PLUGIN_SDK_API_VERSION,
            target_planners=(TargetPlannerSpec(name="identity", target="a.b:S"),),
        )
    )

    code, report = _doctor_json(capsys)

    assert code == 1
    assert _codes(report) == [("error", "duplicate_target_planner")]
    assert "built-in target planner" in report["issues"][0]["message"]


@pytest.mark.usefixtures("setup")
def test_doctor_lists_scheduling_policies_and_reports_a_name_claimed_twice(
    capsys: pytest.CaptureFixture[str],
) -> None:
    register_plugin(
        PluginSpec(
            id="lab-order",
            name="Lab Order",
            version="1",
            sdk_api_version=PLUGIN_SDK_API_VERSION,
            scheduling_policies=(
                SchedulingPolicySpec(name="lab-order", target="a.b:S"),
                SchedulingPolicySpec(name="round", target="a.b:S"),
            ),
        )
    )

    code, report = _doctor_json(capsys)

    assert code == 1
    assert _codes(report) == [("error", "duplicate_scheduling_policy")]
    assert "built-in scheduling policy" in report["issues"][0]["message"]
    [listed] = [plugin for plugin in report["plugins"] if plugin["id"] == "lab-order"]
    assert listed["scheduling_policies"] == ["lab-order", "round"]


def test_doctor_warns_about_unprovided_and_unconfigured_backends(
    setup: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    setup.write_plugins_yaml(
        """
        default_backend: missing_default
        backends:
          lab_one:
            description: Lab
          optional_simulator:
            plugin_only: true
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
    # Every installed plugin loads and none provides missing_default, so QDash falls back.
    assert report["config"]["default_backend"] == "lab_one"
    assert "QDash uses 'lab_one' instead" in report["issues"][0]["message"]


def test_doctor_accepts_a_default_backend_only_a_plugin_provides(
    setup: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    # The installed lab-one plugin provides lab_one; plugins.yaml need not list it.
    setup.write_plugins_yaml("default_backend: lab_one\nbackends: {}\n")

    code, report = _doctor_json(capsys)

    assert code == 0
    assert _codes(report) == []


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
                BackendSpec(
                    name="sloppy_lab",
                    adapter="no_such_package.backend:B",
                    manifest=BackendManifest(
                        name="sloppy_lab", sdk_api_version=PLUGIN_SDK_API_VERSION
                    ),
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
def test_check_modules_covers_task_specs(capsys: pytest.CaptureFixture[str]) -> None:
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


@pytest.mark.usefixtures("setup")
def test_doctor_reports_a_manifest_pinning_a_newer_contract(
    capsys: pytest.CaptureFixture[str],
) -> None:
    register_plugin(
        PluginSpec(
            id="future-lab",
            name="Future Lab",
            version="1",
            sdk_api_version=PLUGIN_SDK_API_VERSION,
            backends=(
                BackendSpec(
                    name="future_lab",
                    adapter="a.b:C",
                    manifest=BackendManifest(name="future_lab", sdk_api_version="99.0.0"),
                ),
            ),
        )
    )

    code, report = _doctor_json(capsys)

    assert code == 1
    assert _codes(report) == [("error", "incompatible_manifest")]
    issue = report["issues"][0]
    assert issue["source"] == "qdash.plugins plugin 'future-lab' backend 'future_lab' manifest"
    assert "99.0.0" in issue["message"]


@pytest.mark.parametrize("content", ["- lab_one\n- lab_two\n", "just text\n"])
def test_doctor_reports_a_plugins_yaml_that_is_not_a_mapping(
    setup: Any, capsys: pytest.CaptureFixture[str], content: str
) -> None:
    setup.write_plugins_yaml(content)

    code, report = _doctor_json(capsys)

    assert code == 1
    assert _codes(report) == [("error", "plugins_config_error")]
    assert "must hold a mapping" in report["issues"][0]["message"]


def test_a_missing_plugins_yaml_is_an_empty_setup(
    setup: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    (ConfigLoader._CONFIG_DIR / "app" / "plugins.yaml").unlink()
    ConfigLoader.clear_cache()
    clear_plugins_config_cache()

    code, report = _doctor_json(capsys)

    assert code == 0
    assert report["config"]["load_error"] is None
    assert report["config"]["configured_backends"] == []


def test_a_plugins_yaml_error_does_not_echo_setting_values(
    setup: Any, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QDASH_TEST_LAB_TOKEN", "xoxb-very-secret-token")
    setup.write_plugins_yaml(
        """
        backends:
          lab_one:
            task_modules: ${QDASH_TEST_LAB_TOKEN}
        """
    )

    code, report = _doctor_json(capsys)

    assert code == 1
    assert _codes(report) == [("error", "plugins_config_error")]
    message = report["issues"][0]["message"]
    assert "backends.lab_one.task_modules" in message
    assert "list_type" in message
    assert "very-secret" not in json.dumps(report)
    _, out = _run(capsys, "list")
    assert "very-secret" not in out


def test_doctor_rejects_an_adapter_backend_name_the_worker_refuses(
    setup: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    setup.write_plugins_yaml(
        """
        default_backend: lab_one
        backends:
          lab_one:
            description: Lab
          Lab-Two:
            adapter: "lab_two.backend:Backend"
          Docs-Only:
            description: No adapter, so the worker never loads it
        """
    )

    code, report = _doctor_json(capsys)

    assert code == 1
    assert ("error", "invalid_backend_name") in _codes(report)
    invalid = [issue for issue in report["issues"] if issue["code"] == "invalid_backend_name"]
    assert len(invalid) == 1
    assert "'Lab-Two'" in invalid[0]["message"]


def test_an_unreadable_plugins_yaml_suppresses_task_backend_warnings(
    setup: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    register_plugin(_task_plugin("extra", "lab_two", f"{PACKAGE}.tasks"))
    setup.write_plugins_yaml("backends: [not, a, mapping]\n")

    code, report = _doctor_json(capsys)

    assert code == 1
    assert _codes(report) == [("error", "plugins_config_error")]


def test_list_names_the_plugins_that_failed_to_load(
    setup: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    setup.install(
        EntryPoint(name="broken", value="missing_package.plugin:P", group="qdash.plugins")
    )

    code, out = _run(capsys, "list")

    assert code == 0
    assert "(none)" not in out
    assert "  cannot be loaded: Plugin 'broken' cannot be loaded" in out
    assert "missing_package.plugin:P" in out


def test_check_modules_reports_a_finder_error_and_checks_the_rest(
    setup: Any, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    real_find_spec = importlib.util.find_spec

    def find_spec(name: str, package: str | None = None) -> Any:
        if name == "qdash_test_exploding":
            raise RuntimeError("finder blew up")
        return real_find_spec(name, package)

    monkeypatch.setattr(_module_resolver.importlib.util, "find_spec", find_spec)
    setup.write_plugins_yaml(
        f"""
        default_backend: lab_one
        backends:
          lab_one:
            task_modules:
              - qdash_test_exploding.tasks
              - {PACKAGE}.absent
        """
    )

    code, report = _doctor_json(capsys, "--check-modules")

    assert code == 1
    assert _codes(report) == [("error", "module_check_error"), ("error", "module_not_found")]
    # A finder error may quote anything, so only its type and raise site are reported.
    assert "RuntimeError at test_plugin_diagnostics.py" in report["issues"][0]["message"]
    assert "blew up" not in report["issues"][0]["message"]


def test_check_modules_reads_each_zip_archive_once(
    setup: Any,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    archive = tmp_path / "zipped_once.zip"
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr("qdash_test_zip_once/__init__.py", "")
        for name in ("a", "b", "c"):
            bundle.writestr(f"qdash_test_zip_once/{name}.py", "")
    monkeypatch.syspath_prepend(str(archive))
    importlib.invalidate_caches()
    reads: list[Path] = []
    real_read = _module_resolver._read_zip_index

    def counting_read(path: Path) -> Any:
        reads.append(path)
        return real_read(path)

    monkeypatch.setattr(_module_resolver, "_read_zip_index", counting_read)
    setup.write_plugins_yaml(
        """
        default_backend: lab_one
        backends:
          lab_one:
            task_modules:
              - qdash_test_zip_once.a
              - qdash_test_zip_once.b
              - qdash_test_zip_once.c
        """
    )

    code, _ = _doctor_json(capsys, "--check-modules")

    assert code == 0
    assert reads == [archive]


def test_check_modules_needs_a_directory_entry_for_a_zipped_namespace_package(
    setup: Any,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    archive = tmp_path / "zipped_namespace.zip"
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr("qdash_test_zns/__init__.py", "")
        bundle.writestr("qdash_test_zns/explicit/", "")
        bundle.writestr("qdash_test_zns/explicit/leaf.py", "")
        bundle.writestr("qdash_test_zns/implicit/leaf.py", "")
        bundle.writestr("qdash_test_zns/prefixed_sibling/leaf.py", "")
        bundle.writestr("qdash_test_zns/prefixed_sibling/", "")
    monkeypatch.syspath_prepend(str(archive))
    importlib.invalidate_caches()
    setup.write_plugins_yaml(
        """
        default_backend: lab_one
        backends:
          lab_one:
            task_modules:
              - qdash_test_zns.explicit.leaf
              - qdash_test_zns.implicit.leaf
              - qdash_test_zns.prefixed
        """
    )

    code, report = _doctor_json(capsys, "--check-modules")

    assert code == 1
    assert [issue["code"] for issue in report["issues"]] == ["module_not_found"] * 2
    assert "'qdash_test_zns.implicit.leaf'" in report["issues"][0]["message"]
    assert "'qdash_test_zns.prefixed'" in report["issues"][1]["message"]


@pytest.mark.usefixtures("setup")
def test_check_modules_accepts_a_compiled_package_initializer(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    site = tmp_path / "site" / PACKAGE
    for name, initializer in (
        ("bytecode", "__init__.pyc"),
        ("extension", f"__init__{importlib.machinery.EXTENSION_SUFFIXES[0]}"),
    ):
        (site / name).mkdir()
        (site / name / initializer).write_bytes(b"")
        (site / name / "leaf.py").write_text("", encoding="utf-8")
    register_plugin(
        _task_plugin("compiled", "lab_one", f"{PACKAGE}.bytecode.leaf", f"{PACKAGE}.extension.leaf")
    )

    code, report = _doctor_json(capsys, "--check-modules")

    assert (code, report["issues"]) == (0, [])


@pytest.mark.parametrize(
    ("loader", "expected"),
    [
        (importlib.machinery.SourceFileLoader("qdash_test_ghost", "/x"), ["module_not_found"]),
        (object(), []),
    ],
    ids=["file-system", "custom-loader"],
)
def test_check_modules_treats_a_vanished_location_by_its_loader(
    setup: Any,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    loader: Any,
    expected: list[str],
) -> None:
    real_find_spec = importlib.util.find_spec
    ghost = importlib.machinery.ModuleSpec("qdash_test_ghost", loader, is_package=True)
    ghost.submodule_search_locations = [str(tmp_path / "gone" / "qdash_test_ghost")]

    def find_spec(name: str, package: str | None = None) -> Any:
        return ghost if name == "qdash_test_ghost" else real_find_spec(name, package)

    monkeypatch.setattr(_module_resolver.importlib.util, "find_spec", find_spec)
    setup.write_plugins_yaml(
        """
        default_backend: lab_one
        backends:
          lab_one:
            task_modules:
              - qdash_test_ghost.tasks
        """
    )

    _, report = _doctor_json(capsys, "--check-modules")

    assert [issue["code"] for issue in report["issues"]] == expected
