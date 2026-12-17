"""Tests for SeedImportService."""

from unittest.mock import MagicMock, patch

import pytest
import yaml

from qdash.api.lib.backend_manifest import (
    BackendManifest,
    clear_backend_manifest_cache,
    register_backend_manifest,
)
from qdash.api.schemas.calibration import (
    SeedImportRequest,
    SeedImportSource,
)
from qdash.api.services.seed_import_service import (
    SeedImportService,
    _load_importable_parameter_names,
)
from qdash.plugin_sdk import ConfigTreeSpec, SeedImportSpec, SeedParameterFile
from qdash.repository.qubit import MongoQubitCalibrationRepository
from qdash_qubex.config.seed_import import QUBEX_SEED_IMPORT


class TestSeedImportServiceConfiguration:
    """Tests for the configured seed-import file allowlist."""

    def test_default_config_only_allows_operational_parameters(self):
        """Measured frequencies are not writable through seed import."""
        assert _load_importable_parameter_names() == {
            "control_amplitude",
            "control_frequency",
            "control_frequency_ef",
            "readout_amplitude",
            "readout_frequency",
        }

    def test_load_importable_parameter_names_converts_yaml_files(self):
        """Configured YAML file names are exposed as parameter names."""
        with patch(
            "qdash.api.services.seed_import_service.ConfigLoader.load_workflow",
            return_value={
                "seed_import": {
                    "params_file_names": ["qubit_frequency.yaml", "readout_amplitude.yaml"]
                }
            },
        ):
            assert _load_importable_parameter_names() == {
                "qubit_frequency",
                "readout_amplitude",
            }

    def test_load_importable_parameter_names_allows_omitted_setting(self):
        """An omitted allowlist preserves historical unrestricted behavior."""
        with patch(
            "qdash.api.services.seed_import_service.ConfigLoader.load_workflow",
            return_value={},
        ):
            assert _load_importable_parameter_names() is None

    @pytest.mark.parametrize(
        "value",
        ["qubit_frequency.yaml", ["../qubit_frequency.yaml"], ["qubit_frequency.yml"]],
    )
    def test_load_importable_parameter_names_rejects_invalid_config(self, value):
        """Malformed allowlists fail during service construction."""
        with (
            patch(
                "qdash.api.services.seed_import_service.ConfigLoader.load_workflow",
                return_value={"seed_import": {"params_file_names": value}},
            ),
            pytest.raises(ValueError, match=r"workflow\.seed_import\.params_file_names"),
        ):
            _load_importable_parameter_names()


class TestSeedImportServicePathValidation:
    """Tests for path traversal prevention in SeedImportService."""

    @pytest.fixture
    def service(self):
        """Create SeedImportService instance."""
        return SeedImportService()

    def test_params_dir_valid_chip_id(self, service):
        """Test _params_dir accepts valid chip IDs."""
        # Alphanumeric
        result = service._params_dir("chip001")
        assert "chip001" in str(result)

        # With underscore
        result = service._params_dir("chip_001")
        assert "chip_001" in str(result)

        # With hyphen
        result = service._params_dir("chip-001")
        assert "chip-001" in str(result)

        # Mixed
        result = service._params_dir("CHIP_001-test")
        assert "CHIP_001-test" in str(result)

    def test_params_dir_rejects_path_traversal(self, service):
        """Test _params_dir rejects path traversal attempts."""
        # Parent directory traversal
        with pytest.raises(ValueError, match="Invalid chip_id"):
            service._params_dir("../../../etc/passwd")

        with pytest.raises(ValueError, match="Invalid chip_id"):
            service._params_dir("..%2F..%2F..%2Fetc%2Fpasswd")

    def test_params_dir_rejects_special_characters(self, service):
        """Test _params_dir rejects special characters."""
        invalid_ids = [
            "chip/001",  # Forward slash
            "chip\\001",  # Backslash
            "chip;001",  # Semicolon
            "chip:001",  # Colon
            "chip 001",  # Space
            "chip.001",  # Dot
            "chip@001",  # At sign
            "chip#001",  # Hash
            "chip$001",  # Dollar
            "chip%001",  # Percent
            "chip*001",  # Asterisk
            "chip?001",  # Question mark
            "chip|001",  # Pipe
            "chip<001",  # Less than
            "chip>001",  # Greater than
            'chip"001',  # Quote
            "chip'001",  # Single quote
            "chip`001",  # Backtick
            "chip\n001",  # Newline
            "chip\t001",  # Tab
        ]

        for chip_id in invalid_ids:
            with pytest.raises(ValueError, match="Invalid chip_id"):
                service._params_dir(chip_id)

    def test_params_dir_rejects_empty_string(self, service):
        """Test _params_dir rejects empty chip ID."""
        with pytest.raises(ValueError, match="Invalid chip_id"):
            service._params_dir("")

    def test_params_dir_returns_correct_path(self, service):
        """Test _params_dir returns correct path structure."""
        result = service._params_dir("chip001")
        assert result.name == "params"
        assert result.parent.name == "chip001"


