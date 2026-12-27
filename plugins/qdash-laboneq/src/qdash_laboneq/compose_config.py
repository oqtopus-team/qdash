"""Combine a deployment's configuration overrides with the LabOne Q plugin configuration.

QDash reads one override directory (``QDASH_CONFIG_OVERRIDE_DIR``). The Compose overlay
(``deploy/compose.yaml`` of this plugin) runs this module once before the services start. It copies the
deployment's override tree into a separate directory and merges the LabOne Q
``plugins.yaml`` over the deployment's ``app/plugins.yaml`` there, with the same rules QDash
uses between layers: mappings merge by key, and any other value, a list included, replaces
the one below. Every other override, ``app/settings.yaml`` or ``agent/`` among them, stays as
the deployment wrote it.

    python -m qdash_laboneq.compose_config SOURCE_DIR LABONEQ_PLUGINS TARGET_DIR

Values are copied as written; QDash expands environment references when it loads the files.
"""

from __future__ import annotations

import logging
import shutil
import sys
from pathlib import Path
from typing import Any

import yaml

logger = logging.getLogger(__name__)

PLUGINS_FILE = Path("app/plugins.yaml")
_LEGACY_BACKEND_FILE = Path("app/backend.yaml")


class ComposeConfigError(ValueError):
    """The override tree or the LabOne Q plugin configuration cannot be combined."""


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for key, value in override.items():
        below = merged.get(key)
        if isinstance(below, dict) and isinstance(value, dict):
            merged[key] = _deep_merge(below, value)
        else:
            merged[key] = value
    return merged


def _read_mapping(path: Path) -> dict[str, Any]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if data is None:
        return {}
    if not isinstance(data, dict):
        msg = f"{path} must hold a mapping of settings, not a {type(data).__name__}"
        raise ComposeConfigError(msg)
    return data


def _clear(directory: Path) -> None:
    """Empty ``directory`` but keep it, since it is usually a volume's mount point."""
    for entry in directory.iterdir():
        if entry.is_dir() and not entry.is_symlink():
            shutil.rmtree(entry)
        else:
            entry.unlink()


def combine(source: Path, laboneq_plugins: Path, target: Path) -> Path:
    """Write ``source`` with ``laboneq_plugins`` merged into its plugins file to ``target``.

    ``source`` may be missing or empty, as a deployment without overrides has it. ``target``
    is emptied first, so overrides removed from ``source`` do not linger.

    Returns:
        The combined ``app/plugins.yaml`` under ``target``.

    Raises:
        ComposeConfigError: A plugins file is not a mapping, or ``source`` has only the legacy
            ``app/backend.yaml``, which QDash refuses until it is renamed.
    """
    if (
        source.is_dir()
        and (source / _LEGACY_BACKEND_FILE).exists()
        and not (source / PLUGINS_FILE).exists()
    ):
        msg = (
            f"{source / _LEGACY_BACKEND_FILE} has no {PLUGINS_FILE.name} beside it; rename it "
            f"to {PLUGINS_FILE} before adding the LabOne Q configuration"
        )
        raise ComposeConfigError(msg)
    deployment = (source / PLUGINS_FILE) if source.is_dir() else None
    plugins = _read_mapping(deployment) if deployment and deployment.is_file() else {}
    plugins = _deep_merge(plugins, _read_mapping(laboneq_plugins))

    target.mkdir(parents=True, exist_ok=True)
    _clear(target)
    if source.is_dir():
        shutil.copytree(source, target, dirs_exist_ok=True)
    combined = target / PLUGINS_FILE
    combined.parent.mkdir(parents=True, exist_ok=True)
    combined.write_text(yaml.safe_dump(plugins, sort_keys=False), encoding="utf-8")
    return combined


def main(argv: list[str] | None = None) -> int:
    """Run :func:`combine` with the command-line arguments; return the exit status."""
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    match sys.argv[1:] if argv is None else argv:
        case [source, laboneq_plugins, target]:
            pass
        case _:
            logger.error(
                "usage: python -m qdash_laboneq.compose_config SOURCE LABONEQ_PLUGINS TARGET"
            )
            return 2
    failure: Exception | None = None
    try:
        combined = combine(Path(source), Path(laboneq_plugins), Path(target))
    except (ComposeConfigError, OSError, yaml.YAMLError) as error:
        failure = error
    else:
        logger.info("Wrote %s over the overrides of %s", combined, source)
        return 0
    logger.error("Cannot combine the configuration overrides: %s", failure)
    return 1


if __name__ == "__main__":
    sys.exit(main())
