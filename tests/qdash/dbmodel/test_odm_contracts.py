"""Persistence contracts of the ODM behind ``qdash.dbmodel.odm``.

The rest of the code relies on these behaviours of the document mapper: how fields are
stored in BSON, which indexes ``init_odm`` creates, and what each query and write call
returns. They hold for the current backend and must keep holding, unchanged, for any
replacement. Every test reads the raw MongoDB document where storage shape matters, so a
backend that only round-trips its own values does not pass.
"""

import enum
import uuid
from collections import OrderedDict
from datetime import UTC, date, datetime, time, timedelta, timezone
from decimal import Decimal
from typing import Any

import pytest
from bson import Binary, Decimal128, ObjectId
from pydantic import BaseModel, Field, RootModel, ValidationError
from pymongo import IndexModel
from pymongo.database import Database
from pymongo.errors import DuplicateKeyError

from qdash.api.schemas.task_result import TimeSeriesProjection
from qdash.datamodel.dashboard import DashboardPanelModel, PanelLayoutModel
from qdash.datamodel.system_info import SystemInfoModel
from qdash.datamodel.user import SystemRole
from qdash.dbmodel.calibration_pipeline_plan import CalibrationPipelinePlanDocument
from qdash.dbmodel.cryostat import CryostatDocument
from qdash.dbmodel.dashboard import DashboardDocument
from qdash.dbmodel.document_models import document_models
from qdash.dbmodel.execution_history import ExecutionHistoryDocument
from qdash.dbmodel.odm import (
    Document,
    DocumentNotFound,
    SortDirection,
    encode_bson,
    init_odm,
)
from qdash.dbmodel.task_result_history import TaskResultHistoryDocument
from qdash.dbmodel.user import UserDocument
from qdash.repository.execution_history import ExecutionStartRow

JST = timezone(timedelta(hours=9))


def _raw(db: Database[Any], model: type[Document], doc_id: Any) -> dict[str, Any]:
    stored = db[model.Settings.name].find_one({"_id": doc_id})
    assert stored is not None
    return stored


def _cryostat(cryo_id: str, *, project_id: str = "p1", **fields: Any) -> CryostatDocument:
    return CryostatDocument(project_id=project_id, cryo_id=cryo_id, **fields)


def _execution(execution_id: str, **fields: Any) -> ExecutionHistoryDocument:
    values: dict[str, Any] = {
        "project_id": "p1",
        "username": "alice",
        "name": "run",
        "execution_id": execution_id,
        "calib_data_path": "/calib",
        "note": {},
        "status": "completed",
        "tags": [],
        "chip_id": "chip-1",
        "message": "",
        "system_info": SystemInfoModel(),
    }
    values.update(fields)
    return ExecutionHistoryDocument(**values)


def _user(username: str, **fields: Any) -> UserDocument:
    values: dict[str, Any] = {
        "username": username,
        "hashed_password": "hash",
        "access_token": f"token-{username}",
        "system_info": SystemInfoModel(),
    }
    values.update(fields)
    return UserDocument(**values)


_MODELS = {model.__name__: model for model in document_models()}

# The index options the in-memory test database keeps (``_patched_create_indexes`` in
# tests/conftest.py). Text-index options such as ``default_language`` are not compared.
_COMPARED_INDEX_OPTIONS = ("unique", "sparse", "partialFilterExpression", "expireAfterSeconds")

# Declared indexes that init_odm never creates, as Bunnet never did. A model's indexes are
# keyed by their sorted field names, so of two indexes over the same fields (in any order or
# direction) only the last declared one is created. Two of the dropped indexes are unique.
_SHADOWED_INDEXES: dict[str, list[tuple[str, int]]] = {
    "ChipHistoryDocument": [("project_id", 1), ("chip_id", 1), ("recorded_date", 1)],
    "TargetNoteDocument": [
        ("project_id", 1),
        ("chip_id", 1),
        ("target_type", 1),
        ("target_id", 1),
        ("scope_key", 1),
    ],
    "ParameterVersionDocument": [
        ("project_id", 1),
        ("chip_id", 1),
        ("parameter_name", 1),
        ("qid", 1),
        ("version", -1),
    ],
}