class TestSeedImportServiceImportSeeds:
    """Tests for import_seeds method."""

    @pytest.fixture
    def mock_repos(self):
        """Create mock repositories."""
        with (
            patch(
                "qdash.api.services.seed_import_service.MongoActivityRepository"
            ) as activity_repo,
            patch(
                "qdash.api.services.seed_import_service.MongoParameterVersionRepository"
            ) as param_repo,
            patch(
                "qdash.api.services.seed_import_service.MongoProvenanceRelationRepository"
            ) as relation_repo,
        ):
            mock_activity = MagicMock()
            mock_activity.activity_id = "test-activity-id"
            activity_repo.return_value.create_activity.return_value = mock_activity

            yield {
                "activity": activity_repo,
                "param_version": param_repo,
                "relation": relation_repo,
            }

    @pytest.fixture
    def service(self, mock_repos):
        """Create SeedImportService with mocked dependencies."""
        return SeedImportService()

    def test_import_seeds_raises_for_unknown_source(self, service):
        """Test import_seeds raises error for unknown source."""
        request = MagicMock()
        request.source = "UNKNOWN"

        with pytest.raises(ValueError, match="Unknown source"):
            service.import_seeds(request, "project-001", "user001")


class TestSeedImportServiceImportFromManual:
    """Tests for _import_from_manual method."""

    @pytest.fixture
    def mock_deps(self):
        """Create mock dependencies."""
        with (
            patch(
                "qdash.api.services.seed_import_service.MongoActivityRepository"
            ) as activity_repo,
            patch(
                "qdash.api.services.seed_import_service.MongoParameterVersionRepository"
            ) as param_repo,
            patch(
                "qdash.api.services.seed_import_service.MongoProvenanceRelationRepository"
            ) as relation_repo,
            patch("qdash.api.services.seed_import_service.MongoUserRepository") as user_repo,
            patch("qdash.repository.qubit.QubitDocument") as qubit_doc,
        ):
            mock_activity = MagicMock()
            mock_activity.activity_id = "test-activity-id"
            activity_repo.return_value.create_activity.return_value = mock_activity

            user_repo.return_value.find_by_username.return_value = None
            qubit_doc.find_one.return_value.run.return_value = None

            yield {
                "activity": activity_repo,
                "param_version": param_repo,
                "relation": relation_repo,
                "user": user_repo,
                "qubit_doc": qubit_doc,
            }

    @pytest.fixture
    def service(self, mock_deps):
        """Create SeedImportService with mocked dependencies."""
        return SeedImportService()

    def test_import_from_manual_requires_manual_data(self, service):
        """Test _import_from_manual raises error when manual_data is missing."""
        request = SeedImportRequest(
            chip_id="chip001",
            source=SeedImportSource.MANUAL,
            manual_data=None,
        )

        with pytest.raises(ValueError, match="manual_data is required"):
            service._import_from_manual(request, "project-001", "user001")

    def test_import_from_manual_rejects_parameter_outside_allowlist(self, service, mock_deps):
        """Manual requests cannot bypass the configured file allowlist."""
        request = SeedImportRequest(
            chip_id="chip001",
            source=SeedImportSource.MANUAL,
            manual_data={"qubit_frequency": {"Q0": 5.0}},
        )

        with pytest.raises(ValueError, match=r"not allowed.*qubit_frequency"):
            service._import_from_manual(request, "project-001", "user001")

        mock_deps["activity"].return_value.create_activity.assert_not_called()

    def test_import_from_manual_skips_null_values(self, service, mock_deps):
        """Test _import_from_manual skips null values."""
        request = SeedImportRequest(
            chip_id="chip001",
            source=SeedImportSource.MANUAL,
            manual_data={
                "control_frequency": {
                    "Q0": 5.0,
                    "Q1": None,  # Should be skipped
                }
            },
        )

        result = service._import_from_manual(request, "project-001", "user001")

        assert result.imported_count == 1
        assert result.skipped_count == 1

    def test_import_from_manual_handles_dict_values(self, service, mock_deps):
        """Test _import_from_manual handles dict values with value/unit."""
        request = SeedImportRequest(
            chip_id="chip001",
            source=SeedImportSource.MANUAL,
            manual_data={
                "control_frequency": {
                    "Q0": {"value": 5.0, "unit": "GHz"},
                }
            },
        )

        result = service._import_from_manual(request, "project-001", "user001")

        assert result.imported_count == 1
        assert result.results[0].value == 5.0
        assert result.results[0].unit == "GHz"

    def test_import_from_manual_filters_by_qids(self, service, mock_deps):
        """Test _import_from_manual filters by specified qids."""
        request = SeedImportRequest(
            chip_id="chip001",
            source=SeedImportSource.MANUAL,
            manual_data={
                "control_frequency": {
                    "Q0": 5.0,
                    "Q1": 5.1,
                    "Q2": 5.2,
                }
            },
            qids=["Q0", "Q2"],  # Only import Q0 and Q2
        )

        result = service._import_from_manual(request, "project-001", "user001")

        assert result.imported_count == 2
        imported_qids = [r.qid for r in result.results if r.status == "imported"]
        assert "Q0" in imported_qids
        assert "Q2" in imported_qids
        assert "Q1" not in imported_qids

    def test_import_from_manual_skips_coupling_qids(self, service, mock_deps):
        """Test _import_from_manual skips coupling-format qids (containing '-')."""
        request = SeedImportRequest(
            chip_id="chip001",
            source=SeedImportSource.MANUAL,
            manual_data={
                "control_amplitude": {
                    "Q0": 97.0,
                    "Q0-Q1": 96.5,
                    "Q1-Q2": 95.0,
                }
            },
        )

        result = service._import_from_manual(request, "project-001", "user001")

        assert result.imported_count == 1  # Only Q0
        assert result.skipped_count == 2  # Q0-Q1 and Q1-Q2

    @pytest.mark.parametrize(
        "invalid_value",
        [
            "8,2655",
            "5.0",
            True,
            float("nan"),
            float("inf"),
            10**400,
            {"value": "8,2655", "unit": "GHz"},
            {"value": False, "unit": "GHz"},
        ],
    )
    def test_import_from_manual_rejects_non_numeric_values(self, service, mock_deps, invalid_value):
        """Invalid values fail the whole request before any provenance or qubit write."""
        request = SeedImportRequest(
            chip_id="chip001",
            source=SeedImportSource.MANUAL,
            manual_data={"control_frequency": {"Q0": 5.0, "Q1": invalid_value}},
        )

        with pytest.raises(ValueError, match=r"control_frequency.*'Q1'.*finite number"):
            service._import_from_manual(request, "project-001", "user001")

        mock_deps["activity"].return_value.create_activity.assert_not_called()
        mock_deps["qubit_doc"].find_one.assert_not_called()
        mock_deps["qubit_doc"].assert_not_called()

    def test_import_from_manual_rejects_dict_without_value(self, service, mock_deps):
        """A dict entry must carry a 'value' key instead of being stored as-is."""
        request = SeedImportRequest(
            chip_id="chip001",
            source=SeedImportSource.MANUAL,
            manual_data={"control_frequency": {"Q0": {"unit": "GHz"}}},
        )

        with pytest.raises(ValueError, match=r"Missing 'value'.*control_frequency.*'Q0'"):
            service._import_from_manual(request, "project-001", "user001")

        mock_deps["activity"].return_value.create_activity.assert_not_called()
        mock_deps["qubit_doc"].find_one.assert_not_called()

    def test_import_from_manual_skips_dict_with_null_value(self, service, mock_deps):
        """An explicit null value inside a dict is skipped like a bare null."""
        request = SeedImportRequest(
            chip_id="chip001",
            source=SeedImportSource.MANUAL,
            manual_data={"control_frequency": {"Q0": 5, "Q1": {"value": None, "unit": "GHz"}}},
        )

        result = service._import_from_manual(request, "project-001", "user001")

        assert result.imported_count == 1
        assert result.skipped_count == 1

    def test_import_from_manual_ignores_invalid_values_outside_import_scope(
        self, service, mock_deps
    ):
        """Entries filtered out by qids or the coupling rule are not validated."""
        request = SeedImportRequest(
            chip_id="chip001",
            source=SeedImportSource.MANUAL,
            manual_data={"control_amplitude": {"Q0": 97.0, "Q1": "bad", "Q0-Q1": "bad"}},
            qids=["Q0"],
        )

        result = service._import_from_manual(request, "project-001", "user001")

        assert result.imported_count == 1


