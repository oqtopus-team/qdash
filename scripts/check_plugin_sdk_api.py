#!/usr/bin/env python3
"""Check that the stable public API of ``qdash.plugin_sdk`` stays backward compatible.

The script extracts a semantic snapshot of every ``stable`` (and ``deprecated``) name that
``qdash.plugin_sdk.stability.PUBLIC_API_STABILITY`` lists and compares it against the
committed baseline ``sdks/plugin-python/api_baseline.json``:

    uv run python scripts/check_plugin_sdk_api.py --check            # default
    uv run python scripts/check_plugin_sdk_api.py --update-baseline  # rewrite the baseline

``--check`` exits 1 and names every incompatible change, such as a removed name, method,
field, parameter, or enum member, a new required parameter or abstract method, or a changed
contract constant. Additions that keep existing plugins working pass. The baseline is only
ever rewritten by ``--update-baseline``, so an intentional break is a reviewed diff of it.

The snapshot records contracts, not source: docstrings, file locations, comments, private
``_`` members, and annotation formatting are ignored. The script needs only
``qdash-plugin-sdk`` and the standard library.
"""

from __future__ import annotations

import argparse
import dataclasses
import enum
import functools
import inspect
import json
import shutil
import subprocess
import sys
import types
import typing
from collections.abc import Mapping, Set
from pathlib import Path
from typing import Any

import pydantic

import qdash.plugin_sdk as sdk
from qdash.plugin_sdk.compatibility import (
    PluginCompatibilityError,
    is_sdk_api_compatible,
    parse_semver,
)
from qdash.plugin_sdk.stability import PUBLIC_API_STABILITY

SCHEMA_VERSION = 1
REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_BASELINE = REPO_ROOT / "sdks/plugin-python/api_baseline.json"
SDK_PACKAGE = "qdash.plugin_sdk"
# Stability levels whose names the baseline protects. A deprecated name keeps its contract
# until the next major version, so it stays in the snapshot.
PROTECTED_LEVELS = ("stable", "deprecated")
# Dunder methods that are part of a class's calling contract.
CONTRACT_DUNDERS = ("__init__", "__call__")
# The contract version constant; a forward minor or patch bump of it is compatible.
SDK_API_VERSION_SYMBOL = "PLUGIN_SDK_API_VERSION"
# Members every Pydantic model gets from Pydantic itself.
PYDANTIC_MEMBERS = frozenset({"model_config", "model_fields", "model_computed_fields"})

Snapshot = dict[str, Any]
Descriptor = dict[str, Any]


@dataclasses.dataclass(frozen=True, order=True)
class ApiBreakingChange:
    """One change that can break a plugin built against the baseline API."""

    symbol: str
    rule: str
    detail: str

    def __str__(self) -> str:
        return f"{self.symbol}: [{self.rule}] {self.detail}"


# Snapshot extraction.


def _is_sdk_class(cls: type) -> bool:
    return cls.__module__ == SDK_PACKAGE or cls.__module__.startswith(f"{SDK_PACKAGE}.")


def _primitive(value: object) -> bool:
    return value is None or isinstance(value, bool | int | float | str)


def _constant_member(value: object) -> str | int | float | bool | None:
    if isinstance(value, enum.Enum):
        value = value.value
    if _primitive(value):
        return typing.cast("str | int | float | bool | None", value)
    return repr(value)


def _describe_value(value: object) -> Descriptor:
    """Type and, where JSON can hold it exactly, the value of a constant."""
    described: Descriptor = {"type": type(value).__name__}
    if isinstance(value, enum.Enum):
        described["value"] = _constant_member(value)
    elif _primitive(value):
        described["value"] = value
    elif isinstance(value, bytes):
        described["value"] = value.hex()
    elif isinstance(value, Set | tuple | list):
        members = [_constant_member(member) for member in value]
        described["members"] = sorted(members, key=repr) if isinstance(value, Set) else members
    return described


def _parameters(func: Any, *, drop_first: bool) -> list[Descriptor]:
    try:
        signature = inspect.signature(func)
    except (TypeError, ValueError):
        return []
    params = list(signature.parameters.values())
    if drop_first and params:
        params = params[1:]
    return [
        {
            "name": param.name,
            "kind": param.kind.name.lower(),
            "required": param.default is inspect.Parameter.empty
            and param.kind not in (param.VAR_POSITIONAL, param.VAR_KEYWORD),
        }
        for param in params
    ]


def _is_public_member(name: str) -> bool:
    return not name.startswith("_") or name in CONTRACT_DUNDERS


def _sdk_mro(cls: type) -> list[type]:
    return [base for base in cls.__mro__ if _is_sdk_class(base)]


