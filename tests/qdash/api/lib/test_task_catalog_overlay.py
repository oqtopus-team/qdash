"""Overlay rules for CALIB_TASKS_EXTRA_PATHS match how the workflow registers tasks."""

from qdash.api.lib.task_catalog import borrow_overlay_tasks, merge_overlay_layers, overlay_tasks
from qdash.api.schemas.task_file import TaskInfo


def task(name: str, origin: str = "base", *, task_type: str | None = "qubit") -> TaskInfo:
    return TaskInfo(name=name, class_name=name, file_path=f"{origin}.py", task_type=task_type)


def test_later_layer_wins_and_keeps_first_position() -> None:
    merged = merge_overlay_layers(
        [[task("A", "first"), task("B", "first")], [task("C", "second"), task("A", "second")]]
    )

    assert list(merged) == ["A", "B", "C"]
    assert merged["A"].file_path == "second.py"


def test_last_declaration_wins_within_a_layer_as_in_the_workflow() -> None:
    """The worker registers classes in path order, so the last one wins, complete or not."""
    merged = merge_overlay_layers([[task("A", "a_first"), task("A", "z_last", task_type=None)]])

    assert merged["A"].file_path == "z_last.py"


def test_overlay_replaces_in_place_and_appends_new_tasks() -> None:
    base = [task("A"), task("B"), task("A", "duplicate"), task("C")]
    overlay = {"B": task("B", "custom"), "D": task("D", "custom"), "A": task("A", "custom")}

    merged = overlay_tasks(base, overlay)

    assert [(item.name, item.file_path) for item in merged] == [
        ("A", "custom.py"),
        ("B", "custom.py"),
        ("C", "base.py"),
        ("D", "custom.py"),
    ]


def test_overlay_without_tasks_keeps_base_unchanged() -> None:
    base = [task("A"), task("A", "duplicate")]

    assert overlay_tasks(base, {}) == base


def test_borrowed_tasks_follow_the_lender_overlay() -> None:
    lender_base = {"Shared": task("Shared", "qubex")}
    emulator_tasks = [
        task("EmulatorOnly", "qubex_emulator"),
        task("Shared", "qubex"),
        task("OwnCopy", "qubex_emulator"),
    ]

    merged = borrow_overlay_tasks(
        emulator_tasks,
        configured=["EmulatorOnly", "Shared", "OwnCopy", "NewLent", "Unlisted"],
        lender_base={**lender_base, "OwnCopy": task("OwnCopy", "qubex")},
        lender_overlay={
            "Shared": task("Shared", "custom"),
            "EmulatorOnly": task("EmulatorOnly", "custom"),
            "OwnCopy": task("OwnCopy", "custom"),
            "NewLent": task("NewLent", "custom"),
        },
        own_overlay=set(),
    )

    assert [(item.name, item.file_path) for item in merged] == [
        # A task the borrower implements itself keeps its declaration.
        ("EmulatorOnly", "qubex_emulator.py"),
        ("Shared", "custom.py"),
        ("OwnCopy", "qubex_emulator.py"),
        ("NewLent", "custom.py"),
    ]


def test_borrower_overlay_takes_precedence_over_the_lender_overlay() -> None:
    emulator_tasks = [task("Shared", "emulator-custom")]

    merged = borrow_overlay_tasks(
        emulator_tasks,
        configured=["Shared"],
        lender_base={},
        lender_overlay={"Shared": task("Shared", "qubex-custom")},
        own_overlay={"Shared"},
    )

    assert merged == emulator_tasks


def test_unconfigured_lender_tasks_are_not_borrowed() -> None:
    merged = borrow_overlay_tasks(
        [],
        configured=[],
        lender_base={},
        lender_overlay={"QubexOnly": task("QubexOnly", "custom")},
        own_overlay=set(),
    )

    assert merged == []