def _declared_indexes(model: type[Document]) -> list[dict[str, Any]]:
    """The declared indexes as ``{"key": [...], **options}``, comparable to index_information."""
    declared: list[dict[str, Any]] = []
    for index in model.Settings.indexes:
        if isinstance(index, IndexModel):
            spec = dict(index.document)
            spec["key"] = list(spec["key"].items())
        else:
            spec = {"key": list(index)}
        declared.append(spec)
    return declared


def _index_problems(model: type[Document], specs: list[dict[str, Any]]) -> list[str]:
    created = list(model.get_collection().index_information().values())
    problems: list[str] = []
    for spec in specs:
        matches = [index for index in created if index["key"] == spec["key"]]
        if not matches:
            problems.append(f"missing {spec['key']}")
            continue
        problems.extend(
            f"{spec['key']} has {option}={matches[0].get(option)!r}"
            for option in _COMPARED_INDEX_OPTIONS
            if matches[0].get(option) != spec.get(option)
        )
    return problems


# Registration and indexes


def test_document_models_have_unique_collection_names() -> None:
    names = [model.Settings.name for model in document_models()]

    assert len(names) == len(set(names))


@pytest.mark.parametrize("model", document_models(), ids=lambda model: model.__name__)
def test_init_odm_binds_every_model_and_creates_its_declared_indexes(
    init_db: Database[Any], model: type[Document]
) -> None:
    collection = model.get_collection()
    assert isinstance(model.Settings.name, str)
    assert collection.name == model.Settings.name
    assert collection.database.name == init_db.name

    shadowed = _SHADOWED_INDEXES.get(model.__name__)
    specs = [spec for spec in _declared_indexes(model) if spec["key"] != shadowed]
    assert _index_problems(model, specs) == []


def test_shadowed_indexes_are_declared_on_their_models() -> None:
    for name, key in _SHADOWED_INDEXES.items():
        assert key in [spec["key"] for spec in _declared_indexes(_MODELS[name])], name


@pytest.mark.xfail(
    strict=True,
    reason=(
        "init_odm drops indexes whose field set repeats an earlier index. Creating them "
        "changes production indexes, so remove this marker deliberately."
    ),
)
@pytest.mark.parametrize("model_name", sorted(_SHADOWED_INDEXES))
def test_shadowed_indexes_are_created(init_db: Database[Any], model_name: str) -> None:
    model = _MODELS[model_name]
    shadowed = [
        spec for spec in _declared_indexes(model) if spec["key"] == _SHADOWED_INDEXES[model_name]
    ]

    assert _index_problems(model, shadowed) == []


def test_init_odm_is_idempotent_and_accepts_any_sequence(init_db: Database[Any]) -> None:
    before = init_db["cryostat"].index_information()

    init_odm(init_db, tuple(document_models()))

    assert init_db["cryostat"].index_information() == before
    _cryostat("c1").insert()
    assert CryostatDocument.find_one({"cryo_id": "c1"}).run() is not None


def test_get_collection_is_the_synchronous_collection_of_the_model(
    init_db: Database[Any],
) -> None:
    collection = CryostatDocument.get_collection()

    assert (collection.database.name, collection.name) == (init_db.name, "cryostat")
    result = collection.insert_one({"project_id": "p1", "cryo_id": "raw"})
    # Synchronous: the write is complete, not awaitable, when the call returns.
    assert result.inserted_id is not None
    assert CryostatDocument.find_one({"cryo_id": "raw"}).run() is not None


def test_unique_index_rejects_a_duplicate_insert(init_db: Database[Any]) -> None:
    _cryostat("c1").insert()

    with pytest.raises(DuplicateKeyError):
        _cryostat("c1").insert()


def test_compound_unique_index_scopes_uniqueness_to_the_key_tuple(init_db: Database[Any]) -> None:
    _cryostat("c1", project_id="p1").insert()
    _cryostat("c1", project_id="p2").insert()

    assert CryostatDocument.find({"cryo_id": "c1"}).count() == 2


