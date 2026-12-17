"""Catalog of flow templates and helper files shipped with the workflow service.

Core templates live in the workflow tree. A backend plugin may contribute more through its
manifest's ``flow_templates_dir_resolver``: a directory with its own ``templates.json`` and
the files it names. A plugin directory is untrusted input, so its entries must name the
plugin's own backend (an entry that leaves it out takes it) and files inside the directory,
and a malformed index is logged and skipped instead of failing the whole listing. A core
template wins over a plugin template with the same ID.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError as PydanticValidationError

from qdash.api.lib.backend_manifest import list_registered_backend_manifests
from qdash.api.lib.errors import (
    AppError,
    NotFoundError,
    OperationFailedError,
    ValidationError,
)
from qdash.api.schemas.flow import FlowTemplate, FlowTemplateWithCode
from qdash.common.config.path_resolver import (
    resolve_workflow_service_dir,
    resolve_workflow_templates_dir,
)

if TYPE_CHECKING:
    from pathlib import Path

    from qdash.plugin_sdk import BackendManifest

logger = logging.getLogger("uvicorn.app")

# Codes of unexpected template catalog failures; the handler logs the cause under an error ID.
FLOW_TEMPLATE_LIST_FAILED = "flow_template_list_failed"
FLOW_TEMPLATE_READ_FAILED = "flow_template_read_failed"
FLOW_HELPER_LIST_FAILED = "flow_helper_list_failed"
FLOW_HELPER_READ_FAILED = "flow_helper_read_failed"

TEMPLATES_INDEX_FILENAME = "templates.json"

# The workflow service modules a user flow may import, served as read-only references in the
# Flow Editor. Everything else in the directory (``_internal/``, the Prefect system flows) is
# worker plumbing, so a new public module must be added here explicitly to be listed or read.
PUBLIC_HELPER_FILES: frozenset[str] = frozenset(
    {
        "__init__.py",
        "calib_service.py",
        "calibration_flow.py",
        "calibration_session.py",
        "context.py",
        "github.py",
        "results.py",
        "targets.py",
        "tasks.py",
    }
)


@dataclass(frozen=True)
class _PluginTemplate:
    """A template a backend plugin contributes, with the resolved file its source is read from."""

    template: FlowTemplate
    code_file: Path


class TemplateCatalog:
    """Load flow templates and helper files from the workflow tree and backend plugins."""

    def __init__(
        self,
        templates_dir: Path | None = None,
        helpers_dir: Path | None = None,
        *,
        include_plugin_templates: bool | None = None,
    ) -> None:
        """Create a catalog over ``templates_dir`` and ``helpers_dir``.

        ``include_plugin_templates`` defaults to listing the templates of installed backend
        plugins only when ``templates_dir`` is not given, so a catalog over an explicit
        directory sees exactly that directory unless the caller asks for plugins.
        """
        self._templates_dir = templates_dir or resolve_workflow_templates_dir()
        self._helpers_dir = helpers_dir or resolve_workflow_service_dir()
        self._include_plugin_templates = (
            templates_dir is None if include_plugin_templates is None else include_plugin_templates
        )

    @property
    def metadata_file(self) -> Path:
        """Path of the template index describing each template file."""
        return self._templates_dir / TEMPLATES_INDEX_FILENAME

    def list_templates(self, backend: str | None = None) -> list[FlowTemplate]:
        """List template metadata, or an empty list when no index exists.

        With ``backend`` only the templates written for that backend are returned, so a
        deployment on the qubex_emulator backend never offers hardware templates and vice versa.
        """
        try:
            if self.metadata_file.exists():
                templates_data = json.loads(self.metadata_file.read_text(encoding="utf-8"))
                templates = [FlowTemplate(**template) for template in templates_data]
            else:
                logger.error("Templates metadata file not found: %s", self.metadata_file)
                templates = []
            core_ids = {template.id for template in templates}
            templates.extend(
                plugin.template
                for plugin in self._plugin_templates()
                if plugin.template.id not in core_ids
            )
            if backend is not None:
                templates = [template for template in templates if template.backend == backend]
            logger.info("Listed %s flow templates (backend=%s)", len(templates), backend or "all")
        except Exception as exc:
            raise OperationFailedError(
                code=FLOW_TEMPLATE_LIST_FAILED, message="Failed to list flow templates"
            ) from exc
        return templates

    def get_template(self, template_id: str) -> FlowTemplateWithCode:
        """Return one template together with its flow source."""
        try:
            template = self._load_template(template_id)
        except AppError:
            raise
        except Exception as exc:
            raise OperationFailedError(
                code=FLOW_TEMPLATE_READ_FAILED, message="Failed to get flow template"
            ) from exc
        return template

    def _load_template(self, template_id: str) -> FlowTemplateWithCode:
        """Read one template from an index and its file, raising a 404 when either is missing.

        The core index is searched first, then the plugin indexes.
        """
        core_index_exists = self.metadata_file.exists()
        if core_index_exists:
            templates_data = json.loads(self.metadata_file.read_text(encoding="utf-8"))
            template_data = next(
                (template for template in templates_data if template["id"] == template_id),
                None,
            )
            if template_data:
                code_file = self._templates_dir / template_data["filename"]
                return FlowTemplateWithCode(**template_data, code=_read_code(code_file))

        plugin = next(
            (item for item in self._plugin_templates() if item.template.id == template_id),
            None,
        )
        if plugin is not None:
            return FlowTemplateWithCode(
                **plugin.template.model_dump(), code=_read_code(plugin.code_file)
            )
        if not core_index_exists:
            raise NotFoundError("Templates metadata file not found")
        raise NotFoundError(f"Template '{template_id}' not found")

    def _plugin_templates(self) -> list[_PluginTemplate]:
        """Return the valid templates installed backend plugins contribute, unique by ID.

        Plugins are read in backend name order, and the first plugin to use an ID keeps it.
        """
        if not self._include_plugin_templates:
            return []
        try:
            manifests = list_registered_backend_manifests()
        except (ImportError, RuntimeError, TypeError, ValueError):
            logger.warning(
                "Cannot load backend manifests; plugin flow templates are not listed",
                exc_info=True,
            )
            return []
        found: list[_PluginTemplate] = []
        seen: set[str] = set()
        for name in sorted(manifests):
            for plugin in _read_plugin_templates(manifests[name]):
                if plugin.template.id in seen:
                    logger.warning(
                        "Skipping flow template %r from backend %r: another backend plugin "
                        "already contributes that ID",
                        plugin.template.id,
                        name,
                    )
                    continue
                seen.add(plugin.template.id)
                found.append(plugin)
        return found

    def list_helper_files(self) -> list[str]:
        """List the public helper modules importable from a user flow (``PUBLIC_HELPER_FILES``)."""
        try:
            if not self._helpers_dir.exists():
                logger.warning("Flow helpers directory not found: %s", self._helpers_dir)
                return []

            files = sorted(
                (
                    helper.name
                    for helper in self._helpers_dir.iterdir()
                    if helper.is_file() and helper.name in PUBLIC_HELPER_FILES
                ),
                key=lambda name: (name != "__init__.py", name),
            )
            logger.info("Listed %s flow helper files", len(files))
        except Exception as exc:
            raise OperationFailedError(
                code=FLOW_HELPER_LIST_FAILED, message="Failed to list flow helper files"
            ) from exc
        return files

    def get_helper_file(self, filename: str) -> str:
        """Return the source of one helper module."""
        if ".." in filename or "/" in filename or "\\" in filename:
            raise ValidationError("Invalid filename")

        if not filename.endswith(".py"):
            raise ValidationError("Only Python files are allowed")

        file_path = self._helpers_dir / filename
        # An internal module is reported as missing, the same as a file that is not there.
        if filename not in PUBLIC_HELPER_FILES or not file_path.exists():
            raise NotFoundError(f"File not found: {filename}")

        try:
            content = file_path.read_text(encoding="utf-8")
        except Exception as exc:
            raise OperationFailedError(
                code=FLOW_HELPER_READ_FAILED, message="Failed to read the flow helper file"
            ) from exc

        logger.info("Read flow helper file: %s", filename)
        return content


def _read_code(code_file: Path) -> str:
    """Return a template's flow source, raising a 404 when it is not a file."""
    if not code_file.is_file():
        logger.error("Template file not found: %s", code_file)
        raise NotFoundError(f"Template file not found: {code_file}")
    return code_file.read_text(encoding="utf-8")


