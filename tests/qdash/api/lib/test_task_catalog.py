import ast
import json
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

import pytest

from qdash.api.lib.backend_manifest import (
    clear_backend_manifest_cache,
    register_backend_manifest,
)
from qdash.api.lib.task_catalog import (
    NO_PARAMETER_HELPERS,
    ConstantCollector,
    ParameterHelpers,
    TaskCatalog,
    TaskCatalogError,
    UnsupportedExpressionError,
    build_task_catalog,
    discover_tasks,
    evaluate_expression,
    extract_parameter_metadata,
    extract_run_parameters,
    extract_tasks_from_source,
    installed_parameter_helpers,
    render_task_catalog,
)
from qdash.api.lib.task_catalog import catalog as catalog_module
from qdash.api.lib.task_catalog import parameter_helpers as parameter_helpers_module
from qdash.api.lib.task_catalog.catalog import select_tasks_by_name
from qdash.api.lib.task_catalog.constants import MAX_IMPORT_DEPTH
from qdash.api.lib.task_catalog.expressions import MAX_EXPRESSION_NODES, validate_value
from qdash.api.lib.task_catalog.registry import read_parameter_definitions
from qdash.api.schemas.task_file import TaskInfo
from qdash.plugin_sdk import BackendCapability, BackendManifest

QDASH_TASKS_DIR = Path(__file__).resolve().parents[4] / "src/qdash/workflow/calibtasks"
NORMALIZATION_INPUT_UNITS = {"signal_amplitude": "a.u.", "signal_angle": "rad"}


@dataclass(frozen=True)
class _LabParameterHelpers(BackendCapability):
    """A plugin's helpers: ``shared_duration()`` and ``**normalization_inputs(...)``."""

    def task_catalog_parameter_defaults(self, helper: str) -> dict[str, object] | None:
        if helper != "shared_duration":
            return None
        return {"unit": "ns", "value_type": "float", "default_value": 512, "description": "Shared"}

    def expand_task_catalog_parameters(
        self, helper: str, options: Mapping[str, object]
    ) -> dict[str, dict[str, object]] | None:
        if helper != "normalization_inputs" or not options.keys() <= {"prefix", "qid_role"}:
            return None
        prefix, qid_role = options.get("prefix", ""), options.get("qid_role", "self")
        if not isinstance(prefix, str) or not isinstance(qid_role, str):
            return None
        return {
            f"{prefix}{name}": {
                "resolution": "database_required",
                "user_override": "allowed",
                "default_value": None,
                "parameter_name": name,
                "qid_role": qid_role,
                "unit": unit,
                "ui_group": "Normalization",
                "ui_group_collapsed": True,
            }
            for name, unit in NORMALIZATION_INPUT_UNITS.items()
        }


LAB_HELPERS = ParameterHelpers.of([_LabParameterHelpers()])


def _normalization_inputs(prefix: str = "", qid_role: str = "self") -> dict[str, object]:
    return {
        f"{prefix}{name}": {
            "resolution": "database_required",
            "user_override": "allowed",
            "default_value": None,
            "parameter_name": name,
            "qid_role": qid_role,
            "unit": unit,
            "ui_group": "Normalization",
            "ui_group_collapsed": True,
        }
        for name, unit in NORMALIZATION_INPUT_UNITS.items()
    }


def _expr(source: str) -> ast.expr:
    return ast.parse(source, mode="eval").body


def _write(path: Path, source: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source, encoding="utf-8")
    return path


def _collect(collector: ConstantCollector, path: Path) -> dict[str, object]:
    return collector.collect(ast.parse(path.read_text(encoding="utf-8")), path)


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("'text'", "text"),
        ("True", True),
        ("-3", -3),
        ("+2.5", 2.5),
        ("(1, [2, 3])", (1, [2, 3])),
        ("7 // 2 + 7 % 2 - 2 ** 3 * 1 / 4", 3 + 1 - 2.0),
        ("'ab' * 2", "abab"),
        ("SCALE * 2", 200),
        ("math.sqrt(16)", 4.0),
        ("np.log10(SCALE)", 2.0),
    ],
)
def test_evaluator_accepts_documented_forms(source: str, expected: object) -> None:
    assert evaluate_expression(_expr(source), {"SCALE": 100}) == expected


@pytest.mark.parametrize(
    "source",
    [
        "None",
        "b'bytes'",
        "1j",
        "...",
        "{'a': 1}",
        "{1}",
        "[x for x in ()]",
        "obj.attr",
        "items[0]",
        "UNKNOWN",
        "not True",
        "1 << 2",
        "1 < 2",
        "os.getcwd()",
        "open('x')",
        "math.floor(1.5)",
        "math.sqrt(x=4)",
        "math.sqrt(*ARGS)",
        "numpy.sqrt(4)",
        "f'{SCALE}'",
        "2 ** 2000",
        "'a' * 1_000_000",
    ],
)
def test_evaluator_rejects_unsupported_expressions(source: str) -> None:
    with pytest.raises(UnsupportedExpressionError):
        evaluate_expression(_expr(source), {"SCALE": 1, "ARGS": (4,)})


@pytest.mark.parametrize(
    "source",
    ["1e999", "-1e999", "1e308 * 10", "(-1) ** 0.5", "[1.0, 1e999]"],
)
def test_evaluator_rejects_non_finite_and_complex_results(source: str) -> None:
    with pytest.raises(UnsupportedExpressionError):
        evaluate_expression(_expr(source), {})


@pytest.mark.parametrize(
    ("source", "error"),
    [("1 / 0", ZeroDivisionError), ("math.log(0)", ValueError), ("10.0 ** 400", OverflowError)],
)
def test_evaluator_propagates_arithmetic_failures(source: str, error: type[Exception]) -> None:
    with pytest.raises(error):
        evaluate_expression(_expr(source), {})