def test_partial_unique_index_only_covers_matching_documents(init_db: Database[Any]) -> None:
    users = init_db["user"]
    # Legacy rows without a string user_id are outside the partial filter.
    users.insert_one({"username": "legacy-1", "access_token": "t1", "user_id": None})
    users.insert_one({"username": "legacy-2", "access_token": "t2", "user_id": None})
    _user("alice", user_id="usr_1").insert()

    with pytest.raises(DuplicateKeyError):
        _user("bob", user_id="usr_1").insert()


def test_ttl_index_is_created_with_its_expiry(init_db: Database[Any]) -> None:
    indexes = CalibrationPipelinePlanDocument.get_collection().index_information()

    ttl = [index for index in indexes.values() if index["key"] == [("delete_after", 1)]]
    assert len(ttl) == 1
    assert ttl[0]["expireAfterSeconds"] == 0


# BSON storage and round-trip


def test_insert_assigns_an_object_id_stored_as_underscore_id(init_db: Database[Any]) -> None:
    doc = _cryostat("c1")
    assert doc.id is None

    returned = doc.insert()

    assert returned is doc
    assert isinstance(doc.id, ObjectId)
    raw = _raw(init_db, CryostatDocument, doc.id)
    assert raw["_id"] == doc.id
    assert "id" not in raw
    loaded = CryostatDocument.find_one({"_id": doc.id}).run()
    assert loaded is not None
    assert loaded.id == doc.id


def test_datetimes_are_stored_as_naive_utc_and_loaded_by_field_type(
    init_db: Database[Any],
) -> None:
    started = datetime(2026, 1, 2, 9, 0, tzinfo=JST)
    cryostat = _cryostat("c1", commissioned_at=started)
    execution = _execution("e1", start_at=started)
    cryostat.insert()
    execution.insert()

    expected_naive = datetime(2026, 1, 2, 0, 0)  # noqa: DTZ001
    assert _raw(init_db, CryostatDocument, cryostat.id)["commissioned_at"] == expected_naive
    assert _raw(init_db, ExecutionHistoryDocument, execution.id)["start_at"] == expected_naive

    loaded_cryostat = CryostatDocument.find_one({"_id": cryostat.id}).run()
    loaded_execution = ExecutionHistoryDocument.find_one({"_id": execution.id}).run()
    assert loaded_cryostat is not None
    assert loaded_execution is not None
    # A plain datetime field reads back naive; TimezoneAwareDatetime makes it UTC-aware.
    assert loaded_cryostat.commissioned_at == expected_naive
    assert loaded_cryostat.commissioned_at is not None
    assert loaded_cryostat.commissioned_at.tzinfo is None
    assert loaded_execution.start_at == datetime(2026, 1, 2, 0, 0, tzinfo=UTC)


def test_nested_models_are_stored_as_subdocuments_bypassing_json_serializers(
    init_db: Database[Any],
) -> None:
    created = datetime(2026, 3, 4, 5, 6, 7, tzinfo=UTC)
    doc = _cryostat("c1", system_info=SystemInfoModel(created_at=created, updated_at=created))
    doc.insert()

    raw = _raw(init_db, CryostatDocument, doc.id)

    # SystemInfoModel serializes to ISO strings for JSON; MongoDB keeps BSON datetimes.
    assert raw["system_info"] == {
        "created_at": datetime(2026, 3, 4, 5, 6, 7),  # noqa: DTZ001
        "updated_at": datetime(2026, 3, 4, 5, 6, 7),  # noqa: DTZ001
    }
    assert raw["note"] == {"content": "", "updated_by": "", "updated_at": None}
    loaded = CryostatDocument.find_one({"_id": doc.id}).run()
    assert loaded is not None
    assert isinstance(loaded.system_info, SystemInfoModel)


