"""Seed import service for importing initial calibration parameters.

This module imports seed parameters from the chip's parameter files in the deployment
backend's configuration tree, or from manual input, into QDash's calibration database with
full provenance tracking. The backend's ``SeedImportSpec`` locates, lists, and reads the
parameter files and maps their labels to QDash qubit IDs.
"""

from __future__ import annotations

import logging
import math
import pathlib
import re
import uuid
from typing import TYPE_CHECKING, Any, Literal

from fastapi import HTTPException

from qdash.api.lib.backend_manifest import get_backend_manifest
from qdash.api.schemas.calibration import (
    SeedCompareResponse,
    SeedImportRequest,
    SeedImportResponse,
    SeedImportResultItem,
    SeedImportSource,
    SeedParameterComparison,
    SeedQubitComparison,
)
from qdash.api.services.seed_units import (
    canonical_parameter_units,
    convert_seed_value,
    parse_frequency_or_time_unit,
    seed_file_unit,
    to_canonical_unit,
)
from qdash.api.services.task_file_service import TaskFileService
from qdash.common.config.loader import ConfigLoader
from qdash.common.config.metrics import load_metrics_config, metric_storage_units
from qdash.common.utils.datetime import now
from qdash.repository.calibration_state import (
    CalibrationStateStore,
    CalibrationTarget,
    CalibrationWriteOptions,
    MongoCalibrationStateStore,
)
from qdash.repository.provenance import (
    MongoActivityRepository,
    MongoParameterVersionRepository,
    MongoProvenanceRelationRepository,
    ProvenanceRelationType,
)
from qdash.repository.qubit import MongoQubitCalibrationRepository

if TYPE_CHECKING:
    from qdash.plugin_sdk import SeedImportSpec

logger = logging.getLogger(__name__)

# Default seed parameters that are commonly imported
DEFAULT_SEED_PARAMETERS = [
    "control_amplitude",
    "readout_amplitude",
    "control_frequency",
    "control_frequency_ef",
    "readout_frequency",
]


def _load_importable_parameter_names() -> set[str] | None:
    """Load the optional seed-import YAML allowlist as parameter names."""
    workflow_settings = ConfigLoader.load_workflow()
    seed_import_settings = workflow_settings.get("seed_import", {})
    if not isinstance(seed_import_settings, dict):
        raise ValueError("workflow.seed_import must be a mapping")  # noqa: TRY004 - invalid config data; callers expect ValueError
    value = seed_import_settings.get("params_file_names")
    if value is None:
        return None
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ValueError("workflow.seed_import.params_file_names must be a list of strings")
    invalid_names = [item for item in value if re.fullmatch(r"[a-zA-Z0-9_-]+\.yaml", item) is None]
    if invalid_names:
        raise ValueError(
            "workflow.seed_import.params_file_names must contain plain .yaml file names"
        )
    return {pathlib.Path(file_name).stem for file_name in value}


def _validate_chip_id(chip_id: str) -> None:
    """Reject a chip ID that could escape the params directory (path traversal)."""
    if not re.match(r"^[a-zA-Z0-9_-]+$", chip_id):
        raise ValueError(f"Invalid chip_id: {chip_id}")


def _is_finite_number(value: object) -> bool:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        # Integers beyond float range cannot be stored as a calibration value.
        return False


