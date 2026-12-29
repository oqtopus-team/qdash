"""The stable ``qdash.plugin_sdk`` API is classified, baselined, and checked for breaks.

``scripts/check_plugin_sdk_api.py`` compares the live SDK against
``sdks/plugin-python/api_baseline.json``. These tests pin its classification inputs and
prove each breaking-change rule fires on a mutated snapshot while compatible additions pass.
"""

from __future__ import annotations

import copy
import importlib.util
import json
import sys
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

import qdash.plugin_sdk as sdk
import qdash.plugin_sdk.testing as sdk_testing
from qdash.plugin_sdk.compatibility import parse_semver
from qdash.plugin_sdk.stability import (
    PUBLIC_API_STABILITY,
    TESTING_API_STABILITY,
    get_api_stability,
    symbols_by_stability,
)

if TYPE_CHECKING:
    from types import ModuleType

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts/check_plugin_sdk_api.py"
BASELINE = REPO_ROOT / "sdks/plugin-python/api_baseline.json"

Snapshot = dict[str, Any]


def _load_checker() -> ModuleType:
    name = "_qdash_check_plugin_sdk_api"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, SCRIPT)
    if spec is None or spec.loader is None:
        msg = f"cannot load {SCRIPT}"
        raise ImportError(msg)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


checker = _load_checker()


@pytest.fixture(scope="module")
def current() -> Snapshot:
    return checker.extract_stable_api_snapshot()


pytestmark = pytest.mark.xdist_group("plugin_sdk_api_compat")


def test_every_public_export_is_classified() -> None:
    exported = set(sdk.__all__)
    classified = set(PUBLIC_API_STABILITY)

    assert exported - classified == set(), "classify new exports in plugin_sdk/stability.py"
    assert classified - exported == set(), "stability.py classifies names the SDK no longer exports"


def test_every_testing_kit_export_is_classified() -> None:
    assert set(TESTING_API_STABILITY) == set(sdk_testing.__all__)


def test_stability_lookup() -> None:
    assert get_api_stability("PluginSpec") == "stable"
    assert get_api_stability("BeforeHookSpec") == "experimental"
    assert get_api_stability("_semver_pattern") == "internal"
    with pytest.raises(KeyError, match=r"not a public qdash\.plugin_sdk name"):
        get_api_stability("NoSuchSymbol")


def test_levels_partition_the_public_api() -> None:
    levels = ("stable", "experimental", "deprecated", "internal")
    partition = [symbols_by_stability(level) for level in levels]

    assert symbols_by_stability("internal") == frozenset()
    assert frozenset().union(*partition) == frozenset(sdk.__all__)
    assert sum(len(names) for names in partition) == len(sdk.__all__)


def test_classification_is_read_only() -> None:
    with pytest.raises(TypeError):
        PUBLIC_API_STABILITY["PluginSpec"] = "internal"  # ty: ignore[invalid-assignment]


def test_live_sdk_is_compatible_with_the_committed_baseline(current: Snapshot) -> None:
    baseline = checker.load_snapshot(BASELINE)

    assert baseline["schema_version"] == checker.SCHEMA_VERSION
    assert (
        parse_semver(baseline["sdk_api_version"])[0] == parse_semver(sdk.PLUGIN_SDK_API_VERSION)[0]
    )
    assert checker.compare_api_snapshots(baseline, current) == []


def test_snapshot_is_deterministic_and_json_serializable(current: Snapshot) -> None:
    rendered = checker.render_snapshot(current)

    assert rendered == checker.render_snapshot(checker.extract_stable_api_snapshot())
    assert json.loads(rendered) == current
    assert set(current["symbols"]) == symbols_by_stability("stable") | symbols_by_stability(
        "deprecated"
    )


def test_snapshot_ignores_docstrings_and_private_members(current: Snapshot) -> None:
    rendered = checker.render_snapshot(current)

    assert "docstring" not in rendered
    assert ".py" not in rendered
    for descriptor in current["symbols"].values():
        for group in ("methods", "properties", "class_attributes"):
            assert not any(
                name.startswith("_") and name not in ("__init__", "__call__")
                for name in descriptor.get(group, {})
            )