def test_lists_of_models_dicts_and_literals_round_trip(init_db: Database[Any]) -> None:
    panel = DashboardPanelModel(
        panel_id="panel-1",
        type="markdown",
        layout=PanelLayoutModel(x=0, y=0, w=6, h=2),
        config={"text": "hello", "nested": {"values": [1, 2.5, None]}},
    )
    doc = DashboardDocument(
        project_id="p1", username="alice", name="Board", visibility="project", panels=[panel]
    )
    doc.insert()

    raw = _raw(init_db, DashboardDocument, doc.id)

    assert raw["visibility"] == "project"
    assert raw["panels"] == [
        {
            "panel_id": "panel-1",
            "type": "markdown",
            "title": "",
            "layout": {"x": 0, "y": 0, "w": 6, "h": 2},
            "config": {"text": "hello", "nested": {"values": [1, 2.5, None]}},
        }
    ]
    loaded = DashboardDocument.find_one({"_id": doc.id}).run()
    assert loaded is not None
    assert loaded.panels == [panel]


def test_dict_any_list_and_elapsed_seconds_round_trip(init_db: Database[Any]) -> None:
    note = {"calibration_run_id": "run-1", "extra": {"depth": [1, {"k": "v"}]}}
    doc = _execution("e1", note=note, tags=["a", "b"], elapsed_time=timedelta(seconds=90))
    doc.insert()

    raw = _raw(init_db, ExecutionHistoryDocument, doc.id)

    assert raw["note"] == note
    assert raw["tags"] == ["a", "b"]
    assert raw["elapsed_time"] == 90.0
    loaded = ExecutionHistoryDocument.find_one({"_id": doc.id}).run()
    assert loaded is not None
    assert (loaded.note, loaded.tags, loaded.elapsed_time) == (note, ["a", "b"], 90.0)


def test_enums_are_stored_by_value_and_loaded_as_members(init_db: Database[Any]) -> None:
    doc = _user("alice", system_role=SystemRole.ADMIN)
    doc.insert()

    assert _raw(init_db, UserDocument, doc.id)["system_role"] == "admin"
    loaded = UserDocument.find_one({"system_role": SystemRole.ADMIN}).run()
    assert loaded is not None
    assert loaded.system_role is SystemRole.ADMIN


def test_field_aliases_name_the_stored_key(init_db: Database[Any]) -> None:
    doc = _user("alice", agent_instructions="be brief")
    doc.insert()

    raw = _raw(init_db, UserDocument, doc.id)

    assert raw["copilot_instructions"] == "be brief"
    assert "agent_instructions" not in raw
    loaded = UserDocument.find_one({"copilot_instructions": "be brief"}).run()
    assert loaded is not None
    assert loaded.agent_instructions == "be brief"


def test_none_is_stored_as_null_and_omitted_fields_load_defaults(
    init_db: Database[Any],
) -> None:
    doc = _cryostat("c1")
    doc.insert()
    raw = _raw(init_db, CryostatDocument, doc.id)
    assert "decommissioned_at" in raw
    assert raw["decommissioned_at"] is None

    inserted = init_db["cryostat"].insert_one(
        {"project_id": "p1", "cryo_id": "sparse", "undeclared": {"kept": True}}
    )
    loaded = CryostatDocument.find_one({"_id": inserted.inserted_id}).run()

    assert loaded is not None
    assert loaded.id == inserted.inserted_id
    assert (loaded.status, loaded.commissioned_at, loaded.name) == ("active", None, "")
    assert "undeclared" not in loaded.model_dump()


# Query builder


@pytest.fixture
def cryostats(init_db: Database[Any]) -> list[CryostatDocument]:
    docs = [
        _cryostat("c3", status="active"),
        _cryostat("c1", status="maintenance"),
        _cryostat("c2", status="active"),
        _cryostat("c4", project_id="p2", status="active"),
    ]
    for doc in docs:
        doc.insert()
    return docs


def test_find_sort_skip_limit_and_terminal_calls(cryostats: list[CryostatDocument]) -> None:
    query = CryostatDocument.find({"project_id": "p1"})

    assert [doc.cryo_id for doc in query.sort("cryo_id").run()] == ["c1", "c2", "c3"]
    assert [
        doc.cryo_id
        for doc in CryostatDocument.find({"project_id": "p1"})
        .sort([("cryo_id", SortDirection.DESCENDING)])
        .skip(1)
        .limit(1)
        .to_list()
    ] == ["c2"]
    assert [doc.cryo_id for doc in CryostatDocument.find({}).sort("-cryo_id").limit(2).run()] == [
        "c4",
        "c3",
    ]
    assert CryostatDocument.find({"project_id": "p1"}).count() == 3
    assert CryostatDocument.find({"project_id": "p1"}).exists() is True
    assert CryostatDocument.find({"project_id": "missing"}).exists() is False
    first = CryostatDocument.find({"project_id": "p1"}).sort("cryo_id").first_or_none()
    assert isinstance(first, CryostatDocument)
    assert first.cryo_id == "c1"
    assert CryostatDocument.find({"project_id": "missing"}).first_or_none() is None


