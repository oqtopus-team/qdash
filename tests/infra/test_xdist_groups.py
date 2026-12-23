"""Tests that share a module-, class-, or package-scoped fixture stay on one xdist worker.

The suite runs with ``--dist loadgroup``, which hands tests to workers one at a time, so a
fixture wider than a function is built again on every worker that runs a test requesting it.
The rules this guard checks:

- A module-scoped fixture, and a class-scoped one defined outside a class, needs a module-level
  ``pytestmark`` with ``pytest.mark.xdist_group`` in each module whose tests request it: its
  own module when defined there, or each requesting module when defined in a ``conftest.py``.
- A class-scoped fixture defined in a class may instead rely on an ``xdist_group`` mark on
  that class.
- A package-scoped fixture is built once per package, so every module requesting it must use
  the same group name, written as a string literal or a module-level constant.

A fixture counts as requested by a module whose functions take it as a parameter, that names
it in ``usefixtures``, or that it applies to with ``autouse=True``, directly or through the
fixtures those request in turn. A class's ``xdist_group`` may be a decorator or a class-level
``pytestmark``.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass, field
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
TEST_ROOTS = (
    ROOT / "tests",
    ROOT / "clients/python/tests",
    ROOT / "sdks/python/tests",
    ROOT / "sdks/plugin-python/tests",
    ROOT / "plugins/qdash-qubex/tests",
    ROOT / "plugins/qdash-qubex-emulator/tests",
    ROOT / "plugins/qdash-slack/tests",
    ROOT / "plugins/qdash-qibocal-emulator/tests",
    ROOT / "plugins/qdash-tergite-emulator/tests",
    ROOT / "plugins/qdash-qm/tests",
    ROOT / "plugins/qdash-laboneq/tests",
    ROOT / "plugins/qdash-qblox/tests",
)
# A session fixture is built once per worker under any distribution mode.
SHARED_SCOPES = {"module", "class", "package"}
FIXTURE_MODULES = {"pytest", "pytest_asyncio"}
# The group of an xdist_group whose name is not a literal: it keeps its module together, but
# whether two modules share it cannot be told.
UNRESOLVED = "<unresolved>"


@dataclass
class _Names:
    """How a module refers to pytest's fixture decorator and marks, and its str constants."""

    modules: set[str] = field(default_factory=set)
    fixtures: set[str] = field(default_factory=set)
    marks: set[str] = field(default_factory=set)
    constants: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class _Fixture:
    path: Path
    name: str
    scope: str
    autouse: bool
    in_class: bool
    # The xdist_group of the class that defines it, when that class has one.
    class_group: str | None
    # The fixtures it requests itself, which a test requesting it also builds.
    requires: frozenset[str]


@dataclass(frozen=True)
class _Module:
    path: Path
    group: str | None
    fixtures: list[_Fixture]
    requested: set[str]


def _names(tree: ast.Module) -> _Names:
    names = _Names()
    for node in tree.body:
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name in FIXTURE_MODULES:
                    names.modules.add(alias.asname or alias.name)
        elif isinstance(node, ast.ImportFrom) and node.module in FIXTURE_MODULES:
            for alias in node.names:
                if alias.name == "fixture":
                    names.fixtures.add(alias.asname or alias.name)
                elif alias.name == "mark":
                    names.marks.add(alias.asname or alias.name)
        elif isinstance(node, ast.Assign | ast.AnnAssign):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
                for target in targets:
                    if isinstance(target, ast.Name):
                        names.constants[target.id] = node.value.value
    return names


def _is_pytest_attribute(node: ast.expr, attribute: str, names: _Names) -> bool:
    return (
        isinstance(node, ast.Attribute)
        and node.attr == attribute
        and isinstance(node.value, ast.Name)
        and node.value.id in names.modules
    )


def _is_fixture(func: ast.expr, names: _Names) -> bool:
    if isinstance(func, ast.Name):
        return func.id in names.fixtures
    return _is_pytest_attribute(func, "fixture", names)