def _symbol(snapshot: Snapshot, name: str) -> dict[str, Any]:
    return snapshot["symbols"][name]


def _params(snapshot: Snapshot, name: str, method: str | None = None) -> list[dict[str, Any]]:
    descriptor = _symbol(snapshot, name)
    if method is None:
        return descriptor["parameters"]
    return descriptor["methods"][method]["parameters"]


def _param(params: list[dict[str, Any]], name: str) -> dict[str, Any]:
    return next(param for param in params if param["name"] == name)


def _remove_param(params: list[dict[str, Any]], name: str) -> None:
    params.remove(_param(params, name))


def _set_class_attribute(snapshot: Snapshot, name: str, attribute: str, value: object) -> None:
    _symbol(snapshot, name)["class_attributes"][attribute]["value"] = value


Mutation = Callable[[Snapshot], object]

BREAKING: list[tuple[str, Mutation, str, str]] = [
    ("removed symbol", lambda s: s["symbols"].pop("PluginSpec"), "PluginSpec", "removed-symbol"),
    (
        "removed method",
        lambda s: _symbol(s, "BaseBackend")["methods"].pop("accepts_task"),
        "BaseBackend",
        "removed-method",
    ),
    (
        "removed property",
        lambda s: _symbol(s, "ConfigSyncCapability")["properties"].pop("config_root"),
        "ConfigSyncCapability",
        "removed-property",
    ),
    (
        "added abstract method",
        lambda s: _symbol(s, "BaseTask")["abstract_methods"].append("calibrate"),
        "BaseTask",
        "added-abstract-method",
    ),
    (
        "added protocol member",
        lambda s: _symbol(s, "ClosableHook")["abstract_methods"].append("flush"),
        "ClosableHook",
        "added-abstract-method",
    ),
    (
        "added required function parameter",
        lambda s: _params(s, "convert_unit").append(
            {"name": "precision", "kind": "keyword_only", "required": True}
        ),
        "convert_unit",
        "added-required-parameter",
    ),
    (
        "added required method parameter",
        lambda s: _params(s, "BaseBackend", "prepare_for_execution").append(
            {"name": "attempt", "kind": "positional_or_keyword", "required": True}
        ),
        "BaseBackend.prepare_for_execution",
        "added-required-parameter",
    ),
    (
        "removed parameter",
        lambda s: _remove_param(_params(s, "convert_unit"), "to_unit"),
        "convert_unit",
        "removed-parameter",
    ),
    (
        "renamed parameter",
        lambda s: _param(_params(s, "convert_unit"), "value").update(name="amount"),
        "convert_unit",
        "removed-parameter",
    ),
    (
        "positional parameter became keyword-only",
        lambda s: _param(_params(s, "convert_unit"), "value").update(kind="keyword_only"),
        "convert_unit",
        "parameter-kind-changed",
    ),
    (
        "positional parameter became positional-only",
        lambda s: _param(_params(s, "parse_unit"), "raw").update(kind="positional_only"),
        "parse_unit",
        "parameter-kind-changed",
    ),
    (
        "optional parameter became required",
        lambda s: _param(
            _params(s, "CalibrationNoteCapability", "update_note"), "project_id"
        ).update(required=True),
        "CalibrationNoteCapability.update_note",
        "parameter-became-required",
    ),
    (
        "positional parameters reordered",
        lambda s: _params(s, "BaseTask", "postprocess").reverse(),
        "BaseTask.postprocess",
        "parameter-moved",
    ),
    (
        "method became a staticmethod",
        lambda s: _symbol(s, "BaseBackend")["methods"]["accepts_task"].update(kind="staticmethod"),
        "BaseBackend.accepts_task",
        "method-kind-changed",
    ),
    (
        "removed dataclass field",
        lambda s: _symbol(s, "PluginSpec")["fields"].pop("description"),
        "PluginSpec",
        "removed-field",
    ),
    (
        "optional dataclass field became required",
        lambda s: _symbol(s, "PluginSpec")["fields"]["description"].update(required=True),
        "PluginSpec",
        "field-became-required",
    ),
    (
        "added required dataclass field",
        lambda s: _symbol(s, "PluginSpec")["fields"].update(
            {"license": {"init": True, "required": True, "kw_only": True, "default_present": False}}
        ),
        "PluginSpec",
        "added-required-field",
    ),
    (
        "positional dataclass field moved",
        lambda s: _symbol(s, "FigureArtifact")["fields"]["png_bytes"].update(position=2),
        "FigureArtifact",
        "field-moved",
    ),
    (
        "dataclass became keyword-only",
        lambda s: _symbol(s, "FigureArtifact").update(kw_only=True),
        "FigureArtifact",
        "became-keyword-only",
    ),
    (
        "dataclass field became keyword-only",
        lambda s: _symbol(s, "FigureArtifact")["fields"]["png_bytes"].update(kw_only=True),
        "FigureArtifact",
        "field-became-keyword-only",
    ),
    (
        "frozen changed",
        lambda s: _symbol(s, "PluginSpec").update(frozen=not _symbol(s, "PluginSpec")["frozen"]),
        "PluginSpec",
        "frozen-changed",
    ),
    (
        "removed pydantic field",
        lambda s: _symbol(s, "PostProcessResult")["fields"].pop("warnings"),
        "PostProcessResult",
        "removed-field",
    ),
    (
        "optional pydantic field became required",
        lambda s: _symbol(s, "PostProcessResult")["fields"]["validation_error"].update(
            required=True
        ),
        "PostProcessResult",
        "field-became-required",
    ),
    (
        "pydantic field alias changed",
        lambda s: _symbol(s, "PostProcessResult")["fields"]["warnings"].update(alias="notes"),
        "PostProcessResult",
        "field-alias-changed",
    ),
    (
        "pydantic model forbids extra fields",
        lambda s: _symbol(s, "PostProcessResult").update(extra="forbid"),
        "PostProcessResult",
        "extra-forbidden",
    ),
    (
        "removed enum member",
        lambda s: _symbol(s, "Unit")["members"].pop("us"),
        "Unit",
        "removed-enum-member",
    ),
    (
        "changed enum member value",
        lambda s: _symbol(s, "Unit")["members"].update(us="us"),
        "Unit",
        "changed-enum-value",
    ),
    (
        "changed constant value",
        lambda s: _symbol(s, "PNG_SIGNATURE").update(value="00"),
        "PNG_SIGNATURE",
        "changed-constant-value",
    ),
    (
        "changed constant type",
        lambda s: _symbol(s, "PNG_SIGNATURE").update(type="str", value="png"),
        "PNG_SIGNATURE",
        "changed-constant-type",
    ),
    (
        "removed constant member",
        lambda s: _symbol(s, "ALLOWED_FIGURE_ROLES")["members"].remove("marked"),
        "ALLOWED_FIGURE_ROLES",
        "removed-constant-member",
    ),
    (
        "changed task type constant",
        lambda s: _set_class_attribute(s, "TaskTypes", "QUBIT", "single_qubit"),
        "TaskTypes",
        "changed-constant-value",
    ),
    (
        "changed event type",
        lambda s: _set_class_attribute(s, "TaskFailedEvent", "event_type", "task.error"),
        "TaskFailedEvent",
        "changed-constant-value",
    ),
    (
        "removed class attribute",
        lambda s: _symbol(s, "TaskTypes")["class_attributes"].pop("MUX"),
        "TaskTypes",
        "removed-class-attribute",
    ),
    (
        "removed literal value",
        lambda s: _symbol(s, "TaskType")["values"].remove("mux"),
        "TaskType",
        "removed-literal-value",
    ),
    (
        "removed base class",
        lambda s: _symbol(s, "ChipSetupError")["bases"].remove("ValueError"),
        "ChipSetupError",
        "removed-base-class",
    ),
    (
        "class became a function",
        lambda s: s["symbols"].update(PluginSpec={"kind": "function", "parameters": []}),
        "PluginSpec",
        "kind-changed",
    ),
    (
        "dataclass became a plain class",
        lambda s: _symbol(s, "BackendManifest").update(kind="class"),
        "BackendManifest",
        "kind-changed",
    ),
]