def test_find_accepts_sort_skip_and_limit_keywords(cryostats: list[CryostatDocument]) -> None:
    docs = CryostatDocument.find(
        {"project_id": "p1"}, sort=[("cryo_id", SortDirection.ASCENDING)], skip=1, limit=1
    ).run()

    assert [doc.cryo_id for doc in docs] == ["c2"]


def test_find_all_returns_every_document(cryostats: list[CryostatDocument]) -> None:
    assert len(CryostatDocument.find_all().run()) == 4
    assert len(CryostatDocument.find_all().to_list()) == 4
    assert CryostatDocument.find_all().count() == 4
    assert [doc.cryo_id for doc in CryostatDocument.find_all().sort("cryo_id").skip(3).run()] == [
        "c4"
    ]


def test_find_one_returns_the_model_or_none(cryostats: list[CryostatDocument]) -> None:
    found = CryostatDocument.find_one({"project_id": "p1", "cryo_id": "c2"}).run()

    assert isinstance(found, CryostatDocument)
    assert found.id == cryostats[2].id
    assert CryostatDocument.find_one({"cryo_id": "missing"}).run() is None


def test_find_one_sort_keyword_picks_the_first_match(cryostats: list[CryostatDocument]) -> None:
    newest = CryostatDocument.find_one(
        {"project_id": "p1"}, sort=[("cryo_id", SortDirection.DESCENDING)]
    ).run()
    oldest = CryostatDocument.find_one({"project_id": "p1"}, sort=[("cryo_id", 1)]).run()

    assert newest is not None
    assert oldest is not None
    assert (newest.cryo_id, oldest.cryo_id) == ("c3", "c1")


def test_multiple_filters_are_combined_as_a_conjunction(
    cryostats: list[CryostatDocument],
) -> None:
    many = CryostatDocument.find({"project_id": "p1"}, {"status": "active"}).sort("cryo_id")
    one = CryostatDocument.find_one({"project_id": "p1"}, {"status": "maintenance"}).run()

    assert [doc.cryo_id for doc in many.run()] == ["c2", "c3"]
    assert one is not None
    assert one.cryo_id == "c1"
    assert CryostatDocument.find_one({"project_id": "p2"}, {"status": "maintenance"}).run() is None


def test_project_loads_only_the_projection_model_fields(init_db: Database[Any]) -> None:
    for index, status in enumerate(["completed", "failed"]):
        start_at = datetime(2026, 1, 1 + index, tzinfo=UTC)
        _execution(f"e{index}", status=status, start_at=start_at).insert()

    rows = (
        ExecutionHistoryDocument.find({"project_id": "p1"})
        .sort([("start_at", SortDirection.ASCENDING)])
        .project(ExecutionStartRow)
        .run()
    )

    assert rows == [
        ExecutionStartRow(start_at=datetime(2026, 1, 1), status="completed"),  # noqa: DTZ001
        ExecutionStartRow(start_at=datetime(2026, 1, 2), status="failed"),  # noqa: DTZ001
    ]


def test_project_reads_documents_that_lack_unprojected_required_fields(
    init_db: Database[Any],
) -> None:
    # Task result rows hold many required fields; the time-series projection reads three.
    init_db["task_result_history"].insert_one(
        {
            "project_id": "p1",
            "qid": "0",
            "start_at": datetime(2026, 1, 1),  # noqa: DTZ001
            "output_parameters": {"t1": {"value": 12.5, "unit": "us"}},
        }
    )

    rows = (
        TaskResultHistoryDocument.find({"project_id": "p1"}).project(TimeSeriesProjection).to_list()
    )

    assert len(rows) == 1
    assert isinstance(rows[0], TimeSeriesProjection)
    assert rows[0].qid == "0"
    assert rows[0].output_parameters == {"t1": {"value": 12.5, "unit": "us"}}


