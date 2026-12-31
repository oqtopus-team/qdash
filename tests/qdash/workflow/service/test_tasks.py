from qdash.datamodel.calibration_spec import BRINGUP_TASKS


def test_default_bringup_sequence_skips_optimal_readout_amplitude() -> None:
    assert "CheckOptimalReadoutAmplitude" not in [call.name for call in BRINGUP_TASKS]
