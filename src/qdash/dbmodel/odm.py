"""Synchronous MongoDB document mapper on PyMongo and Pydantic v2.

A ``Document`` subclass names its collection and indexes in a nested ``Settings`` class and
is bound to a database by ``init_odm``. Reads are built with ``find``, ``find_one`` and
``aggregate`` and run by ``run()`` or ``to_list()``; update and delete queries also run on
``run()``, while ``insert``, ``save``, ``replace`` and ``delete`` on a document write at once.

The storage format and call semantics are those of Bunnet, which this module replaced, and
``tests/qdash/dbmodel/test_odm_contracts.py`` pins them.
"""

from __future__ import annotations

import datetime as dt
import decimal
import enum
import functools
import ipaddress
import itertools
import pathlib
import re
import uuid
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from typing import (
    TYPE_CHECKING,
    Annotated,
    Any,
    ClassVar,
    Generic,
    Literal,
    Self,
    TypeVar,
    cast,
    overload,
)

import bson
from bson import ObjectId
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    GetCoreSchemaHandler,
    GetJsonSchemaHandler,
    RootModel,
    SecretBytes,
    SecretStr,
)
from pydantic_core import CoreSchema, Url, core_schema
from pymongo import IndexModel, ReturnDocument

if TYPE_CHECKING:
    from pydantic.json_schema import JsonSchemaValue
    from pymongo.collection import Collection
    from pymongo.cursor import Cursor
    from pymongo.database import Database
    from pymongo.results import DeleteResult, InsertManyResult, UpdateResult

__all__ = ["Document", "DocumentNotFound", "SortDirection", "init_odm"]

ModelT = TypeVar("ModelT")
ProjectionT = TypeVar("ProjectionT")
RowT = TypeVar("RowT")

Filter = Mapping[str, Any]
SortKey = tuple[str, int]
SortSpec = str | SortKey | Sequence[SortKey] | None
Update = Mapping[str, Any] | Sequence[Mapping[str, Any]]


class SortDirection(int, enum.Enum):
    """Sort direction of a query key."""

    ASCENDING = 1
    DESCENDING = -1


class DocumentNotFound(Exception):
    """No stored document matched the filter of a replacement."""


def _validate_object_id(value: Any) -> ObjectId:
    if isinstance(value, ObjectId):
        return value
    if isinstance(value, str | bytes) and ObjectId.is_valid(value):
        return ObjectId(value)
    raise ValueError(f"Invalid ObjectId: {value!r}")