class _StatusCount(BaseModel):
    id: str
    count: int


def test_aggregate_returns_raw_rows_or_projection_models(
    cryostats: list[CryostatDocument],
) -> None:
    pipeline: list[dict[str, Any]] = [
        {"$match": {"project_id": "p1"}},
        {"$group": {"_id": "$status", "count": {"$sum": 1}}},
        {"$sort": {"_id": 1}},
    ]

    rows = CryostatDocument.aggregate(pipeline).to_list()
    run_rows = list(CryostatDocument.aggregate(pipeline).run())
    projected = CryostatDocument.aggregate(
        [*pipeline, {"$project": {"_id": 0, "id": "$_id", "count": 1}}],
        projection_model=_StatusCount,
    ).to_list()

    expected = [{"_id": "active", "count": 2}, {"_id": "maintenance", "count": 1}]
    assert rows == expected
    assert run_rows == expected
    assert projected == [
        _StatusCount(id="active", count=2),
        _StatusCount(id="maintenance", count=1),
    ]


def test_find_to_list_validates_only_the_rows_within_its_length(
    init_db: Database[Any],
) -> None:
    _cryostat("a").insert()
    init_db["cryostat"].insert_one({"project_id": "p1", "cryo_id": "z", "status": 123})
    query = {"project_id": "p1"}

    first = CryostatDocument.find(query).sort("cryo_id").to_list(1)

    assert [doc.cryo_id for doc in first] == ["a"]
    with pytest.raises(ValidationError):
        CryostatDocument.find(query).sort("cryo_id").to_list()


def test_projected_aggregate_to_list_validates_only_the_rows_within_its_length(
    init_db: Database[Any],
) -> None:
    init_db["cryostat"].insert_many(
        [
            {"project_id": "p1", "cryo_id": "a", "n": 1},
            {"project_id": "p1", "cryo_id": "z", "n": "not a count"},
        ]
    )
    pipeline: list[dict[str, Any]] = [
        {"$sort": {"cryo_id": 1}},
        {"$project": {"_id": 0, "id": "$cryo_id", "count": "$n"}},
    ]

    first = CryostatDocument.aggregate(pipeline, projection_model=_StatusCount).to_list(1)

    assert first == [_StatusCount(id="a", count=1)]
    with pytest.raises(ValidationError):
        CryostatDocument.aggregate(pipeline, projection_model=_StatusCount).to_list()


def test_model_count_counts_the_whole_collection(cryostats: list[CryostatDocument]) -> None:
    assert CryostatDocument.count() == 4


# Query fast paths and BSON encoding


def _fail_count(*args: Any, **kwargs: Any) -> int:
    raise AssertionError("exists() must not count every match")