@pytest.mark.parametrize(
    "source",
    [
        "'%100001s' % 'x'",
        "'%d' % 5",
        "('a' * 100000) + ('a' * 100000)",
        "[0] * 60000 + [0] * 60000",
        "2 ** 100 ** 100",
        "(2 ** 1000) ** 1000",
        "10 ** 1000 * 10 ** 1000 * 10 ** 1000",
        "1" + "0" * 2000,
    ],
    ids=[
        "string-format",
        "string-format-number",
        "string-concatenation",
        "list-concatenation",
        "chained-power",
        "power-of-large-base",
        "large-product",
        "large-literal",
    ],
)
def test_evaluator_enforces_resource_limits(source: str) -> None:
    with pytest.raises(UnsupportedExpressionError):
        evaluate_expression(_expr(source), {})


def test_evaluator_rejects_expressions_with_too_many_nodes() -> None:
    # A flat list stays shallow, so it parses on every supported Python version.
    node = _expr("[" + ", ".join(["1"] * MAX_EXPRESSION_NODES) + "]")

    with pytest.raises(UnsupportedExpressionError, match="too large"):
        evaluate_expression(node, {})


def test_evaluator_rejects_expressions_nested_too_deeply() -> None:
    # Built directly: ast.parse itself refuses sources this deep on Python 3.11.
    node: ast.expr = ast.Constant(1)
    for _ in range(3_000):
        node = ast.UnaryOp(op=ast.UAdd(), operand=node)

    with pytest.raises(UnsupportedExpressionError, match="nested too deeply"):
        evaluate_expression(node, {})


def test_evaluator_keeps_numeric_modulo_and_bounded_sequences() -> None:
    assert evaluate_expression(_expr("7 % 3 + 7.5 % 2"), {}) == 2.5
    assert evaluate_expression(_expr("'a' * 50000 + 'b' * 50000"), {}) == "a" * 50000 + "b" * 50000


def test_evaluator_counts_every_reference_to_shared_containers() -> None:
    with pytest.raises(UnsupportedExpressionError, match="too large"):
        evaluate_expression(_expr("[ROW] * 1000"), {"ROW": [0.0] * 1000})


@pytest.mark.parametrize(
    "value",
    [
        {"limit": float("inf")},
        {float("nan"): 1},
        [{"nested": (1.0, [float("-inf")])}],
        {1, 2j},
    ],
)
def test_validate_value_checks_nested_containers(value: object) -> None:
    with pytest.raises(UnsupportedExpressionError):
        validate_value(value)


def test_render_task_catalog_refuses_non_finite_values() -> None:
    with pytest.raises(ValueError, match="JSON compliant"):
        render_task_catalog({"version": 1, "backends": {"qubex": [{"value": float("nan")}]}})


def test_constants_resolve_forward_references_and_skip_unsupported_values() -> None:
    module = ast.parse(
        "A = 2\n"
        "B = math.sqrt(A * 8)\n"
        "C: tuple = (A, -B, A // 3, 2**3)\n"
        "D = open('x')\n"
        "E = A + D\n"
        "F = G * 2\n"
        "G = 5\n"
        "H = 1e999\n"
        "a, b = 1, 2\n"
        "lower = 3\n"
    )

    assert ConstantCollector(import_roots=()).collect(module) == {
        "A": 2,
        "B": 4.0,
        "C": (2, -4.0, 0, 8),
        "F": 10,
        "G": 5,
        "lower": 3,
    }


def test_constants_follow_nested_absolute_imports_with_aliases(tmp_path: Path) -> None:
    root = tmp_path / "root"
    _write(root / "pkg" / "__init__.py", "PACKAGE = 'pkg'\n")
    _write(root / "pkg" / "base.py", "BASE = 4\n")
    _write(root / "pkg" / "derived.py", "from pkg.base import BASE\nDERIVED = BASE * 2\n")
    task = _write(
        tmp_path / "task.py",
        "from pkg.derived import DERIVED as SHOTS, BASE\n"
        "from pkg import PACKAGE\n"
        "from pkg.derived import lowercase\n"
        "INTERVAL = SHOTS * 10\n",
    )

    constants = _collect(ConstantCollector(import_roots=(root,)), task)

    assert constants == {"SHOTS": 8, "BASE": 4, "PACKAGE": "pkg", "INTERVAL": 80}


def test_constants_prefer_the_first_import_root(tmp_path: Path) -> None:
    _write(tmp_path / "first" / "mod.py", "VALUE = 1\n")
    _write(tmp_path / "second" / "mod.py", "VALUE = 2\n")
    task = _write(tmp_path / "task.py", "from mod import VALUE\n")
    collector = ConstantCollector(import_roots=(tmp_path / "first", tmp_path / "second"))

    assert _collect(collector, task) == {"VALUE": 1}


def test_constants_skip_imports_already_defined_locally(tmp_path: Path) -> None:
    _write(tmp_path / "root" / "mod.py", "VALUE = 1\n")
    task = _write(tmp_path / "task.py", "VALUE = 3\nfrom mod import VALUE\n")

    assert _collect(ConstantCollector(import_roots=(tmp_path / "root",)), task) == {"VALUE": 3}


def test_constants_check_the_alias_an_import_binds(tmp_path: Path) -> None:
    _write(tmp_path / "root" / "mod.py", "VALUE = 1\n")
    task = _write(tmp_path / "task.py", "VALUE = 3\nfrom mod import VALUE as OTHER\n")

    constants = _collect(ConstantCollector(import_roots=(tmp_path / "root",)), task)

    assert constants == {"VALUE": 3, "OTHER": 1}


def test_constants_follow_relative_imports_inside_roots(tmp_path: Path) -> None:
    root = tmp_path / "root"
    _write(root / "pkg" / "shared.py", "SHARED = 3\n")
    _write(root / "pkg" / "sub" / "near.py", "NEAR = 1\n")
    task = _write(
        root / "pkg" / "sub" / "task.py",
        "from .near import NEAR\nfrom ..shared import SHARED\nTOTAL = NEAR + SHARED\n",
    )

    constants = _collect(ConstantCollector(import_roots=(root,)), task)

    assert constants == {"NEAR": 1, "SHARED": 3, "TOTAL": 4}


