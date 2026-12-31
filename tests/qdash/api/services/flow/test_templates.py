"""Tests for the flow template catalog."""

from __future__ import annotations

import json
import logging
import sys
from typing import TYPE_CHECKING, Any

import pytest

from qdash.api.lib.errors import AppError, OperationFailedError
from qdash.api.schemas.flow import FlowTemplate, FlowTemplateWithCode
from qdash.api.services.flow import templates as templates_module
from qdash.api.services.flow.templates import TemplateCatalog
from qdash.plugin_sdk import BackendManifest

if TYPE_CHECKING:
    from pathlib import Path

TEMPLATE = {
    "id": "daily",
    "name": "Daily calibration",
    "description": "A daily calibration",
    "category": "example",
    "backend": "qubex",
    "filename": "daily.py",
    "function_name": "daily",
}


def _catalog(
    tmp_path: Path,
    *,
    templates_dir: Path | None = None,
    helpers_dir: Path | None = None,
    create_helpers: bool = True,
) -> tuple[TemplateCatalog, Path, Path]:
    templates = templates_dir or tmp_path / "templates"
    helpers = helpers_dir or tmp_path / "helpers"
    paths = (templates, helpers) if create_helpers else (templates,)
    for path in paths:
        if not path.exists():
            path.mkdir(parents=True)
    return TemplateCatalog(templates_dir=templates, helpers_dir=helpers), templates, helpers


def _write_index(templates_dir: Path, entries: list[dict[str, Any]]) -> None:
    (templates_dir / "templates.json").write_text(json.dumps(entries), encoding="utf-8")


class TestListTemplates:
    """list_templates() returns template metadata or an empty list without an index."""

    def test_missing_index_returns_empty(self, tmp_path: Path, caplog):
        catalog, _, _ = _catalog(tmp_path)

        with caplog.at_level(logging.ERROR):
            templates = catalog.list_templates()

        assert templates == []
        assert "Templates metadata file not found" in caplog.text

    def test_lists_every_indexed_template(self, tmp_path: Path):
        catalog, templates_dir, _ = _catalog(tmp_path)
        second = {**TEMPLATE, "id": "t1", "name": "T1", "filename": "t1.py", "function_name": "t1"}
        _write_index(templates_dir, [TEMPLATE, second])

        templates = catalog.list_templates()

        assert [template.id for template in templates] == ["daily", "t1"]
        assert all(isinstance(template, FlowTemplate) for template in templates)

    def test_filters_by_backend(self, tmp_path: Path):
        catalog, templates_dir, _ = _catalog(tmp_path)
        fake = {
            **TEMPLATE,
            "id": "qubex_emulator",
            "backend": "qubex_emulator",
            "filename": "fake.py",
        }
        _write_index(templates_dir, [TEMPLATE, fake])

        assert [t.id for t in catalog.list_templates("qubex")] == ["daily"]
        assert [t.id for t in catalog.list_templates("qubex_emulator")] == ["qubex_emulator"]
        assert catalog.list_templates("quel") == []
        assert [t.id for t in catalog.list_templates()] == ["daily", "qubex_emulator"]

    def test_entry_without_backend_raises_500(self, tmp_path: Path):
        catalog, templates_dir, _ = _catalog(tmp_path)
        entry = {key: value for key, value in TEMPLATE.items() if key != "backend"}
        _write_index(templates_dir, [entry])

        with pytest.raises(AppError) as exc_info:
            catalog.list_templates()

        assert exc_info.value.status_code == 500

    def test_invalid_json_raises_500(self, tmp_path: Path):
        catalog, templates_dir, _ = _catalog(tmp_path)
        (templates_dir / "templates.json").write_text("not json", encoding="utf-8")

        with pytest.raises(OperationFailedError) as exc_info:
            catalog.list_templates()

        assert exc_info.value.status_code == 500
        assert exc_info.value.code == "flow_template_list_failed"
        assert exc_info.value.__cause__ is not None

    def test_unreadable_index_raises_500(self, tmp_path: Path):
        catalog, templates_dir, _ = _catalog(tmp_path)
        (templates_dir / "templates.json").mkdir()

        with pytest.raises(AppError) as exc_info:
            catalog.list_templates()

        assert exc_info.value.status_code == 500

    def test_incomplete_entry_raises_500(self, tmp_path: Path):
        catalog, templates_dir, _ = _catalog(tmp_path)
        _write_index(templates_dir, [{"id": "daily", "filename": "daily.py"}])

        with pytest.raises(AppError) as exc_info:
            catalog.list_templates()

        assert exc_info.value.status_code == 500