def _mark_call(node: ast.expr, mark: str, names: _Names) -> ast.Call | None:
    """``node`` when it is ``pytest.mark.<mark>(...)``, also through an alias of ``mark``."""
    if not (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == mark
    ):
        return None
    marks = node.func.value
    if isinstance(marks, ast.Name) and marks.id in names.marks:
        return node
    return node if _is_pytest_attribute(marks, "mark", names) else None


def _string(node: ast.expr | None, names: _Names) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Name):
        return names.constants.get(node.id)
    return None


def _group(marks: list[ast.expr], names: _Names) -> str | None:
    """The xdist_group name among ``marks``, or None when none of them is an xdist_group."""
    for node in marks:
        call = _mark_call(node, "xdist_group", names)
        if call is None:
            continue
        name = call.args[0] if call.args else None
        for keyword in call.keywords:
            if keyword.arg == "name":
                name = keyword.value
        return _string(name, names) or UNRESOLVED
    return None


def _pytestmark(body: list[ast.stmt]) -> list[ast.expr]:
    """The marks of a module- or class-level ``pytestmark``."""
    for node in body:
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            targets, value = [node.target], node.value
        else:
            continue
        if any(isinstance(t, ast.Name) and t.id == "pytestmark" for t in targets):
            return list(value.elts) if isinstance(value, ast.List | ast.Tuple) else [value]
    return []


def _fixture(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    path: Path,
    names: _Names,
    owner: ast.ClassDef | None,
) -> _Fixture | None:
    for decorator in node.decorator_list:
        call = decorator if isinstance(decorator, ast.Call) else None
        if not _is_fixture(call.func if call else decorator, names):
            continue
        keywords = {k.arg: k.value for k in call.keywords} if call else {}
        scope = _string(keywords.get("scope"), names) or "function"
        autouse = keywords.get("autouse")
        arguments = node.args.posonlyargs + node.args.args + node.args.kwonlyargs
        class_marks = [*owner.decorator_list, *_pytestmark(owner.body)] if owner else []
        return _Fixture(
            path=path,
            name=_string(keywords.get("name"), names) or node.name,
            scope=scope,
            autouse=isinstance(autouse, ast.Constant) and autouse.value is True,
            in_class=owner is not None,
            class_group=_group(class_marks, names) if owner else None,
            requires=frozenset(argument.arg for argument in arguments),
        )
    return None


def _requested(tree: ast.Module, names: _Names) -> set[str]:
    requested: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            arguments = node.args.posonlyargs + node.args.args + node.args.kwonlyargs
            requested.update(argument.arg for argument in arguments)
        elif isinstance(node, ast.Call) and _mark_call(node, "usefixtures", names):
            requested.update(
                s for s in (_string(arg, names) for arg in node.args) if s is not None and s != ""
            )
    return requested


def _parse(path: Path, source: str) -> _Module:
    tree = ast.parse(source)
    names = _names(tree)
    fixtures: list[_Fixture] = []
    for node in tree.body:
        owner = node if isinstance(node, ast.ClassDef) else None
        for child in owner.body if owner else [node]:
            if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef):
                fixture = _fixture(child, path, names, owner)
                if fixture is not None:
                    fixtures.append(fixture)
    return _Module(path, _group(_pytestmark(tree.body), names), fixtures, _requested(tree, names))


def _is_test_module(path: Path) -> bool:
    return path.name.startswith("test_") or path.name.endswith("_test.py")


def _built(test: _Module, conftests: list[_Module]) -> set[str]:
    """Every fixture a test module builds: those it requests or that are autouse, and theirs."""
    visible = [*test.fixtures] + [
        fixture
        for conftest in conftests
        if test.path.is_relative_to(conftest.path.parent)
        for fixture in conftest.fixtures
    ]
    pending = set(test.requested) | {fixture.name for fixture in visible if fixture.autouse}
    built: set[str] = set()
    while pending:
        name = pending.pop()
        built.add(name)
        for fixture in visible:
            if fixture.name == name:
                pending |= fixture.requires - built
    return built


