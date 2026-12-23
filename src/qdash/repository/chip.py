"""MongoDB implementation of ChipRepository.

This module provides the concrete MongoDB implementation for chip
data persistence operations.
"""

import logging
from collections.abc import Mapping
from typing import Any, cast

from pymongo import DESCENDING
from pymongo.errors import DuplicateKeyError

from qdash.common.units.metrics import merge_unit_average_buckets, metric_value_in_unit
from qdash.datamodel.chip import ChipModel
from qdash.datamodel.task import CalibDataModel
from qdash.dbmodel.chip import ChipDocument
from qdash.dbmodel.coupling import CouplingDocument
from qdash.dbmodel.coupling_history import CouplingHistoryDocument
from qdash.dbmodel.lookups import user_id_for_username
from qdash.dbmodel.qubit import QubitDocument
from qdash.dbmodel.qubit_history import QubitHistoryDocument
from qdash.plugin_sdk import Unit
from qdash.repository.metric_pipeline import FINITE_METRIC_VALUE_STAGE
from qdash.repository.types import (
    ChipMetricsSummaryDict,
    ChipSummaryDict,
    EntityBriefDict,
    EntityRecordDict,
    MetricHeatmapDict,
)

logger = logging.getLogger(__name__)


class MongoChipRepository:
    """MongoDB implementation of ChipRepository.

    This class encapsulates all MongoDB-specific logic for chip data access,
    providing a clean abstraction over the underlying database operations.

    Example
    -------
        >>> repo = MongoChipRepository()
        >>> chips = repo.list_by_project(project_id="proj-1")
        >>> chip = repo.find_by_id(project_id="proj-1", chip_id="64Qv3")

    """

    def list_by_project(self, project_id: str) -> list[ChipModel]:
        """List all chips in a project.

        Parameters
        ----------
        project_id : str
            The project identifier

        Returns
        -------
        list[ChipModel]
            List of chips in the project

        """
        docs = ChipDocument.find({"project_id": project_id}).run()
        return [self._to_model(doc) for doc in docs]

    def find_by_id(self, project_id: str, chip_id: str) -> ChipModel | None:
        """Find a chip by project_id and chip_id.

        Parameters
        ----------
        project_id : str
            The project identifier
        chip_id : str
            The chip identifier

        Returns
        -------
        ChipModel | None
            The chip if found, None otherwise

        """
        doc = ChipDocument.find_one({"project_id": project_id, "chip_id": chip_id}).run()
        if doc is None:
            return None
        return self._to_model(doc)

    def exists(self, project_id: str, chip_id: str) -> bool:
        """Whether the project has a chip with this ID."""
        return (
            ChipDocument.find_one({"project_id": project_id, "chip_id": chip_id}).run() is not None
        )

    def create(self, chip: ChipModel) -> ChipModel:
        """Create a new chip.

        Parameters
        ----------
        chip : ChipModel
            The chip to create

        Returns
        -------
        ChipModel
            The created chip

        Raises
        ------
        ValueError
            If a chip with the same chip_id already exists in the project, including one
            inserted concurrently after the existence check

        """
        # Check for existing chip
        existing = ChipDocument.find_one(
            {"project_id": chip.project_id, "chip_id": chip.chip_id}
        ).run()
        if existing is not None:
            raise ValueError(f"Chip {chip.chip_id} already exists in project {chip.project_id}")

        # Create new document
        doc = ChipDocument(
            project_id=chip.project_id,
            chip_id=chip.chip_id,
            user_id=user_id_for_username(chip.username),
            username=chip.username,
            size=chip.size,
            topology_id=chip.topology_id,
            activity_status=chip.activity_status,
            installed_at=chip.installed_at,
            system_info=chip.system_info,
        )
        try:
            doc.insert()
        except DuplicateKeyError as exc:
            raise ValueError(
                f"Chip {chip.chip_id} already exists in project {chip.project_id}"
            ) from exc
        return self._to_model(doc)

    def get_current_chip(self, username: str) -> ChipModel | None:
        """Get the most recently installed chip for a user.

        Parameters
        ----------
        username : str
            The username to look up the chip

        Returns
        -------
        ChipModel | None
            The current chip or None if not found

        """
        doc = ChipDocument.find_one(
            {"username": username}, sort=[("installed_at", DESCENDING)]
        ).run()
        if doc is None:
            return None
        return self._to_model(doc)

    def get_chip_by_id(self, username: str, chip_id: str) -> ChipModel | None:
        """Get a specific chip by chip_id and username.

        Parameters
        ----------
        username : str
            The username of the chip owner
        chip_id : str
            The specific chip ID to retrieve

        Returns
        -------
        ChipModel | None
            The chip if found, None otherwise

        """
        doc = ChipDocument.find_one({"username": username, "chip_id": chip_id}).run()
        if doc is None:
            return None
        return self._to_model(doc)

    def update_chip_data(
        self,
        chip_id: str,
        calib_data: CalibDataModel,
        username: str,
    ) -> None:
        """Update chip calibration data.

        Parameters
        ----------
        chip_id : str
            The chip identifier
        calib_data : CalibDataModel
            The calibration data to merge
        username : str
            The user performing the update

        """
        # Calibration values live in the project-scoped qubit and coupling
        # collections. Retain this compatibility hook as an intentional no-op.
        _ = chip_id, calib_data, username

    def _to_model(self, doc: ChipDocument) -> ChipModel:
        """Convert a document to a domain model.

        Parameters
        ----------
        doc : ChipDocument
            The MongoDB document

        Returns
        -------
        ChipModel
            The domain model

        """
        return ChipModel(
            project_id=doc.project_id,
            chip_id=doc.chip_id,
            username=doc.username,
            size=doc.size,
            topology_id=doc.topology_id,
            activity_status=doc.activity_status,
            installed_at=doc.installed_at,
            system_info=doc.system_info,
        )

    # =========================================================================
    # Optimized methods for scalability (256+ qubits)
    # =========================================================================

    def _get_counts_by_chip_ids(
        self, project_id: str, chip_ids: list[str]
    ) -> tuple[dict[str, int], dict[str, int]]:
        """Get qubit and coupling counts for multiple chips in batch.

        Uses MongoDB aggregation to fetch counts in 2 queries instead of N*2.

        Parameters
        ----------
        project_id : str
            The project identifier
        chip_ids : list[str]
            List of chip IDs to get counts for

        Returns
        -------
        tuple[dict[str, int], dict[str, int]]
            Tuple of (qubit_counts, coupling_counts) dicts keyed by chip_id

        """
        if not chip_ids:
            return {}, {}

        # Aggregate qubit counts by chip_id in one query
        qubit_pipeline = [
            {"$match": {"project_id": project_id, "chip_id": {"$in": chip_ids}}},
            {"$group": {"_id": "$chip_id", "count": {"$sum": 1}}},
        ]
        qubit_results = QubitDocument.aggregate(qubit_pipeline).run()
        qubit_counts: dict[str, int] = {r["_id"]: r["count"] for r in qubit_results}

        # Aggregate coupling counts by chip_id in one query
        coupling_pipeline = [
            {"$match": {"project_id": project_id, "chip_id": {"$in": chip_ids}}},
            {"$group": {"_id": "$chip_id", "count": {"$sum": 1}}},
        ]
        coupling_results = CouplingDocument.aggregate(coupling_pipeline).run()
        coupling_counts: dict[str, int] = {r["_id"]: r["count"] for r in coupling_results}

        return qubit_counts, coupling_counts

    @staticmethod
    def _to_summary(
        doc: ChipDocument, qubit_counts: dict[str, int], coupling_counts: dict[str, int]
    ) -> ChipSummaryDict:
        return {
            "chip_id": doc.chip_id,
            "size": doc.size,
            "topology_id": doc.topology_id,
            "installed_at": doc.installed_at,
            "activity_status": doc.activity_status,
            "current_cooldown_id": doc.current_cooldown_id,
            "note": doc.note.model_dump(mode="json"),
            "qubit_count": qubit_counts.get(doc.chip_id, 0),
            "coupling_count": coupling_counts.get(doc.chip_id, 0),
        }

    @staticmethod
    def _to_entity_brief(doc: QubitDocument | CouplingDocument) -> EntityBriefDict:
        return {"qid": doc.qid, "chip_id": doc.chip_id, "status": doc.status, "data": doc.data}

    @staticmethod
    def _to_entity_record(doc: QubitDocument | CouplingDocument) -> EntityRecordDict:
        return {
            "qid": doc.qid,
            "chip_id": doc.chip_id,
            "status": doc.status,
            "data": doc.data,
            "note": doc.note.model_dump(mode="json"),
            "metric_notes": {k: v.model_dump(mode="json") for k, v in doc.metric_notes.items()},
        }

    def list_summary_by_project(self, project_id: str) -> list[ChipSummaryDict]:
        """List chips with summary info only (no qubit/coupling data).

        Uses MongoDB aggregation for efficient batch count retrieval.
        Optimized to use 3 queries instead of 1 + N*2 queries.

        Parameters
        ----------
        project_id : str
            The project identifier

        Returns
        -------
        list[ChipSummaryDict]
            List of chip summary dictionaries

        """
        docs = list(ChipDocument.find({"project_id": project_id}).run())
        if not docs:
            return []

        # Batch fetch counts for all chips (2 queries instead of N*2)
        chip_ids = [doc.chip_id for doc in docs]
        qubit_counts, coupling_counts = self._get_counts_by_chip_ids(project_id, chip_ids)

        return [self._to_summary(doc, qubit_counts, coupling_counts) for doc in docs]

    def find_summary_by_id(self, project_id: str, chip_id: str) -> ChipSummaryDict | None:
        """Find chip summary by ID (no qubit/coupling data).

        Uses batch count retrieval for consistency with list_summary_by_project.

        Parameters
        ----------
        project_id : str
            The project identifier
        chip_id : str
            The chip identifier

        Returns
        -------
        ChipSummaryDict | None
            Chip summary dictionary or None

        """
        doc = ChipDocument.find_one({"project_id": project_id, "chip_id": chip_id}).run()
        if doc is None:
            return None

        # Use batch method for consistency (still 2 count queries, but reuses logic)
        qubit_counts, coupling_counts = self._get_counts_by_chip_ids(project_id, [chip_id])
        return self._to_summary(doc, qubit_counts, coupling_counts)

    def list_qubits(
        self,
        project_id: str,
        chip_id: str,
        limit: int = 50,
        offset: int = 0,
        qids: list[str] | None = None,
    ) -> tuple[list[EntityRecordDict], int]:
        """List qubits from QubitDocument collection with pagination.

        Parameters
        ----------
        project_id : str
            The project identifier
        chip_id : str
            The chip identifier
        limit : int
            Maximum number of qubits
        offset : int
            Number to skip
        qids : list[str] | None
            Optional specific qubit IDs

        Returns
        -------
        tuple[list[EntityRecordDict], int]
            List of qubit dicts and total count

        """
        query: dict[str, Any] = {"project_id": project_id, "chip_id": chip_id}
        if qids is not None and len(qids) > 0:
            query["qid"] = {"$in": qids}

        total = QubitDocument.find(query).count()
        docs = list(QubitDocument.find(query).skip(offset).limit(limit).run())
        return [self._to_entity_record(doc) for doc in docs], total

    def find_qubit(self, project_id: str, chip_id: str, qid: str) -> EntityRecordDict | None:
        """Find a single qubit from QubitDocument collection.

        Parameters
        ----------
        project_id : str
            The project identifier
        chip_id : str
            The chip identifier
        qid : str
            The qubit identifier

        Returns
        -------
        EntityRecordDict | None
            Qubit data or None

        """
        doc = QubitDocument.find_one(
            {"project_id": project_id, "chip_id": chip_id, "qid": qid}
        ).run()
        if doc is None:
            return None
        return self._to_entity_record(doc)

    def list_couplings(
        self,
        project_id: str,
        chip_id: str,
        limit: int = 100,
        offset: int = 0,
    ) -> tuple[list[EntityRecordDict], int]:
        """List couplings from CouplingDocument collection with pagination.

        Parameters
        ----------
        project_id : str
            The project identifier
        chip_id : str
            The chip identifier
        limit : int
            Maximum number of couplings
        offset : int
            Number to skip

        Returns
        -------
        tuple[list[EntityRecordDict], int]
            List of coupling dicts and total count

        """
        query: dict[str, Any] = {"project_id": project_id, "chip_id": chip_id}

        total = CouplingDocument.find(query).count()
        docs = list(CouplingDocument.find(query).skip(offset).limit(limit).run())
        return [self._to_entity_record(doc) for doc in docs], total

    def find_coupling(
        self, project_id: str, chip_id: str, coupling_id: str
    ) -> EntityRecordDict | None:
        """Find a single coupling from CouplingDocument collection.

        Parameters
        ----------
        project_id : str
            The project identifier
        chip_id : str
            The chip identifier
        coupling_id : str
            The coupling identifier

        Returns
        -------
        EntityRecordDict | None
            Coupling data or None

        """
        doc = CouplingDocument.find_one(
            {"project_id": project_id, "chip_id": chip_id, "qid": coupling_id}
        ).run()
        if doc is None:
            return None
        return self._to_entity_record(doc)

    def aggregate_metrics_summary(
        self,
        project_id: str,
        chip_id: str,
        metric_keys: list[str] | None = None,
        target_units: Mapping[str, Unit | None] | None = None,
        expected_units: Mapping[str, str] | None = None,
    ) -> ChipMetricsSummaryDict | None:
        """Aggregate metrics summary using MongoDB pipeline.

        Each metric is averaged per stored unit in MongoDB over finite values only, and the
        per-unit means are converted to the metric's target unit, if any, and pooled in
        Python, so qubits recorded in different units average correctly.

        Parameters
        ----------
        project_id : str
            The project identifier
        chip_id : str
            The chip identifier
        metric_keys : list[str] | None
            List of metric keys to aggregate (from metrics.yaml).
            If None, returns only counts.
        target_units : Mapping[str, Unit | None] | None
            Optional unit per metric to convert stored values to before averaging
        expected_units : Mapping[str, str] | None
            Declared unit per metric; without a target unit, values recorded in an
            incompatible unit are left out of the average

        Returns
        -------
        ChipMetricsSummaryDict | None
            Aggregated metrics or None

        """
        # Check if chip exists first
        chip = ChipDocument.find_one({"project_id": project_id, "chip_id": chip_id}).run()
        if chip is None:
            return None

        want_metrics = metric_keys is not None and len(metric_keys) > 0
        # One aggregation reads the chip's qubits once for both the count and the averages.
        facets: dict[str, list[dict[str, Any]]] = {
            "count": [{"$group": {"_id": None, "qubit_count": {"$sum": 1}}}]
        }
        if want_metrics:
            facets["metrics"] = self._metric_average_stages(metric_keys or [])
        pipeline: list[dict[str, Any]] = [
            {"$match": {"project_id": project_id, "chip_id": chip_id}},
            {"$facet": facets},
        ]
        results = list(QubitDocument.aggregate(pipeline).run())
        facet = results[0] if results else {}
        counts = facet.get("count") or []
        # MongoDB emits no group for a chip without qubits; treat a zero count the same.
        if not counts or not counts[0].get("qubit_count"):
            return {"qubit_count": 0, "averages": {}}

        averages: dict[str, float | None] = {}
        if want_metrics:
            averages = self._pool_metric_averages(
                facet.get("metrics") or [],
                metric_keys or [],
                target_units or {},
                expected_units or {},
            )

        return {"qubit_count": counts[0]["qubit_count"], "averages": averages}

    @staticmethod
    def _metric_average_stages(metric_keys: list[str]) -> list[dict[str, Any]]:
        """Stages after the chip match that average each metric per stored unit."""
        return [
            {"$project": {"metrics": {"$objectToArray": "$data"}}},
            {"$unwind": "$metrics"},
            {"$match": {"metrics.k": {"$in": metric_keys}}},
            FINITE_METRIC_VALUE_STAGE,
            {
                "$group": {
                    "_id": {"metric": "$metrics.k", "unit": "$metrics.v.unit"},
                    "count": {"$sum": 1},
                    "value": {"$avg": "$metrics.v.value"},
                }
            },
        ]

    @staticmethod
    def _pool_metric_averages(
        unit_means: list[dict[str, Any]],
        metric_keys: list[str],
        target_units: Mapping[str, Unit | None],
        expected_units: Mapping[str, str],
    ) -> dict[str, float | None]:
        """Average each metric over qubits after converting every stored unit to its target."""
        buckets: dict[str, list[tuple[int, float, float | None]]] = {}
        for doc in unit_means:
            metric = doc["_id"]["metric"]
            mean = metric_value_in_unit(
                doc.get("value"),
                doc["_id"].get("unit"),
                target_units.get(metric),
                expected_unit=expected_units.get(metric),
            )
            if mean is not None:
                buckets.setdefault(metric, []).append((int(doc["count"]), mean, None))
        pooled = {
            metric: merge_unit_average_buckets(metric_buckets)[0]
            for metric, metric_buckets in buckets.items()
        }
        # $avg returns null for a metric no qubit has, so keep reporting such metrics as None.
        return {key: pooled.get(key) for key in metric_keys}

    def aggregate_metric_heatmap(
        self,
        project_id: str,
        chip_id: str,
        metric: str,
        is_coupling: bool = False,
        target_unit: Unit | None = None,
        expected_unit: str | None = None,
    ) -> MetricHeatmapDict | None:
        """Aggregate heatmap data for a single metric.

        Parameters
        ----------
        project_id : str
            The project identifier
        chip_id : str
            The chip identifier
        metric : str
            The metric name
        is_coupling : bool
            Whether to query coupling or qubit collection
        target_unit : Unit | None
            Optional unit to convert every stored value to; it is then the returned unit
        expected_unit : str | None
            The metric's declared unit; without a target unit, a value recorded in an
            incompatible unit is reported as ``None``

        Returns
        -------
        MetricHeatmapDict | None
            Heatmap data with values and unit

        """
        # Check if chip exists first
        chip = ChipDocument.find_one({"project_id": project_id, "chip_id": chip_id}).run()
        if chip is None:
            return None

        collection = CouplingDocument if is_coupling else QubitDocument

        pipeline = [
            {"$match": {"project_id": project_id, "chip_id": chip_id}},
            {
                "$project": {
                    "qid": 1,
                    "value": f"$data.{metric}.value",
                    "unit": f"$data.{metric}.unit",
                }
            },
        ]

        results = list(collection.aggregate(pipeline).run())

        values: dict[str, float | None] = {}
        unit: str | None = None

        for r in results:
            qid = r.get("qid")
            if qid:
                values[qid] = metric_value_in_unit(
                    r.get("value"), r.get("unit"), target_unit, expected_unit=expected_unit
                )
                if unit is None and r.get("unit"):
                    unit = cast("str", r.get("unit"))

        if target_unit is not None:
            unit = target_unit.value
        return {"values": values, "unit": unit}

    def get_qubit_ids(self, project_id: str, chip_id: str) -> list[str]:
        """Get all qubit IDs for a chip from QubitDocument collection.

        Parameters
        ----------
        project_id : str
            The project identifier
        chip_id : str
            The chip identifier

        Returns
        -------
        list[str]
            List of qubit IDs

        """
        pipeline = [
            {"$match": {"project_id": project_id, "chip_id": chip_id}},
            {"$project": {"qid": 1}},
        ]
        results = list(QubitDocument.aggregate(pipeline).run())
        return [r["qid"] for r in results if r.get("qid")]

    def get_coupling_ids(self, project_id: str, chip_id: str) -> list[str]:
        """Get all coupling IDs for a chip from CouplingDocument collection.

        Parameters
        ----------
        project_id : str
            The project identifier
        chip_id : str
            The chip identifier

        Returns
        -------
        list[str]
            List of coupling IDs

        """
        pipeline = [
            {"$match": {"project_id": project_id, "chip_id": chip_id}},
            {"$project": {"qid": 1}},
        ]
        results = list(CouplingDocument.aggregate(pipeline).run())
        return [r["qid"] for r in results if r.get("qid")]

    def get_qubits_by_ids(
        self, project_id: str, chip_id: str, qids: list[str]
    ) -> dict[str, EntityBriefDict]:
        """Get multiple qubits by their IDs.

        Parameters
        ----------
        project_id : str
            The project identifier
        chip_id : str
            The chip identifier
        qids : list[str]
            List of qubit IDs to fetch

        Returns
        -------
        dict[str, EntityBriefDict]
            Map of qubit ID to qubit data

        """
        docs = list(
            QubitDocument.find(
                {"project_id": project_id, "chip_id": chip_id, "qid": {"$in": qids}}
            ).run()
        )
        return {doc.qid: self._to_entity_brief(doc) for doc in docs}

    def get_couplings_by_ids(
        self, project_id: str, chip_id: str, coupling_ids: list[str]
    ) -> dict[str, EntityBriefDict]:
        """Get multiple couplings by their IDs.

        Parameters
        ----------
        project_id : str
            The project identifier
        chip_id : str
            The chip identifier
        coupling_ids : list[str]
            List of coupling IDs to fetch

        Returns
        -------
        dict[str, EntityBriefDict]
            Map of coupling ID to coupling data

        """
        docs = list(
            CouplingDocument.find(
                {"project_id": project_id, "chip_id": chip_id, "qid": {"$in": coupling_ids}}
            ).run()
        )
        return {doc.qid: self._to_entity_brief(doc) for doc in docs}

    # Entity model methods for metrics extraction

    def get_all_qubit_models(
        self, project_id: str, chip_id: str, username: str | None = None
    ) -> dict[str, QubitDocument]:
        """Get all qubit documents as a dict keyed by qubit ID.

        Returns documents that can be used directly with _extract_latest_metrics
        since QubitDocument has a .data attribute.

        Parameters
        ----------
        project_id : str
            The project identifier
        chip_id : str
            The chip identifier

        Returns
        -------
        dict[str, QubitDocument]
            Map of qubit ID to QubitDocument

        """
        # ``username`` is retained for source compatibility. Calibration state is
        # shared by all members of the project.
        _ = username
        query = {"project_id": project_id, "chip_id": chip_id}
        docs = list(QubitDocument.find(query).run())
        return {doc.qid: doc for doc in docs}

    def get_all_coupling_models(
        self, project_id: str, chip_id: str, username: str | None = None
    ) -> dict[str, CouplingDocument]:
        """Get all coupling documents as a dict keyed by coupling ID.

        Returns documents that can be used directly with _extract_latest_metrics
        since CouplingDocument has a .data attribute.

        Parameters
        ----------
        project_id : str
            The project identifier
        chip_id : str
            The chip identifier

        Returns
        -------
        dict[str, CouplingDocument]
            Map of coupling ID to CouplingDocument

        """
        _ = username
        query = {"project_id": project_id, "chip_id": chip_id}
        docs = list(CouplingDocument.find(query).run())
        return {doc.qid: doc for doc in docs}

    def get_qubit_count(self, project_id: str, chip_id: str) -> int:
        """Get the number of qubits for a chip.

        Parameters
        ----------
        project_id : str
            The project identifier
        chip_id : str
            The chip identifier

        Returns
        -------
        int
            Number of qubits

        """
        count: int = QubitDocument.find({"project_id": project_id, "chip_id": chip_id}).count()
        return count

    def get_coupling_count(self, project_id: str, chip_id: str) -> int:
        """Get the number of couplings for a chip.

        Parameters
        ----------
        project_id : str
            The project identifier
        chip_id : str
            The chip identifier

        Returns
        -------
        int
            Number of couplings

        """
        count: int = CouplingDocument.find({"project_id": project_id, "chip_id": chip_id}).count()
        return count

    # Historical data methods (using QubitHistoryDocument/CouplingHistoryDocument)

    def get_historical_qubit_ids(
        self, project_id: str, chip_id: str, recorded_date: str
    ) -> list[str]:
        """Get all qubit IDs for a chip at a specific historical date.

        Parameters
        ----------
        project_id : str
            The project identifier
        chip_id : str
            The chip identifier
        recorded_date : str
            The date in YYYYMMDD format

        Returns
        -------
        list[str]
            List of qubit IDs

        """
        pipeline = [
            {
                "$match": {
                    "project_id": project_id,
                    "chip_id": chip_id,
                    "recorded_date": recorded_date,
                }
            },
            {"$project": {"qid": 1}},
        ]
        results = list(QubitHistoryDocument.aggregate(pipeline).run())
        return [r["qid"] for r in results if r.get("qid")]

    def get_historical_coupling_ids(
        self, project_id: str, chip_id: str, recorded_date: str
    ) -> list[str]:
        """Get all coupling IDs for a chip at a specific historical date.

        Parameters
        ----------
        project_id : str
            The project identifier
        chip_id : str
            The chip identifier
        recorded_date : str
            The date in YYYYMMDD format

        Returns
        -------
        list[str]
            List of coupling IDs

        """
        pipeline = [
            {
                "$match": {
                    "project_id": project_id,
                    "chip_id": chip_id,
                    "recorded_date": recorded_date,
                }
            },
            {"$project": {"qid": 1}},
        ]
        results = list(CouplingHistoryDocument.aggregate(pipeline).run())
        return [r["qid"] for r in results if r.get("qid")]