def test_relative_imports_need_the_importing_file(tmp_path: Path) -> None:
    _write(tmp_path / "near.py", "NEAR = 1\n")
    module = ast.parse("from .near import NEAR\n")

    assert ConstantCollector(import_roots=(tmp_path,)).collect(module) == {}


def test_relative_imports_cannot_leave_the_import_roots(tmp_path: Path) -> None:
    root = tmp_path / "root"
    _write(tmp_path / "secret.py", "SECRET = 'outside'\n")
    task = _write(root / "task.py", "from ..secret import SECRET\n")

    assert _collect(ConstantCollector(import_roots=(root,)), task) == {}


def test_relative_imports_cannot_climb_above_the_filesystem_root(tmp_path: Path) -> None:
    task = _write(tmp_path / "task.py", "from " + "." * 200 + "secret import SECRET\n")

    assert _collect(ConstantCollector(import_roots=(tmp_path,)), task) == {}


def test_absolute_imports_do_not_follow_links_out_of_their_root(tmp_path: Path) -> None:
    root = tmp_path / "root"
    outside = _write(tmp_path / "outside" / "mod.py", "SECRET = 'outside'\n")
    root.mkdir()
    (root / "mod.py").symlink_to(outside)
    (root / "pkg").symlink_to(outside.parent, target_is_directory=True)
    task = _write(tmp_path / "task.py", "from mod import SECRET\nfrom pkg.mod import SECRET as S\n")

    assert _collect(ConstantCollector(import_roots=(root,)), task) == {}


def test_import_cycles_stop_and_keep_resolved_constants(tmp_path: Path) -> None:
    root = tmp_path / "root"
    _write(root / "a.py", "from b import B\nA = 1\n")
    _write(root / "b.py", "from a import A\nB = 2\nA_PLUS = A + 1\n")
    task = _write(root / "task.py", "from task import OTHER\nfrom a import A, B\nSELF = 3\n")

    constants = _collect(ConstantCollector(import_roots=(root,)), task)

    assert constants == {"A": 1, "B": 2, "SELF": 3}


def test_unresolvable_and_invalid_imported_modules_contribute_nothing(tmp_path: Path) -> None:
    root = tmp_path / "root"
    _write(root / "broken.py", "VALUE = (\n")
    (root / "binary.py").write_bytes(b"VALUE = '\xff'\n")
    task = _write(
        tmp_path / "task.py",
        "from broken import VALUE\nfrom binary import OTHER\nfrom missing import GONE\nLOCAL = 1\n",
    )

    assert _collect(ConstantCollector(import_roots=(root,)), task) == {"LOCAL": 1}


def test_imported_modules_are_parsed_not_executed(tmp_path: Path) -> None:
    root = tmp_path / "root"
    marker = tmp_path / "executed"
    _write(
        root / "loud.py",
        f"open({str(marker)!r}, 'w').write('ran')\n"
        "raise SystemExit('modules must not be imported')\n"
        "VALUE = 5\n",
    )
    task = _write(tmp_path / "task.py", "from loud import VALUE\n")

    assert _collect(ConstantCollector(import_roots=(root,)), task) == {"VALUE": 5}
    assert not marker.exists()


def test_extract_parameter_metadata_understands_named_spec_constructors() -> None:
    node = _expr(
        """{
            "frequency": InputParameterSpec.required_database(unit="GHz"),
            "amplitude": InputParameterSpec.database_or_default(
                default=0.1,
                user_override="forbidden",
                greater_than=0.0,
            ),
            "coarse_amplitude": InputParameterSpec.database_or_default(
                default=0.0625,
                greater_than_or_equal=0.0001,
                less_than_or_equal=1.0,
            ),
            "anharmonicity": InputParameterSpec.database_optional(
                unit="GHz",
                user_override="forbidden",
                less_than=0,
            ),
            "dependency": None,
            "ignored": 3,
            1: InputParameterSpec.default_only(default=1),
        }"""
    )

    assert extract_parameter_metadata(node) == {
        "frequency": {
            "resolution": "database_required",
            "user_override": "allowed",
            "default_value": None,
            "unit": "GHz",
        },
        "amplitude": {
            "resolution": "database_or_default",
            "user_override": "forbidden",
            "default_value": 0.1,
            "greater_than": 0.0,
        },
        "coarse_amplitude": {
            "resolution": "database_or_default",
            "user_override": "allowed",
            "default_value": 0.0625,
            "greater_than_or_equal": 0.0001,
            "less_than_or_equal": 1.0,
        },
        "anharmonicity": {
            "resolution": "database_optional",
            "user_override": "forbidden",
            "default_value": None,
            "unit": "GHz",
            "less_than": 0,
        },
        "dependency": {},
    }


def test_extract_parameter_metadata_reads_unit_members_and_drops_unknown_ones() -> None:
    node = _expr(
        """{
            "t1": OutputParameterSpec(unit=Unit.us),
            "amplitude": OutputParameterSpec(unit=Unit.none),
            "frequency": OutputParameterSpec(unit=Unit.GHz),
            "typo": OutputParameterSpec(unit=Unit.KHz, description="kept"),
            "foreign": OutputParameterSpec(unit=Other.GHz, description="kept"),
        }"""
    )

    assert extract_parameter_metadata(node) == {
        "t1": {"unit": "μs"},
        "amplitude": {"unit": ""},
        "frequency": {"unit": "GHz"},
        "typo": {"description": "kept"},
        "foreign": {"description": "kept"},
    }


def test_extract_parameter_metadata_normalizes_unit_labels() -> None:
    node = _expr(
        """{
            "alias": OutputParameterSpec(unit="us"),
            "custom": OutputParameterSpec(unit=" dBm "),
            "constant": RunParameterSpec(unit=POWER_UNIT),
            "control": OutputParameterSpec(unit="m\\nV", description="kept"),
            "number": OutputParameterSpec(unit=3, description="kept"),
        }"""
    )

    assert extract_parameter_metadata(node, {"POWER_UNIT": "mW"}) == {
        "alias": {"unit": "μs"},
        "custom": {"unit": "dBm"},
        "constant": {"unit": "mW"},
        "control": {"description": "kept"},
        "number": {"description": "kept"},
    }


