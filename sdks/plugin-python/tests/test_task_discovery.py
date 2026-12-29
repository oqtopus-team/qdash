"""The rule that decides which task classes a loaded task module contributes."""

from __future__ import annotations

import importlib
import importlib.abc
import importlib.machinery
import logging
import sys
import textwrap
from typing import TYPE_CHECKING

import pytest
from typing_extensions import override

from qdash.plugin_sdk.task_discovery import find_module_tasks, source_order
from qdash.plugin_sdk.testing import isolated_task_registry

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path
    from types import ModuleType

PACKAGE = "discovery_lab"

_FACTORY = """
from qdash.plugin_sdk import BaseTask


def make(class_name, name, backend="lab", bases=(BaseTask,), module=__name__):
    return type(class_name, bases, {"name": name, "backend": backend, "__module__": module})
"""


def _task(class_name: str, name: str, backend: str = "lab", base: str = "BaseTask") -> str:
    return textwrap.dedent(
        f"""
        from qdash.plugin_sdk import BaseTask


        class {class_name}({base}):
            name = "{name}"
            backend = "{backend}"
        """
    )


@pytest.fixture
def lab(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[..., list[str]]]:
    """Write a package, import its ``module``, and return the class names it contributes."""
    monkeypatch.syspath_prepend(str(tmp_path))

    def discover(
        files: dict[str, str], module: str = "tasks", other_sources: tuple[str, ...] = ()
    ) -> list[str]:
        for relative, source in {"__init__.py": "", "factory.py": _FACTORY, **files}.items():
            path = tmp_path / PACKAGE / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(source, encoding="utf-8")
        importlib.invalidate_caches()
        others = [f"{PACKAGE}.{other}" for other in other_sources]
        for name in (*others, f"{PACKAGE}.{module}"):
            importlib.import_module(name)
        tasks = find_module_tasks(f"{PACKAGE}.{module}", "lab", other_sources=others)
        return [task.__name__ for task in tasks]

    with isolated_task_registry(PACKAGE):
        yield discover


def test_source_order_puts_a_package_after_its_contents() -> None:
    files = ["__init__.py", "b.py", "a/__init__.py", "a/z.py", "c/x.py"]

    assert sorted(files, key=lambda file: source_order(file.split("/"))) == [
        "a/z.py",
        "a/__init__.py",
        "b.py",
        "c/x.py",
        "__init__.py",
    ]


def test_module_contributes_its_named_classes(lab: Callable[..., list[str]]) -> None:
    source = _task("Base", "") + _task("Probe", "Probe") + "\nalias = Probe\n"

    assert lab({"tasks.py": source}) == ["Probe"]


def test_module_contributes_generated_classes_it_holds(lab: Callable[..., list[str]]) -> None:
    source = (
        "from qdash.plugin_sdk import BaseTask\n"
        f"from {PACKAGE}.factory import make\n"
        "ONE = make('One', 'One')\n"
        "MANY = [make('Two', 'Two', module=__name__), make('Three', 'Three')]\n"
        "KEYED = {'four': type('Four', (BaseTask,), {'name': 'Four', 'backend': 'lab'})}\n"
        "make('Dropped', 'Dropped')\n"
    )

    assert lab({"tasks.py": source}) == ["One", "Two", "Three", "Four"]


def test_generated_classes_of_a_factory_in_the_same_package(lab: Callable[..., list[str]]) -> None:
    files = {
        "tasks/__init__.py": "from .generated import TASKS  # noqa: F401\n",
        "tasks/build.py": _FACTORY,
        "tasks/generated.py": "from .build import make\nTASKS = (make('One', 'One'),)\n",
    }

    assert lab(files) == ["One"]


def test_package_contributes_all_its_submodules_in_source_order(
    lab: Callable[..., list[str]],
) -> None:
    files = {
        # Imported in reverse, so import order would let ``a`` win.
        "tasks/__init__.py": "from . import b, a  # noqa: F401\nfrom .a import A  # noqa: F401\n",
        "tasks/a.py": _task("A", "Shared") + _task("OnlyA", "OnlyA"),
        "tasks/b.py": _task("B", "Shared"),
        "tasks/not_imported.py": _task("NotImported", "NotImported"),
        "tasks/namespace/nested.py": _task("Nested", "Nested"),
        "tasks/data/table.txt": "",
        "tasks/__main__.py": "raise AssertionError('importing a program runs it')\n",
    }

    assert sorted(lab(files)) == ["B", "Nested", "NotImported", "OnlyA"]
    assert f"{PACKAGE}.tasks.data" not in sys.modules