class TestSeedImportServiceImportFromBackendParams:
    """Tests for _import_from_backend_params method."""

    @pytest.fixture
    def mock_deps(self):
        """Create mock dependencies."""
        with (
            patch(
                "qdash.api.services.seed_import_service.MongoActivityRepository"
            ) as activity_repo,
            patch(
                "qdash.api.services.seed_import_service.MongoParameterVersionRepository"
            ) as param_repo,
            patch(
                "qdash.api.services.seed_import_service.MongoProvenanceRelationRepository"
            ) as relation_repo,
            patch("qdash.api.services.seed_import_service.MongoUserRepository") as user_repo,
            patch("qdash.repository.qubit.QubitDocument") as qubit_doc,
        ):
            mock_activity = MagicMock()
            mock_activity.activity_id = "test-activity-id"
            activity_repo.return_value.create_activity.return_value = mock_activity

            user_repo.return_value.find_by_username.return_value = None
            qubit_doc.find_one.return_value.run.return_value = None

            yield {
                "activity": activity_repo,
                "param_version": param_repo,
                "relation": relation_repo,
                "user": user_repo,
                "qubit_doc": qubit_doc,
            }

    @pytest.fixture
    def service(self, mock_deps):
        """Create SeedImportService with mocked dependencies."""
        return SeedImportService()

    def test_import_from_backend_params_skips_missing_files(self, service, mock_deps, tmp_path):
        """Test _import_from_backend_params skips missing parameter files."""
        # Set up a temporary params directory with no files
        service._config_base = str(tmp_path)
        params_dir = tmp_path / "chip001" / "params"
        params_dir.mkdir(parents=True)

        request = SeedImportRequest(
            chip_id="chip001",
            source=SeedImportSource.BACKEND_PARAMS,
            parameters=["control_frequency"],  # This file doesn't exist
        )

        result = service._import_from_backend_params(request, "project-001", "user001")

        assert result.imported_count == 0
        assert result.skipped_count == 1

    def test_import_from_backend_params_rejects_parameter_outside_allowlist(
        self, service, mock_deps, tmp_path
    ):
        """Parameter-file requests cannot import a file outside the allowlist."""
        service._config_base = str(tmp_path)
        request = SeedImportRequest(
            chip_id="chip001",
            source=SeedImportSource.BACKEND_PARAMS,
            parameters=["resonator_frequency"],
        )

        with pytest.raises(ValueError, match=r"not allowed.*resonator_frequency"):
            service._import_from_backend_params(request, "project-001", "user001")

        mock_deps["activity"].return_value.create_activity.assert_not_called()

    @pytest.mark.parametrize("parameters", [None, []])
    def test_import_from_backend_params_filters_defaults_by_allowlist(
        self, service, mock_deps, tmp_path, parameters
    ):
        """Omitted parameters import only defaults permitted by the allowlist."""
        service._config_base = str(tmp_path)
        service._importable_parameters = {"control_frequency_ef"}
        params_dir = tmp_path / "chip001" / "params"
        params_dir.mkdir(parents=True)
        request = SeedImportRequest(
            chip_id="chip001",
            source=SeedImportSource.BACKEND_PARAMS,
            parameters=parameters,
        )

        result = service._import_from_backend_params(request, "project-001", "user001")

        assert result.imported_count == 0
        assert result.skipped_count == 1

    def test_import_from_backend_params_loads_yaml_correctly(self, service, mock_deps, tmp_path):
        """Test _import_from_backend_params correctly loads and imports YAML files."""
        # Set up a temporary params directory with a YAML file
        service._config_base = str(tmp_path)
        params_dir = tmp_path / "chip001" / "params"
        params_dir.mkdir(parents=True)

        yaml_content = """
meta:
  unit: GHz
data:
  Q0: 5.0
  Q1: 5.1
"""
        (params_dir / "control_frequency.yaml").write_text(yaml_content)

        request = SeedImportRequest(
            chip_id="chip001",
            source=SeedImportSource.BACKEND_PARAMS,
            parameters=["control_frequency"],
        )

        result = service._import_from_backend_params(request, "project-001", "user001")

        assert result.imported_count == 2
        assert result.chip_id == "chip001"

    def test_import_from_backend_params_skips_coupling_qids(self, service, mock_deps, tmp_path):
        """Test _import_from_backend_params skips coupling-format qids (containing '-')."""
        service._config_base = str(tmp_path)
        params_dir = tmp_path / "chip001" / "params"
        params_dir.mkdir(parents=True)

        yaml_content = """
meta:
  unit: '%'
data:
  Q0: 97.0
  Q0-Q1: 96.5
  Q1-Q2: 95.0
  Q2: 98.0
"""
        (params_dir / "control_amplitude.yaml").write_text(yaml_content)

        request = SeedImportRequest(
            chip_id="chip001",
            source=SeedImportSource.BACKEND_PARAMS,
            parameters=["control_amplitude"],
        )

        result = service._import_from_backend_params(request, "project-001", "user001")

        assert result.imported_count == 2  # Only Q0 and Q2
        assert result.skipped_count == 2  # Q0-Q1 and Q1-Q2
        imported_qids = [r.qid for r in result.results if r.status == "imported"]
        assert "Q0" in imported_qids
        assert "Q2" in imported_qids

    def test_import_from_backend_params_skips_null_values_in_yaml(
        self, service, mock_deps, tmp_path
    ):
        """Test _import_from_backend_params skips null values in YAML."""
        service._config_base = str(tmp_path)
        params_dir = tmp_path / "chip001" / "params"
        params_dir.mkdir(parents=True)

        yaml_content = """
meta:
  unit: GHz
data:
  Q0: 5.0
  Q1: null
"""
        (params_dir / "control_frequency.yaml").write_text(yaml_content)

        request = SeedImportRequest(
            chip_id="chip001",
            source=SeedImportSource.BACKEND_PARAMS,
            parameters=["control_frequency"],
        )

        result = service._import_from_backend_params(request, "project-001", "user001")

        assert result.imported_count == 1
        assert result.skipped_count == 1