def test_exists_stops_at_the_first_match_without_counting(
    cryostats: list[CryostatDocument], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(CryostatDocument.get_collection(), "count_documents", _fail_count)

    assert CryostatDocument.find({"status": "active"}).exists() is True
    assert CryostatDocument.find({"status": "retired"}).exists() is False
    assert CryostatDocument.find_one({"cryo_id": "c4"}).exists() is True
    assert CryostatDocument.find_one({"cryo_id": "missing"}).exists() is False


def _spy_find_limits(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    collection = CryostatDocument.get_collection()
    find = collection.find
    limits: list[int] = []

    def recording_find(*args: Any, **kwargs: Any) -> Any:
        limits.append(kwargs["limit"])
        return find(*args, **kwargs)

    monkeypatch.setattr(collection, "find", recording_find)
    return limits


def test_to_list_length_caps_the_server_side_limit(
    cryostats: list[CryostatDocument], monkeypatch: pytest.MonkeyPatch
) -> None:
    limits = _spy_find_limits(monkeypatch)
    unlimited = CryostatDocument.find({}).sort("cryo_id")
    limited = CryostatDocument.find({}).sort("cryo_id").limit(3)

    assert [doc.cryo_id for doc in unlimited.to_list(2)] == ["c1", "c2"]
    assert [doc.cryo_id for doc in limited.to_list(2)] == ["c1", "c2"]
    assert [doc.cryo_id for doc in limited.to_list(5)] == ["c1", "c2", "c3"]
    assert len(unlimited.to_list()) == 4
    assert limits == [2, 2, 3, 0]
    assert len(unlimited.run()) == 4
    assert len(limited.run()) == 3


def test_to_list_of_zero_length_does_not_query(
    cryostats: list[CryostatDocument], monkeypatch: pytest.MonkeyPatch
) -> None:
    limits = _spy_find_limits(monkeypatch)

    assert CryostatDocument.find({}).to_list(0) == []
    assert limits == []
    with pytest.raises(ValueError, match="islice"):
        CryostatDocument.find({}).to_list(-1)


class _Color(enum.Enum):
    RED = "red"


class _Level(enum.IntEnum):
    LOW = 1


class _Mode(enum.StrEnum):
    FAST = "fast"


class _Point(BaseModel):
    x: float
    label: str = Field(alias="name")


class _Points(RootModel[list[_Point]]):
    pass


def test_encode_bson_stores_values_as_before() -> None:
    run_id = uuid.UUID("12345678-1234-5678-1234-567812345678")
    point = _Point(x=1.5, name="p")
    value = {
        "mode": _Mode.FAST,
        "level": _Level.LOW,
        "color": _Color.RED,
        "flag": True,
        "keys": {_Mode.FAST: 1, 2: "two", "plain": None},
        "ordered": OrderedDict([(3, "three")]),
        "items": [1, "a", (2, date(2026, 1, 2))],
        "point": point,
        "points": _Points([point]),
        "elapsed": timedelta(minutes=1),
        "at": datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC),
        "run_id": run_id,
        "amount": Decimal("1.25"),
    }

    encoded = encode_bson(value)

    assert encoded == {
        "mode": "fast",
        "level": 1,
        "color": "red",
        "flag": True,
        "keys": {_Mode.FAST: 1, "2": "two", "plain": None},
        "ordered": {"3": "three"},
        "items": [1, "a", [2, datetime.combine(date(2026, 1, 2), time.min)]],
        "point": {"x": 1.5, "name": "p"},
        "points": [{"x": 1.5, "name": "p"}],
        "elapsed": 60.0,
        "at": datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC),
        "run_id": Binary.from_uuid(run_id),
        "amount": Decimal128("1.25"),
    }
    assert type(encoded["mode"]) is _Mode
    assert type(encoded["level"]) is _Level
    assert type(encoded["flag"]) is bool
    assert type(next(iter(encoded["keys"]))) is _Mode
    assert type(encoded["ordered"]) is dict


# Writes and atomic mutations


def test_insert_many_inserts_every_document(init_db: Database[Any]) -> None:
    result = CryostatDocument.insert_many([_cryostat("c1"), _cryostat("c2")])

    assert len(result.inserted_ids) == 2
    assert init_db["cryostat"].count_documents({}) == 2


def test_save_inserts_a_new_document_and_assigns_its_id(init_db: Database[Any]) -> None:
    doc = _cryostat("c1")

    doc.save()

    assert isinstance(doc.id, ObjectId)
    assert _raw(init_db, CryostatDocument, doc.id)["cryo_id"] == "c1"


def test_save_sets_declared_fields_and_preserves_undeclared_ones(
    init_db: Database[Any],
) -> None:
    doc = _cryostat("c1", name="Old")
    doc.insert()
    init_db["cryostat"].update_one({"_id": doc.id}, {"$set": {"legacy_field": {"keep": 1}}})

    loaded = CryostatDocument.find_one({"_id": doc.id}).run()
    assert loaded is not None
    loaded.name = "New"
    loaded.decommissioned_at = None
    loaded.save()

    raw = _raw(init_db, CryostatDocument, doc.id)
    assert raw["name"] == "New"
    assert raw["legacy_field"] == {"keep": 1}
    assert raw["decommissioned_at"] is None
    assert init_db["cryostat"].count_documents({}) == 1