def test_package_tasks_do_not_depend_on_what_was_imported_before(
    lab: Callable[..., list[str]],
) -> None:
    files = {
        "tasks/__init__.py": "from .a import Selected  # noqa: F401\n",
        "tasks/a.py": _task("Selected", "Shared"),
        "tasks/z.py": _task("Draft", "Shared"),
    }
    first = lab(files)
    for name in [name for name in sys.modules if name.startswith(PACKAGE)]:
        del sys.modules[name]
    importlib.import_module(f"{PACKAGE}.tasks.z")

    # The last file in path order wins, as in the source-parsing catalog.
    assert first == ["Draft"]
    assert lab(files) == first


def test_failing_submodule_is_left_out_with_what_it_gave_to_others(
    lab: Callable[..., list[str]], caplog: pytest.LogCaptureFixture
) -> None:
    files = {
        "tasks/__init__.py": "",
        "tasks/a_broken.py": _task("Partial", "Partial")
        + "\nfrom . import b_holds  # noqa\n\nraise SystemExit\n",
        "tasks/b_holds.py": "from .a_broken import Partial  # noqa: F401\n",
        "tasks/c_healthy.py": _task("Healthy", "Healthy"),
    }

    with caplog.at_level(logging.ERROR):
        assert lab(files) == ["Healthy"]

    assert f"Skipping submodule {PACKAGE}.tasks.a_broken" in caplog.text


@pytest.mark.parametrize("name", ["['Probe']", "None"])
def test_name_changed_to_a_non_string_after_the_class_was_created(
    lab: Callable[..., list[str]], name: str
) -> None:
    with pytest.raises(ValueError, match=r"Probe must define its 'name' .* as a string"):
        lab({"tasks.py": _task("Probe", "Probe") + f"\n\nProbe.name = {name}\n"})


@pytest.mark.parametrize(
    "leak",
    [
        "tasks.TASKS.append(FailedOnly)",
        "tasks.LEAKED = FailedOnly",
        # A generated class need not name the module that made it.
        "tasks.TASKS.append(make('FailedOnly', 'Shared', module='abc'))",
    ],
)
def test_failing_submodule_cannot_publish_through_the_package(
    lab: Callable[..., list[str]], leak: str
) -> None:
    files = {
        "tasks/__init__.py": "TASKS = []\n",
        "tasks/a_good.py": _task("Healthy", "Shared"),
        "tasks/z_broken.py": (
            f"from {PACKAGE} import tasks\nfrom {PACKAGE}.factory import make\n"
            + _task("FailedOnly", "Shared")
            + f"\n{leak}\nraise RuntimeError('broken')\n"
        ),
    }

    assert lab(files) == ["Healthy"]


def test_submodule_whose_failure_the_package_caught_contributes_nothing(
    lab: Callable[..., list[str]],
) -> None:
    files = {
        "tasks/__init__.py": (
            "TASKS = []\ntry:\n    from . import z_broken\nexcept RuntimeError:\n    pass\n"
        ),
        "tasks/a_good.py": _task("Healthy", "Shared"),
        "tasks/z_broken.py": (
            "from . import TASKS\n"
            + _task("FailedOnly", "Shared")
            + "\nTASKS.append(FailedOnly)\nraise RuntimeError('broken')\n"
        ),
    }

    assert lab(files) == ["Healthy"]


