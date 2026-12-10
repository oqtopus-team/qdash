"""Catalog of flow templates and helper files shipped with the workflow service."""

from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING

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

logger = logging.getLogger("uvicorn.app")

# Codes of unexpected template catalog failures; the handler logs the cause under an error ID.
FLOW_TEMPLATE_LIST_FAILED = "flow_template_list_failed"
FLOW_TEMPLATE_READ_FAILED = "flow_template_read_failed"
FLOW_HELPER_LIST_FAILED = "flow_helper_list_failed"
FLOW_HELPER_READ_FAILED = "flow_helper_read_failed"


class TemplateCatalog:
    """Load flow templates and helper files from the workflow tree."""

    def __init__(
        self,
        templates_dir: Path | None = None,
        helpers_dir: Path | None = None,
    ) -> None:
        self._templates_dir = templates_dir or resolve_workflow_templates_dir()
        self._helpers_dir = helpers_dir or resolve_workflow_service_dir()

    @property
    def metadata_file(self) -> Path:
        """Path of the template index describing each template file."""
        return self._templates_dir / "templates.json"

    def list_templates(self, backend: str | None = None) -> list[FlowTemplate]:
        """List template metadata, or an empty list when no index exists.

        With ``backend`` only the templates written for that backend are returned, so a
        deployment on the qubex_emulator backend never offers hardware templates and vice versa.
        """
        try:
            if not self.metadata_file.exists():
                logger.error("Templates metadata file not found: %s", self.metadata_file)
                return []

            templates_data = json.loads(self.metadata_file.read_text(encoding="utf-8"))
            templates = [FlowTemplate(**template) for template in templates_data]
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
        """Read one template from the index and its file, raising a 404 when either is missing."""
        if not self.metadata_file.exists():
            raise NotFoundError("Templates metadata file not found")

        templates_data = json.loads(self.metadata_file.read_text(encoding="utf-8"))
        template_data = next(
            (template for template in templates_data if template["id"] == template_id),
            None,
        )
        if not template_data:
            raise NotFoundError(f"Template '{template_id}' not found")

        code_file = self._templates_dir / template_data["filename"]
        if not code_file.exists():
            logger.error("Template file not found: %s", code_file)
            raise NotFoundError(f"Template file not found: {code_file}")

        code = code_file.read_text(encoding="utf-8")
        return FlowTemplateWithCode(**template_data, code=code)

    def list_helper_files(self) -> list[str]:
        """List the Python helper modules importable from a user flow."""
        try:
            if not self._helpers_dir.exists():
                logger.warning("Flow helpers directory not found: %s", self._helpers_dir)
                return []

            files = [
                helper.name
                for helper in self._helpers_dir.iterdir()
                if helper.is_file() and helper.suffix == ".py" and not helper.name.startswith("_")
            ]
            if (self._helpers_dir / "__init__.py").exists():
                files.insert(0, "__init__.py")

            files = sorted(set(files), key=lambda name: (name != "__init__.py", name))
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
        if not file_path.exists():
            raise NotFoundError(f"File not found: {filename}")

        try:
            content = file_path.read_text(encoding="utf-8")
        except Exception as exc:
            raise OperationFailedError(
                code=FLOW_HELPER_READ_FAILED, message="Failed to read the flow helper file"
            ) from exc

        logger.info("Read flow helper file: %s", filename)
        return content