def _excluded_members(cls: type, kind: str) -> set[str]:
    """Members described elsewhere (fields) or owned by a framework (validators)."""
    excluded: set[str] = set()
    if kind == "dataclass":
        excluded |= {field.name for field in dataclasses.fields(cls)}
        excluded.add("__init__")
    if kind == "pydantic_model":
        model = typing.cast("type[pydantic.BaseModel]", cls)
        excluded |= set(model.model_fields) | PYDANTIC_MEMBERS | {"__init__"}
        # Validators and serializers are wiring, not API; computed fields stay properties.
        decorators = model.__pydantic_decorators__
        for field in dataclasses.fields(decorators):
            group = getattr(decorators, field.name)
            if field.name != "computed_fields" and isinstance(group, Mapping):
                excluded |= set(group)
    if kind in ("enum", "typed_dict", "protocol"):
        excluded.add("__init__")
    return excluded


def _describe_members(cls: type, kind: str) -> Descriptor:
    """Methods, properties, and class attributes the SDK classes of ``cls`` define."""
    excluded = _excluded_members(cls, kind)
    methods: dict[str, Descriptor] = {}
    properties: dict[str, Descriptor] = {}
    attributes: dict[str, Descriptor] = {}
    seen: set[str] = set()
    for owner in _sdk_mro(cls):
        for name, raw in vars(owner).items():
            if name in seen or name in excluded or not _is_public_member(name):
                continue
            seen.add(name)
            if kind == "enum" and isinstance(raw, cls):
                continue
            abstract = bool(getattr(raw, "__isabstractmethod__", False))
            if isinstance(raw, property | functools.cached_property):
                properties[name] = {"abstract": abstract}
            elif isinstance(raw, staticmethod):
                methods[name] = {
                    "kind": "staticmethod",
                    "abstract": abstract,
                    "parameters": _parameters(raw.__func__, drop_first=False),
                }
            elif isinstance(raw, classmethod):
                methods[name] = {
                    "kind": "classmethod",
                    "abstract": abstract,
                    "parameters": _parameters(raw.__func__, drop_first=True),
                }
            elif inspect.isfunction(raw):
                methods[name] = {
                    "kind": "method",
                    "abstract": abstract,
                    "parameters": _parameters(raw, drop_first=True),
                }
            elif not name.startswith("_"):
                described = {"value_present": True}
                if _primitive(raw):
                    described["value"] = raw
                attributes[name] = described
        annotations = inspect.get_annotations(owner)
        for name in annotations:
            if name in seen or name in excluded or name.startswith("_"):
                continue
            seen.add(name)
            attributes[name] = {"value_present": False}
    return {
        "methods": dict(sorted(methods.items())),
        "properties": dict(sorted(properties.items())),
        "class_attributes": dict(sorted(attributes.items())),
    }


def _class_kind(cls: type) -> str:
    if issubclass(cls, enum.Enum):
        return "enum"
    if typing.is_typeddict(cls):
        return "typed_dict"
    if getattr(cls, "_is_protocol", False):
        return "protocol"
    if issubclass(cls, pydantic.BaseModel):
        return "pydantic_model"
    if dataclasses.is_dataclass(cls):
        return "dataclass"
    return "class"


def _base_names(cls: type) -> list[str]:
    """SDK and builtin classes ``cls`` derives from; callers rely on them in ``except``."""
    return sorted(
        base.__qualname__
        for base in cls.__mro__[1:]
        if base is not object and (base.__module__ == "builtins" or _is_sdk_class(base))
    )


def _abstract_members(cls: type, kind: str, members: Descriptor) -> list[str]:
    if kind == "protocol":
        # An implementer must provide every protocol member, so each one is abstract.
        return sorted(
            name
            for group in ("methods", "properties", "class_attributes")
            for name in members[group]
            if name not in CONTRACT_DUNDERS or name == "__call__"
        )
    return sorted(
        name for name in getattr(cls, "__abstractmethods__", ()) if _is_public_member(name)
    )


def _describe_dataclass(cls: type) -> Descriptor:
    fields: dict[str, Descriptor] = {}
    position = 0
    init_fields = [field for field in dataclasses.fields(cls) if field.init]
    for field in dataclasses.fields(cls):
        has_default = (
            field.default is not dataclasses.MISSING
            or field.default_factory is not dataclasses.MISSING
        )
        described: Descriptor = {
            "init": field.init,
            "required": field.init and not has_default,
            "kw_only": bool(field.kw_only),
            "default_present": has_default,
        }
        if field.init and not field.kw_only:
            described["position"] = position
            position += 1
        fields[field.name] = described
    params = getattr(cls, "__dataclass_params__", None)
    return {
        "frozen": bool(getattr(params, "frozen", False)),
        "kw_only": bool(init_fields) and all(field.kw_only for field in init_fields),
        "fields": dict(sorted(fields.items())),
    }


