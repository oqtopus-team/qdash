import math

import pytest
from pydantic import ValidationError

from qdash.common.config.metrics import MetricMetadata, load_metrics_config
from qdash.common.parameters import (
    SHARED_PARAMETERS,
    SharedParameter,
    get_shared_parameter,
    require_shared_parameter,
)
from qdash.common.units import Unit, convert_unit, unit_family
from qdash.datamodel.task import InputParameterSpec, OutputParameterSpec


def _metrics() -> list[tuple[str, str, MetricMetadata]]:
    config = load_metrics_config()
    return [
        *(("qubit", name, metric) for name, metric in config.qubit_metrics.items()),
        *(("coupling", name, metric) for name, metric in config.coupling_metrics.items()),
    ]


def _display_scale(stored: Unit, display: Unit) -> float:
    """Return the factor that turns a stored value into the metric's display unit."""
    if stored == display:
        return 1.0
    if stored == Unit.au and display == Unit.percent:
        # Fractions are stored in a.u. and shown as percentages.
        return 100.0
    if unit_family(stored) is not None and unit_family(stored) == unit_family(display):
        return convert_unit(1.0, stored, display)
    raise AssertionError(f"No display scale from {stored!r} to {display!r}")


@pytest.mark.parametrize(
    ("entity_type", "name", "metric"),
    _metrics(),
    ids=lambda value: value if isinstance(value, str) else "",
)
def test_every_metric_is_shared_with_a_consistent_unit(
    entity_type: str, name: str, metric: MetricMetadata
) -> None:
    parameter = SHARED_PARAMETERS.get(name)

    assert parameter is not None, f"{name} is missing from SHARED_PARAMETERS"
    assert parameter.name == name
    assert parameter.entity_type == entity_type
    assert parameter.description
    assert math.isclose(_display_scale(parameter.unit, metric.unit), metric.scale)


def test_registry_holds_only_dashboard_metrics() -> None:
    assert set(SHARED_PARAMETERS) == {name for _, name, _ in _metrics()}


def test_lookup_helpers() -> None:
    assert get_shared_parameter("t1") == SharedParameter(
        name="t1", unit=Unit.us, entity_type="qubit", description="Energy relaxation time"
    )
    assert get_shared_parameter("unknown") is None
    assert require_shared_parameter("static_zz_interaction").unit == Unit.GHz
    with pytest.raises(KeyError, match="Unknown shared parameter 'unknown'"):
        require_shared_parameter("unknown")


def test_shared_parameters_are_immutable() -> None:
    with pytest.raises(AttributeError):
        SHARED_PARAMETERS["t1"].unit = Unit.ns  # ty: ignore[invalid-assignment]


def test_output_spec_from_shared_uses_registry_metadata() -> None:
    spec = OutputParameterSpec.from_shared("zx90_gate_fidelity", qid_role="coupling")

    assert spec == OutputParameterSpec(
        unit=Unit.au,
        description="Fidelity of two-qubit ZX90 gate",
        qid_role="coupling",
    )


def test_output_spec_from_shared_applies_overrides() -> None:
    spec = OutputParameterSpec.from_shared(
        "t1",
        description="T1 from a single decay fit",
        default=None,
        value_type="int",
        publish_targets=("t1_average",),
    )

    assert spec.unit == Unit.us
    assert spec.description == "T1 from a single decay fit"
    assert spec.default is None
    assert spec.value_type == "int"
    assert spec.publish_targets == ("t1_average",)


def test_output_spec_from_shared_rejects_unknown_names() -> None:
    with pytest.raises(KeyError):
        OutputParameterSpec.from_shared("control_frequency")


def test_input_spec_from_shared_defaults_to_required_database() -> None:
    spec = InputParameterSpec.from_shared("qubit_frequency")

    assert spec == InputParameterSpec.required_database(
        unit=Unit.GHz, description="Resonance frequency of the qubit"
    )


def test_input_spec_from_shared_applies_resolution_and_metadata() -> None:
    spec = InputParameterSpec.from_shared(
        "qubit_anharmonicity",
        resolution="database_or_default",
        default=-0.3,
        user_override="forbidden",
        description="Control-qubit anharmonicity",
        parameter_name="qubit_anharmonicity",
        qid_role="control",
        fallback_parameter_names=("anharmonicity",),
        less_than=0,
    )

    assert spec == InputParameterSpec.database_or_default(
        default=-0.3,
        user_override="forbidden",
        unit=Unit.GHz,
        description="Control-qubit anharmonicity",
        parameter_name="qubit_anharmonicity",
        qid_role="control",
        fallback_parameter_names=("anharmonicity",),
        less_than=0,
    )


def test_input_spec_from_shared_keeps_resolution_validation() -> None:
    with pytest.raises(ValidationError, match="database_or_default requires a default"):
        InputParameterSpec.from_shared("t1", resolution="database_or_default")
    with pytest.raises(TypeError):
        InputParameterSpec.from_shared("t1", unit=Unit.ns)