def test_extract_parameter_metadata_evaluates_defaults_and_drops_unreadable_values() -> None:
    node = _expr(
        """{
            "shots": RunParameterModel(default=SHOTS * 2, unit="", unknown_key=1),
            "range": RunParameterModel(default=(2.0, np.log10(100), 51)),
            "huge": RunParameterModel(default=1e999),
            "nested": Spec.default_only(default={"limit": 1e999, "ok": 1.0}),
            "mapping": Spec.default_only(default={"ok": [1.0, 2.0]}),
            "call": RunParameterModel(default=compute(), description="kept"),
        }"""
    )

    assert extract_parameter_metadata(node, {"SHOTS": 512}) == {
        "shots": {"default_value": 1024, "unit": ""},
        "range": {"default_value": (2.0, 2.0, 51)},
        "huge": {},
        "nested": {"resolution": "default_only", "user_override": "allowed"},
        "mapping": {
            "resolution": "default_only",
            "user_override": "allowed",
            "default_value": {"ok": [1.0, 2.0]},
        },
        "call": {"description": "kept"},
    }


def test_extract_parameter_metadata_expands_plugin_helper_calls() -> None:
    node = _expr(
        """{
            **normalization_inputs(),
            **normalization_inputs(prefix="control_", qid_role="control"),
            **normalization_inputs(prefix=PREFIX),
            **normalization_inputs("target_"),
            **normalization_inputs(**OPTIONS),
            **normalization_inputs(unknown="x"),
            **module.normalization_inputs(prefix="module_"),
            **other_helper(),
        }"""
    )

    parameters = extract_parameter_metadata(node, helpers=LAB_HELPERS)

    assert parameters == {**_normalization_inputs(), **_normalization_inputs("control_", "control")}


def test_inputs_builder_expands_plugin_helper_calls() -> None:
    node = _expr('inputs(**normalization_inputs(prefix="target_", qid_role="target"))')

    assert extract_parameter_metadata(node, helpers=LAB_HELPERS) == _normalization_inputs(
        "target_", "target"
    )


def test_run_parameters_start_from_plugin_helper_defaults() -> None:
    node = _expr(
        """{
            "duration": shared_duration(),
            "described": shared_duration(description="Task specific", unknown=1),
            "plain": unknown_helper(unit="ns"),
        }"""
    )

    parameters = extract_run_parameters(node, helpers=LAB_HELPERS)

    assert parameters == {
        "duration": {"unit": "ns", "value_type": "float", "value": 512, "description": "Shared"},
        "described": {
            "unit": "ns",
            "value_type": "float",
            "value": 512,
            "description": "Task specific",
        },
        "plain": {"unit": "ns"},
    }


def test_helper_calls_are_skipped_without_plugin_helpers() -> None:
    node = _expr('{**normalization_inputs(), "duration": shared_duration(unit="ns")}')

    assert extract_parameter_metadata(node, helpers=NO_PARAMETER_HELPERS) == {
        "duration": {"unit": "ns"}
    }


@dataclass(frozen=True)
class _UnsafeParameterHelpers(BackendCapability):
    def task_catalog_parameter_defaults(self, helper: str) -> dict[str, object] | None:
        return {"default_value": float("nan"), "unit": "ns", "internal": "dropped"}

    def expand_task_catalog_parameters(
        self, helper: str, options: Mapping[str, object]
    ) -> dict[str, dict[str, object]] | None:
        return {"x": {"default_value": float("inf"), "qid_role": "self", "internal": 1}}


def test_helper_metadata_keeps_only_valid_metadata_keys() -> None:
    node = _expr('{**any_helper(), "value": any_helper()}')

    parameters = extract_parameter_metadata(
        node, helpers=ParameterHelpers.of([_UnsafeParameterHelpers()])
    )

    assert parameters == {"x": {"qid_role": "self"}, "value": {"unit": "ns"}}


@dataclass(frozen=True)
class _BrokenParameterHelpers(BackendCapability):
    def task_catalog_parameter_defaults(self, helper: str) -> dict[str, object] | None:
        raise RuntimeError("broken")

    def expand_task_catalog_parameters(
        self, helper: str, options: Mapping[str, object]
    ) -> dict[str, dict[str, object]] | None:
        raise RuntimeError("broken")


def test_a_failing_helper_capability_is_logged_and_the_next_one_asked(
    caplog: pytest.LogCaptureFixture,
) -> None:
    helpers = ParameterHelpers.of([_BrokenParameterHelpers(), _LabParameterHelpers()])
    node = _expr('{**normalization_inputs(), "duration": shared_duration()}')

    with caplog.at_level(logging.WARNING, logger=parameter_helpers_module.__name__):
        parameters = extract_parameter_metadata(node, helpers=helpers)

    assert parameters == {
        **_normalization_inputs(),
        "duration": {
            "unit": "ns",
            "value_type": "float",
            "default_value": 512,
            "description": "Shared",
        },
    }
    assert [record.getMessage() for record in caplog.records] == [
        (
            "Ignoring the task catalog parameter helper 'normalization_inputs' of "
            "_BrokenParameterHelpers: it failed"
        ),
        (
            "Ignoring the task catalog parameter helper 'shared_duration' of "
            "_BrokenParameterHelpers: it failed"
        ),
    ]


def test_helper_results_are_copied_from_the_capability() -> None:
    shared: dict[str, object] = {"default_value": 1, "unit": "ns"}

    @dataclass(frozen=True)
    class _Shared(BackendCapability):
        def task_catalog_parameter_defaults(self, helper: str) -> dict[str, object] | None:
            return shared

        def expand_task_catalog_parameters(
            self, helper: str, options: Mapping[str, object]
        ) -> dict[str, dict[str, object]] | None:
            return None

    extract_run_parameters(
        _expr('{"duration": shared()}'), helpers=ParameterHelpers.of([_Shared()])
    )

    assert shared == {"default_value": 1, "unit": "ns"}