class TestGetTemplate:
    """get_template() returns one template together with its flow source."""

    def test_missing_index_raises_404(self, tmp_path: Path):
        catalog, _, _ = _catalog(tmp_path)

        with pytest.raises(AppError) as exc_info:
            catalog.get_template("daily")

        assert exc_info.value.status_code == 404
        assert "Templates metadata file not found" in str(exc_info.value.detail)

    def test_unknown_template_raises_404(self, tmp_path: Path):
        catalog, templates_dir, _ = _catalog(tmp_path)
        _write_index(templates_dir, [TEMPLATE])

        with pytest.raises(AppError) as exc_info:
            catalog.get_template("t1")

        assert exc_info.value.status_code == 404
        assert "Template 't1' not found" in str(exc_info.value.detail)

    def test_directory_code_file_raises_404(self, tmp_path: Path):
        catalog, templates_dir, _ = _catalog(tmp_path)
        _write_index(templates_dir, [{**TEMPLATE, "filename": "flows"}])
        (templates_dir / "flows").mkdir()

        with pytest.raises(AppError) as exc_info:
            catalog.get_template("daily")

        assert exc_info.value.status_code == 404

    def test_missing_code_file_raises_404(self, tmp_path: Path, caplog):
        catalog, templates_dir, _ = _catalog(tmp_path)
        _write_index(templates_dir, [{**TEMPLATE, "filename": "missing.py"}])

        with caplog.at_level(logging.ERROR), pytest.raises(AppError) as exc_info:
            catalog.get_template("daily")

        assert exc_info.value.status_code == 404
        assert "Template file not found" in str(exc_info.value.detail)

    def test_returns_the_source(self, tmp_path: Path):
        catalog, templates_dir, _ = _catalog(tmp_path)
        _write_index(templates_dir, [TEMPLATE])
        (templates_dir / "daily.py").write_text("# flow\n", encoding="utf-8")

        template = catalog.get_template("daily")

        assert isinstance(template, FlowTemplateWithCode)
        assert template.id == "daily"
        assert template.code == "# flow\n"

    def test_incomplete_entry_raises_500(self, tmp_path: Path):
        catalog, templates_dir, _ = _catalog(tmp_path)
        _write_index(templates_dir, [{"id": "daily", "filename": "daily.py"}])
        (templates_dir / "daily.py").write_text("# flow\n", encoding="utf-8")

        with pytest.raises(OperationFailedError) as exc_info:
            catalog.get_template("daily")

        assert exc_info.value.status_code == 500
        assert exc_info.value.code == "flow_template_read_failed"
        assert exc_info.value.__cause__ is not None