class TestSeedImportServiceAvailableParameters:
    """Tests for filtering available files through the allowlist."""

    def test_get_available_parameters_only_returns_allowed_files(self, tmp_path):
        """Disallowed YAML files are hidden from comparison and import UI data."""
        service = SeedImportService.__new__(SeedImportService)
        service._config_base = tmp_path
        service._importable_parameters = {"qubit_frequency", "readout_amplitude"}
        params_dir = tmp_path / "chip001" / "params"
        params_dir.mkdir(parents=True)
        for file_name in (
            "qubit_frequency.yaml",
            "readout_amplitude.yaml",
            "t1.yaml",
            "params.yaml",
        ):
            (params_dir / file_name).touch()

        result = service.get_available_parameters("chip001")

        assert set(result) == {"qubit_frequency", "readout_amplitude"}

    def test_get_available_parameters_empty_allowlist_returns_no_files(self, tmp_path):
        """An explicitly empty allowlist disables file imports."""
        service = SeedImportService.__new__(SeedImportService)
        service._config_base = tmp_path
        service._importable_parameters = set()
        params_dir = tmp_path / "chip001" / "params"
        params_dir.mkdir(parents=True)
        (params_dir / "qubit_frequency.yaml").touch()

        assert service.get_available_parameters("chip001") == []


