"""Support loaders for small facade-oriented Agent helpers."""

from __future__ import annotations

import base64
from typing import TYPE_CHECKING, Any, Protocol, cast

from qdash.common.config.path_resolver import PathOutsideCalibData, resolve_served_calib_data_path
from qdash.common.utils.json import sanitize_for_json

if TYPE_CHECKING:
    import logging
    from pathlib import Path

# Raster figure formats multimodal model APIs accept as image inputs. SVG is left out on
# purpose: it is a vector document, and the model providers reject it as an image.
_VISION_FIGURE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".webp"})


class AgentSupportDataAccessProtocol(Protocol):
    """Subset of data-access methods used by support helpers."""

    def load_latest_installed_chip(self, project_id: str) -> Any | None: ...

    def load_qubit(self, project_id: str, chip_id: str, qid: str) -> Any | None: ...

    def load_task_result(self, project_id: str, task_id: str) -> Any | None: ...

    def load_distinct_output_parameter_names(
        self, project_id: str, chip_id: str, qid: str | None
    ) -> list[str] | None: ...

    def load_output_parameter_name_fallback_docs(
        self, project_id: str, chip_id: str, qid: str | None
    ) -> list[Any]: ...


class AgentSupportService:
    """Small support helpers used by the Agent facade and analysis flow."""

    def __init__(
        self,
        *,
        data_access: AgentSupportDataAccessProtocol,
        logger: logging.Logger,
        max_figure_size: int,
    ) -> None:
        self._data_access = data_access
        self._logger = logger
        self._max_figure_size = max_figure_size

    def load_default_chip_id(self, project_id: str) -> str | None:
        """Load the project's most recently installed chip_id from DB."""
        doc = self._data_access.load_latest_installed_chip(project_id)
        if doc is None:
            return None
        return str(doc.chip_id)

    def load_qubit_params(self, project_id: str, chip_id: str, qid: str) -> dict[str, Any]:
        """Load current qubit parameters from DB."""
        doc = self._data_access.load_qubit(project_id, chip_id, qid)
        if doc is None:
            return {}
        return cast("dict[str, Any]", sanitize_for_json(dict(doc.data)))

    def load_task_result(self, project_id: str, task_id: str) -> dict[str, Any] | None:
        """Load a project's task result from DB."""
        doc = self._data_access.load_task_result(project_id, task_id)
        if doc is None:
            return None
        return {
            "input_parameters": doc.input_parameters or {},
            "output_parameters": doc.output_parameters or {},
            "run_parameters": getattr(doc, "run_parameters", {}) or {},
            "figure_path": getattr(doc, "figure_path", []) or [],
        }

    def load_figure_as_base64(self, figure_paths: list[str]) -> str | None:
        """Read the first existing raster figure from figure_paths and return base64."""
        images = self.load_figures_as_base64(figure_paths)
        return images[0][0] if images else None

    def load_figures_as_base64(self, figure_paths: list[str]) -> list[tuple[str, str]]:
        """Read existing raster figures (PNG, JPEG, WebP) and return labeled target images."""
        images: list[tuple[str, str]] = []
        for figure_path in figure_paths:
            try:
                path = resolve_served_calib_data_path(figure_path)
            except PathOutsideCalibData:
                self._logger.warning("Figure %s is outside calibration data, skipping", figure_path)
                continue
            if path.is_file() and path.suffix.lower() in _VISION_FIGURE_SUFFIXES:
                if path.stat().st_size > self._max_figure_size:
                    self._logger.warning("Figure %s exceeds 5MB size limit, skipping", figure_path)
                    continue
                role = self._target_figure_role(path, len(images))
                images.append((base64.b64encode(path.read_bytes()).decode("ascii"), role))
        return images

    @staticmethod
    def _target_figure_role(path: Path, index: int) -> str:
        """Infer the target figure role from filename suffixes."""
        stem = path.stem.lower()
        if "marked" in stem:
            return "target marked result image; validate heuristic markers against the raw signal"
        if "raw" in stem:
            return "target raw result image; inspect the measured signal without overlays"
        return f"target supporting result image {index + 1}"

    @staticmethod
    def collect_expected_images(
        knowledge: Any,
        max_images: int | None = None,
        *,
        include_example_images: bool = True,
    ) -> list[tuple[str, str]]:
        """Reference figures of a task as (base64, alt): the expected plot, then labeled examples."""
        if knowledge is None:
            return []
        result: list[tuple[str, str]] = []
        for figure in knowledge.figures:
            loaded = knowledge.load_figure_base64(figure.path)
            if loaded:
                result.append((loaded[0], figure.alt or "expected plot"))
        if include_example_images:
            for example in knowledge.examples:
                for figure in example.figures:
                    loaded = knowledge.load_figure_base64(figure.path)
                    if loaded:
                        result.append(
                            (
                                loaded[0],
                                f"[Example: {example.title} — {example.outcome}] {figure.alt}",
                            )
                        )
        if max_images is not None and max_images >= 0:
            return result[:max_images]
        return result

    def load_available_parameters(
        self,
        project_id: str,
        chip_id: str,
        qid: str | None = None,
    ) -> dict[str, Any]:
        """List distinct output parameter names recorded for a chip."""
        try:
            names = self._data_access.load_distinct_output_parameter_names(project_id, chip_id, qid)
        except (AttributeError, TypeError) as error:
            self._logger.warning("distinct() failed for output_parameter_names: %s", error)
            docs = self._data_access.load_output_parameter_name_fallback_docs(
                project_id, chip_id, qid
            )
            name_set: set[str] = set()
            for doc in docs:
                if doc.output_parameter_names:
                    name_set.update(doc.output_parameter_names)
            names = sorted(name_set)

        if names is None or len(names) == 0:
            return {
                "error": f"No output parameters found for chip_id={chip_id}"
                + (f", qid={qid}" if qid is not None and qid != "" else "")
            }

        return {
            "chip_id": chip_id,
            "qid": qid,
            "parameter_names": sorted(names),
            "count": len(names),
        }

    @staticmethod
    def build_images_sent_metadata(
        image_base64: str | None,
        figure_paths: list[str],
        expected_images: list[tuple[str, str]],
        task_name: str,
        experiment_images: list[tuple[str, str]] | None = None,
    ) -> dict[str, Any]:
        """Build the ``images_sent`` metadata dict for analysis responses."""
        has_experiment_figure = (experiment_images is not None and len(experiment_images) > 0) or (
            image_base64 is not None and image_base64 != ""
        )
        return {
            "experiment_figure": has_experiment_figure,
            "experiment_figure_paths": figure_paths if has_experiment_figure else [],
            "experiment_images": [
                {"alt_text": alt, "index": i} for i, (_, alt) in enumerate(experiment_images or [])
            ],
            "expected_images": [
                {"alt_text": alt, "index": i} for i, (_, alt) in enumerate(expected_images)
            ],
            "task_name": task_name,
        }
