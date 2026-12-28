"""Former single-file modules keep their import paths after being split into packages."""

from __future__ import annotations

import importlib

import pytest

# Names callers imported from each module before the split. Each must stay importable
# from the package root so no caller has to know which submodule now defines it.
_FACADE_NAMES: dict[str, tuple[str, ...]] = {
    "qdash.datamodel.calibration_spec": (
        "BRINGUP_METRICS",
        "BRINGUP_TASKS",
        "CONFIGURE_ALL_CALL",
        "FORMER_ONE_QUBIT_METRICS",
        "INITIAL_CONTEXT_KEYS",
        "REMOVED_STEP_TYPES",
        "SPEC_V3_CHANGES",
        "SPEC_VERSION",
        "STEP_CATALOG",
        "STEP_ID_PATTERN",
        "BringUpStep",
        "CalibrationSpec",
        "ConfigureAllStep",
        "FilterByMetricStep",
        "FilterByStatusStep",
        "GenerateCRScheduleStep",
        "OneQubitStep",
        "CalibrationSpecStep",
        "CalibrationSpecStepKind",
        "CalibrationSpecTargets",
        "QubitIdPair",
        "StepCatalogEntry",
        "TaskScope",
        "TwoQubitStep",
        "UnsupportedCalibrationSpecError",
        "check_spec_version",
        "configure_all_call",
        "legacy_spec_problems",
        "calibration_spec_json_schema",
        "calibration_spec_warnings",
        "step_calls",
        "step_continue_on_failure",
        "step_id",
        "step_manual_rounds",
        "step_name",
        "step_provides",
        "step_tasks",
        "validate_step_chain",
    ),
    "qdash_qubex.analysis.spectroscopy.estimate_resonator_frequency": (
        "MARKER_COLORS",
        "MIN_BARE_SHIFT_X_SPAN",
        "ComposeResonancesConfig",
        "CorrelationBasedMinimumUsablePowerEstimator",
        "EstimateResonatorFrequencyConfig",
        "FindPeaksConfig",
        "GroupPeaksConfig",
        "GroupResonancesConfig",
        "Peak",
        "PeakGroup",
        "Resonance",
        "annotate_resonator_assignments",
        "create_marked_figure",
        "estimate_and_mark_figure",
        "estimate_local_bare_shift_boundary",
        "estimate_minimum_usable_power",
        "estimate_optimal_powers",
        "estimate_resonator_frequency",
        "estimate_resonator_frequency_from_figure",
    ),
    "qdash.repository.provenance": (
        "LineageEdge",
        "LineageGraph",
        "LineageNode",
        "MongoActivityRepository",
        "MongoParameterVersionRepository",
        "MongoProvenanceRelationRepository",
        "ParameterDiff",
    ),
}


@pytest.mark.parametrize(("module_name", "names"), list(_FACADE_NAMES.items()))
def test_facade_exports_every_former_public_name(module_name: str, names: tuple[str, ...]) -> None:
    module = importlib.import_module(module_name)

    missing = [name for name in names if not hasattr(module, name)]

    assert missing == []
    assert set(names) <= set(module.__all__)


@pytest.mark.parametrize("module_name", list(_FACADE_NAMES))
def test_facade_all_resolves_to_objects(module_name: str) -> None:
    module = importlib.import_module(module_name)

    assert [name for name in module.__all__ if not hasattr(module, name)] == []