def violations(sources: dict[Path, str]) -> list[str]:
    """Describe each module where a shared fixture would be built on more than one worker."""
    modules = [_parse(path, source) for path, source in sources.items()]
    conftests = [module for module in modules if module.path.name == "conftest.py"]
    built = {
        module.path: _built(module, conftests) for module in modules if _is_test_module(module.path)
    }
    tests = [module for module in modules if module.path in built]
    found: list[str] = []
    for module in modules:
        for fixture in module.fixtures:
            if fixture.scope not in SHARED_SCOPES:
                continue
            where = f"{fixture.path}: {fixture.scope}-scoped fixture {fixture.name!r}"
            if fixture.path.name == "conftest.py":
                directory = fixture.path.parent
                users = [
                    test
                    for test in tests
                    if test.path.is_relative_to(directory) and fixture.name in built[test.path]
                ]
            else:
                users = [module]
            if fixture.scope == "package":
                groups = {user.group for user in users}
                if None in groups or UNRESOLVED in groups or len(groups) > 1:
                    listed = ", ".join(f"{user.path} ({user.group})" for user in users)
                    found.append(f"{where} needs one xdist_group shared by: {listed}")
            elif not (fixture.in_class and fixture.class_group is not None):
                found.extend(
                    f"{where} needs pytestmark = pytest.mark.xdist_group(...) in {user.path}"
                    for user in users
                    if user.group is None
                )
    return found


def test_modules_with_shared_fixtures_set_an_xdist_group() -> None:
    sources = {
        path.relative_to(ROOT): path.read_text(encoding="utf-8")
        for root in TEST_ROOTS
        for path in sorted(root.rglob("*.py"))
    }

    found = violations(sources)

    assert not found, "\n".join(found)


MODULE_FIXTURE = """
import pytest

@pytest.fixture(scope="module")
def server(): ...

def test_a(server): ...
"""


@pytest.mark.parametrize(
    "pytestmark",
    [
        'pytestmark = pytest.mark.xdist_group("server")',
        'pytestmark = [pytest.mark.skipif(False, reason="x"), pytest.mark.xdist_group(name="s")]',
        'pytestmark: list[pytest.MarkDecorator] = [pytest.mark.xdist_group("server")]',
        'from pytest import mark as m\npytestmark = m.xdist_group("server")',
    ],
    ids=["plain", "list-with-name", "annotated", "mark-alias"],
)
def test_a_module_level_group_satisfies_a_module_fixture(pytestmark: str) -> None:
    assert violations({Path("test_m.py"): MODULE_FIXTURE + pytestmark + "\n"}) == []


@pytest.mark.parametrize(
    "pytestmark",
    [
        "",
        'pytestmark = pytest.mark.skip(reason="xdist_group")',
        'pytestmark = other.mark.xdist_group("server")',
    ],
    ids=["none", "name-in-a-string", "not-pytest-mark"],
)
def test_a_module_fixture_without_a_real_group_is_reported(pytestmark: str) -> None:
    assert len(violations({Path("test_m.py"): MODULE_FIXTURE + pytestmark + "\n"})) == 1


def test_aliased_fixture_decorators_and_constant_scopes_are_detected() -> None:
    source = """
from pytest import fixture as fx
import pytest as pt

SCOPE = "module"

@fx(scope=SCOPE)
def first(): ...

@pt.fixture(scope="class")
def second(): ...

@fx
def plain(): ...
"""
    found = violations({Path("test_m.py"): source})

    assert len(found) == 2
    assert "'first'" in found[0] and "'second'" in found[1]