class TestListHelperFiles:
    """list_helper_files() returns the modules importable from a user flow."""

    def test_missing_helpers_dir_returns_empty(self, tmp_path: Path, caplog):
        catalog, _, _ = _catalog(tmp_path, helpers_dir=tmp_path / "absent", create_helpers=False)

        with caplog.at_level(logging.WARNING):
            files = catalog.list_helper_files()

        assert files == []
        assert "Flow helpers directory not found" in caplog.text

    def test_empty_helpers_dir_returns_empty(self, tmp_path: Path):
        catalog, _, _ = _catalog(tmp_path)

        assert catalog.list_helper_files() == []

    def test_lists_public_modules_with_init_first(self, tmp_path: Path):
        catalog, _, helpers_dir = _catalog(tmp_path)
        for name in ("results.py", "context.py", "notes.txt", "__init__.py"):
            (helpers_dir / name).write_text("# helper\n", encoding="utf-8")

        files = catalog.list_helper_files()

        assert files == ["__init__.py", "context.py", "results.py"]

    def test_excludes_internal_modules_and_system_flows(self, tmp_path: Path):
        """Only allowlisted public modules are listed; worker plumbing never is."""
        catalog, _, helpers_dir = _catalog(tmp_path)
        for name in (
            "results.py",
            "_private.py",
            "one_qubit_strategy.py",
            "calibration_run_flow.py",
            "single_task_flow.py",
            "agent_candidate_apply_flow.py",
            "brand_new_module.py",
        ):
            (helpers_dir / name).write_text("# helper\n", encoding="utf-8")
        (helpers_dir / "flows").mkdir()

        assert catalog.list_helper_files() == ["results.py"]

    def test_unlistable_helpers_dir_raises_500(self, tmp_path: Path):
        helpers_file = tmp_path / "helpers.py"
        helpers_file.write_text("# not a directory\n", encoding="utf-8")
        catalog, _, _ = _catalog(tmp_path, helpers_dir=helpers_file)

        with pytest.raises(OperationFailedError) as exc_info:
            catalog.list_helper_files()

        assert exc_info.value.status_code == 500
        assert exc_info.value.code == "flow_helper_list_failed"
        assert exc_info.value.__cause__ is not None

    def test_logs_the_listing(self, tmp_path: Path, caplog):
        """Listing helper files logs how many were found."""
        catalog, _, helpers_dir = _catalog(tmp_path)
        (helpers_dir / "results.py").write_text("# helper\n", encoding="utf-8")

        with caplog.at_level(logging.INFO, logger="uvicorn.app"):
            catalog.list_helper_files()

        assert "Listed 1 flow helper files" in caplog.text

    def test_shipped_service_lists_every_public_module(self):
        """Each allowlisted module exists in the shipped workflow service, and nothing else shows."""
        files = TemplateCatalog().list_helper_files()

        assert set(files) == templates_module.PUBLIC_HELPER_FILES
        assert files[0] == "__init__.py"


class TestGetHelperFile:
    """get_helper_file() returns the source of one helper module."""

    @pytest.mark.parametrize("filename", ["../etc/passwd", "subdir/util.py", "a\\b.py"])
    def test_rejects_path_segments(self, tmp_path: Path, filename: str):
        catalog, _, _ = _catalog(tmp_path)

        with pytest.raises(AppError) as exc_info:
            catalog.get_helper_file(filename)

        assert exc_info.value.status_code == 400
        assert "Invalid filename" in str(exc_info.value.detail)

    def test_rejects_non_python_files(self, tmp_path: Path):
        catalog, _, _ = _catalog(tmp_path)

        with pytest.raises(AppError) as exc_info:
            catalog.get_helper_file("readme.md")

        assert exc_info.value.status_code == 400
        assert "Only Python files are allowed" in str(exc_info.value.detail)

    def test_missing_file_raises_404(self, tmp_path: Path):
        catalog, _, _ = _catalog(tmp_path)

        with pytest.raises(AppError) as exc_info:
            catalog.get_helper_file("missing.py")

        assert exc_info.value.status_code == 404
        assert "File not found" in str(exc_info.value.detail)

    @pytest.mark.parametrize(
        "filename", ["one_qubit_strategy.py", "calibration_run_flow.py", "util.py"]
    )
    def test_non_public_module_raises_404(self, tmp_path: Path, filename: str):
        """A module outside the allowlist is reported missing even when the file exists."""
        catalog, _, helpers_dir = _catalog(tmp_path)
        (helpers_dir / filename).write_text("# internal\n", encoding="utf-8")

        with pytest.raises(AppError) as exc_info:
            catalog.get_helper_file(filename)

        assert exc_info.value.status_code == 404
        assert "File not found" in str(exc_info.value.detail)

    def test_returns_the_source(self, tmp_path: Path, caplog):
        """Reading a helper file returns its source."""
        catalog, _, helpers_dir = _catalog(tmp_path)
        (helpers_dir / "results.py").write_text("def helper():\n    return 1\n", encoding="utf-8")

        with caplog.at_level(logging.INFO, logger="uvicorn.app"):
            content = catalog.get_helper_file("results.py")

        assert content == "def helper():\n    return 1\n"
        assert "Read flow helper file" in caplog.text

    def test_unreadable_file_raises_500(self, tmp_path: Path):
        catalog, _, helpers_dir = _catalog(tmp_path)
        (helpers_dir / "results.py").mkdir()

        with pytest.raises(OperationFailedError) as exc_info:
            catalog.get_helper_file("results.py")

        assert exc_info.value.status_code == 500
        assert exc_info.value.code == "flow_helper_read_failed"
        assert exc_info.value.__cause__ is not None