class TestSeedImportServiceValueComparison:
    """Tests for _values_equal method."""

    @pytest.fixture
    def service(self):
        """Create SeedImportService instance."""
        return SeedImportService()

    def test_values_equal_for_identical_floats(self, service):
        """Test _values_equal returns True for identical floats."""
        assert service._values_equal(5.0, 5.0) is True

    def test_values_equal_for_close_floats(self, service):
        """Test _values_equal returns True for close floats within tolerance."""
        # Values within 1e-9 relative tolerance (default)
        assert service._values_equal(5.0, 5.0 + 1e-10) is True
        # Values outside 1e-9 relative tolerance
        assert service._values_equal(5.0, 5.04) is False

    def test_values_equal_for_different_floats(self, service):
        """Test _values_equal returns False for different floats."""
        # Values outside 1% relative tolerance
        assert service._values_equal(5.0, 5.1) is False

    def test_values_equal_for_zero_values(self, service):
        """Test _values_equal handles zero values correctly."""
        assert service._values_equal(0.0, 0.0) is True
        # With 1e-9 absolute tolerance for zero comparison
        assert service._values_equal(0.0, 1e-10) is True  # Within tolerance
        assert service._values_equal(0.0, 0.001) is False  # Outside tolerance
        assert service._values_equal(0.0, 1.0) is False

    def test_values_equal_for_non_numeric(self, service):
        """Test _values_equal uses equality for non-numeric values."""
        assert service._values_equal("value", "value") is True
        assert service._values_equal("value1", "value2") is False
        assert service._values_equal([1, 2], [1, 2]) is True
        assert service._values_equal([1, 2], [1, 3]) is False