def _describe_pydantic(cls: type[pydantic.BaseModel]) -> Descriptor:
    config = cls.model_config
    return {
        "extra": config.get("extra"),
        "frozen": bool(config.get("frozen", False)),
        "fields": {
            name: {"required": field.is_required(), "alias": field.alias}
            for name, field in sorted(cls.model_fields.items())
        },
    }


def _describe_class(cls: type) -> Descriptor:
    kind = _class_kind(cls)
    described: Descriptor = {"kind": kind, "bases": _base_names(cls)}
    members = _describe_members(cls, kind)
    if kind == "enum":
        enum_cls = typing.cast("type[enum.Enum]", cls)
        described["members"] = {
            member.name: _constant_member(member) for member in enum_cls.__members__.values()
        }
    elif kind == "typed_dict":
        required = getattr(cls, "__required_keys__", frozenset())
        optional = getattr(cls, "__optional_keys__", frozenset())
        described["fields"] = {
            name: {"required": name in required} for name in sorted(required | optional)
        }
        members["class_attributes"] = {}
    elif kind == "dataclass":
        described.update(_describe_dataclass(cls))
    elif kind == "pydantic_model":
        described.update(_describe_pydantic(typing.cast("type[pydantic.BaseModel]", cls)))
    described["is_protocol"] = kind == "protocol"
    described["abstract_methods"] = _abstract_members(cls, kind, members)
    described.update(members)
    return described


def _describe_type_alias(value: object) -> Descriptor:
    origin = typing.get_origin(value)
    if value is typing.Any:
        return {"kind": "type_alias", "alias_of": "any"}
    if origin is typing.Literal:
        literals = [_constant_member(arg) for arg in typing.get_args(value)]
        return {"kind": "type_alias", "alias_of": "literal", "values": sorted(literals, key=repr)}
    if origin is typing.Annotated:
        return {"kind": "type_alias", "alias_of": "annotated"}
    if origin is typing.Union or isinstance(value, types.UnionType):
        return {"kind": "type_alias", "alias_of": "union"}
    return {"kind": "type_alias", "alias_of": "generic"}


def _is_type_alias(value: object) -> bool:
    return (
        value is typing.Any
        or isinstance(value, types.UnionType | types.GenericAlias)
        or typing.get_origin(value) is not None
    )


def describe_symbol(value: object) -> Descriptor:
    """The semantic contract of one exported SDK object."""
    if _is_type_alias(value):
        return _describe_type_alias(value)
    if inspect.isclass(value):
        return _describe_class(value)
    if inspect.isfunction(value) or inspect.isbuiltin(value):
        return {"kind": "function", "parameters": _parameters(value, drop_first=False)}
    return {"kind": "constant", **_describe_value(value)}


def extract_stable_api_snapshot() -> Snapshot:
    """A deterministic, JSON-serializable snapshot of the protected SDK API."""
    symbols: dict[str, Descriptor] = {}
    for name, level in sorted(PUBLIC_API_STABILITY.items()):
        if level not in PROTECTED_LEVELS:
            continue
        descriptor = describe_symbol(getattr(sdk, name))
        descriptor["stability"] = level
        symbols[name] = descriptor
    return {
        "schema_version": SCHEMA_VERSION,
        "sdk_api_version": sdk.PLUGIN_SDK_API_VERSION,
        "symbols": symbols,
    }


# Snapshot comparison.


class _Collector:
    def __init__(self) -> None:
        self.changes: list[ApiBreakingChange] = []

    def add(self, symbol: str, rule: str, detail: str) -> None:
        self.changes.append(ApiBreakingChange(symbol, rule, detail))


def _positional(params: list[Descriptor]) -> list[str]:
    return [
        param["name"]
        for param in params
        if param["kind"] in ("positional_only", "positional_or_keyword")
    ]


_KIND_COMPATIBLE = {
    # old kind -> new kinds that accept every call the old kind accepted
    "positional_only": {"positional_only", "positional_or_keyword"},
    "positional_or_keyword": {"positional_or_keyword"},
    "keyword_only": {"keyword_only", "positional_or_keyword"},
    "var_positional": {"var_positional"},
    "var_keyword": {"var_keyword"},
}


