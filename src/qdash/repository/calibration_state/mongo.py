"""MongoDB implementation of the calibration state store.

Each write is one ``find_one_and_update`` on the qubit or coupling document with field-level
``$set`` / ``$unset`` of ``data.<name>`` and the editor metadata, never a whole-document
save, so it cannot overwrite a concurrent change to another parameter, the status, or the
notes of the same document. The document returned as it was before the update is the
write's atomic record of the values it replaced.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import bson
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError
from typing_extensions import override

from qdash.common.utils.datetime import now
from qdash.datamodel.coupling import CouplingModel
from qdash.datamodel.qubit import QubitModel
from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.hardware.coupling import CouplingDocument
from qdash.dbmodel.hardware.qubit import QubitDocument
from qdash.repository._calib_target import calib_target_query
from qdash.repository.calibration_state._atomic import (
    AtomicCalibrationStateStore,
    Attribution,
    StoredTarget,
    TargetState,
)
from qdash.repository.calibration_state.validation import (
    check_bulk_read,
    check_parameter_name,
    check_target,
)
from qdash.repository.daily_history import (
    create_coupling_history_at_revision,
    create_qubit_history_at_revision,
)
from qdash.repository.lookups import user_id_for_username

if TYPE_CHECKING:
    from collections.abc import Hashable, Mapping, Sequence

    from qdash.repository.calibration_state.types import (
        CalibrationTarget,
        CalibrationTargetType,
        StoredParameter,
    )
    from qdash.repository.daily_history import SnapshotSource


def _document(target_type: str) -> type[QubitDocument] | type[CouplingDocument]:
    return QubitDocument if target_type == "qubit" else CouplingDocument


@dataclass(frozen=True)
class _DocumentKey:
    """A stored qubit or coupling document: its target type and ``_id``."""

    target_type: str
    document_id: Any


_STATE_PROJECTION = {
    "data": 1,
    "data_revision": 1,
    "data_revisions": 1,
    "data_unsettled": 1,
    "username": 1,
    "user_id": 1,
}
# A document stored without a creation time orders before every other one.
_UNKNOWN_CREATION = datetime(1970, 1, 1, tzinfo=UTC)


def _condition(parameter: StoredParameter) -> dict[str, Any]:
    """A query matching exactly ``parameter`` as stored.

    ``$exists`` keeps a stored null distinct from an absent field, which ``$eq`` alone would
    also match, and a scalar or mapping never matches an array that merely contains it.
    """
    if not parameter.present:
        return {"$exists": False}
    condition: dict[str, Any] = {"$exists": True, "$eq": parameter.value}
    if not isinstance(parameter.value, list):
        condition["$not"] = {"$type": "array"}
    return condition


def _revision_condition(revision: int) -> Any:
    """A query matching a ``data_revisions`` entry of ``revision``; 0 means none recorded."""
    return revision or {"$exists": False}


def _state(row: Mapping[str, Any]) -> TargetState:
    data = row.get("data")
    revisions = row.get("data_revisions")
    unsettled = row.get("data_unsettled")
    return TargetState(
        data=dict(data) if isinstance(data, dict) else {},
        revision=int(row.get("data_revision") or 0),
        revisions=dict(revisions) if isinstance(revisions, dict) else {},
        unsettled=dict(unsettled) if isinstance(unsettled, dict) else {},
        username=row.get("username"),
        user_id=row.get("user_id"),
    )


class MongoCalibrationStateStore(AtomicCalibrationStateStore):
    """Reads and atomically writes ``qubit.data`` and ``coupling.data`` in MongoDB."""

    @override
    def read_parameters(
        self, target: CalibrationTarget, names: Sequence[str] | None = None
    ) -> dict[str, Any] | None:
        """The stored parameters (only ``names`` when given), or None when the target is absent."""
        check_target(target)
        if target.project_id is None:
            raise ValueError("Only a calibration target in a project can be read")
        if names is None:
            projection: dict[str, int] = {"data": 1}
        elif names:
            projection = {f"data.{check_parameter_name(name)}": 1 for name in names}
        else:
            # An empty projection would return the whole document.
            projection = {"_id": 1}
        row = (
            _document(target.target_type)
            .get_collection()
            .find_one(
                {"project_id": target.project_id, "chip_id": target.chip_id, "qid": target.qid},
                projection,
            )
        )
        if row is None:
            return None
        data = row.get("data")
        return dict(data) if isinstance(data, dict) else {}

    @override
    def read_many_parameters_with_revisions(
        self,
        *,
        project_id: str,
        chip_id: str,
        target_type: CalibrationTargetType,
        qids: Sequence[str],
        names: Sequence[str] | None = None,
    ) -> dict[str, tuple[dict[str, Any], dict[str, int]]]:
        """``read_parameters_with_revisions`` of every target in ``qids``, in one query.

        Only the requested ``data.<name>`` and ``data_revisions.<name>`` fields leave MongoDB
        (``data`` and ``data_revisions`` without ``names``; the qid alone for no name). A
        qid without a document is left out, and no query is made for no qid.
        """
        unique = check_bulk_read(project_id, chip_id, target_type, qids, names)
        projection: dict[str, int] = {"qid": 1}
        if names is None:
            projection |= {"data": 1, "data_revisions": 1}
        else:
            for name in names:
                projection |= {f"data.{name}": 1, f"data_revisions.{name}": 1}
        if not unique:
            return {}
        rows = (
            _document(target_type)
            .get_collection()
            .find(
                {"project_id": project_id, "chip_id": chip_id, "qid": {"$in": unique}}, projection
            )
        )
        found: dict[str, tuple[dict[str, Any], dict[str, int]]] = {}
        for row in rows:
            qid = row.get("qid")
            # The first document of a qid, as a single read's ``find_one`` returns it.
            if not isinstance(qid, str) or qid in found:
                continue
            data = row.get("data")
            stored = dict(data) if isinstance(data, dict) else {}
            revisions = row.get("data_revisions")
            known = revisions if isinstance(revisions, dict) else {}
            found[qid] = (stored, {name: known.get(name, 0) for name in stored})
        return found

    @override
    def _find(self, target: CalibrationTarget, username: str) -> StoredTarget | None:
        row = (
            _document(target.target_type)
            .get_collection()
            .find_one(
                calib_target_query(
                    project_id=target.project_id,
                    username=username,
                    qid=target.qid,
                    chip_id=target.chip_id,
                ),
                {**_STATE_PROJECTION, "project_id": 1, "system_info.created_at": 1},
            )
        )
        if row is None:
            return None
        system_info = row.get("system_info")
        created_at = system_info.get("created_at") if isinstance(system_info, dict) else None
        return StoredTarget(
            key=_DocumentKey(target.target_type, row["_id"]),
            project_id=row.get("project_id"),
            document_id=str(row["_id"]),
            created_at=created_at if isinstance(created_at, datetime) else _UNKNOWN_CREATION,
            state=_state(row),
        )

    @override
    def _load(self, key: Hashable) -> TargetState | None:
        if not isinstance(key, _DocumentKey):
            raise TypeError(f"Not a calibration document key: {key!r}")
        row = (
            _document(key.target_type)
            .get_collection()
            .find_one({"_id": key.document_id}, _STATE_PROJECTION)
        )
        return _state(row) if row is not None else None

    @override
    def _update(
        self,
        key: Hashable,
        *,
        conditions: Mapping[str, StoredParameter],
        revisions: Mapping[str, int],
        set_values: Mapping[str, Any],
        unset_names: Sequence[str],
        attribution: Attribution | None,
        restored_revisions: Mapping[str, int] | None = None,
        unsettled_conditions: Mapping[str, StoredParameter] | None = None,
        unsettled: Mapping[str, dict[str, Any] | None] | None = None,
    ) -> TargetState | None:
        if not isinstance(key, _DocumentKey):
            raise TypeError(f"Not a calibration document key: {key!r}")
        query: dict[str, Any] = {"_id": key.document_id}
        query.update({f"data.{name}": _condition(value) for name, value in conditions.items()})
        query.update(
            {
                f"data_revisions.{name}": _revision_condition(revision)
                for name, revision in revisions.items()
            }
        )
        query.update(
            {
                f"data_unsettled.{name}": _condition(record)
                for name, record in (unsettled_conditions or {}).items()
            }
        )
        fields: dict[str, Any] = {f"data.{name}": value for name, value in set_values.items()}
        if attribution is not None:
            fields.update(
                {
                    "username": attribution.username,
                    "user_id": attribution.user_id,
                    "system_info.updated_at": now(),
                }
            )
        removed: dict[str, Any] = {f"data.{name}": "" for name in unset_names}
        increments: dict[str, int] = {"data_revision": 1} if set_values or unset_names else {}
        restored = restored_revisions or {}
        for name in [*set_values, *unset_names]:
            if name not in restored:
                increments[f"data_revisions.{name}"] = 1
            elif restored[name]:
                fields[f"data_revisions.{name}"] = restored[name]
            else:
                removed[f"data_revisions.{name}"] = ""
        for name, record in (unsettled or {}).items():
            if record is None:
                removed[f"data_unsettled.{name}"] = ""
            else:
                fields[f"data_unsettled.{name}"] = record
        update: dict[str, Any] = {}
        if increments:
            update["$inc"] = increments
        if fields:
            update["$set"] = fields
        if removed:
            update["$unset"] = removed
        row = (
            _document(key.target_type)
            .get_collection()
            .find_one_and_update(
                query, update, projection=_STATE_PROJECTION, return_document=ReturnDocument.BEFORE
            )
        )
        return _state(row) if row is not None else None

    @override
    def _insert(
        self,
        target: CalibrationTarget,
        data: dict[str, Any],
        attribution: Attribution,
        unsettled: dict[str, dict[str, Any]],
    ) -> StoredTarget | None:
        if target.project_id is None:
            raise ValueError("Only a calibration target in a project can be created")
        document = _document(target.target_type)(
            project_id=target.project_id,
            user_id=attribution.user_id,
            username=attribution.username,
            chip_id=target.chip_id,
            qid=target.qid,
            status="active",
            data=data,
            data_revision=1,
            data_revisions=dict.fromkeys(data, 1),
            data_unsettled=unsettled,
            system_info=SystemInfoModel(),
        )
        try:
            document.insert()
        except DuplicateKeyError:
            return None
        return StoredTarget(
            key=_DocumentKey(target.target_type, document.id),
            project_id=document.project_id,
            document_id=str(document.id),
            created_at=document.system_info.created_at,
            state=TargetState(
                data=dict(data),
                revision=1,
                revisions=dict.fromkeys(data, 1),
                unsettled=dict(unsettled),
                username=attribution.username,
                user_id=attribution.user_id,
            ),
        )

    @override
    def _record_history(
        self,
        target: CalibrationTarget,
        project_id: str | None,
        data: dict[str, Any],
        attribution: Attribution,
        source: SnapshotSource,
    ) -> None:
        if target.target_type == "qubit":
            create_qubit_history_at_revision(
                QubitModel(
                    project_id=project_id,
                    user_id=attribution.user_id,
                    qid=target.qid,
                    chip_id=target.chip_id,
                    data=data,
                    username=attribution.username,
                ),
                source=source,
            )
        else:
            create_coupling_history_at_revision(
                CouplingModel(
                    project_id=project_id,
                    user_id=attribution.user_id,
                    qid=target.qid,
                    chip_id=target.chip_id,
                    data=data,
                    username=attribution.username,
                ),
                source=source,
            )

    @override
    def _user_id(self, username: str) -> str | None:
        return user_id_for_username(username)

    @override
    def _normalize(self, value: Any) -> Any:
        # A BSON round trip with the collection's codec options yields what a read returns,
        # such as datetimes truncated to milliseconds.
        stored = QubitDocument.get_collection().codec_options
        options = bson.CodecOptions(tz_aware=stored.tz_aware, tzinfo=stored.tzinfo)
        encoded = bson.encode({"value": value}, codec_options=options)
        return bson.decode(encoded, codec_options=options)["value"]
