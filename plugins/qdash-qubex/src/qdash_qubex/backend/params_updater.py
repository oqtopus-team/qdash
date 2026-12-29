"""Write calibrated values to the Qubex params YAML files a backend reads."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Protocol, cast

from typing_extensions import override

from qdash_qubex.config.params_updater import YamlParamsUpdater
from qdash_qubex.config.paths import get_qubex_paths

logger = logging.getLogger(__name__)


class QubexSessionOwner(Protocol):
    """The session API the Qubex backend and its emulator share."""

    @property
    def is_connected(self) -> bool:
        """Whether the backend already owns a session."""
        ...

    def get_instance(self) -> object:
        """The session, connected on first use."""
        ...


class QubexParamsUpdater(YamlParamsUpdater):
    """Resolve worker-side configuration and labels without reconnecting hardware."""

    def __init__(self, backend: QubexSessionOwner, chip_id: str | None) -> None:
        super().__init__()
        self._backend = backend
        self._chip_id = chip_id

    def _real_params_dir(self) -> Path | None:
        # Imported lazily: the Qubex backend module creates this updater.
        from qdash_qubex.backend.adapter import QubexBackend

        if isinstance(self._backend, QubexBackend):
            return self._backend.params_dir
        return None

    @override
    def _resolve_params_dir(self) -> Path | None:
        config_dir = getattr(self._backend, "config", {}).get("params_dir")
        if config_dir:
            path = Path(config_dir)
            if path.exists():
                return path

        # The Qubex session may read a temporary params overlay; write to the real directory.
        real_params_dir = self._real_params_dir()
        if real_params_dir is not None and real_params_dir.exists():
            return real_params_dir

        # Only request the session if already connected (avoid reconnecting with empty qids).
        session_obj = None
        try:
            if self._backend.is_connected:
                session_obj = self._backend.get_instance()
        except Exception:
            session_obj = None

        if session_obj is not None:
            params_path = getattr(session_obj, "params_path", None)
            if params_path:
                path = Path(params_path)
                if path.exists():
                    return path

        configured_chip_id = getattr(self._backend, "config", {}).get("chip_id")
        chip_id = cast("str | None", configured_chip_id) or self._chip_id
        if chip_id is None or chip_id == "":
            return None

        for candidate in (
            get_qubex_paths().params_dir(chip_id),
            Path("config") / "qubex" / chip_id / "params",
        ):
            if candidate.exists():
                return candidate

        return None

    @override
    def _resolve_qubit_label(self, qid: str) -> str | None:
        try:
            index = int(qid)
        except ValueError:
            return qid

        config = getattr(self._backend, "config", {})
        project_id = config.get("project_id")
        chip_id = cast("str | None", config.get("chip_id")) or self._chip_id
        if project_id and chip_id is not None and chip_id != "":
            try:
                from qdash_qubex.backend.labels import qid_to_label_from_chip

                return qid_to_label_from_chip(qid, project_id=project_id, chip_id=chip_id)
            except Exception:
                logger.debug(
                    "Failed to resolve qid label from chip metadata for qid=%s",
                    qid,
                    exc_info=True,
                )

        # A pipeline owner can prepare calibration files without connecting
        # hardware. Do not reconnect it as a label lookup fallback.
        if not self._backend.is_connected:
            return None

        try:
            experiment = self._backend.get_instance()
        except Exception:
            return None

        get_label = getattr(experiment, "get_qubit_label", None)
        if callable(get_label):
            return cast("str", get_label(index))
        return None