def _compare_parameters(
    out: _Collector, where: str, old: list[Descriptor], new: list[Descriptor]
) -> None:
    old_by_name = {param["name"]: param for param in old}
    new_by_name = {param["name"]: param for param in new}
    for name, before in old_by_name.items():
        after = new_by_name.get(name)
        if after is None:
            # A removed *args or **kwargs is matched by kind, since its name is free.
            if before["kind"].startswith("var_") and any(
                param["kind"] == before["kind"] for param in new
            ):
                continue
            out.add(where, "removed-parameter", f"parameter {name!r} was removed or renamed")
            continue
        if after["kind"] not in _KIND_COMPATIBLE[before["kind"]]:
            out.add(
                where,
                "parameter-kind-changed",
                f"parameter {name!r} changed from {before['kind']} to {after['kind']}",
            )
        if after["required"] and not before["required"]:
            out.add(where, "parameter-became-required", f"parameter {name!r} became required")
    for name, after in new_by_name.items():
        if name not in old_by_name and after["required"]:
            out.add(where, "added-required-parameter", f"new parameter {name!r} is required")
    old_positional = _positional(old)
    new_positional = _positional(new)
    for index, name in enumerate(old_positional):
        if name in new_positional and new_positional.index(name) != index:
            out.add(
                where,
                "parameter-moved",
                f"positional parameter {name!r} moved from position {index} to "
                f"{new_positional.index(name)}",
            )


def _compare_members(out: _Collector, symbol: str, old: Descriptor, new: Descriptor) -> None:
    for name, before in old.get("methods", {}).items():
        after = new.get("methods", {}).get(name)
        where = f"{symbol}.{name}"
        if after is None:
            moved = "a property" if name in new.get("properties", {}) else "removed"
            out.add(symbol, "removed-method", f"public method {name!r} was {moved}")
            continue
        if after["kind"] != before["kind"]:
            out.add(
                where,
                "method-kind-changed",
                f"{name!r} changed from {before['kind']} to {after['kind']}",
            )
            continue
        _compare_parameters(out, where, before["parameters"], after["parameters"])
    for name in old.get("properties", {}):
        if name not in new.get("properties", {}):
            out.add(symbol, "removed-property", f"public property {name!r} was removed")
    for name, before in old.get("class_attributes", {}).items():
        after = new.get("class_attributes", {}).get(name)
        if after is None:
            if name in new.get("properties", {}) or name in new.get("fields", {}):
                continue
            out.add(symbol, "removed-class-attribute", f"class attribute {name!r} was removed")
        elif "value" in before and after.get("value", object()) != before["value"]:
            out.add(
                symbol,
                "changed-constant-value",
                f"class attribute {name!r} changed from {before['value']!r} to "
                f"{after.get('value')!r}",
            )
    added_abstract = set(new.get("abstract_methods", ())) - set(old.get("abstract_methods", ()))
    for name in sorted(added_abstract):
        out.add(
            symbol,
            "added-abstract-method",
            f"{name!r} is newly abstract, so existing subclasses and implementations break",
        )
    removed_bases = set(old.get("bases", ())) - set(new.get("bases", ()))
    for name in sorted(removed_bases):
        out.add(symbol, "removed-base-class", f"no longer derives from {name!r}")


def _compare_fields(out: _Collector, symbol: str, old: Descriptor, new: Descriptor) -> None:
    old_fields = old.get("fields", {})
    new_fields = new.get("fields", {})
    for name, before in old_fields.items():
        after = new_fields.get(name)
        if after is None:
            out.add(symbol, "removed-field", f"field {name!r} was removed")
            continue
        if after.get("required") and not before.get("required"):
            out.add(symbol, "field-became-required", f"field {name!r} became required")
        if after.get("kw_only") and not before.get("kw_only") and before.get("init", True):
            out.add(symbol, "field-became-keyword-only", f"field {name!r} became keyword-only")
        if before.get("init", True) and after.get("init", True) is False:
            out.add(symbol, "field-left-init", f"field {name!r} is no longer an init argument")
        if "position" in before and after.get("position", before["position"]) != before["position"]:
            out.add(
                symbol,
                "field-moved",
                f"positional field {name!r} moved from position {before['position']} to "
                f"{after['position']}",
            )
        if "alias" in before and after.get("alias") != before["alias"]:
            out.add(
                symbol,
                "field-alias-changed",
                f"field {name!r} alias changed from {before['alias']!r} to {after.get('alias')!r}",
            )
    for name, after in new_fields.items():
        if name not in old_fields and after.get("required"):
            out.add(symbol, "added-required-field", f"new field {name!r} is required")
    if old.get("frozen") is not None and new.get("frozen") != old.get("frozen"):
        out.add(symbol, "frozen-changed", f"frozen changed from {old['frozen']} to {new['frozen']}")
    if new.get("kw_only") and old.get("kw_only") is False:
        out.add(symbol, "became-keyword-only", "the class became keyword-only")
    if new.get("extra") == "forbid" and old.get("extra") != "forbid" and "extra" in old:
        out.add(symbol, "extra-forbidden", "the model now forbids extra fields")