def test_a_class_group_covers_a_class_fixture_defined_in_that_class() -> None:
    source = """
import pytest

@pytest.mark.xdist_group("calibration")
class TestCalibration:
    @pytest.fixture(scope="class")
    def session(self): ...

    def test_a(self, session): ...

class TestOther:
    @pytest.fixture(scope="class")
    def other(self): ...
"""
    found = violations({Path("test_m.py"): source})

    assert len(found) == 1 and "'other'" in found[0]


@pytest.mark.parametrize(
    "class_mark",
    [
        '@pytest.mark.xdist_group("calibration")\nclass TestCalibration:',
        'class TestCalibration:\n    pytestmark = pytest.mark.xdist_group("calibration")',
        (
            "class TestCalibration:\n"
            '    pytestmark: list[pytest.MarkDecorator] = [pytest.mark.xdist_group("c")]'
        ),
    ],
    ids=["decorator", "class-pytestmark", "annotated-class-pytestmark"],
)
def test_each_form_of_class_group_covers_its_class_fixture(class_mark: str) -> None:
    source = f"""
import pytest

{class_mark}
    @pytest.fixture(scope="class")
    def session(self): ...

    def test_a(self, session): ...
"""
    assert violations({Path("test_m.py"): source}) == []


def test_a_conftest_fixture_requested_through_another_fixture_is_reported() -> None:
    conftest = """
import pytest

@pytest.fixture(scope="module")
def server(): ...

@pytest.fixture
def client(server): ...

@pytest.fixture
def session(client): ...
"""
    found = violations(
        {
            Path("pkg/conftest.py"): conftest,
            Path("pkg/test_indirect.py"): "def test_a(session): ...\n",
            Path("pkg/test_unrelated.py"): "def test_b(): ...\n",
        }
    )

    assert len(found) == 1 and found[0].endswith(str(Path("pkg/test_indirect.py")))


def test_conftest_fixtures_need_a_group_only_in_the_modules_that_request_them() -> None:
    conftest = """
import pytest

@pytest.fixture(scope="module")
def server(): ...
"""
    grouped = 'import pytest\npytestmark = pytest.mark.xdist_group("s")\ndef test_d(server): ...\n'
    found = violations(
        {
            Path("pkg/conftest.py"): conftest,
            Path("pkg/test_uses.py"): "def test_a(server): ...\n",
            Path("pkg/test_grouped.py"): grouped,
            Path("pkg/test_ignores.py"): "def test_b(): ...\n",
            Path("other/test_far.py"): "def test_c(server): ...\n",
        }
    )

    assert len(found) == 1 and found[0].endswith(str(Path("pkg/test_uses.py")))


def test_a_package_fixture_needs_one_group_across_its_modules() -> None:
    conftest = """
import pytest

@pytest.fixture(scope="package", autouse=True)
def database(): ...
"""
    mark = 'import pytest\npytestmark = pytest.mark.xdist_group("{}")\n'
    shared = {
        Path("pkg/conftest.py"): conftest,
        Path("pkg/test_a.py"): mark.format("db"),
        Path("pkg/test_b.py"): mark.format("db"),
    }

    assert violations(shared) == []
    assert len(violations({**shared, Path("pkg/test_b.py"): mark.format("other")})) == 1
    assert len(violations({**shared, Path("pkg/test_b.py"): ""})) == 1


def test_a_package_fixture_cannot_rely_on_computed_group_names() -> None:
    conftest = """
import pytest

@pytest.fixture(scope="package", autouse=True)
def database(): ...
"""
    computed = "import pytest\npytestmark = pytest.mark.xdist_group(group_name())\n"
    found = violations(
        {
            Path("pkg/conftest.py"): conftest,
            Path("pkg/test_a.py"): computed,
            Path("pkg/test_b.py"): computed,
        }
    )

    assert len(found) == 1 and "one xdist_group" in found[0]


def test_a_computed_group_still_covers_a_module_fixture() -> None:
    computed = "pytestmark = pytest.mark.xdist_group(group_name())"

    assert violations({Path("test_m.py"): MODULE_FIXTURE + computed + "\n"}) == []
