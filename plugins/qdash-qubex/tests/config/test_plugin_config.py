"""The ``config_schema`` of the ``qubex`` plugin: its workflow settings."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from qdash_qubex.config.plugin_config import QubexPluginConfig
from qdash_qubex.plugin import PLUGIN

FULL: dict[str, Any] = {
    "seed_import": {"params_file_names": ["control_amplitude.yaml"]},
    "params_updater": {
        "parameter_file_map": {"t1": "t1.yaml"},
        "extra_file_map": {"t1": ["t1_extra.yaml"]},
        "mux_file_names": ["capture_delay.yaml"],
    },
    "github": {"enabled": False, "branch": "lab", "params_file_names": ["t1.yaml"]},
}


def test_the_plugin_names_the_schema() -> None:
    assert PLUGIN.config_schema == "qdash_qubex.config.plugin_config:QubexPluginConfig"


@pytest.mark.parametrize(
    "raw",
    [
        {},
        FULL,
        {"seed_import": {"params_file_names": []}},
        {"seed_import": {"params_file_names": None}},
        {"github": {"params_file_names": None, "enabled": None}},
    ],
    ids=["empty", "full", "no-seed-files", "every-seed-file", "null-optional-settings"],
)
def test_the_workflow_settings_are_accepted(raw: dict[str, Any]) -> None:
    QubexPluginConfig.model_validate(raw)


@pytest.mark.parametrize(
    ("raw", "location"),
    [
        ({"seed": {}}, ("seed",)),
        ({"github": {"enable": True}}, ("github", "enable")),
        ({"github": {"enabled": "yes"}}, ("github", "enabled")),
        ({"github": {"branch": ""}}, ("github", "branch")),
        ({"params_updater": {"parameter_file_map": {"t1": 1}}}, None),
        ({"params_updater": {"mux_file_names": "capture_delay.yaml"}}, None),
        ({"seed_import": []}, ("seed_import",)),
        ({"seed_import": None}, ("seed_import",)),
        ({"params_updater": None}, ("params_updater",)),
        ({"github": None}, ("github",)),
        ({"github": {"branch": None}}, ("github", "branch")),
        ({"seed_import": {"params_file_names": ["t1.yml"]}}, ("seed_import",)),
        ({"seed_import": {"params_file_names": ["sub/t1.yaml"]}}, ("seed_import",)),
        ({"params_updater": {"parameter_file_map": {"t1": "t1.yml"}}}, ("params_updater",)),
        ({"params_updater": {"extra_file_map": {"t1": ["../t1.yaml"]}}}, ("params_updater",)),
        ({"params_updater": {"mux_file_names": [" "]}}, ("params_updater",)),
        ({"github": {"params_file_names": ["a/b.yaml"]}}, ("github",)),
    ],
    ids=[
        "unknown-section",
        "misspelled-setting",
        "string-bool",
        "empty-branch",
        "non-string-file",
        "string-list",
        "list-section",
        "null-seed-import",
        "null-params-updater",
        "null-github",
        "null-branch",
        "seed-yml",
        "seed-subdirectory",
        "param-map-yml",
        "extra-map-parent",
        "blank-mux-file",
        "github-subdirectory",
    ],
)
def test_invalid_workflow_settings_are_rejected(
    raw: dict[str, Any], location: tuple[str, ...] | None
) -> None:
    with pytest.raises(ValidationError) as info:
        QubexPluginConfig.model_validate(raw)
    if location is not None:
        assert info.value.errors()[0]["loc"][: len(location)] == location