def _compare_sdk_api_version(out: _Collector, symbol: str, old: object, new: object) -> None:
    """Accept a forward minor or patch bump of the contract version; report anything else."""
    try:
        compatible = isinstance(old, str) and is_sdk_api_compatible(old, current=str(new))
    except PluginCompatibilityError:
        compatible = False
    if not compatible:
        out.add(
            symbol,
            "incompatible-sdk-api-version",
            f"changed from {old!r} to {new!r}; plugins built for {old!r} would be refused",
        )


def _compare_constant(out: _Collector, symbol: str, old: Descriptor, new: Descriptor) -> None:
    if new.get("type") != old.get("type"):
        out.add(
            symbol,
            "changed-constant-type",
            f"type changed from {old.get('type')} to {new.get('type')}",
        )
        return
    if symbol == SDK_API_VERSION_SYMBOL and "value" in old:
        _compare_sdk_api_version(out, symbol, old["value"], new.get("value"))
    elif "value" in old and new.get("value") != old["value"]:
        out.add(
            symbol,
            "changed-constant-value",
            f"value changed from {old['value']!r} to {new.get('value')!r}",
        )
    removed = [member for member in old.get("members", ()) if member not in new.get("members", ())]
    if removed:
        out.add(symbol, "removed-constant-member", f"members removed: {removed!r}")


def _compare_symbol(out: _Collector, symbol: str, old: Descriptor, new: Descriptor) -> None:
    if new["kind"] != old["kind"]:
        out.add(symbol, "kind-changed", f"changed from {old['kind']} to {new['kind']}")
        return
    kind = old["kind"]
    if kind == "function":
        _compare_parameters(out, symbol, old["parameters"], new["parameters"])
    elif kind == "constant":
        _compare_constant(out, symbol, old, new)
    elif kind == "type_alias":
        removed = [value for value in old.get("values", ()) if value not in new.get("values", ())]
        if removed:
            out.add(symbol, "removed-literal-value", f"literal values removed: {removed!r}")
    else:
        if kind == "enum":
            for name, value in old.get("members", {}).items():
                if name not in new.get("members", {}):
                    out.add(symbol, "removed-enum-member", f"member {name!r} was removed")
                elif new["members"][name] != value:
                    out.add(
                        symbol,
                        "changed-enum-value",
                        f"member {name!r} changed from {value!r} to {new['members'][name]!r}",
                    )
        _compare_fields(out, symbol, old, new)
        _compare_members(out, symbol, old, new)


def compare_api_snapshots(baseline: Snapshot, current: Snapshot) -> list[ApiBreakingChange]:
    """Every change from ``baseline`` to ``current`` that can break an existing plugin.

    Additions that keep existing plugins working, such as a new symbol, an optional
    parameter, an optional field, a concrete method, or an enum member, are not reported.
    """
    out = _Collector()
    current_symbols = current["symbols"]
    for name, old in baseline["symbols"].items():
        new = current_symbols.get(name)
        if new is None:
            level = PUBLIC_API_STABILITY.get(name)
            detail = (
                "removed from the public API"
                if level is None
                else f"demoted from {old.get('stability', 'stable')} to {level}"
            )
            out.add(name, "removed-symbol", detail)
            continue
        _compare_symbol(out, name, old, new)
    return sorted(out.changes)


def compatible_additions(baseline: Snapshot, current: Snapshot) -> list[str]:
    """Protected names in ``current`` that ``baseline`` does not cover yet."""
    return sorted(set(current["symbols"]) - set(baseline["symbols"]))


# Baseline loading.


class BaselineError(Exception):
    """A baseline that is missing, unreadable, or not a snapshot of this schema."""


CLASS_KINDS = frozenset({"class", "enum", "typed_dict", "protocol", "pydantic_model", "dataclass"})
DESCRIPTOR_KINDS = CLASS_KINDS | {"function", "constant", "type_alias"}
METHOD_KINDS = frozenset({"method", "classmethod", "staticmethod"})
# Field keys a snapshot may record, by the JSON type each must hold.
_FIELD_KEY_TYPES: dict[str, tuple[type, ...]] = {
    "required": (bool,),
    "init": (bool,),
    "kw_only": (bool,),
    "default_present": (bool,),
    "position": (int,),
    "alias": (str, type(None)),
}