class _ObjectIdSchema:
    """Validates an ``ObjectId`` or its hex string; serializes to a string only in JSON mode."""

    @classmethod
    def __get_pydantic_core_schema__(
        cls, source_type: Any, handler: GetCoreSchemaHandler
    ) -> CoreSchema:
        return core_schema.no_info_plain_validator_function(
            _validate_object_id,
            serialization=core_schema.plain_serializer_function_ser_schema(str, when_used="json"),
        )

    @classmethod
    def __get_pydantic_json_schema__(
        cls, schema: CoreSchema, handler: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        return {"type": "string", "examples": ["5eb7cf5a86d9755df3a6c593"]}


PydanticObjectId = Annotated[ObjectId, _ObjectIdSchema]


# BSON encoding


_BSON_SCALARS = (
    type(None),
    str,
    int,
    float,
    dt.datetime,
    bson.Binary,
    bson.DBRef,
    bson.Decimal128,
    bson.MaxKey,
    bson.MinKey,
    ObjectId,
)

# Exact types checked by identity before any isinstance check; subclasses such as str and
# int Enums still reach ``_BSON_SCALARS`` and are stored as themselves.
_EXACT_BSON_SCALARS = frozenset(
    {
        type(None),
        str,
        int,
        float,
        bool,
        dt.datetime,
        ObjectId,
        bson.Binary,
        bson.DBRef,
        bson.Decimal128,
        bson.MaxKey,
        bson.MinKey,
    }
)

_IP_TYPES = (
    ipaddress.IPv4Address,
    ipaddress.IPv4Interface,
    ipaddress.IPv4Network,
    ipaddress.IPv6Address,
    ipaddress.IPv6Interface,
    ipaddress.IPv6Network,
)

# Checked in order after the BSON scalars, so a str or int Enum is stored as itself.
_CONVERTERS: tuple[tuple[type | tuple[type, ...], Callable[[Any], Any]], ...] = (
    (_IP_TYPES, str),
    (pathlib.PurePath, str),
    ((SecretBytes, SecretStr), lambda secret: secret.get_secret_value()),
    (dt.date, lambda day: dt.datetime.combine(day, dt.time.min)),
    (dt.timedelta, lambda delta: delta.total_seconds()),
    (enum.Enum, lambda member: member.value),
    (bytes, bson.Binary),
    (decimal.Decimal, bson.Decimal128),
    (uuid.UUID, bson.Binary.from_uuid),
    (re.Pattern, bson.Regex.from_native),
    (Url, str),
)


def _model_items(model: BaseModel) -> Iterator[tuple[str, Any]]:
    """The stored name and raw value of each field, including extra fields."""
    fields = type(model).model_fields
    for name, value in model:
        field = fields.get(name)
        yield (field.alias or name) if field is not None else name, value


def encode_bson(value: Any) -> Any:
    """Encode ``value`` for PyMongo.

    Models are encoded field by field under their aliases, bypassing pydantic serializers, so
    datetimes stay BSON datetimes even where a model serializes them to strings for JSON.
    """
    value_type = type(value)
    if value_type in _EXACT_BSON_SCALARS:
        return value
    if value_type is dict:
        return {
            key if type(key) is str or isinstance(key, enum.Enum) else str(key): encode_bson(item)
            for key, item in value.items()
        }
    if value_type is list:
        return [encode_bson(item) for item in value]
    if isinstance(value, _BSON_SCALARS):
        return value
    for kind, convert in _CONVERTERS:
        if isinstance(value, kind):
            return convert(value)
    if isinstance(value, RootModel):
        return encode_bson(value.root)
    if isinstance(value, BaseModel):
        return {key: encode_bson(item) for key, item in _model_items(value)}
    if isinstance(value, Mapping):
        return {
            key if isinstance(key, enum.Enum) else str(key): encode_bson(item)
            for key, item in value.items()
        }
    if isinstance(value, Iterable):
        return [encode_bson(item) for item in value]
    raise ValueError(f"Cannot encode {value!r}")


@functools.cache
def _projection(model: type[BaseModel]) -> dict[str, int] | None:
    """The fields to read for ``model``: its declared fields, or all when it allows extras.

    Cached per model, so callers must not mutate the returned dict.
    """
    settings = getattr(model, "Settings", None)
    declared = getattr(settings, "projection", None)
    if declared is not None:
        return cast("dict[str, int]", declared)
    if model.model_config.get("extra") == "allow":
        return None
    return {field.alias or name: 1 for name, field in model.model_fields.items()}


def _combine_filters(filters: Sequence[Filter]) -> dict[str, Any]:
    if not filters:
        return {}
    query = filters[0] if len(filters) == 1 else {"$and": list(filters)}
    return encode_bson(query)


def _combine_updates(updates: Sequence[Update]) -> dict[str, Any] | list[Any]:
    """Merge update documents, or concatenate update pipelines."""
    if any(not isinstance(update, Mapping) for update in updates):
        pipeline = [stage for update in updates for stage in cast("Sequence[Any]", update)]
        return encode_bson(pipeline)
    merged: dict[str, Any] = {}
    for update in updates:
        merged.update(cast("Mapping[str, Any]", update))
    return encode_bson(merged)


def _sort_keys(specs: Iterable[SortSpec]) -> list[SortKey]:
    """Normalize ``"field"``, ``"-field"``, ``(field, direction)`` and lists of them."""
    keys: list[SortKey] = []
    for spec in specs:
        if spec is None:
            continue
        if isinstance(spec, str):
            if spec.startswith("-"):
                keys.append((spec[1:], SortDirection.DESCENDING))
            else:
                keys.append((spec.removeprefix("+"), SortDirection.ASCENDING))
        elif isinstance(spec, tuple):
            keys.append(cast("SortKey", spec))
        else:
            keys.extend(_sort_keys(spec))
    return keys


def _merge_models(target: BaseModel, source: BaseModel) -> None:
    """Copy ``source`` onto ``target``, updating nested models in place."""
    for name, value in source:
        current = getattr(target, name, None)
        if (
            isinstance(value, BaseModel)
            and type(current) is type(value)
            and not value.model_config.get("frozen")
        ):
            _merge_models(cast("BaseModel", current), value)
        else:
            setattr(target, name, value)


# Queries


class UpdateQuery:
    """An update of the documents a find query matched; ``run()`` applies it."""

    def __init__(
        self,
        document_model: type[Document],
        filter_query: dict[str, Any],
        *,
        many: bool,
    ) -> None:
        self._document_model = document_model
        self._filter = filter_query
        self._many = many
        self._updates: list[Update] = []
        self._pymongo_kwargs: dict[str, Any] = {}

    def update(self, *updates: Update, **pymongo_kwargs: Any) -> Self:
        self._updates.extend(updates)
        self._pymongo_kwargs.update(pymongo_kwargs)
        return self

    update_one = update
    update_many = update

    def run(self) -> UpdateResult:
        collection = self._document_model.get_collection()
        apply = collection.update_many if self._many else collection.update_one
        return apply(self._filter, _combine_updates(self._updates), **self._pymongo_kwargs)


class DeleteQuery:
    """A deletion of the documents a find query matched; ``run()`` applies it."""

    def __init__(
        self,
        document_model: type[Document],
        filter_query: dict[str, Any],
        *,
        many: bool,
        pymongo_kwargs: dict[str, Any],
    ) -> None:
        self._document_model = document_model
        self._filter = filter_query
        self._many = many
        self._pymongo_kwargs = pymongo_kwargs

    def run(self) -> DeleteResult:
        collection = self._document_model.get_collection()
        delete = collection.delete_many if self._many else collection.delete_one
        return delete(self._filter, **self._pymongo_kwargs)


class AggregationQuery(Generic[RowT]):
    """An aggregation pipeline, preceded by the find filter and followed by a projection."""

    def __init__(
        self,
        document_model: type[Document],
        pipeline: Sequence[Mapping[str, Any]],
        *,
        filter_query: dict[str, Any],
        projection_model: type[BaseModel] | None,
        pymongo_kwargs: dict[str, Any],
    ) -> None:
        self._document_model = document_model
        self._pipeline = list(pipeline)
        self._filter = filter_query
        self._projection_model = projection_model
        self._pymongo_kwargs = pymongo_kwargs

    def get_aggregation_pipeline(self) -> list[Mapping[str, Any]]:
        stages: list[Mapping[str, Any]] = [{"$match": self._filter}] if self._filter else []
        stages.extend(self._pipeline)
        if self._projection_model is not None:
            projection = _projection(self._projection_model)
            if projection is not None:
                stages.append({"$project": projection})
        return stages

    def _parse(self, row: dict[str, Any]) -> RowT:
        if self._projection_model is None:
            return cast("RowT", row)
        return cast("RowT", self._projection_model.model_validate(row))

    def _rows(self) -> Iterator[dict[str, Any]]:
        return self._document_model.get_collection().aggregate(
            self.get_aggregation_pipeline(), **self._pymongo_kwargs
        )

    def __iter__(self) -> Iterator[RowT]:
        return map(self._parse, self._rows())

    def to_list(self, length: int | None = None) -> list[RowT]:
        """The first ``length`` rows (all when None); rows past it are not validated."""
        return [self._parse(row) for row in itertools.islice(self._rows(), length)]

    def run(self) -> list[RowT]:
        return self.to_list()


class FindMany(Generic[ModelT]):
    """Documents matching every filter, read as ``ModelT``."""

    def __init__(
        self,
        document_model: type[Document],
        filters: Sequence[Filter],
        projection_model: type[BaseModel],
        pymongo_kwargs: dict[str, Any],
    ) -> None:
        self._document_model = document_model
        self._filters = list(filters)
        self._projection_model: type[BaseModel] = projection_model
        self._pymongo_kwargs = pymongo_kwargs
        self._sort: list[SortKey] = []
        self._skip = 0
        self._limit = 0

    def find(self, *filters: Filter) -> Self:
        self._filters.extend(filters)
        return self

    def sort(self, *specs: SortSpec) -> Self:
        self._sort.extend(_sort_keys(specs))
        return self

    def skip(self, n: int | None) -> Self:
        if n is not None:
            self._skip = n
        return self

    def limit(self, n: int | None) -> Self:
        if n is not None:
            self._limit = n
        return self

    def project(self, projection_model: type[ProjectionT]) -> FindMany[ProjectionT]:
        self._projection_model = cast("type[BaseModel]", projection_model)
        return cast("FindMany[ProjectionT]", self)

    def get_filter_query(self) -> dict[str, Any]:
        return _combine_filters(self._filters)

    def _cursor(self, limit: int | None = None) -> Cursor[dict[str, Any]]:
        return self._document_model.get_collection().find(
            self.get_filter_query(),
            projection=_projection(self._projection_model),
            sort=self._sort or None,
            skip=self._skip,
            limit=self._limit if limit is None else limit,
            **self._pymongo_kwargs,
        )

    def _parse(self, row: dict[str, Any]) -> ModelT:
        return cast("ModelT", self._projection_model.model_validate(row))

    def __iter__(self) -> Iterator[ModelT]:
        return map(self._parse, self._cursor())

    def to_list(self, length: int | None = None) -> list[ModelT]:
        """The first ``length`` documents (all when None); rows past it are not validated.

        A positive ``length`` also caps the server-side limit, so MongoDB returns no more rows
        than are read.
        """
        if length == 0:
            return []
        limit = None
        if length is not None and length > 0:
            limit = length if self._limit == 0 else min(self._limit, length)
        return [self._parse(row) for row in itertools.islice(self._cursor(limit), length)]

    def run(self) -> list[ModelT]:
        return self.to_list()

    def first_or_none(self) -> ModelT | None:
        found = self.limit(1).to_list()
        return found[0] if found else None

    def count(self) -> int:
        """Documents matching the filters; sort, skip and limit do not apply."""
        return self._document_model.get_collection().count_documents(self.get_filter_query())

    def exists(self) -> bool:
        """Whether any document matches the filters; stops at the first match."""
        found = self._document_model.get_collection().find_one(
            self.get_filter_query(), projection={"_id": 1}
        )
        return found is not None

    def update(self, *updates: Update, **pymongo_kwargs: Any) -> UpdateQuery:
        query = UpdateQuery(self._document_model, self.get_filter_query(), many=True)
        return query.update(*updates, **pymongo_kwargs)

    update_many = update

    def delete(self, **pymongo_kwargs: Any) -> DeleteQuery:
        return DeleteQuery(
            self._document_model,
            self.get_filter_query(),
            many=True,
            pymongo_kwargs=pymongo_kwargs,
        )

    delete_many = delete

    @overload
    def aggregate(
        self,
        aggregation_pipeline: Sequence[Mapping[str, Any]],
        projection_model: None = None,
        **pymongo_kwargs: Any,
    ) -> AggregationQuery[dict[str, Any]]: ...

    @overload
    def aggregate(
        self,
        aggregation_pipeline: Sequence[Mapping[str, Any]],
        projection_model: type[ProjectionT],
        **pymongo_kwargs: Any,
    ) -> AggregationQuery[ProjectionT]: ...

    def aggregate(
        self,
        aggregation_pipeline: Sequence[Mapping[str, Any]],
        projection_model: type[Any] | None = None,
        **pymongo_kwargs: Any,
    ) -> AggregationQuery[Any]:
        return AggregationQuery(
            self._document_model,
            aggregation_pipeline,
            filter_query=self.get_filter_query(),
            projection_model=projection_model,
            pymongo_kwargs=pymongo_kwargs,
        )


class FindOne(Generic[ModelT]):
    """The first document matching every filter, read as ``ModelT``."""

    def __init__(
        self,
        document_model: type[Document],
        filters: Sequence[Filter],
        projection_model: type[BaseModel],
        pymongo_kwargs: dict[str, Any],
    ) -> None:
        self._document_model = document_model
        self._filters = list(filters)
        self._projection_model: type[BaseModel] = projection_model
        self._pymongo_kwargs = pymongo_kwargs

    def project(self, projection_model: type[ProjectionT]) -> FindOne[ProjectionT]:
        self._projection_model = cast("type[BaseModel]", projection_model)
        return cast("FindOne[ProjectionT]", self)

    def get_filter_query(self) -> dict[str, Any]:
        return _combine_filters(self._filters)

    def run(self) -> ModelT | None:
        row = self._document_model.get_collection().find_one(
            self.get_filter_query(),
            projection=_projection(self._projection_model),
            **self._pymongo_kwargs,
        )
        if row is None:
            return None
        return cast("ModelT", self._projection_model.model_validate(row))

    def count(self) -> int:
        return self._document_model.get_collection().count_documents(self.get_filter_query())

    def exists(self) -> bool:
        """Whether any document matches the filters; stops at the first match."""
        found = self._document_model.get_collection().find_one(
            self.get_filter_query(), projection={"_id": 1}
        )
        return found is not None

    def update(self, *updates: Update, **pymongo_kwargs: Any) -> UpdateQuery:
        query = UpdateQuery(self._document_model, self.get_filter_query(), many=False)
        return query.update(*updates, **pymongo_kwargs)

    update_one = update

    def delete(self, **pymongo_kwargs: Any) -> DeleteQuery:
        return DeleteQuery(
            self._document_model,
            self.get_filter_query(),
            many=False,
            pymongo_kwargs=pymongo_kwargs,
        )

    delete_one = delete

    def replace_one(self, document: Document, **pymongo_kwargs: Any) -> UpdateResult:
        """Replace the matched document, raising ``DocumentNotFound`` when none matched."""
        result = self._document_model.get_collection().replace_one(
            self.get_filter_query(), document.to_bson(include_id=False), **pymongo_kwargs
        )
        if result.matched_count == 0:
            raise DocumentNotFound
        return result


# Documents


# Type checkers see documents as they saw Bunnet's, whose model base they could not resolve:
# constructors and inherited model attributes are not checked, while the query API is.
_DocumentBase: Any = BaseModel


class Document(_DocumentBase):
    """A model stored as one document of the collection named in ``Settings``.

    Subclasses declare a nested ``class Settings`` with ``name`` and ``indexes``.
    """

    model_config = ConfigDict(populate_by_name=True)

    id: PydanticObjectId | None = Field(
        default=None, alias="_id", description="MongoDB document ObjectID"
    )

    _collection: ClassVar[Collection[dict[str, Any]] | None] = None

    def __bool__(self) -> Literal[True]:
        # Always true, as for any model; stated so ``if doc:`` narrows ``Doc | None``.
        return True

    @classmethod
    def is_bound(cls) -> bool:
        """Whether ``init_odm`` bound this model to a collection."""
        return cls._collection is not None

    @classmethod
    def get_collection(cls) -> Collection[dict[str, Any]]:
        if cls._collection is None:
            raise RuntimeError(f"{cls.__name__} is not bound to a database; call init_odm")
        return cls._collection

    @classmethod
    def find(
        cls,
        *filters: Filter,
        sort: SortSpec = None,
        skip: int | None = None,
        limit: int | None = None,
        **pymongo_kwargs: Any,
    ) -> FindMany[Self]:
        query = FindMany[Self](cls, filters, cls, pymongo_kwargs)
        return query.sort(sort).skip(skip).limit(limit)

    @classmethod
    def find_all(
        cls,
        sort: SortSpec = None,
        skip: int | None = None,
        limit: int | None = None,
        **pymongo_kwargs: Any,
    ) -> FindMany[Self]:
        return cls.find({}, sort=sort, skip=skip, limit=limit, **pymongo_kwargs)

    @classmethod
    def find_one(cls, *filters: Filter, **pymongo_kwargs: Any) -> FindOne[Self]:
        return FindOne[Self](cls, filters, cls, pymongo_kwargs)

    @classmethod
    def count(cls) -> int:
        return cls.find_all().count()

    @overload
    @classmethod
    def aggregate(
        cls,
        aggregation_pipeline: Sequence[Mapping[str, Any]],
        projection_model: None = None,
        **pymongo_kwargs: Any,
    ) -> AggregationQuery[dict[str, Any]]: ...

    @overload
    @classmethod
    def aggregate(
        cls,
        aggregation_pipeline: Sequence[Mapping[str, Any]],
        projection_model: type[ProjectionT],
        **pymongo_kwargs: Any,
    ) -> AggregationQuery[ProjectionT]: ...

    @classmethod
    def aggregate(
        cls,
        aggregation_pipeline: Sequence[Mapping[str, Any]],
        projection_model: type[Any] | None = None,
        **pymongo_kwargs: Any,
    ) -> AggregationQuery[Any]:
        return cls.find_all().aggregate(aggregation_pipeline, projection_model, **pymongo_kwargs)

    @classmethod
    def insert_many(cls, documents: Iterable[Self], **pymongo_kwargs: Any) -> InsertManyResult:
        """Insert ``documents``; their ``id`` stays as it was."""
        rows = [document.to_bson(include_id=True) for document in documents]
        return cls.get_collection().insert_many(rows, **pymongo_kwargs)

    def to_bson(self, *, include_id: bool) -> dict[str, Any]:
        """The stored form of this document; ``_id`` only when included and assigned."""
        row = cast("dict[str, Any]", encode_bson(self))
        if not include_id or self.id is None:
            row.pop("_id", None)
        return row

    def insert(self) -> Self:
        result = self.get_collection().insert_one(self.to_bson(include_id=True))
        self.id = result.inserted_id
        return self

    def save(self) -> Self:
        """Upsert by ``_id`` with ``$set``, keeping undeclared stored fields.

        A document without an ``id`` is inserted under a new one. The stored document is
        read back into this instance, so it holds what MongoDB stored (for example naive
        UTC datetimes).
        """
        doc_id = self.id if self.id is not None else ObjectId()
        stored = self.get_collection().find_one_and_update(
            {"_id": doc_id},
            {"$set": self.to_bson(include_id=False)},
            upsert=True,
            return_document=ReturnDocument.AFTER,
        )
        _merge_models(self, type(self).model_validate(stored))
        return self

    def upsert_by(self, key: Sequence[str], *, insert_only: Sequence[str] = ()) -> Self:
        """Atomically upsert this document on its ``key`` fields and read it back.

        The instance is a validated model, so nothing invalid reaches MongoDB. The ``key``
        fields select the stored document; ``insert_only`` fields are written only when it
        is created; every other field is ``$set``. One ``findAndModify`` replaces a read
        followed by a write, so when ``key`` is an equality match on a unique index,
        concurrent first writers cannot both insert: MongoDB retries the losing upsert as an
        update. The stored document's ``id`` and values are read back into this instance.
        """
        row = self.to_bson(include_id=False)
        query = {field: row.pop(field) for field in key}
        update: dict[str, Any] = {"$set": row}
        if insert_only:
            update["$setOnInsert"] = {field: row.pop(field) for field in insert_only}
        stored = self.get_collection().find_one_and_update(
            query, update, upsert=True, return_document=ReturnDocument.AFTER
        )
        _merge_models(self, type(self).model_validate(stored))
        return self

    def set(self, expression: Mapping[str, Any]) -> Self:
        """Apply ``{"$set": expression}`` to the stored document and read it back."""
        stored = self.get_collection().find_one_and_update(
            {"_id": self.id},
            {"$set": encode_bson(expression)},
            return_document=ReturnDocument.AFTER,
        )
        if stored is None:
            raise DocumentNotFound
        _merge_models(self, type(self).model_validate(stored))
        return self

    def replace(self) -> Self:
        """Replace the stored document, raising ``DocumentNotFound`` when it is absent."""
        if self.id is None:
            raise ValueError(f"{type(self).__name__} has no id to replace")
        type(self).find_one({"_id": self.id}).replace_one(self)
        return self

    def delete(self) -> DeleteResult:
        return self.get_collection().delete_one({"_id": self.id})

    @classmethod
    def _bind(cls, collection: Collection[dict[str, Any]]) -> None:
        cls._collection = collection


def _created_indexes(declared: Sequence[Any]) -> list[IndexModel]:
    """The declared indexes that ``init_odm`` creates.

    Bunnet keyed a model's indexes by their sorted field names, so of two indexes over the
    same fields (in any order or direction) only the last declared one was created, and
    existing databases were built that way. Two of the shadowed indexes are unique; creating
    them now could fail on rows that already duplicate their keys, so the rule is kept until
    they are introduced deliberately.
    """
    by_fields: dict[tuple[str, ...], IndexModel] = {}
    for index in declared:
        model = index if isinstance(index, IndexModel) else IndexModel(index)
        by_fields[tuple(sorted(model.document["key"]))] = model
    return list(by_fields.values())


def init_odm(
    database: Database[Any],
    document_models: Sequence[type[Document]] | list[Any],
) -> None:
    """Bind ``document_models`` to collections of ``database`` and create their indexes."""
    for model in document_models:
        collection = database[model.Settings.name or model.__name__]
        model._bind(collection)
        indexes = _created_indexes(model.Settings.indexes)
        if indexes:
            collection.create_indexes(indexes)