def test_save_with_an_unstored_id_upserts_under_that_id(init_db: Database[Any]) -> None:
    doc_id = ObjectId()
    doc = _cryostat("c1", id=doc_id)

    doc.save()

    assert doc.id == doc_id
    assert _raw(init_db, CryostatDocument, doc_id)["cryo_id"] == "c1"
    assert init_db["cryostat"].count_documents({}) == 1


def test_save_reads_the_stored_document_back_into_the_instance(
    init_db: Database[Any],
) -> None:
    doc = _cryostat("c1", commissioned_at=datetime(2026, 1, 2, 9, 0, tzinfo=JST))
    doc.insert()
    assert doc.commissioned_at is not None
    assert doc.commissioned_at.tzinfo is not None

    doc.save()

    assert doc.commissioned_at == datetime(2026, 1, 2, 0, 0)  # noqa: DTZ001


def test_save_raises_duplicate_key_error_on_a_unique_conflict(init_db: Database[Any]) -> None:
    _cryostat("c1").insert()
    duplicate = _cryostat("c1")

    with pytest.raises(DuplicateKeyError):
        duplicate.save()

    assert duplicate.id is None
    assert init_db["cryostat"].count_documents({}) == 1


def test_set_updates_the_stored_fields_and_the_instance(init_db: Database[Any]) -> None:
    doc = _cryostat("c1", name="Old")
    doc.insert()
    init_db["cryostat"].update_one({"_id": doc.id}, {"$set": {"location": "Lab B"}})

    doc.set({"name": "New", "status": "maintenance"})

    raw = _raw(init_db, CryostatDocument, doc.id)
    assert (raw["name"], raw["status"]) == ("New", "maintenance")
    assert (doc.name, doc.status, doc.location) == ("New", "maintenance", "Lab B")


def test_replace_one_is_an_optimistic_lock(init_db: Database[Any]) -> None:
    doc = DashboardDocument(project_id="p1", username="alice", name="Board")
    doc.insert()

    doc.name = "Renamed"
    doc.version = 1
    DashboardDocument.find_one({"_id": doc.id, "version": 0}).replace_one(doc)

    stored = _raw(init_db, DashboardDocument, doc.id)
    assert (stored["name"], stored["version"]) == ("Renamed", 1)

    doc.name = "Lost update"
    doc.version = 2
    with pytest.raises(DocumentNotFound):
        DashboardDocument.find_one({"_id": doc.id, "version": 0}).replace_one(doc)
    assert _raw(init_db, DashboardDocument, doc.id)["name"] == "Renamed"


def test_update_one_and_update_many_apply_raw_update_documents(
    init_db: Database[Any], cryostats: list[CryostatDocument]
) -> None:
    one = (
        CryostatDocument.find_one({"cryo_id": "c1"})
        .update_one({"$set": {"status": "decommissioned"}})
        .run()
    )
    many = (
        CryostatDocument.find({"project_id": "p1", "status": "active"})
        .update_many({"$set": {"location": "Lab B"}})
        .run()
    )
    missing = (
        CryostatDocument.find({"project_id": "missing"})
        .update_many({"$set": {"location": "Nowhere"}})
        .run()
    )

    assert one is not None
    assert one.modified_count == 1
    assert many is not None
    assert many.modified_count == 2
    assert missing is not None
    assert missing.modified_count == 0
    assert _raw(init_db, CryostatDocument, cryostats[1].id)["status"] == "decommissioned"
    assert sorted(doc["cryo_id"] for doc in init_db["cryostat"].find({"location": "Lab B"})) == [
        "c2",
        "c3",
    ]


def test_delete_calls_remove_the_matching_documents(
    init_db: Database[Any], cryostats: list[CryostatDocument]
) -> None:
    cryostats[0].delete()
    deleted = CryostatDocument.find({"cryo_id": "c1"}).delete().run()
    deleted_many = CryostatDocument.find({"project_id": "p2"}).delete_many().run()

    assert deleted is not None
    assert deleted.deleted_count == 1
    assert deleted_many is not None
    assert deleted_many.deleted_count == 1
    assert [doc["cryo_id"] for doc in init_db["cryostat"].find({})] == ["c2"]