def test_metadata_file_points_at_the_index(tmp_path: Path):
    catalog, templates_dir, _ = _catalog(tmp_path)

    assert catalog.metadata_file == templates_dir / "templates.json"


PLUGIN_TEMPLATE = {
    **TEMPLATE,
    "id": "lab_daily",
    "name": "Lab daily",
    "backend": "my_lab",
    "filename": "lab_daily.py",
    "function_name": "lab_daily",
}


def _plugin_dir(root: Path, entries: list[dict[str, Any]], files: dict[str, str]) -> Path:
    root.mkdir(parents=True)
    _write_index(root, entries)
    for name, code in files.items():
        (root / name).write_text(code, encoding="utf-8")
    return root


def _install_plugins(monkeypatch: pytest.MonkeyPatch, *manifests: BackendManifest) -> None:
    monkeypatch.setattr(
        templates_module,
        "list_registered_backend_manifests",
        lambda: {manifest.name: manifest for manifest in manifests},
    )


def _manifest(name: str, templates_dir: Path | None) -> BackendManifest:
    return BackendManifest(name=name, flow_templates_dir_resolver=lambda: templates_dir)


def _plugin_catalog(tmp_path: Path, core: list[dict[str, Any]]) -> TemplateCatalog:
    templates_dir = tmp_path / "templates"
    templates_dir.mkdir()
    _write_index(templates_dir, core)
    (templates_dir / "daily.py").write_text("# core flow\n", encoding="utf-8")
    return TemplateCatalog(
        templates_dir=templates_dir, helpers_dir=tmp_path, include_plugin_templates=True
    )


