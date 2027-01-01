"""The task catalog's description of the Qubex parameter helpers matches the helpers."""

from __future__ import annotations

import ast
from typing import Literal

import pytest
from qdash_qubex_emulator.manifest import MANIFEST as EMULATOR_MANIFEST

from qdash.api.lib.task_catalog import (
    ParameterHelpers,
    TaskCatalogParameterHelpers,
    extract_parameter_metadata,
    extract_run_parameters,
)
from qdash.plugin_sdk import BackendManifest, Unit
from qdash_qubex.config.preflight import RABI_NORMALIZATION_PARAMETERS
from qdash_qubex.manifest import MANIFEST
from qdash_qubex.task_catalog_helpers import (
    RABI_NORMALIZATION_HELPER,
    RABI_NORMALIZATION_INPUTS,
    READOUT_DURATION_HELPER,
    TASK_CATALOG_PARAMETER_HELPERS,
)
from qdash_qubex.tasks.base import (
    RABI_CONTEXT_PARAMETERS,
    readout_duration_run_parameter,
    required_rabi_normalization_inputs,
)

HELPERS = ParameterHelpers.of([TASK_CATALOG_PARAMETER_HELPERS])


def _expr(source: str) -> ast.expr:
    return ast.parse(source, mode="eval").body


def _spec_value(spec: object, key: str) -> object:
    value = getattr(spec, "default" if key == "default_value" else key)
    return value.value if isinstance(value, Unit) else value


def test_helper_names_are_the_runtime_helpers() -> None:
    assert required_rabi_normalization_inputs.__name__ == RABI_NORMALIZATION_HELPER
    assert readout_duration_run_parameter.__name__ == READOUT_DURATION_HELPER


def test_rabi_normalization_inputs_are_shared_with_the_runtime() -> None:
    assert RABI_CONTEXT_PARAMETERS is RABI_NORMALIZATION_INPUTS
    assert {parameter.name for parameter in RABI_NORMALIZATION_INPUTS} == (
        RABI_NORMALIZATION_PARAMETERS
    )


@pytest.mark.parametrize(
    ("source", "prefix", "qid_role"),
    [
        ("**required_rabi_normalization_inputs()", "", "self"),
        (
            '**required_rabi_normalization_inputs(prefix="control_", qid_role="control")',
            "control_",
            "control",
        ),
        (
            '**required_rabi_normalization_inputs(qid_role="coupling", prefix="target_")',
            "target_",
            "coupling",
        ),
    ],
)
def test_rabi_normalization_expansion_matches_the_runtime_helper(
    source: str, prefix: str, qid_role: Literal["self", "control", "target", "coupling"]
) -> None:
    published = extract_parameter_metadata(_expr(f"{{{source}}}"), helpers=HELPERS)
    runtime = required_rabi_normalization_inputs(prefix=prefix, qid_role=qid_role)

    assert published.keys() == runtime.keys()
    for name, metadata in published.items():
        assert metadata == {key: _spec_value(runtime[name], key) for key in metadata}, name
        assert metadata["parameter_name"] == name.removeprefix(prefix)


@pytest.mark.parametrize(
    "source",
    [
        "**required_rabi_normalization_inputs(prefix=PREFIX)",
        '**required_rabi_normalization_inputs(qid_role="neighbor")',
        "**required_rabi_normalization_inputs(prefix=1)",
        '**required_rabi_normalization_inputs(suffix="_x")',
        '**required_rabi_normalization_inputs("control_")',
        "**required_rabi_normalization_inputs(invalidates_outputs=0)",
    ],
)
def test_rabi_normalization_calls_the_runtime_helper_rejects_are_not_expanded(source: str) -> None:
    assert extract_parameter_metadata(_expr(f"{{{source}}}"), helpers=HELPERS) == {}


def test_rabi_normalization_expansion_publishes_inputs_that_void_no_output() -> None:
    source = "{**required_rabi_normalization_inputs(invalidates_outputs=False)}"
    published = extract_parameter_metadata(_expr(source), helpers=HELPERS)
    runtime = required_rabi_normalization_inputs(invalidates_outputs=False)

    assert published.keys() == runtime.keys()
    for name, metadata in published.items():
        assert metadata["invalidates_outputs"] is runtime[name].invalidates_outputs is False


def test_readout_duration_matches_the_runtime_helper() -> None:
    published = extract_run_parameters(
        _expr('{"readout_duration": readout_duration_run_parameter()}'), helpers=HELPERS
    )
    spec = readout_duration_run_parameter()

    assert published == {
        "readout_duration": {
            "unit": _spec_value(spec, "unit"),
            "value_type": spec.value_type,
            "value": spec.default,
            "description": spec.description,
        }
    }


def test_unknown_helpers_are_left_to_other_plugins() -> None:
    assert TASK_CATALOG_PARAMETER_HELPERS.task_catalog_parameter_defaults("other") is None
    assert TASK_CATALOG_PARAMETER_HELPERS.expand_task_catalog_parameters("other", {}) is None


@pytest.mark.parametrize("manifest", [MANIFEST, EMULATOR_MANIFEST], ids=lambda m: m.name)
def test_manifests_list_the_parameter_helpers(manifest: BackendManifest) -> None:
    capabilities = [
        capability
        for capability in manifest.capabilities
        if isinstance(capability, TaskCatalogParameterHelpers)
    ]

    assert capabilities == [TASK_CATALOG_PARAMETER_HELPERS]