class _DescriptorShape:
    """Checks one symbol descriptor against the structure ``describe_symbol`` emits."""

    def __init__(self, source: str, symbol: str) -> None:
        self.source = source
        self.symbol = symbol

    def require(self, ok: bool, path: str, expected: str) -> None:
        if not ok:
            msg = (
                f"{self.source}: symbol {self.symbol!r} has a malformed descriptor: {path} "
                f"must be {expected}"
            )
            raise BaselineError(msg)

    def one_of(self, value: object, choices: Set[str] | Mapping[str, object], path: str) -> str:
        """``value`` as one of ``choices``; checked as a string first, so ``{}`` cannot crash."""
        options = f"one of {', '.join(sorted(choices))}"
        self.require(isinstance(value, str) and value in choices, path, options)
        return typing.cast("str", value)

    def objects(self, value: object, path: str) -> dict[str, dict[str, Any]]:
        self.require(isinstance(value, dict), path, "an object keyed by name")
        mapping = typing.cast("dict[str, Any]", value)
        for name, item in mapping.items():
            self.require(isinstance(item, dict), f"{path}.{name}", "an object")
        return typing.cast("dict[str, dict[str, Any]]", mapping)

    def strings(self, value: object, path: str) -> None:
        ok = isinstance(value, list) and all(isinstance(item, str) for item in value)
        self.require(ok, path, "a list of strings")

    def parameters(self, value: object, path: str) -> None:
        self.require(isinstance(value, list), path, "a list of parameter objects")
        for index, param in enumerate(typing.cast("list[object]", value)):
            at = f"{path}[{index}]"
            self.require(isinstance(param, dict), at, "an object")
            param = typing.cast("dict[str, object]", param)
            self.require(isinstance(param.get("name"), str), f"{at}.name", "a string")
            self.one_of(param.get("kind"), _KIND_COMPATIBLE, f"{at}.kind")
            self.require(isinstance(param.get("required"), bool), f"{at}.required", "a bool")

    def flags(self, descriptor: dict[str, Any], *keys: str) -> None:
        for key in keys:
            self.require(isinstance(descriptor.get(key), bool), key, "a bool")

    def check_class(self, descriptor: dict[str, Any], kind: str) -> None:
        self.strings(descriptor.get("bases"), "bases")
        self.strings(descriptor.get("abstract_methods"), "abstract_methods")
        self.flags(descriptor, "is_protocol")
        for name, method in self.objects(descriptor.get("methods"), "methods").items():
            self.one_of(method.get("kind"), METHOD_KINDS, f"methods.{name}.kind")
            self.require(
                isinstance(method.get("abstract"), bool), f"methods.{name}.abstract", "a bool"
            )
            self.parameters(method.get("parameters"), f"methods.{name}.parameters")
        for name, prop in self.objects(descriptor.get("properties"), "properties").items():
            self.require(
                isinstance(prop.get("abstract"), bool), f"properties.{name}.abstract", "a bool"
            )
        attributes = self.objects(descriptor.get("class_attributes"), "class_attributes")
        for name, attribute in attributes.items():
            present = attribute.get("value_present")
            self.require(
                isinstance(present, bool), f"class_attributes.{name}.value_present", "a bool"
            )
        if kind == "enum":
            self.require(isinstance(descriptor.get("members"), dict), "members", "an object")
        if kind in ("typed_dict", "dataclass", "pydantic_model"):
            for name, field in self.objects(descriptor.get("fields"), "fields").items():
                self.require(
                    isinstance(field.get("required"), bool), f"fields.{name}.required", "a bool"
                )
                for key, types in _FIELD_KEY_TYPES.items():
                    if key in field and key != "required":
                        ok = isinstance(field[key], types) and not (
                            key == "position" and isinstance(field[key], bool)
                        )
                        self.require(ok, f"fields.{name}.{key}", f"a {types[0].__name__}")
        if kind in ("dataclass", "pydantic_model"):
            self.flags(descriptor, "frozen")
        if kind == "dataclass":
            self.flags(descriptor, "kw_only")
        if kind == "pydantic_model":
            extra = descriptor.get("extra", ...)
            self.require(extra is None or isinstance(extra, str), "extra", "a string or null")

    def check(self, descriptor: dict[str, Any]) -> None:
        kind = self.one_of(descriptor.get("kind"), DESCRIPTOR_KINDS, "kind")
        stability = descriptor.get("stability", "stable")
        self.require(isinstance(stability, str), "stability", "a string")
        if kind == "function":
            self.parameters(descriptor.get("parameters"), "parameters")
        elif kind == "constant":
            self.require(isinstance(descriptor.get("type"), str), "type", "a string")
            if "members" in descriptor:
                self.require(isinstance(descriptor["members"], list), "members", "a list")
        elif kind == "type_alias":
            self.require(isinstance(descriptor.get("alias_of"), str), "alias_of", "a string")
            if "values" in descriptor:
                self.require(isinstance(descriptor["values"], list), "values", "a list")
        else:
            self.check_class(descriptor, kind)