@pytest.mark.parametrize(
    ("mutate", "symbol", "rule"),
    [pytest.param(mutate, symbol, rule, id=case) for case, mutate, symbol, rule in BREAKING],
)
def test_breaking_change_is_detected(
    current: Snapshot, mutate: Mutation, symbol: str, rule: str
) -> None:
    changed = copy.deepcopy(current)
    mutate(changed)

    found = checker.compare_api_snapshots(current, changed)

    assert (symbol, rule) in [(change.symbol, change.rule) for change in found], found


COMPATIBLE: list[tuple[str, Mutation]] = [
    (
        "new symbol",
        lambda s: s["symbols"].update(NewContract={"kind": "function", "parameters": []}),
    ),
    (
        "new optional positional parameter",
        lambda s: _params(s, "convert_unit").append(
            {"name": "precision", "kind": "positional_or_keyword", "required": False}
        ),
    ),
    (
        "new optional keyword-only parameter",
        lambda s: _params(s, "BaseTask", "postprocess").append(
            {"name": "context", "kind": "keyword_only", "required": False}
        ),
    ),
    (
        "new *args and **kwargs",
        lambda s: _params(s, "resolve_qid").extend(
            [
                {"name": "args", "kind": "var_positional", "required": False},
                {"name": "kwargs", "kind": "var_keyword", "required": False},
            ]
        ),
    ),
    (
        "required parameter became optional",
        lambda s: _param(_params(s, "parse_unit"), "raw").update(required=False),
    ),
    (
        "keyword-only parameter became positional-or-keyword",
        lambda s: _param(
            _params(s, "InputParameterSpec", "required_database"), "user_override"
        ).update(kind="positional_or_keyword"),
    ),
    (
        "new optional dataclass field",
        lambda s: _symbol(s, "PluginSpec")["fields"].update(
            {"license": {"init": True, "required": False, "kw_only": True, "default_present": True}}
        ),
    ),
    (
        "new optional pydantic field",
        lambda s: _symbol(s, "PostProcessResult")["fields"].update(
            {"provenance": {"required": False, "alias": None}}
        ),
    ),
    (
        "new concrete method",
        lambda s: _symbol(s, "BaseBackend")["methods"].update(
            {"health": {"kind": "method", "abstract": False, "parameters": []}}
        ),
    ),
    ("new property", lambda s: _symbol(s, "BaseBackend")["properties"].update(uptime={})),
    ("new enum member", lambda s: _symbol(s, "Unit")["members"].update(mV="mV")),
    (
        "new constant member",
        lambda s: _symbol(s, "ALLOWED_FIGURE_ROLES")["members"].append("annotated"),
    ),
    ("new literal value", lambda s: _symbol(s, "TaskType")["values"].append("readout")),
    (
        "abstract method became concrete",
        lambda s: _symbol(s, "BaseBackend")["abstract_methods"].remove("connect"),
    ),
    (
        "stable name deprecated",
        lambda s: _symbol(s, "run_logger").update(stability="deprecated"),
    ),
]