class _UnlistedImporter(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    """Import modules from memory, without a way to list them."""

    def __init__(self, sources: dict[str, str]) -> None:
        self.sources = sources

    @override
    def find_spec(
        self, fullname: str, path: object, target: object = None
    ) -> importlib.machinery.ModuleSpec | None:
        if fullname not in self.sources:
            return None
        is_package = any(name.startswith(f"{fullname}.") for name in self.sources)
        return importlib.machinery.ModuleSpec(fullname, self, is_package=is_package)

    @override
    def exec_module(self, module: ModuleType) -> None:
        exec(self.sources[module.__name__], vars(module))  # noqa: S102 - the test's own source


@pytest.mark.parametrize("imported_before", [False, True])
def test_package_whose_importer_cannot_list_submodules_ignores_incidental_imports(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, *, imported_before: bool
) -> None:
    importer = _UnlistedImporter(
        {
            PACKAGE: f"from {PACKAGE}.selected import Selected\n",
            f"{PACKAGE}.selected": _task("Selected", "Shared"),
            f"{PACKAGE}.z_draft": _task("Draft", "Shared") + _task("Extra", "Extra"),
        }
    )
    monkeypatch.setattr(sys, "meta_path", [importer, *sys.meta_path])

    with isolated_task_registry(PACKAGE):
        if imported_before:
            # The import system also binds ``z_draft`` as an attribute of the package.
            importlib.import_module(f"{PACKAGE}.z_draft")
        importlib.import_module(PACKAGE)
        tasks = [task.__name__ for task in find_module_tasks(PACKAGE, "lab")]

    assert tasks == ["Selected"]
    assert f"cannot list its submodule {PACKAGE}.selected" in caplog.text


def test_all_tasks_of_a_package_is_exact(
    lab: Callable[..., list[str]], caplog: pytest.LogCaptureFixture
) -> None:
    files = {
        "tasks/__init__.py": (
            "from . import draft\n"
            "from .a import A, OldA  # noqa: F401\n"
            f"from {PACKAGE}.outside import Outside\n"
            "ALL_TASKS = (A, Outside)\n"
        ),
        "tasks/a.py": _task("OldA", "Probe") + _task("A", "Probe"),
        "tasks/draft.py": _task("Draft", "Draft"),
        "outside.py": _task("Outside", "Outside"),
    }

    with caplog.at_level(logging.WARNING):
        assert lab(files) == ["A", "Outside"]

    assert f"{PACKAGE}.tasks.ALL_TASKS leaves out Draft," in caplog.text


@pytest.mark.parametrize(
    "all_tasks", ["('Probe',)", "{'Probe': Probe}", "None", "(Probe, 'Other')"]
)
def test_all_tasks_of_another_shape_enumerates_nothing(
    lab: Callable[..., list[str]], all_tasks: str
) -> None:
    files = {
        "tasks/__init__.py": f"from .probe import Probe, Other\nALL_TASKS = {all_tasks}\n",
        "tasks/probe.py": _task("Probe", "Probe") + _task("Other", "Other"),
    }

    assert lab(files) == ["Probe", "Other"]


def test_all_tasks_imported_from_another_source_is_not_an_enumeration(
    lab: Callable[..., list[str]],
) -> None:
    files = {
        "own/__init__.py": "from .probe import Probe\nALL_TASKS = [Probe]\n",
        "own/probe.py": _task("Probe", "Probe"),
        "tasks/__init__.py": f"from {PACKAGE}.own import ALL_TASKS\nfrom .extra import Extra\n",
        "tasks/extra.py": _task("Extra", "Extra"),
    }

    assert lab(files, other_sources=("own",)) == ["Extra"]


def test_imported_class_counts_unless_another_source_contributes_it(
    lab: Callable[..., list[str]],
) -> None:
    files = {
        "own.py": _task("Own", "Own"),
        "library.py": (
            _task("Reexported", "Reexported")
            + _task("Replaced", "Replaced")
            + _task("OtherBackend", "OtherBackend", backend="other")
        ),
        "tasks.py": (
            f"from {PACKAGE}.own import Own\n"
            f"from {PACKAGE}.library import OtherBackend, Reexported, Replaced\n"
            + _task("Mine", "Replaced", base="Replaced")
            + _task("ForOther", "ForOther", backend="other")
        ),
    }

    assert lab(files, other_sources=("own",)) == ["Reexported", "Mine", "ForOther"]


def test_subclass_replaces_the_task_it_extends(lab: Callable[..., list[str]]) -> None:
    source = _task("Probe", "Probe") + "\n\nclass Tuned(Probe):\n    r2_threshold = 0.9\n"

    assert lab({"tasks.py": source}) == ["Tuned"]
    assert lab({"more.py": source + "\nTuned, Probe = Probe, Tuned\n"}, "more") == ["Tuned"]


@pytest.mark.parametrize(
    ("files", "owner"),
    [
        ({"tasks.py": _task("A", "Twin") + _task("B", "Twin")}, "Task module '{0}'"),
        (
            {
                "tasks/__init__.py": "from .a import A\nfrom .b import B\nALL_TASKS = (A, B)\n",
                "tasks/a.py": _task("A", "Twin"),
                "tasks/b.py": _task("B", "Twin"),
            },
            "{0}.ALL_TASKS",
        ),
    ],
)
def test_unrelated_classes_with_one_name_are_ambiguous(
    lab: Callable[..., list[str]], files: dict[str, str], owner: str
) -> None:
    owner = owner.format(f"{PACKAGE}.tasks")

    with pytest.raises(ValueError, match=f"{owner} defines task 'Twin' of backend 'lab' more"):
        lab(files)