def validate_snapshot(data: object, source: str) -> Snapshot:
    """``data`` as a snapshot, or :class:`BaselineError` naming what is wrong with it."""
    if not isinstance(data, dict):
        msg = f"{source} is not a JSON object"
        raise BaselineError(msg)
    snapshot = typing.cast("Snapshot", data)
    if snapshot.get("schema_version") != SCHEMA_VERSION:
        msg = (
            f"{source} has schema_version {snapshot.get('schema_version')!r}, not "
            f"{SCHEMA_VERSION}; regenerate it with `mise run update-plugin-sdk-api-baseline`"
        )
        raise BaselineError(msg)
    symbols = snapshot.get("symbols")
    if not isinstance(symbols, dict) or not all(
        isinstance(descriptor, dict) for descriptor in symbols.values()
    ):
        msg = f"{source} has no 'symbols' object mapping names to descriptors"
        raise BaselineError(msg)
    for name, descriptor in typing.cast("dict[str, dict[str, Any]]", symbols).items():
        _DescriptorShape(source, name).check(descriptor)
    try:
        parse_semver(str(snapshot.get("sdk_api_version")))
    except PluginCompatibilityError as err:
        msg = f"{source} has no valid 'sdk_api_version' (expected MAJOR.MINOR.PATCH)"
        raise BaselineError(msg) from err
    return snapshot


def parse_snapshot(text: str, source: str) -> Snapshot:
    try:
        data = json.loads(text)
    except json.JSONDecodeError as err:
        msg = f"{source} is not valid JSON: {err}"
        raise BaselineError(msg) from err
    return validate_snapshot(data, source)


def load_snapshot(path: Path) -> Snapshot:
    if not path.is_file():
        msg = f"missing baseline {path}; create it with `mise run update-plugin-sdk-api-baseline`"
        raise BaselineError(msg)
    return parse_snapshot(path.read_text(encoding="utf-8"), str(path))


