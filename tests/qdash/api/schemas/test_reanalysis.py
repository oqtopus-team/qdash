import pytest
from pydantic import ValidationError

from qdash.api.schemas.reanalysis import ReanalyzeResonatorSpectroscopyParams
from qdash.plugin_sdk import ReanalysisRequest
from qdash_qubex.reanalysis.resonator_assignment import pick_resonator_assignment_order


def test_resonator_assignment_order_accepts_each_mux_offset_once() -> None:
    params = ReanalyzeResonatorSpectroscopyParams(resonator_assignment_order=[0, 3, 1, 2])

    assert params.resonator_assignment_order == [0, 3, 1, 2]


def test_resonator_assignment_order_rejects_duplicate_offsets() -> None:
    with pytest.raises(ValidationError, match=r"each qubit offset 0\.\.3 exactly once"):
        ReanalyzeResonatorSpectroscopyParams(resonator_assignment_order=[0, 0, 1, 2])


def test_resonator_assignment_order_openapi_constraints() -> None:
    schema = ReanalyzeResonatorSpectroscopyParams.model_json_schema()
    assignment_schema = schema["properties"]["resonator_assignment_order"]["anyOf"][0]

    assert assignment_schema["minItems"] == 4
    assert assignment_schema["maxItems"] == 4
    assert schema["properties"]["resonator_assignment_order"]["uniqueItems"] is True
    assert assignment_schema["items"]["minimum"] == 0
    assert assignment_schema["items"]["maximum"] == 3


def test_reanalysis_reads_legacy_named_assignment_pattern() -> None:
    params = ReanalyzeResonatorSpectroscopyParams()

    assignment_order = pick_resonator_assignment_order(
        ReanalysisRequest(
            qid="0",
            figure=None,
            run_parameters={"resonator_assignment_pattern": {"value": "16q", "value_type": "str"}},
            overrides=params.model_dump(),
        )
    )

    assert assignment_order == [0, 3, 1, 2]