def test_nested_helper_values_are_isolated_from_the_capability() -> None:
    defaults: dict[str, object] = {"default_value": [1, 2], "unit": "ns"}
    entry: dict[str, object] = {"default_value": {"points": [1, 2]}, "qid_role": "self"}

    @dataclass(frozen=True)
    class _Shared(BackendCapability):
        def task_catalog_parameter_defaults(self, helper: str) -> dict[str, object] | None:
            return defaults

        def expand_task_catalog_parameters(
            self, helper: str, options: Mapping[str, object]
        ) -> dict[str, dict[str, object]] | None:
            return {"entry": entry}

    helpers = ParameterHelpers.of([_Shared()])
    value = helpers.value_defaults("shared")
    expanded = helpers.expand("shared", {})
    assert value is not None
    value_list = value["default_value"]
    entry_dict = expanded["entry"]["default_value"]
    assert isinstance(value_list, list)
    assert isinstance(entry_dict, dict)
    value_list.append(3)
    entry_dict["points"].append(3)

    assert defaults == {"default_value": [1, 2], "unit": "ns"}
    assert entry == {"default_value": {"points": [1, 2]}, "qid_role": "self"}
    assert helpers.value_defaults("shared") == {"default_value": [1, 2], "unit": "ns"}
    assert helpers.expand("shared", {}) == {
        "entry": {"default_value": {"points": [1, 2]}, "qid_role": "self"}
    }


def test_installed_parameter_helpers_come_from_registered_manifests() -> None:
    capability = _LabParameterHelpers()
    register_backend_manifest(BackendManifest(name="lab_hw", capabilities=(capability,)))
    register_backend_manifest(BackendManifest(name="lab_sim", capabilities=(capability,)))
    try:
        providers = installed_parameter_helpers().providers
    finally:
        clear_backend_manifest_cache()

    assert [provider for provider in providers if provider is capability] == [capability]