class SeedImportService:
    """Service for importing seed calibration parameters.

    This service handles importing initial calibration parameters from the
    backend's parameter files or from manual input into QDash's MongoDB,
    with full provenance tracking for data lineage.
    """

    # The backend whose manifest reads the parameter files; None is the default backend.
    _backend: str | None = None
    # Storage unit per parameter, read from the backend's task catalog on first use.
    _canonical_unit_cache: dict[str, str] | None = None

    def __init__(
        self,
        activity_repo: MongoActivityRepository | None = None,
        param_version_repo: MongoParameterVersionRepository | None = None,
        relation_repo: MongoProvenanceRelationRepository | None = None,
        qubit_repo: MongoQubitCalibrationRepository | None = None,
        calibration_state: CalibrationStateStore | None = None,
        config_base: pathlib.Path | None = None,
        backend: str | None = None,
    ) -> None:
        """Initialize the seed import service.

        ``backend`` names the backend whose manifest locates and reads the parameter
        files; None means the deployment's default backend. ``config_base`` replaces that
        backend's configuration tree.
        """
        self._config_base: pathlib.Path | str | None = config_base
        self._backend = backend
        self._activity_repo = activity_repo or MongoActivityRepository()
        self._param_version_repo = param_version_repo or MongoParameterVersionRepository()
        self._relation_repo = relation_repo or MongoProvenanceRelationRepository()
        self._qubit_repo = qubit_repo or MongoQubitCalibrationRepository()
        self._calibration_state = calibration_state or MongoCalibrationStateStore()
        self._importable_parameters = _load_importable_parameter_names()

    def _validate_importable_parameters(self, parameters: set[str]) -> None:
        """Reject parameters outside the configured seed-import allowlist."""
        importable_parameters = getattr(self, "_importable_parameters", None)
        if importable_parameters is None:
            return
        disallowed = sorted(parameters - importable_parameters)
        if disallowed:
            raise ValueError("Parameters are not allowed for seed import: " + ", ".join(disallowed))

    def _seed_import_spec(self) -> SeedImportSpec:
        """The deployment backend's ``SeedImportSpec``.

        Raises
        ------
        ValueError
            If the backend has no parameter files to import.

        """
        manifest = get_backend_manifest(self._backend)
        spec = manifest.seed_import
        if spec is None:
            raise ValueError(
                f"The '{manifest.name}' backend has no parameter files to import; "
                "use the manual source instead"
            )
        return spec

    def _params_dir(self, chip_id: str) -> pathlib.Path:
        """Get the chip's parameter directory in the backend's configuration tree.

        Raises
        ------
        ValueError
            If chip_id contains invalid characters (path traversal prevention), the
            backend has no parameter files, or it resolves no configuration tree

        """
        _validate_chip_id(chip_id)
        spec = self._seed_import_spec()
        base = self._config_tree_base()
        if base is None:
            raise ValueError(
                f"The '{get_backend_manifest(self._backend).name}' backend resolves no configuration "
                "tree, so it has no parameter files"
            )
        return spec.params_dir_resolver(base, chip_id)

    def _config_tree_base(self) -> pathlib.Path | None:
        """The explicit ``config_base``, else the deployment backend's configuration tree.

        ``None`` when the backend has no tree or its tree resolves to no directory; another
        backend's tree is never read in its place.
        """
        if self._config_base is not None:
            return pathlib.Path(self._config_base)
        return get_backend_manifest(self._backend).config_tree_base()

    def _canonical_units(self) -> dict[str, str]:
        """The storage unit of each parameter, read once from tasks and metrics.

        Task input declarations give the unit of the parameters tasks read; the frequency
        and time metrics of ``metrics.yaml`` cover parameters tasks only write. A parameter
        neither declares keeps the unit it was given.
        """
        if self._canonical_unit_cache is not None:
            return self._canonical_unit_cache
        backend = get_backend_manifest(self._backend).name
        try:
            tasks = TaskFileService().list_task_info(backend).tasks
        except HTTPException as exc:
            logger.warning("No task catalog for backend %s: %s", backend, exc.detail)
            tasks = []
        metrics = load_metrics_config()
        metric_units = {
            **metric_storage_units(metrics.coupling_metrics),
            **metric_storage_units(metrics.qubit_metrics),
        }
        self._canonical_unit_cache = canonical_parameter_units(tasks, metric_units)
        return self._canonical_unit_cache

    def import_seeds(
        self,
        request: SeedImportRequest,
        project_id: str,
        username: str,
    ) -> SeedImportResponse:
        """Import seed parameters from the specified source.

        Parameters
        ----------
        request : SeedImportRequest
            Import request with source and parameters
        project_id : str
            Target project ID
        username : str
            Username performing the import

        Returns
        -------
        SeedImportResponse
            Results of the import operation

        """
        if request.source == SeedImportSource.BACKEND_PARAMS:
            return self._import_from_backend_params(request, project_id, username)
        if request.source == SeedImportSource.MANUAL:
            return self._import_from_manual(request, project_id, username)
        raise ValueError(f"Unknown source: {request.source}")

    def _import_from_backend_params(
        self,
        request: SeedImportRequest,
        project_id: str,
        username: str,
    ) -> SeedImportResponse:
        """Import parameters from the chip's parameter files in the backend's tree.

        Parameters
        ----------
        request : SeedImportRequest
            Import request
        project_id : str
            Target project ID
        username : str
            Username performing the import

        Returns
        -------
        SeedImportResponse
            Results of the import operation

        """
        spec = self._seed_import_spec()
        params_dir = self._params_dir(request.chip_id)
        if request.parameters is not None and len(request.parameters) > 0:
            parameters = request.parameters
            self._validate_importable_parameters(set(parameters))
        else:
            allowed_parameters = getattr(self, "_importable_parameters", None)
            parameters = [
                parameter
                for parameter in DEFAULT_SEED_PARAMETERS
                if allowed_parameters is None or parameter in allowed_parameters
            ]
        results: list[SeedImportResultItem] = []
        imported_count = 0
        skipped_count = 0
        error_count = 0

        # Create execution and task IDs for provenance
        execution_id = f"seed-import-{uuid.uuid4().hex[:8]}"
        task_id = f"seed-import-backend-{uuid.uuid4().hex[:8]}"
        start_time = now()

        # Create activity for provenance tracking
        activity = self._activity_repo.create_activity(
            execution_id=execution_id,
            task_id=task_id,
            task_name="SeedImport",
            project_id=project_id,
            task_type="seed_import",
            qid="",  # Multi-qubit operation
            chip_id=request.chip_id,
            started_at=start_time,
            status="running",
        )

        requested_qids = (
            {self._normalize_qid(request_qid) for request_qid in request.qids}
            if request.qids is not None and len(request.qids) > 0
            else None
        )
        for param_name in parameters:
            try:
                param_file = spec.parameter_reader(params_dir, param_name)
                if param_file is None:
                    logger.warning("Parameter file not found: %s in %s", param_name, params_dir)
                    skipped_count += 1
                    continue
                canonical_unit = self._canonical_units().get(param_name)
                file_unit = seed_file_unit(param_file.unit, canonical_unit)

                for yaml_qid, raw_value in param_file.values.items():
                    parsed_qid = spec.qid_parser(yaml_qid)
                    # Seed import only handles qubit parameters, not couplings
                    if parsed_qid is None:
                        skipped_count += 1
                        continue
                    normalized_qid = parsed_qid

                    if requested_qids is not None and normalized_qid not in requested_qids:
                        continue

                    # Skip null values
                    if raw_value is None:
                        skipped_count += 1
                        continue
                    if not isinstance(raw_value, (int, float, str)):
                        logger.warning(
                            "Skipping %s for %s: %r is not a scalar",
                            param_name,
                            yaml_qid,
                            raw_value,
                        )
                        error_count += 1
                        continue
                    value, unit = to_canonical_unit(raw_value, file_unit, canonical_unit)

                    try:
                        # Upsert the stored qubit
                        self._upsert_qubit_parameter(
                            project_id=project_id,
                            username=username,
                            chip_id=request.chip_id,
                            qid=normalized_qid,
                            param_name=param_name,
                            value=value,
                            unit=unit,
                        )

                        # Record provenance
                        self._record_provenance(
                            project_id=project_id,
                            chip_id=request.chip_id,
                            param_name=param_name,
                            qid=normalized_qid,
                            value=value,
                            unit=unit,
                            execution_id=execution_id,
                            task_id=task_id,
                            activity_id=activity.activity_id,
                        )

                        results.append(
                            SeedImportResultItem(
                                parameter_name=param_name,
                                qid=yaml_qid,
                                value=value,
                                unit=unit,
                                status="imported",
                            )
                        )
                        imported_count += 1
                    except Exception as e:
                        logger.exception("Failed to import %s for %s", param_name, yaml_qid)
                        results.append(
                            SeedImportResultItem(
                                parameter_name=param_name,
                                qid=yaml_qid,
                                value=value,
                                unit=unit,
                                status="error",
                                message=str(e),
                            )
                        )
                        error_count += 1

            except Exception:
                logger.exception("Failed to load parameter %s from %s", param_name, params_dir)
                error_count += 1

        # Update activity status
        activity.ended_at = now()
        activity.status = "completed" if error_count == 0 else "completed_with_errors"
        activity.save()

        return SeedImportResponse(
            chip_id=request.chip_id,
            source=request.source.value,
            imported_count=imported_count,
            skipped_count=skipped_count,
            error_count=error_count,
            results=results,
            provenance_activity_id=activity.activity_id,
        )

    def _validate_manual_values(self, request: SeedImportRequest) -> None:
        """Reject non-numeric manual values before any provenance or qubit write.

        Mirrors the skip and filter rules of ``_import_from_manual`` so only entries
        that would actually be written are checked, and the import fails atomically.
        """
        if request.manual_data is None:
            return
        requested_qids = (
            {self._normalize_qid(request_qid) for request_qid in request.qids}
            if request.qids is not None and len(request.qids) > 0
            else None
        )
        for param_name, qid_values in request.manual_data.items():
            for qid, value_data in qid_values.items():
                if "-" in qid:
                    continue
                if requested_qids is not None and self._normalize_qid(qid) not in requested_qids:
                    continue
                if isinstance(value_data, dict):
                    if "value" not in value_data:
                        msg = f"Missing 'value' for parameter '{param_name}' on qubit '{qid}'"
                        raise ValueError(msg)
                    value = value_data["value"]
                else:
                    value = value_data
                if value is None:
                    continue
                if not _is_finite_number(value):
                    msg = (
                        f"Invalid value {value!r} for parameter '{param_name}' on qubit "
                        f"'{qid}': expected a finite number"
                    )
                    raise ValueError(msg)

    def _import_from_manual(
        self,
        request: SeedImportRequest,
        project_id: str,
        username: str,
    ) -> SeedImportResponse:
        """Import parameters from manual input.

        Parameters
        ----------
        request : SeedImportRequest
            Import request with manual_data
        project_id : str
            Target project ID
        username : str
            Username performing the import

        Returns
        -------
        SeedImportResponse
            Results of the import operation

        """
        if request.manual_data is None or len(request.manual_data) == 0:
            raise ValueError("manual_data is required for MANUAL source")
        self._validate_importable_parameters(set(request.manual_data))
        self._validate_manual_values(request)

        results: list[SeedImportResultItem] = []
        imported_count = 0
        skipped_count = 0
        error_count = 0

        # Create execution and task IDs for provenance
        execution_id = f"seed-import-{uuid.uuid4().hex[:8]}"
        task_id = f"seed-import-manual-{uuid.uuid4().hex[:8]}"
        start_time = now()

        # Create activity for provenance tracking
        activity = self._activity_repo.create_activity(
            execution_id=execution_id,
            task_id=task_id,
            task_name="SeedImportManual",
            project_id=project_id,
            task_type="seed_import",
            qid="",  # Multi-qubit operation
            chip_id=request.chip_id,
            started_at=start_time,
            status="running",
        )

        for param_name, qid_values in request.manual_data.items():
            for qid, value_data in qid_values.items():
                normalized_qid = self._normalize_qid(qid)
                # Skip coupling-format qids (e.g. "Q024-Q025")
                if "-" in qid:
                    skipped_count += 1
                    continue

                # Filter by qids if specified
                if (
                    request.qids is not None
                    and len(request.qids) > 0
                    and normalized_qid
                    not in {self._normalize_qid(request_qid) for request_qid in request.qids}
                ):
                    continue

                # Handle both simple values and dict with value/unit
                if isinstance(value_data, dict):
                    value = value_data["value"]
                    raw_unit = value_data.get("unit")
                    unit = raw_unit if isinstance(raw_unit, str) else ""
                else:
                    value = value_data
                    unit = ""
                # A manual value without a unit is entered in the parameter's storage unit.
                canonical_unit = self._canonical_units().get(param_name)
                if not unit.strip() and canonical_unit is not None:
                    unit = canonical_unit
                value, unit = to_canonical_unit(value, unit, canonical_unit)

                # Skip null values
                if value is None:
                    skipped_count += 1
                    continue

                try:
                    # Upsert the stored qubit
                    self._upsert_qubit_parameter(
                        project_id=project_id,
                        username=username,
                        chip_id=request.chip_id,
                        qid=normalized_qid,
                        param_name=param_name,
                        value=value,
                        unit=unit,
                    )

                    # Record provenance
                    self._record_provenance(
                        project_id=project_id,
                        chip_id=request.chip_id,
                        param_name=param_name,
                        qid=normalized_qid,
                        value=value,
                        unit=unit,
                        execution_id=execution_id,
                        task_id=task_id,
                        activity_id=activity.activity_id,
                    )

                    results.append(
                        SeedImportResultItem(
                            parameter_name=param_name,
                            qid=qid,
                            value=value,
                            unit=unit,
                            status="imported",
                        )
                    )
                    imported_count += 1
                except Exception as e:
                    logger.exception("Failed to import %s for %s", param_name, qid)
                    results.append(
                        SeedImportResultItem(
                            parameter_name=param_name,
                            qid=qid,
                            value=value,
                            unit=unit,
                            status="error",
                            message=str(e),
                        )
                    )
                    error_count += 1

        # Update activity status
        activity.ended_at = now()
        activity.status = "completed" if error_count == 0 else "completed_with_errors"
        activity.save()

        return SeedImportResponse(
            chip_id=request.chip_id,
            source=request.source.value,
            imported_count=imported_count,
            skipped_count=skipped_count,
            error_count=error_count,
            results=results,
            provenance_activity_id=activity.activity_id,
        )

    def _upsert_qubit_parameter(
        self,
        project_id: str,
        username: str,
        chip_id: str,
        qid: str,
        param_name: str,
        value: Any,
        unit: str,
    ) -> None:
        """Upsert a qubit parameter in the database.

        Creates the stored qubit if it doesn't exist, otherwise updates it.

        Parameters
        ----------
        project_id : str
            Project ID
        username : str
            Username
        chip_id : str
            Chip ID
        qid : str
            Qubit ID (e.g., "Q00")
        param_name : str
            Parameter name (e.g., "qubit_frequency")
        value : Any
            Parameter value
        unit : str
            Parameter unit

        """
        # Normalize qid: remove 'Q' prefix and leading zeros to match
        # chip_initializer format (e.g. "Q024" -> "24", "Q000" -> "0")
        normalized_qid = self._normalize_qid(qid)

        param_data = {
            param_name: {
                "value": value,
                "unit": unit,
                "description": f"Imported from seed ({param_name})",
            }
        }

        # A seed import writes no history snapshot and does not require the chip to exist.
        created = self._calibration_state.apply_parameters(
            CalibrationTarget(
                project_id=project_id, chip_id=chip_id, qid=normalized_qid, target_type="qubit"
            ),
            param_data,
            CalibrationWriteOptions(
                username=username,
                source="seed_import",
                record_history=False,
                create_if_missing=True,
            ),
        ).created
        if created:
            logger.info("Created new QubitDocument for %s/%s", chip_id, normalized_qid)
        else:
            logger.info("Updated QubitDocument for %s/%s", chip_id, normalized_qid)

    def _record_provenance(
        self,
        project_id: str,
        chip_id: str,
        param_name: str,
        qid: str,
        value: Any,
        unit: str,
        execution_id: str,
        task_id: str,
        activity_id: str,
    ) -> None:
        """Record provenance for an imported parameter.

        Creates a ParameterVersion and links it to the import activity
        via a wasGeneratedBy relation.

        Parameters
        ----------
        project_id : str
            Project ID
        chip_id : str
            Chip ID
        param_name : str
            Parameter name
        qid : str
            Qubit ID
        value : Any
            Parameter value
        unit : str
            Parameter unit
        execution_id : str
            Execution ID for this import
        task_id : str
            Task ID for this import
        activity_id : str
            Activity ID for provenance relation

        """
        # Determine value type
        if isinstance(value, float):
            value_type = "float"
        elif isinstance(value, int):
            value_type = "int"
        else:
            value_type = "str"
            value = str(value)

        # Create parameter version
        param_version = self._param_version_repo.create_version(
            parameter_name=param_name,
            qid=qid,
            value=value,
            execution_id=execution_id,
            task_id=task_id,
            project_id=project_id,
            task_name="SeedImport",
            chip_id=chip_id,
            unit=unit,
            error=0.0,
            value_type=value_type,
        )

        # Create wasGeneratedBy relation (entity -> activity)
        self._relation_repo.create_relation(
            relation_type=ProvenanceRelationType.GENERATED_BY,
            source_type="entity",
            source_id=param_version.entity_id,
            target_type="activity",
            target_id=activity_id,
            project_id=project_id,
            execution_id=execution_id,
        )

        logger.debug(
            "Recorded provenance for %s:%s (entity_id=%s)", param_name, qid, param_version.entity_id
        )

    def get_available_parameters(self, chip_id: str) -> list[str]:
        """Get the parameters the chip's parameter files hold.

        Parameters
        ----------
        chip_id : str
            Chip ID

        Returns
        -------
        list[str]
            Names of the importable parameters; empty when the backend has no parameter
            files, its tree is not resolved, or the chip has no parameter directory

        """
        _validate_chip_id(chip_id)
        spec = get_backend_manifest(self._backend).seed_import
        if spec is None or self._config_tree_base() is None:
            return []
        params_dir = self._params_dir(chip_id)
        if not params_dir.is_dir():
            return []

        importable_parameters = getattr(self, "_importable_parameters", None)
        return [
            name
            for name in spec.parameter_lister(params_dir)
            if importable_parameters is None or name in importable_parameters
        ]

    def compare_seed_values(
        self,
        chip_id: str,
        project_id: str,
        username: str,
        parameters: list[str] | None = None,
    ) -> SeedCompareResponse:
        """Compare YAML seed values with current QDash values.

        Parameters
        ----------
        chip_id : str
            Chip ID
        project_id : str
            Project ID
        username : str
            Username
        parameters : list[str] | None
            List of parameters to compare (None = all available)

        Returns
        -------
        SeedCompareResponse
            Comparison data with structure:
            {
                "chip_id": str,
                "parameters": {
                    "param_name": {
                        "unit": str,
                        "qubits": {
                            "Q0": {
                                "yaml_value": float | None,
                                "qdash_value": float | None,
                                "qdash_unit": str,
                                "status": "new" | "same" | "different" | "missing"
                            }
                        }
                    }
                }
            }

        """
        available_params = self.get_available_parameters(chip_id)
        if not available_params:
            return SeedCompareResponse(chip_id=chip_id)
        spec = self._seed_import_spec()
        params_dir = self._params_dir(chip_id)

        # Filter parameters if specified
        if parameters is not None and len(parameters) > 0:
            param_list = [p for p in parameters if p in available_params]
        else:
            param_list = available_params

        stored_data = self._qubit_repo.get_calibration_data_by_chip(
            project_id=project_id, chip_id=chip_id
        )

        # Build QDash values lookup: {normalized_qid: {param_name: (value, unit)}}
        # Key is the numeric qid stored in DB (e.g. "24", "0")
        qdash_values: dict[str, dict[str, tuple[Any, str]]] = {}
        for stored_qid, data in stored_data.items():
            qdash_values[stored_qid] = {}
            for param_name, param_data in data.items():
                if isinstance(param_data, dict) and "value" in param_data:
                    stored_unit = param_data.get("unit")
                    qdash_values[stored_qid][param_name] = (
                        param_data["value"],
                        stored_unit if isinstance(stored_unit, str) else "",
                    )

        # Build comparison data
        result = SeedCompareResponse(chip_id=chip_id)

        for param_name in param_list:
            try:
                param_file = spec.parameter_reader(params_dir, param_name)
                if param_file is None:
                    continue

                yaml_unit = seed_file_unit(param_file.unit, self._canonical_units().get(param_name))
                param_comparison = SeedParameterComparison(unit=yaml_unit)

                for qid, yaml_value in param_file.values.items():
                    if yaml_value is None:
                        continue

                    # The backend maps its label to the DB qid (e.g. "Q024" -> "24")
                    normalized_qid = spec.qid_parser(qid)
                    if normalized_qid is None:
                        continue
                    qdash_value, qdash_unit = qdash_values.get(normalized_qid, {}).get(
                        param_name, (None, "")
                    )

                    # Determine status
                    status: Literal["new", "same", "different"]
                    if qdash_value is None:
                        status = "new"
                    elif self._seed_matches_stored(yaml_value, yaml_unit, qdash_value, qdash_unit):
                        status = "same"
                    else:
                        status = "different"

                    param_comparison.qubits[normalized_qid] = SeedQubitComparison(
                        yaml_qid=str(qid),
                        yaml_value=yaml_value,
                        qdash_value=qdash_value,
                        qdash_unit=qdash_unit,
                        status=status,
                    )

                result.parameters[param_name] = param_comparison

            except Exception:
                logger.exception("Failed to load parameter %s from %s", param_name, params_dir)
                continue

        return result

    def _seed_matches_stored(
        self, yaml_value: object, yaml_unit: str, qdash_value: object, qdash_unit: str
    ) -> bool:
        """Whether a seed value equals the stored one once both are in the seed's unit.

        A frequency or time seed never matches a stored value without a unit, or in a unit
        that does not convert, since its scale is unknown.
        """
        if parse_frequency_or_time_unit(yaml_unit) is None:
            return self._values_equal(yaml_value, qdash_value)
        stored = convert_seed_value(qdash_value, qdash_unit, yaml_unit)
        if stored is None:
            return False
        if isinstance(yaml_value, int) and not isinstance(yaml_value, bool):
            yaml_value = float(yaml_value)
        return self._values_equal(yaml_value, stored)

    def _values_equal(self, v1: object, v2: object, tolerance: float = 1e-9) -> bool:
        """Check if two values are equal within tolerance.

        Parameters
        ----------
        v1 : object
            First value
        v2 : object
            Second value
        tolerance : float
            Relative tolerance for float comparison

        Returns
        -------
        bool
            True if values are equal

        """
        if isinstance(v1, float) and isinstance(v2, float):
            if v1 == 0 and v2 == 0:
                return True
            if v1 == 0 or v2 == 0:
                return abs(v1 - v2) < tolerance
            return abs(v1 - v2) / max(abs(v1), abs(v2)) < tolerance
        return bool(v1 == v2)

    @staticmethod
    def _normalize_qid(qid: str | int) -> str:
        """Convert a requested or manually entered qubit label to QDash's numeric qid."""
        text = str(qid)
        stripped = text.removeprefix("Q")
        return str(int(stripped)) if stripped.isdigit() else stripped