def test_upsert_qubit_parameter_finds_project_scoped_document_from_another_user():
    """Calibration values belong to a project and can be updated by another editor."""
    service = SeedImportService.__new__(SeedImportService)
    service._user_repository = MagicMock()
    service._qubit_repo = MongoQubitCalibrationRepository()
    service._user_repository.find_by_username.return_value = None
    existing = MagicMock(
        data={"qubit_frequency": {"value": 4.9, "unit": "GHz"}},
        system_info=MagicMock(),
    )

    with patch("qdash.repository.qubit.QubitDocument") as qubit_document:
        qubit_document.find_one.return_value.run.return_value = existing
        qubit_document.merge_calib_data.return_value = {
            "qubit_frequency": {"value": 5.0, "unit": "GHz"}
        }
        service._upsert_qubit_parameter(
            project_id="project-001",
            username="editor",
            chip_id="chip001",
            qid="Q03",
            param_name="qubit_frequency",
            value=5.0,
            unit="GHz",
        )

    qubit_document.find_one.assert_called_once_with(
        {"project_id": "project-001", "chip_id": "chip001", "qid": "3"}
    )
    existing.save.assert_called_once_with()


@pytest.mark.parametrize(("yaml_key", "yaml_qid"), [(24, "24"), ("24", "24"), ("Q024", "Q024")])
def test_compare_seed_values_normalizes_supported_qubex_keys(tmp_path, yaml_key, yaml_qid):
    """Integer, numeric-string, and concrete-label keys merge with a QDash qid."""
    service = SeedImportService.__new__(SeedImportService)
    service._config_base = tmp_path
    service._qubit_repo = MongoQubitCalibrationRepository()
    params_dir = tmp_path / "chip001" / "params"
    params_dir.mkdir(parents=True)
    yaml.safe_dump(
        {"meta": {"unit": "GHz"}, "data": {yaml_key: 5.0}},
        (params_dir / "qubit_frequency.yaml").open("w", encoding="utf-8"),
    )
    qubit = MagicMock(qid="24", data={"qubit_frequency": {"value": 4.9, "unit": "GHz"}})

    with patch("qdash.repository.qubit.QubitDocument") as qubit_document:
        qubit_document.find.return_value.run.return_value = [qubit]
        result = service.compare_seed_values("chip001", "project-001", "user001")

    qubit_document.find.assert_called_once_with({"project_id": "project-001", "chip_id": "chip001"})

    rows = result.model_dump()["parameters"]["qubit_frequency"]["qubits"]
    assert rows == {
        "24": {
            "yaml_qid": yaml_qid,
            "yaml_value": 5.0,
            "qdash_value": 4.9,
            "qdash_unit": "GHz",
            "status": "different",
        }
    }


@pytest.fixture
def plugin_params(tmp_path, monkeypatch):
    """A plugin backend, set as the deployment default, whose tree holds chip001's params."""
    root = tmp_path / "my-lab-config"
    params_dir = root / "chip001" / "params"
    params_dir.mkdir(parents=True)
    (params_dir / "qubit_frequency.yaml").touch()
    monkeypatch.setenv("DEFAULT_BACKEND", "my_lab")
    clear_backend_manifest_cache()
    register_backend_manifest(
        BackendManifest(
            name="my_lab",
            capabilities=(ConfigTreeSpec(root_resolver=lambda: root), QUBEX_SEED_IMPORT),
        )
    )
    yield root
    clear_backend_manifest_cache()


def test_seed_import_reads_the_tree_a_plugin_backend_resolves(plugin_params):
    service = SeedImportService()
    # Accept every file, whatever allowlist the deployment config sets.
    service._importable_parameters = None

    assert service._params_dir("chip001") == plugin_params / "chip001" / "params"
    assert service.get_available_parameters("chip001") == ["qubit_frequency"]