def test_installed_parameter_helpers_are_empty_when_manifests_fail(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail() -> dict[str, BackendManifest]:
        raise ValueError("duplicate manifest")

    monkeypatch.setattr(parameter_helpers_module, "list_registered_backend_manifests", fail)

    assert installed_parameter_helpers() is NO_PARAMETER_HELPERS


def test_extraction_uses_installed_helpers_by_default() -> None:
    register_backend_manifest(
        BackendManifest(name="lab_hw", capabilities=(_LabParameterHelpers(),))
    )
    try:
        result = extract_tasks_from_source(
            'class Task:\n    name = "Task"\n    input_parameters = {**normalization_inputs()}\n',
            "task.py",
            ConstantCollector(()),
        )
    finally:
        clear_backend_manifest_cache()

    assert result.tasks[0].input_parameters == _normalization_inputs()


def test_extraction_reports_syntax_errors_without_tasks() -> None:
    result = extract_tasks_from_source("class Broken(:\n", "broken.py", ConstantCollector(()))

    assert result.tasks == []
    assert result.documentation_errors == []


@pytest.mark.parametrize("error", [RecursionError, MemoryError, ValueError])
def test_extraction_skips_sources_ast_parse_cannot_build(
    monkeypatch: pytest.MonkeyPatch, error: type[Exception]
) -> None:
    def refuse(*args: object, **kwargs: object) -> ast.Module:
        raise error("refused")

    monkeypatch.setattr(ast, "parse", refuse)

    result = extract_tasks_from_source(
        "class T:\n    name = 'T'\n", "deep.py", ConstantCollector(())
    )

    assert result.tasks == []


def test_constants_skip_imported_modules_ast_parse_cannot_build(tmp_path: Path) -> None:
    root = tmp_path / "root"
    _write(root / "deep.py", "VALUE = " + "-" * 100_000 + "1\n")
    _write(root / "parens.py", "P = " + "(" * 1_000 + "1" + ")" * 1_000 + "\n")
    _write(root / "nul.py", "OTHER = 1\n\x00\n")
    task = _write(
        tmp_path / "task.py",
        "from deep import VALUE\nfrom parens import P\nfrom nul import OTHER\nLOCAL = 2\n",
    )

    assert _collect(ConstantCollector(import_roots=(root,)), task) == {"LOCAL": 2}


@pytest.mark.parametrize(
    ("chain_length", "expected"),
    [(3, {"VALUE": 1}), (MAX_IMPORT_DEPTH + 5, {})],
)
def test_constants_stop_following_imports_past_the_depth_limit(
    tmp_path: Path, chain_length: int, expected: dict[str, object]
) -> None:
    root = tmp_path / "root"
    for index in range(chain_length):
        _write(root / f"m{index}.py", f"from m{index + 1} import VALUE\n")
    _write(root / f"m{chain_length}.py", "VALUE = 1\n")
    task = _write(tmp_path / "task.py", "from m0 import VALUE\n")

    assert _collect(ConstantCollector(import_roots=(root,)), task) == expected


def test_extraction_reads_task_classes_with_module_constants() -> None:
    source = (
        "SHOTS = 128\n"
        "class Helper:\n"
        "    name = ''\n"
        "class Task:\n"
        '    """Doc."""\n'
        "    name: str = 'Task'\n"
        "    task_type = 'qubit'\n"
        "    run_parameters = {'shots': RunParameterModel(default=SHOTS)}\n"
        "    output_parameters = {'freq': None, 'amp': None}\n"
    )

    result = extract_tasks_from_source(source, "tasks.py", ConstantCollector(()))

    assert [task.model_dump(exclude={"category", "enabled"}) for task in result.tasks] == [
        {
            "name": "Task",
            "class_name": "Task",
            "task_type": "qubit",
            "description": "Doc.",
            "documentation": None,
            "file_path": "tasks.py",
            "input_parameters": {},
            "run_parameters": {"shots": {"value": 128}},
            "output_parameters": ["freq", "amp"],
        }
    ]


def test_discovery_orders_tasks_by_path_and_resolves_relative_imports(tmp_path: Path) -> None:
    backend = tmp_path / "qubex"
    _write(backend / "z_last.py", "class Z:\n    name = 'Z'\n")
    _write(backend / "shared.py", "SHOTS = 64\n")
    _write(backend / "__init__.py", "class Ignored:\n    name = 'Ignored'\n")
    _write(
        backend / "a" / "task.py",
        "from ..shared import SHOTS\n"
        "class A:\n"
        "    name = 'A'\n"
        "    run_parameters = {'shots': RunParameterModel(default=SHOTS)}\n",
    )

    discovery = discover_tasks(tmp_path, backend)

    assert [(task.name, task.file_path) for task in discovery.tasks] == [
        ("A", "a/task.py"),
        ("Z", "z_last.py"),
    ]
    assert discovery.tasks[0].run_parameters == {"shots": {"value": 64}}


def _task(name: str, **fields: object) -> TaskInfo:
    return TaskInfo.model_validate(
        {"name": name, "class_name": name, "file_path": "t.py", **fields}
    )


def test_select_tasks_by_name_prefers_the_most_complete_declaration() -> None:
    first = _task("T")
    typed = _task("T", task_type="qubit")
    richer = _task("T", task_type="qubit", input_parameters={"a": {}})
    tie = _task("T", task_type="qubit", run_parameters={"b": {"value": 1}})

    assert select_tasks_by_name([first, typed, richer, tie])["T"] is richer


@pytest.fixture
def catalog_tree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(
        catalog_module, "resolve_inherited_tasks", lambda backend, _lender_tasks: ["Shared"]
    )
    _write(
        tmp_path / "qubex" / "tasks.py",
        "class Shared:\n"
        "    name = 'Shared'\n"
        "    task_type = 'qubit'\n"
        "    run_parameters = {'shots': RunParameterModel(default=2 ** 10)}\n"
        "class Beta:\n"
        "    name = 'Beta'\n",
    )
    _write(tmp_path / "qubex_emulator" / "tasks.py", "class Own:\n    name = 'Own'\n")
    _write(tmp_path / "_private" / "tasks.py", "class Hidden:\n    name = 'Hidden'\n")
    return tmp_path


def test_build_task_catalog_is_deterministic_and_inherits_emulator_tasks(
    catalog_tree: Path,
) -> None:
    rendered = render_task_catalog(build_task_catalog(catalog_tree))

    assert rendered == render_task_catalog(build_task_catalog(catalog_tree))
    catalog = json.loads(rendered)
    assert catalog["version"] == 1
    assert set(catalog["backends"]) == {"qubex_emulator", "qubex"}
    assert [task["name"] for task in catalog["backends"]["qubex"]] == ["Beta", "Shared"]
    assert [task["name"] for task in catalog["backends"]["qubex_emulator"]] == ["Own", "Shared"]
    assert catalog["backends"]["qubex_emulator"][1] == catalog["backends"]["qubex"][1]
    assert catalog["backends"]["qubex"][1]["run_parameters"] == {"shots": {"value": 1024}}
    assert "category" not in catalog["backends"]["qubex"][0]
    assert "enabled" not in catalog["backends"]["qubex"][0]


def test_build_task_catalog_rejects_missing_inherited_task(
    catalog_tree: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        catalog_module, "resolve_inherited_tasks", lambda backend, _lender_tasks: ["Missing"]
    )

    with pytest.raises(TaskCatalogError, match="'Missing' for the qubex_emulator backend"):
        build_task_catalog(catalog_tree)


@pytest.fixture
def custom_tree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """``my_hw`` and ``my_sim`` sources, with ``Shared`` configured for every backend."""
    monkeypatch.setattr(
        catalog_module, "resolve_inherited_tasks", lambda backend, _lender_tasks: ["Shared"]
    )
    _write(
        tmp_path / "my_hw" / "tasks.py",
        "class Shared:\n    name = 'Shared'\n    task_type = 'qubit'\n",
    )
    _write(tmp_path / "my_sim" / "tasks.py", "class SimOnly:\n    name = 'SimOnly'\n")
    return tmp_path


def _names(catalog: TaskCatalog, backend: str) -> list[str]:
    return [str(task["name"]) for task in catalog["backends"][backend]]


def test_build_task_catalog_inherits_tasks_of_any_backend(custom_tree: Path) -> None:
    catalog = build_task_catalog(custom_tree, inheritance={"my_sim": "my_hw"})

    assert _names(catalog, "my_sim") == ["Shared", "SimOnly"]
    assert catalog["backends"]["my_sim"][0] == catalog["backends"]["my_hw"][0]


def test_build_task_catalog_reads_inheritance_from_the_registered_manifests(
    custom_tree: Path,
) -> None:
    register_backend_manifest(BackendManifest(name="my_sim", inherits_tasks_from="my_hw"))
    try:
        catalog = build_task_catalog(custom_tree)
    finally:
        clear_backend_manifest_cache()

    assert _names(catalog, "my_sim") == ["Shared", "SimOnly"]


def test_build_task_catalog_inherits_nothing_without_inheritance(custom_tree: Path) -> None:
    catalog = build_task_catalog(custom_tree, inheritance={})

    assert _names(catalog, "my_sim") == ["SimOnly"]


def test_build_task_catalog_inheritance_does_not_chain(
    custom_tree: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(custom_tree / "my_sim_lite" / "tasks.py", "class Lite:\n    name = 'Lite'\n")
    monkeypatch.setattr(
        catalog_module,
        "resolve_inherited_tasks",
        lambda backend, _lender_tasks: {"my_sim_lite": ["Shared"]}.get(backend, []),
    )

    with pytest.raises(TaskCatalogError, match="'Shared' for the my_sim_lite backend"):
        build_task_catalog(custom_tree, inheritance={"my_sim_lite": "my_sim", "my_sim": "my_hw"})


def test_build_task_catalog_rejects_unresolved_run_defaults(catalog_tree: Path) -> None:
    _write(
        catalog_tree / "qubex" / "unresolved.py",
        "class Late:\n"
        "    name = 'Late'\n"
        "    run_parameters = {'shots': RunParameterModel(default=UNKNOWN)}\n",
    )

    with pytest.raises(TaskCatalogError, match=r"qubex\.Late\.shots"):
        build_task_catalog(catalog_tree)


def test_build_task_catalog_rejects_non_literal_documentation(catalog_tree: Path) -> None:
    _write(
        catalog_tree / "qubex" / "documented.py",
        "class Documented:\n    name = 'Documented'\n    documentation = build_docs()\n",
    )

    with pytest.raises(TaskCatalogError, match=r"documented\.py:Documented"):
        build_task_catalog(catalog_tree)


REGISTRY_SOURCE = """
from qdash.plugin_sdk import ParameterDef, Unit

import qdash.workflow  # never executed by the catalog

drag_hpi_duration = ParameterDef(name="drag_hpi_duration", unit=Unit.ns, description="Duration")
qubit_frequency = ParameterDef("qubit_frequency", Unit.GHz, "Frequency")
capture_word = ParameterDef(
    name="capture_word", unit="word", description="Word", value_type="int"
)
dynamic = ParameterDef(name=NAME, unit=Unit.ns, description="Skipped")
literal_unit = ParameterDef(name="literal_unit", unit="us", description="Alias")
flux_bias = ParameterDef(name="flux_bias", unit="mV", description="Custom")
bad_unit = ParameterDef(name="bad_unit", unit="m\\nV", description="Skipped")
computed_unit = ParameterDef(name="computed_unit", unit=UNIT, description="Skipped")
"""

REGISTRY_TASK_SOURCE = """
from qdash.plugin_sdk import inputs, outputs
from qdash_qubex import params as qp

DEFAULT = 0.25


class RegistryTask:
    name = "RegistryTask"
    input_spec = inputs(
        qp.qubit_frequency.or_default(DEFAULT, fallback_parameter_names=("resonator_frequency",)),
        qp.capture_word.optional(less_than=8),
        control_drag_hpi_duration=qp.drag_hpi_duration.role("control").required(
            parameter_aliases=("drag_hpi_length",)
        ),
        target_qubit_frequency=qp.qubit_frequency.role("target").with_description("Target"),
        shots=InputParameterSpec.default_only(default=1024),
        published=qp.qubit_frequency.publish("control_frequency"),
        unknown_modifier=qp.qubit_frequency.scaled(2),
        unknown_override=qp.qubit_frequency.required(unit=Unit.MHz),
        missing=qp.not_defined,
        **normalization_inputs(prefix="control_", qid_role="control"),
    )
    output_spec = outputs(
        qp.qubit_frequency.publish("control_frequency"),
        qp.drag_hpi_duration.role("coupling").with_default(None),
        custom=OutputParameterSpec(unit=Unit.au),
    )
"""


def _registry_tree(tmp_path: Path) -> tuple[Path, Path]:
    root = tmp_path / "root"
    for package in ("qdash_qubex", "qdash_qubex/tasks"):
        _write(root / package / "__init__.py", "raise RuntimeError('imported')\n")
    _write(root / "qdash_qubex/params.py", REGISTRY_SOURCE)
    task = _write(tmp_path / "tasks/qubex/registry_task.py", REGISTRY_TASK_SOURCE)
    return root, task


def test_registry_definitions_are_read_statically(tmp_path: Path) -> None:
    root, _ = _registry_tree(tmp_path)
    module = ast.parse((root / "qdash_qubex/params.py").read_text())

    assert read_parameter_definitions(module) == {
        "drag_hpi_duration": {"name": "drag_hpi_duration", "unit": "ns", "description": "Duration"},
        "qubit_frequency": {"name": "qubit_frequency", "unit": "GHz", "description": "Frequency"},
        "capture_word": {
            "name": "capture_word",
            "unit": "word",
            "description": "Word",
            "value_type": "int",
        },
        "literal_unit": {"name": "literal_unit", "unit": "μs", "description": "Alias"},
        "flux_bias": {"name": "flux_bias", "unit": "mV", "description": "Custom"},
    }


def test_inputs_and_outputs_calls_resolve_registry_references(tmp_path: Path) -> None:
    root, task = _registry_tree(tmp_path)
    collector = ConstantCollector(import_roots=(root,))

    result = extract_tasks_from_source(
        task.read_text(), "registry_task.py", collector, origin=task, helpers=LAB_HELPERS
    )

    [info] = result.tasks
    assert info.input_parameters == {
        "qubit_frequency": {
            "resolution": "database_or_default",
            "user_override": "allowed",
            "default_value": 0.25,
            "unit": "GHz",
            "description": "Frequency",
            "fallback_parameter_names": ("resonator_frequency",),
        },
        "capture_word": {
            "resolution": "database_optional",
            "user_override": "allowed",
            "default_value": None,
            "unit": "word",
            "description": "Word",
            "value_type": "int",
            "less_than": 8,
        },
        "control_drag_hpi_duration": {
            "resolution": "database_required",
            "user_override": "allowed",
            "default_value": None,
            "unit": "ns",
            "description": "Duration",
            "qid_role": "control",
            "parameter_aliases": ("drag_hpi_length",),
            "parameter_name": "drag_hpi_duration",
        },
        "target_qubit_frequency": {
            "resolution": "database_required",
            "user_override": "allowed",
            "default_value": None,
            "unit": "GHz",
            "description": "Target",
            "qid_role": "target",
            "parameter_name": "qubit_frequency",
        },
        "shots": {"resolution": "default_only", "user_override": "allowed", "default_value": 1024},
        **_normalization_inputs("control_", "control"),
    }
    assert info.output_parameters == ["qubit_frequency", "drag_hpi_duration", "custom"]


def test_registry_references_need_an_imported_registry_module(tmp_path: Path) -> None:
    _, task = _registry_tree(tmp_path)

    result = extract_tasks_from_source(
        task.read_text(),
        "registry_task.py",
        ConstantCollector(()),
        origin=task,
        helpers=LAB_HELPERS,
    )

    [info] = result.tasks
    assert set(info.input_parameters) == {"shots"} | set(_normalization_inputs("control_"))
    assert info.output_parameters == ["custom"]


def test_registry_aliases_follow_relative_imports(tmp_path: Path) -> None:
    root, _ = _registry_tree(tmp_path)
    task = _write(
        root / "qdash_qubex/tasks/local_task.py",
        "from .. import params\n\n"
        "class LocalTask:\n"
        '    name = "LocalTask"\n'
        "    input_spec = inputs(params.qubit_frequency)\n",
    )

    result = extract_tasks_from_source(
        task.read_text(), "local_task.py", ConstantCollector(import_roots=(root,)), origin=task
    )

    assert result.tasks[0].input_parameters["qubit_frequency"]["unit"] == "GHz"


def test_catalog_modules_do_not_import_workflow_code() -> None:
    """Locating bundled packages reads only the plugins' lightweight manifests, never tasks."""
    import subprocess
    import sys

    forbidden = (
        "qdash.workflow",
        "prefect",
        "qubex",
        "qubecalib",
        "qdash_qubex.tasks",
        "qdash_qubex.backend",
        "qdash_qubex_emulator.tasks",
        "qdash_qubex_emulator.backend",
        "qdash_qubex_emulator.simulator",
    )
    probe = (
        "import sys\n"
        "import qdash.api.lib.task_catalog\n"
        "from qdash.api.lib.task_catalog import build_task_catalog, bundled_task_directories\n"
        "packages = bundled_task_directories()\n"
        "assert set(packages) == {'qubex', 'qubex_emulator'}, packages\n"
        f"build_task_catalog(__import__('pathlib').Path({str(QDASH_TASKS_DIR)!r}), packages)\n"
        f"forbidden = {forbidden!r}\n"
        "loaded = [\n"
        "    m for m in sys.modules\n"
        "    if any(m == name or m.startswith(name + '.') for name in forbidden)\n"
        "]\n"
        "assert not loaded, loaded\n"
    )
    subprocess.run([sys.executable, "-c", probe], check=True)  # noqa: S603


def test_unreadable_fallback_defaults_are_omitted(tmp_path: Path) -> None:
    root, _ = _registry_tree(tmp_path)
    task = _write(
        tmp_path / "tasks/qubex/fallback_task.py",
        "from qdash_qubex import params\n\n"
        "class FallbackTask:\n"
        '    name = "FallbackTask"\n'
        "    input_spec = inputs(params.qubit_frequency.or_default(compute()))\n",
    )

    result = extract_tasks_from_source(
        task.read_text(), "fallback_task.py", ConstantCollector(import_roots=(root,)), origin=task
    )

    assert result.tasks[0].input_parameters["qubit_frequency"] == {
        "resolution": "database_or_default",
        "user_override": "allowed",
        "unit": "GHz",
        "description": "Frequency",
    }


def _extract_registry_inputs(tmp_path: Path, entries: str) -> dict[str, dict[str, object]]:
    root, _ = _registry_tree(tmp_path)
    task = _write(
        tmp_path / "tasks/qubex/entries_task.py",
        "import qdash.datamodel.task as task\n"
        "from qdash_qubex import params\n\n"
        "class EntriesTask:\n"
        '    name = "EntriesTask"\n'
        f"    input_spec = inputs({entries})\n",
    )
    result = extract_tasks_from_source(
        task.read_text(), "entries_task.py", ConstantCollector(import_roots=(root,)), origin=task
    )
    return result.tasks[0].input_parameters


def test_qualified_spec_factories_are_read_and_unresolved_references_skipped(
    tmp_path: Path,
) -> None:
    parameters = _extract_registry_inputs(
        tmp_path,
        "shots=task.InputParameterSpec.default_only(default=1024),"
        "unknown=unknown_params.qubit_frequency,"
        "unknown_chain=unknown_params.qubit_frequency.optional(),"
        "missing=params.nonexistent",
    )

    assert parameters == {
        "shots": {"resolution": "default_only", "user_override": "allowed", "default_value": 1024}
    }


@pytest.mark.parametrize(
    "modifiers",
    [
        '.role("control").with_description("Local")',
        '.role(qid_role="control").with_description(description="Local")',
    ],
)
def test_shared_modifiers_accept_positional_or_keyword_arguments(
    tmp_path: Path, modifiers: str
) -> None:
    parameters = _extract_registry_inputs(tmp_path, f"local=params.qubit_frequency{modifiers}")

    assert parameters["local"]["qid_role"] == "control"
    assert parameters["local"]["description"] == "Local"


@pytest.mark.parametrize(
    "modifier",
    [
        ".role()",
        '.role("control", qid_role="control")',
        '.role(other="control")',
        '.with_description(text="Local")',
        '.with_description("Local", "Extra")',
    ],
)
def test_shared_modifiers_with_invalid_arguments_skip_the_input(
    tmp_path: Path, modifier: str
) -> None:
    assert _extract_registry_inputs(tmp_path, f"local=params.qubit_frequency{modifier}") == {}


def test_extraction_reads_evaluation_guidance_statically() -> None:
    source = (
        "class Spectroscopy:\n"
        "    name = 'Spectroscopy'\n"
        "    documentation = TaskDocumentation(\n"
        "        description='Sweeps frequency.',\n"
        "        evaluation_guidance=('Read the raw plot ' 'first.'),\n"
        "    )\n"
        "class Plain:\n"
        "    name = 'Plain'\n"
        "    documentation = TaskDocumentation(description='No guidance.')\n"
    )

    result = extract_tasks_from_source(source, "spectroscopy.py", ConstantCollector(()))

    documentation = {task.name: task.documentation for task in result.tasks}
    assert result.documentation_errors == []
    assert documentation["Spectroscopy"] is not None
    assert documentation["Spectroscopy"].evaluation_guidance == "Read the raw plot first."
    assert documentation["Plain"] is not None
    assert documentation["Plain"].evaluation_guidance == ""
