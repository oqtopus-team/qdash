"""The ``config`` of the ``qubex`` plugin entry, such as ``config.d/plugins/qubex.yaml``.

It holds the workflow settings of the Qubex configuration tree: ``seed_import`` (which
``params/*.yaml`` files may seed the database), ``params_updater`` (which files calibration
results update), and ``github`` (pulling and pushing the tree). QDash merges them over the
bundled ``config/app/workflow.yaml`` and over a legacy ``config.d/app/workflow.yaml``, and the
plugin and QDash read the merged settings, so this model only validates what an operator wrote;
``qdash server config validate`` runs it as the plugin's ``config_schema``.

The rules match the readers of the merged settings (``qdash_qubex.config.params_updater``,
QDash's seed import and GitHub push), so a configuration that passes here does not fail when a
calibration runs. Every model forbids unknown keys, so a misspelled setting is reported instead
of ignored, and is strict, so ``enabled: "yes"`` is not read as true. A section or ``branch``
may be left out, but not set to null, which the readers reject.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Annotated, Any, Final

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, field_validator

_SEED_FILE_NAME: Final = re.compile(r"[a-zA-Z0-9_-]+\.yaml")


def _params_file_name(value: str) -> str:
    """A plain ``params/*.yaml`` file name, as the params updater and the GitHub push accept."""
    normalized = value.strip()
    if not normalized or Path(normalized).name != normalized or Path(normalized).suffix != ".yaml":
        msg = "must be a plain .yaml file name"
        raise ValueError(msg)
    return value


def _seed_file_name(value: str) -> str:
    """A ``.yaml`` file name of letters, digits, ``_`` and ``-``, as the seed import accepts."""
    if _SEED_FILE_NAME.fullmatch(value) is None:
        msg = "must be a plain .yaml file name of letters, digits, '_' and '-'"
        raise ValueError(msg)
    return value


ParamsFileName = Annotated[str, AfterValidator(_params_file_name)]
SeedFileName = Annotated[str, AfterValidator(_seed_file_name)]


def _not_null(value: Any) -> Any:
    if value is None:
        msg = "must not be null; leave the setting out instead"
        raise ValueError(msg)
    return value


class _Settings(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class SeedImportConfig(_Settings):
    """``seed_import``: the ``params/*.yaml`` files that may update the database."""

    params_file_names: list[SeedFileName] | None = None
    """Allowed file names; None allows every file and an empty list none."""


class ParamsUpdaterConfig(_Settings):
    """``params_updater``: the ``params/*.yaml`` files calibration results update."""

    parameter_file_map: dict[str, ParamsFileName] | None = None
    """The file each output parameter updates."""
    extra_file_map: dict[str, list[ParamsFileName]] | None = None
    """More files the same output parameter updates."""
    mux_file_names: list[ParamsFileName] | None = None
    """Files keyed by MUX index instead of qubit label."""


class GitHubConfig(_Settings):
    """``github``: pulling and pushing the configuration tree's Git repository."""

    enabled: bool | None = None
    branch: str | None = Field(default=None, min_length=1)
    params_file_names: list[ParamsFileName] | None = None
    """The ``params/*.yaml`` files a push publishes; None publishes every file."""

    # Runs only for a value given; leaving branch out keeps the default branch.
    _branch_not_null = field_validator("branch", mode="before")(_not_null)


class QubexPluginConfig(_Settings):
    """The ``qubex`` plugin's ``config``; every setting is optional."""

    seed_import: SeedImportConfig | None = None
    params_updater: ParamsUpdaterConfig | None = None
    github: GitHubConfig | None = None

    _sections_not_null = field_validator("seed_import", "params_updater", "github", mode="before")(
        _not_null
    )