def test_explicit_config_base_wins_over_the_plugin_tree(plugin_params, tmp_path):
    service = SeedImportService(config_base=tmp_path / "other")

    assert service._params_dir("chip001") == tmp_path / "other" / "chip001" / "params"
    assert service.get_available_parameters("chip001") == []


@pytest.fixture(
    params=[
        BackendManifest(name="my_lab", capabilities=(ConfigTreeSpec(), QUBEX_SEED_IMPORT)),
        BackendManifest(
            name="my_lab",
            capabilities=(ConfigTreeSpec(root_resolver=lambda: None), QUBEX_SEED_IMPORT),
        ),
    ],
    ids=["no-resolver", "resolver-returns-none"],
)
def unresolved_service(request, monkeypatch):
    """A seed import service on a plugin backend whose configuration tree resolves to nothing."""
    monkeypatch.setenv("DEFAULT_BACKEND", "my_lab")
    clear_backend_manifest_cache()
    register_backend_manifest(request.param)
    service = SeedImportService(qubit_repo=MagicMock())
    service._importable_parameters = None
    yield service
    clear_backend_manifest_cache()


def test_unresolved_plugin_tree_has_no_parameter_files(unresolved_service):
    assert unresolved_service.get_available_parameters("chip001") == []
    compared = unresolved_service.compare_seed_values(
        chip_id="chip001", project_id="p", username="alice"
    )
    assert compared.parameters == {}
    with pytest.raises(ValueError, match="'my_lab' backend resolves no configuration tree"):
        unresolved_service._params_dir("chip001")
    with pytest.raises(ValueError, match="'my_lab' backend resolves no configuration tree"):
        unresolved_service.import_seeds(
            SeedImportRequest(chip_id="chip001", source=SeedImportSource.BACKEND_PARAMS),
            project_id="p",
            username="alice",
        )


def test_unresolved_plugin_tree_still_rejects_invalid_chip_ids(unresolved_service):
    with pytest.raises(ValueError, match="Invalid chip_id"):
        unresolved_service.get_available_parameters("../escape")


def _lab_seed_import(root) -> BackendManifest:
    """A lab backend whose ``lab:<n>`` labels live in one ``seeds.txt`` per chip."""

    def read(params_dir, name):
        rows = [line.split() for line in (params_dir / "seeds.txt").read_text().splitlines()]
        values = {label: float(value) for parameter, label, value in rows if parameter == name}
        return SeedParameterFile(unit="GHz", values=values) if values else None

    return BackendManifest(
        name="my_lab",
        capabilities=(
            ConfigTreeSpec(root_resolver=lambda: root),
            SeedImportSpec(
                params_dir_resolver=lambda tree, chip_id: tree / "chips" / chip_id,
                parameter_lister=lambda params_dir: ["qubit_frequency"],
                parameter_reader=read,
                qid_parser=lambda label: label.removeprefix("lab:") if "&" not in label else None,
            ),
        ),
    )


def test_a_backend_spec_locates_reads_and_labels_its_parameter_files(tmp_path, monkeypatch):
    chip_dir = tmp_path / "chips" / "chip001"
    chip_dir.mkdir(parents=True)
    (chip_dir / "seeds.txt").write_text(
        "qubit_frequency lab:3 5.5\nqubit_frequency lab:3&lab:4 0.1\n"
    )
    monkeypatch.setenv("DEFAULT_BACKEND", "my_lab")
    clear_backend_manifest_cache()
    register_backend_manifest(_lab_seed_import(tmp_path))
    try:
        qubit_repo = MagicMock()
        qubit_repo.get_calibration_data_by_chip.return_value = {
            "3": {"qubit_frequency": {"value": 5.5, "unit": "GHz"}}
        }
        service = SeedImportService(qubit_repo=qubit_repo)
        service._importable_parameters = None

        assert service._params_dir("chip001") == chip_dir
        assert service.get_available_parameters("chip001") == ["qubit_frequency"]
        compared = service.compare_seed_values("chip001", "project-001", "alice")
    finally:
        clear_backend_manifest_cache()

    rows = compared.model_dump()["parameters"]["qubit_frequency"]["qubits"]
    assert rows == {
        "3": {
            "yaml_qid": "lab:3",
            "yaml_value": 5.5,
            "qdash_value": 5.5,
            "qdash_unit": "GHz",
            "status": "same",
        }
    }