@pytest.mark.parametrize("mutate", [pytest.param(mutate, id=case) for case, mutate in COMPATIBLE])
def test_backward_compatible_change_passes(current: Snapshot, mutate: Mutation) -> None:
    changed = copy.deepcopy(current)
    mutate(changed)

    assert checker.compare_api_snapshots(current, changed) == []


def test_check_command_passes_on_the_committed_baseline(capsys: pytest.CaptureFixture[str]) -> None:
    assert checker.main(["--check", "--baseline", str(BASELINE)]) == 0
    assert "compatible with the baseline" in capsys.readouterr().out


def test_check_command_fails_and_names_the_break(
    current: Snapshot, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    baseline = copy.deepcopy(current)
    baseline["symbols"]["RemovedContract"] = {"kind": "function", "parameters": []}
    path = tmp_path / "api_baseline.json"
    path.write_text(checker.render_snapshot(baseline), encoding="utf-8")

    assert checker.main(["--check", "--baseline", str(path)]) == 1
    err = capsys.readouterr().err
    assert "RemovedContract: [removed-symbol]" in err
    assert path.read_text(encoding="utf-8") == checker.render_snapshot(baseline), (
        "--check must never rewrite the baseline"
    )


def test_check_command_reports_unbaselined_additions(
    current: Snapshot, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    baseline = copy.deepcopy(current)
    baseline["symbols"].pop("run_logger")
    path = tmp_path / "api_baseline.json"
    path.write_text(checker.render_snapshot(baseline), encoding="utf-8")

    assert checker.main(["--check", "--baseline", str(path)]) == 0
    assert "not yet in the baseline: run_logger" in capsys.readouterr().out


def test_check_command_fails_without_a_baseline(tmp_path: Path) -> None:
    assert checker.main(["--check", "--baseline", str(tmp_path / "missing.json")]) == 1


def test_update_baseline_writes_the_sorted_snapshot(current: Snapshot, tmp_path: Path) -> None:
    path = tmp_path / "api_baseline.json"

    assert checker.main(["--update-baseline", "--baseline", str(path)]) == 0
    text = path.read_text(encoding="utf-8")
    assert text == checker.render_snapshot(current)
    assert text.startswith('{\n  "schema_version": 1,\n  "sdk_api_version": ')
    assert text.endswith("}\n")


def _with_sdk_api_version(snapshot: Snapshot, version: object) -> Snapshot:
    changed = copy.deepcopy(snapshot)
    _symbol(changed, "PLUGIN_SDK_API_VERSION")["value"] = version
    return changed


@pytest.mark.parametrize(
    ("old", "new"), [("1.0.0", "1.1.0"), ("1.0.0", "1.0.1"), ("1.2.3", "1.2.3")]
)
def test_forward_minor_or_patch_contract_bump_is_compatible(
    current: Snapshot, old: str, new: str
) -> None:
    found = checker.compare_api_snapshots(
        _with_sdk_api_version(current, old), _with_sdk_api_version(current, new)
    )

    assert found == []


@pytest.mark.parametrize(
    ("old", "new"),
    [("1.1.0", "1.0.0"), ("1.0.1", "1.0.0"), ("1.0.0", "2.0.0"), ("1.0.0", "1.1"), ("1.0.0", None)],
)
def test_contract_downgrade_major_bump_or_malformed_version_is_breaking(
    current: Snapshot, old: str, new: object
) -> None:
    found = checker.compare_api_snapshots(
        _with_sdk_api_version(current, old), _with_sdk_api_version(current, new)
    )

    assert [(change.symbol, change.rule) for change in found] == [
        ("PLUGIN_SDK_API_VERSION", "incompatible-sdk-api-version")
    ]


def _kwargs_only(**kwargs: object) -> None: ...


def _kwargs_with_required(*, required: object, **kwargs: object) -> None: ...


def _kwargs_with_optional(*, optional: object = 1, **kwargs: object) -> None: ...


def _args_only(*args: object) -> None: ...


def _args_with_required(required: object, *args: object) -> None: ...


def _compare_signatures(
    current: Snapshot, before: Callable[..., None], after: Callable[..., None]
) -> list[tuple[str, str]]:
    old, new = copy.deepcopy(current), copy.deepcopy(current)
    _symbol(old, "convert_unit")["parameters"] = checker._parameters(before, drop_first=False)
    _symbol(new, "convert_unit")["parameters"] = checker._parameters(after, drop_first=False)
    return [(change.symbol, change.rule) for change in checker.compare_api_snapshots(old, new)]


@pytest.mark.parametrize(
    ("before", "after"),
    [(_kwargs_only, _kwargs_with_required), (_args_only, _args_with_required)],
    ids=["keyword-only beside **kwargs", "positional before *args"],
)
def test_new_required_parameter_is_breaking_even_beside_var_parameters(
    current: Snapshot, before: Callable[..., None], after: Callable[..., None]
) -> None:
    # f() was a valid call before the change and raises TypeError after it.
    assert _compare_signatures(current, before, after) == [
        ("convert_unit", "added-required-parameter")
    ]


def test_new_optional_keyword_beside_kwargs_is_compatible(current: Snapshot) -> None:
    assert _compare_signatures(current, _kwargs_only, _kwargs_with_optional) == []