def run_git(repo_root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    git = shutil.which("git")
    if git is None:
        msg = "git is not on PATH; --base-ref needs it"
        raise BaselineError(msg)
    return subprocess.run(
        [git, "-C", str(repo_root), *args], capture_output=True, text=True, check=False
    )


def resolve_commit(repo_root: Path, ref: str) -> str:
    """The commit ``ref`` names in ``repo_root``, or :class:`BaselineError`."""
    resolved = run_git(repo_root, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")
    if resolved.returncode != 0 or not resolved.stdout.strip():
        msg = f"base ref {ref!r} is not a commit in {repo_root}; fetch it first"
        raise BaselineError(msg)
    return resolved.stdout.strip()


def load_base_snapshot(repo_root: Path, commit: str, relpath: str) -> Snapshot | None:
    """The baseline committed at ``commit``, or ``None`` when that commit has none yet."""
    listed = run_git(repo_root, "ls-tree", commit, "--", relpath)
    if listed.returncode != 0:
        msg = f"cannot list {relpath} at {commit}: {listed.stderr.strip()}"
        raise BaselineError(msg)
    if not listed.stdout.strip():
        return None
    shown = run_git(repo_root, "show", f"{commit}:{relpath}")
    if shown.returncode != 0:
        msg = f"cannot read {relpath} at {commit}: {shown.stderr.strip()}"
        raise BaselineError(msg)
    return parse_snapshot(shown.stdout, f"{relpath} at {commit[:12]}")


def _baseline_relpath(repo_root: Path, baseline_path: Path) -> str:
    try:
        return baseline_path.resolve().relative_to(repo_root.resolve()).as_posix()
    except ValueError as err:
        msg = f"baseline {baseline_path} is outside the repository {repo_root}"
        raise BaselineError(msg) from err


# Command line.


def render_snapshot(snapshot: Snapshot) -> str:
    return json.dumps(snapshot, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def _fail(message: str) -> int:
    sys.stderr.write(f"check_plugin_sdk_api: {message}\n")
    return 1


def _breaking_report(
    changes: list[ApiBreakingChange], baseline: Snapshot, current: Snapshot, against: str
) -> str:
    return "\n".join(
        [
            f"{len(changes)} breaking change(s) to the stable qdash.plugin_sdk API against "
            f"{against} (baseline {baseline['sdk_api_version']}, current "
            f"{current['sdk_api_version']}):",
            *(f"  - {change}" for change in changes),
        ]
    )


def _stale_symbols(baseline: Snapshot, current: Snapshot) -> list[str]:
    """Protected names whose recorded contract differs from the current snapshot."""
    old, new = baseline["symbols"], current["symbols"]
    return sorted(name for name in set(old) | set(new) if old.get(name) != new.get(name))


def _check_against_base(
    current: Snapshot, repo_root: Path, base_ref: str, baseline_path: Path
) -> int:
    """Fail on a break relative to the baseline committed at ``base_ref``.

    Comparing against the base commit, not just the candidate baseline, means a pull
    request cannot hide a break by regenerating ``api_baseline.json`` in the same change.
    """
    commit = resolve_commit(repo_root, base_ref)
    relpath = _baseline_relpath(repo_root, baseline_path)
    base = load_base_snapshot(repo_root, commit, relpath)
    if base is None:
        sys.stdout.write(
            f"check_plugin_sdk_api: {base_ref} has no {relpath} yet; bootstrapping from the "
            "candidate baseline\n"
        )
        return 0
    changes = compare_api_snapshots(base, current)
    if changes:
        report = _breaking_report(changes, base, current, f"the baseline at {base_ref}")
        return _fail(
            f"{report}\nRegenerating the baseline does not hide a break. Restore "
            "compatibility; an intended break needs a reviewed major PLUGIN_SDK_API_VERSION "
            "bump and an explicit maintainer decision."
        )
    return 0


def _check(
    baseline_path: Path,
    *,
    base_ref: str | None = None,
    require_up_to_date: bool = False,
    repo_root: Path = REPO_ROOT,
) -> int:
    try:
        baseline = load_snapshot(baseline_path)
    except BaselineError as err:
        return _fail(str(err))
    current = extract_stable_api_snapshot()
    changes = compare_api_snapshots(baseline, current)
    if changes:
        report = _breaking_report(changes, baseline, current, "the committed baseline")
        return _fail(
            f"{report}\nRestore compatibility, or, for an intended break, raise the major "
            "PLUGIN_SDK_API_VERSION and run `mise run update-plugin-sdk-api-baseline`."
        )
    if base_ref is not None:
        try:
            status = _check_against_base(current, repo_root, base_ref, baseline_path)
        except BaselineError as err:
            return _fail(str(err))
        if status != 0:
            return status
    if require_up_to_date or base_ref is not None:
        stale = _stale_symbols(baseline, current)
        if stale or baseline["sdk_api_version"] != current["sdk_api_version"]:
            return _fail(
                f"the baseline does not record the current API (differs for: "
                f"{', '.join(stale) or 'sdk_api_version'}); run "
                "`mise run update-plugin-sdk-api-baseline` and commit the reviewed diff"
            )
    additions = compatible_additions(baseline, current)
    summary = (
        f"check_plugin_sdk_api: {len(baseline['symbols'])} protected symbols compatible with "
        f"the baseline (SDK API {current['sdk_api_version']})"
    )
    if base_ref is not None:
        summary += f" and with {base_ref}"
    if additions:
        summary += (
            f"; {len(additions)} new protected symbol(s) not yet in the baseline: "
            f"{', '.join(additions)}. Run `mise run update-plugin-sdk-api-baseline` to protect them"
        )
    sys.stdout.write(summary + "\n")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--check",
        action="store_true",
        help="compare the SDK against the baseline and fail on breaking changes (default)",
    )
    mode.add_argument(
        "--update-baseline",
        action="store_true",
        help="rewrite the baseline from the installed SDK",
    )
    parser.add_argument(
        "--base-ref",
        help="also fail on breaks against the baseline committed at this git ref, and require "
        "an up-to-date baseline (for pull requests)",
    )
    parser.add_argument(
        "--require-baseline-up-to-date",
        action="store_true",
        help="fail unless the baseline records exactly the current protected API",
    )
    parser.add_argument("--baseline", type=Path, default=DEFAULT_BASELINE, help=argparse.SUPPRESS)
    parser.add_argument("--repo-root", type=Path, default=REPO_ROOT, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.update_baseline:
        if args.base_ref or args.require_baseline_up_to_date:
            parser.error("--base-ref and --require-baseline-up-to-date apply only to --check")
        args.baseline.write_text(render_snapshot(extract_stable_api_snapshot()), encoding="utf-8")
        sys.stdout.write(f"check_plugin_sdk_api: wrote {args.baseline}\n")
        return 0
    return _check(
        args.baseline,
        base_ref=args.base_ref,
        require_up_to_date=args.require_baseline_up_to_date,
        repo_root=args.repo_root,
    )


if __name__ == "__main__":
    sys.exit(main())