class TestPluginTemplates:
    """Backend plugins contribute templates through their manifest's templates directory."""

    def test_explicit_templates_dir_ignores_plugins_by_default(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        plugin_dir = _plugin_dir(tmp_path / "lab", [PLUGIN_TEMPLATE], {"lab_daily.py": "# lab\n"})
        _install_plugins(monkeypatch, _manifest("my_lab", plugin_dir))
        catalog, templates_dir, _ = _catalog(tmp_path)
        _write_index(templates_dir, [TEMPLATE])

        assert [template.id for template in catalog.list_templates()] == ["daily"]

    def test_lists_and_reads_plugin_templates(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        plugin_dir = _plugin_dir(tmp_path / "lab", [PLUGIN_TEMPLATE], {"lab_daily.py": "# lab\n"})
        _install_plugins(
            monkeypatch, _manifest("my_lab", plugin_dir), BackendManifest(name="plain")
        )
        catalog = _plugin_catalog(tmp_path, [TEMPLATE])

        assert [template.id for template in catalog.list_templates()] == ["daily", "lab_daily"]
        assert [template.id for template in catalog.list_templates("my_lab")] == ["lab_daily"]
        assert [template.id for template in catalog.list_templates("qubex")] == ["daily"]
        template = catalog.get_template("lab_daily")
        assert template.backend == "my_lab"
        assert template.code == "# lab\n"
        assert catalog.get_template("daily").code == "# core flow\n"

    def test_plugin_templates_are_listed_without_a_core_index(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        plugin_dir = _plugin_dir(tmp_path / "lab", [PLUGIN_TEMPLATE], {"lab_daily.py": "# lab\n"})
        _install_plugins(monkeypatch, _manifest("my_lab", plugin_dir))
        catalog = TemplateCatalog(
            templates_dir=tmp_path / "missing",
            helpers_dir=tmp_path,
            include_plugin_templates=True,
        )

        assert [template.id for template in catalog.list_templates()] == ["lab_daily"]
        assert catalog.get_template("lab_daily").code == "# lab\n"
        with pytest.raises(AppError) as exc_info:
            catalog.get_template("daily")
        assert "Templates metadata file not found" in str(exc_info.value.detail)

    def test_entry_without_backend_takes_the_plugin_backend(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        entry = {key: value for key, value in PLUGIN_TEMPLATE.items() if key != "backend"}
        plugin_dir = _plugin_dir(tmp_path / "lab", [entry], {"lab_daily.py": "# lab\n"})
        _install_plugins(monkeypatch, _manifest("my_lab", plugin_dir))
        catalog = _plugin_catalog(tmp_path, [TEMPLATE])

        assert [(template.id, template.backend) for template in catalog.list_templates()] == [
            ("daily", "qubex"),
            ("lab_daily", "my_lab"),
        ]
        assert [template.id for template in catalog.list_templates("my_lab")] == ["lab_daily"]
        assert catalog.get_template("lab_daily").backend == "my_lab"

    def test_entry_for_another_backend_is_skipped(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog
    ):
        spoofed = {**PLUGIN_TEMPLATE, "id": "spoofed", "backend": "qubex"}
        plugin_dir = _plugin_dir(
            tmp_path / "lab", [spoofed, PLUGIN_TEMPLATE], {"lab_daily.py": "# lab\n"}
        )
        _install_plugins(monkeypatch, _manifest("my_lab", plugin_dir))
        catalog = _plugin_catalog(tmp_path, [TEMPLATE])

        with caplog.at_level(logging.WARNING):
            listed = [template.id for template in catalog.list_templates()]

        assert listed == ["daily", "lab_daily"]
        assert "it declares backend 'qubex'" in caplog.text
        with pytest.raises(AppError) as exc_info:
            catalog.get_template("spoofed")
        assert exc_info.value.status_code == 404

    @pytest.mark.parametrize("filename", ["../core/daily.py", "/etc/passwd", "sub/../.."])
    def test_file_outside_the_plugin_directory_is_skipped(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog, filename: str
    ):
        escaping = {**PLUGIN_TEMPLATE, "id": "escape", "filename": filename}
        plugin_dir = _plugin_dir(tmp_path / "lab", [escaping], {})
        _install_plugins(monkeypatch, _manifest("my_lab", plugin_dir))
        catalog = _plugin_catalog(tmp_path, [TEMPLATE])

        with caplog.at_level(logging.WARNING):
            assert [template.id for template in catalog.list_templates()] == ["daily"]

        assert "is outside" in caplog.text
        with pytest.raises(AppError) as exc_info:
            catalog.get_template("escape")
        assert exc_info.value.status_code == 404

    @pytest.mark.parametrize(
        ("filename", "reason"),
        [
            # Python 3.13 resolves a symlink loop to the link instead of raising.
            (
                "loop.py",
                "cannot be resolved" if sys.version_info < (3, 13) else "is not a regular file",
            ),
            ("bad\x00.py", "cannot be resolved"),
            ("subdir", "is not a regular file"),
            (".", "is not a regular file"),
            ("missing.py", "is not a regular file"),
        ],
    )
    def test_unreadable_file_is_skipped_without_hiding_other_templates(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        caplog,
        filename: str,
        reason: str,
    ):
        broken = {**PLUGIN_TEMPLATE, "id": "broken", "filename": filename}
        plugin_dir = _plugin_dir(
            tmp_path / "lab", [broken, PLUGIN_TEMPLATE], {"lab_daily.py": "# lab\n"}
        )
        (plugin_dir / "loop.py").symlink_to(plugin_dir / "loop.py")
        (plugin_dir / "subdir").mkdir()
        _install_plugins(monkeypatch, _manifest("my_lab", plugin_dir))
        catalog = _plugin_catalog(tmp_path, [TEMPLATE])

        with caplog.at_level(logging.WARNING):
            listed = [template.id for template in catalog.list_templates()]

        assert listed == ["daily", "lab_daily"]
        assert reason in caplog.text
        assert catalog.get_template("lab_daily").code == "# lab\n"
        assert catalog.get_template("daily").code == "# core flow\n"
        with pytest.raises(AppError) as exc_info:
            catalog.get_template("broken")
        assert exc_info.value.status_code == 404

    def test_core_template_wins_over_a_plugin_with_the_same_id(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        clash = {**PLUGIN_TEMPLATE, "id": "daily", "filename": "lab_daily.py"}
        plugin_dir = _plugin_dir(tmp_path / "lab", [clash], {"lab_daily.py": "# lab\n"})
        _install_plugins(monkeypatch, _manifest("my_lab", plugin_dir))
        catalog = _plugin_catalog(tmp_path, [TEMPLATE])

        templates = catalog.list_templates()

        assert [(template.id, template.backend) for template in templates] == [("daily", "qubex")]
        assert catalog.get_template("daily").code == "# core flow\n"
        assert catalog.list_templates("my_lab") == []

    def test_first_plugin_by_backend_name_keeps_a_shared_id(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog
    ):
        code = {"lab_daily.py": "# lab\n"}
        first = _plugin_dir(tmp_path / "a", [{**PLUGIN_TEMPLATE, "backend": "a_lab"}], code)
        second = _plugin_dir(tmp_path / "b", [{**PLUGIN_TEMPLATE, "backend": "b_lab"}], code)
        _install_plugins(monkeypatch, _manifest("b_lab", second), _manifest("a_lab", first))
        catalog = _plugin_catalog(tmp_path, [])

        with caplog.at_level(logging.WARNING):
            templates = catalog.list_templates()

        assert [(template.id, template.backend) for template in templates] == [
            ("lab_daily", "a_lab")
        ]
        assert "another backend plugin already contributes that ID" in caplog.text

    @pytest.mark.parametrize(
        "index",
        ["not json", '{"id": "x"}', json.dumps([{"id": "incomplete"}])],
    )
    def test_malformed_plugin_index_is_skipped(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog, index: str
    ):
        broken = tmp_path / "broken"
        broken.mkdir()
        (broken / "templates.json").write_text(index, encoding="utf-8")
        healthy = _plugin_dir(tmp_path / "lab", [PLUGIN_TEMPLATE], {"lab_daily.py": "# lab\n"})
        _install_plugins(monkeypatch, _manifest("broken", broken), _manifest("my_lab", healthy))
        catalog = _plugin_catalog(tmp_path, [TEMPLATE])

        with caplog.at_level(logging.WARNING):
            listed = [template.id for template in catalog.list_templates()]

        assert listed == ["daily", "lab_daily"]
        assert "'broken'" in caplog.text

    def test_missing_plugin_index_or_failing_resolver_is_skipped(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog
    ):
        def fail() -> Path:
            raise RuntimeError("boom")

        _install_plugins(
            monkeypatch,
            _manifest("empty_lab", tmp_path / "nowhere"),
            BackendManifest(name="failing_lab", flow_templates_dir_resolver=fail),
        )
        catalog = _plugin_catalog(tmp_path, [TEMPLATE])

        with caplog.at_level(logging.WARNING):
            assert [template.id for template in catalog.list_templates()] == ["daily"]

        assert "flow templates index not found" in caplog.text
        assert "could not be resolved" in caplog.text

    def test_unloadable_manifests_leave_core_templates(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog
    ):
        def fail() -> dict[str, BackendManifest]:
            raise ImportError("broken entry point")

        monkeypatch.setattr(templates_module, "list_registered_backend_manifests", fail)
        catalog = _plugin_catalog(tmp_path, [TEMPLATE])

        with caplog.at_level(logging.WARNING):
            assert [template.id for template in catalog.list_templates()] == ["daily"]

        assert "Cannot load backend manifests" in caplog.text