def _read_plugin_templates(manifest: BackendManifest) -> list[_PluginTemplate]:
    """Return the valid templates ``manifest``'s plugin contributes; log and skip the rest."""
    try:
        templates_dir = manifest.resolve_flow_templates_dir()
    except Exception:
        # The resolver is plugin code; one broken plugin must not hide the other templates.
        logger.warning(
            "Backend %r flow templates directory could not be resolved",
            manifest.name,
            exc_info=True,
        )
        return []
    if templates_dir is None:
        return []
    index = templates_dir / TEMPLATES_INDEX_FILENAME
    if not index.is_file():
        logger.warning("Backend %r flow templates index not found: %s", manifest.name, index)
        return []
    try:
        entries: Any = json.loads(index.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        logger.warning("Skipping backend %r flow templates index %s: %s", manifest.name, index, exc)
        return []
    if not isinstance(entries, list):
        logger.warning(
            "Skipping backend %r flow templates index %s: it must be a JSON list",
            manifest.name,
            index,
        )
        return []

    root = templates_dir.resolve()
    templates: list[_PluginTemplate] = []
    for entry in entries:
        # An entry may leave out its backend; it then runs on the plugin's own backend.
        data = (
            {**entry, "backend": manifest.name}
            if isinstance(entry, dict) and "backend" not in entry
            else entry
        )
        try:
            template = FlowTemplate.model_validate(data)
        except PydanticValidationError as exc:
            logger.warning(
                "Skipping malformed flow template from backend %r: %s", manifest.name, exc
            )
            continue
        if template.backend != manifest.name:
            logger.warning(
                "Skipping flow template %r from backend %r: it declares backend %r",
                template.id,
                manifest.name,
                template.backend,
            )
            continue
        try:
            code_file = (root / template.filename).resolve()
            outside = not code_file.is_relative_to(root)
            is_file = not outside and code_file.is_file()
        except (OSError, RuntimeError, ValueError) as exc:
            # A NUL byte raises ValueError. Before Python 3.13 a symlink loop raises
            # RuntimeError; 3.13 resolves it to the link itself, which fails is_file().
            logger.warning(
                "Skipping flow template %r from backend %r: file %r cannot be resolved: %s",
                template.id,
                manifest.name,
                template.filename,
                exc,
            )
            continue
        if outside:
            logger.warning(
                "Skipping flow template %r from backend %r: file %r is outside %s",
                template.id,
                manifest.name,
                template.filename,
                root,
            )
            continue
        if not is_file:
            logger.warning(
                "Skipping flow template %r from backend %r: file %r is not a regular file",
                template.id,
                manifest.name,
                template.filename,
            )
            continue
        templates.append(_PluginTemplate(template=template, code_file=code_file))
    return templates
