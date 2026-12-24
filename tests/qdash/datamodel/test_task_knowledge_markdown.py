"""The built-in reader of Markdown task-knowledge directories."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

from qdash.datamodel import task_knowledge as tk
from qdash.datamodel.task_knowledge_markdown import parse_markdown_task_dir, read_markdown_tree

if TYPE_CHECKING:
    from pathlib import Path

PNG = b"\x89PNG\r\n\x1a\nfake"

TASK_MD = """---
type: qdash.calibration-task
profile: qdash-calibration/v1
name: CheckRabi
category: one_qubit_coarse
next_actions:
  SUCCESS: {action: continue}
---
# CheckRabi

Measures Rabi oscillation. <!-- writer's hint -->

![expected](expected.png)

## Expected plot

A good result: a damped cosine.

## Common failures

- Low contrast (<70%) — small amplitude; next: check readout.
"""

EXAMPLE_MD = """---
type: qdash.calibration-example
profile: qdash-calibration/v1
outcome: suboptimal
verdict: pass_with_note
date: 2026-01-02
parameters: {rabi_amplitude: 0.4}
---
# Low contrast

![plot](low.png)

Contrast is about 60%.
"""


def _task(root: Path, *parts: str, task_md: str = TASK_MD) -> Path:
    task_dir = root.joinpath(*parts)
    (task_dir / "examples").mkdir(parents=True)
    (task_dir / "task.md").write_text(task_md, encoding="utf-8")
    (task_dir / "expected.png").write_bytes(PNG)
    (task_dir / "examples" / "low.md").write_text(EXAMPLE_MD, encoding="utf-8")
    (task_dir / "examples" / "low.png").write_bytes(PNG)
    return task_dir


def test_a_task_directory_reads_like_the_generator(tmp_path: Path) -> None:
    task_dir = _task(tmp_path, "one_qubit_coarse", "CheckRabi")

    entry, warnings = parse_markdown_task_dir(task_dir, "one_qubit_coarse")

    assert warnings == []
    assert entry is not None
    assert entry["background"].startswith("Measures Rabi oscillation.")
    assert "## Expected plot\n\nA good result: a damped cosine." in entry["background"]
    assert "![expected]" not in entry["background"]
    assert "writer's hint" not in entry["background"]
    assert entry["figures"] == [{"alt": "expected", "path": "expected.png"}]
    [example] = entry["examples"]
    assert example["figures"] == [{"alt": "plot", "path": "examples/low.png"}]
    assert (example["outcome"], example["verdict"], example["date"]) == (
        "suboptimal",
        "pass_with_note",
        "2026-01-02",
    )
    assert json.loads(example["parameters"]) == {"rabi_amplitude": 0.4}
    assert example["diagnosis"] == "Contrast is about 60%."
    knowledge = tk.TaskKnowledge(**entry)
    assert knowledge.next_actions["SUCCESS"].action == "continue"
    assert knowledge.status_codes() == ("SUCCESS", "LOW_CONTRAST")


def test_problems_are_warnings_and_unusable_examples_are_dropped(tmp_path: Path) -> None:
    task_dir = _task(
        tmp_path, "CheckRabi", task_md="# CheckT1\n\nMeasures T1.\n\n## Extra\n\nText.\n"
    )
    (task_dir / "examples" / "bad.md").write_text("# Bad\n\n- outcome: great\n", encoding="utf-8")

    entry, warnings = parse_markdown_task_dir(task_dir)

    assert entry is not None
    assert entry["name"] == "CheckT1"
    assert [example["id"] for example in entry["examples"]] == ["low"]
    assert "/CheckRabi: H1 'CheckT1' differs from the directory name" in warnings
    assert "/CheckRabi: missing '## Expected plot'" in warnings
    assert any("outcome 'great' must be one of" in warning for warning in warnings)


def test_a_task_without_a_title_is_rejected(tmp_path: Path) -> None:
    task_dir = _task(tmp_path, "CheckRabi", task_md="No title here.\n")

    entry, warnings = parse_markdown_task_dir(task_dir)

    assert entry is None
    assert warnings[-1] == "/CheckRabi: no H1 title"


def test_a_tree_holds_categorized_and_flat_task_directories(tmp_path: Path) -> None:
    _task(tmp_path, "one_qubit_coarse", "CheckRabi")
    _task(tmp_path, "CheckT1", task_md="# CheckT1\n\nMeasures T1.\n\n## Expected plot\n\nDecay.\n")
    (tmp_path / "__pycache__").mkdir()
    (tmp_path / "notes").mkdir()

    found, _ = read_markdown_tree(tmp_path)

    assert [(path.name, entry["category"]) for path, entry in found] == [
        ("CheckT1", ""),
        ("CheckRabi", "one_qubit_coarse"),
    ]


@pytest.fixture
def no_checkout(
    isolated_config_caches: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Path:
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    monkeypatch.setattr(
        "qdash.common.config.loader.ConfigLoader.get_config_dir",
        classmethod(lambda cls: config_dir),
    )
    return config_dir


def test_parse_task_dir_falls_back_to_the_built_in_reader(
    no_checkout: Path, tmp_path: Path
) -> None:
    task_dir = _task(tmp_path / "draft", "CheckRabi")

    knowledge, warnings = tk.parse_task_dir(task_dir, category="one_qubit_coarse")

    assert warnings == []
    assert knowledge is not None
    assert knowledge.task_dir() == task_dir
    assert knowledge.load_figure("examples/low.png") == (PNG, "image/png")


def test_parse_task_dir_reports_invalid_next_actions_as_a_rejection(
    no_checkout: Path, tmp_path: Path
) -> None:
    task_md = TASK_MD.replace("{action: continue}", "{action: jump}")
    task_dir = _task(tmp_path / "draft", "CheckRabi", task_md=task_md)

    knowledge, warnings = tk.parse_task_dir(task_dir, category="one_qubit_coarse")

    assert knowledge is None
    assert warnings == ["CheckRabi: 1 invalid field(s)"]


def test_a_draft_with_yaml_dates_and_unusable_parameters_still_parses(
    no_checkout: Path, tmp_path: Path
) -> None:
    task_dir = _task(tmp_path / "draft", "CheckRabi")
    (task_dir / "examples" / "low.md").write_text(
        EXAMPLE_MD.replace("{rabi_amplitude: 0.4}", "{date: 2026-01-02}"), encoding="utf-8"
    )
    (task_dir / "examples" / "set.md").write_text(
        EXAMPLE_MD.replace("{rabi_amplitude: 0.4}", "!!set {a}").replace("low.png", "set.png"),
        encoding="utf-8",
    )
    (task_dir / "examples" / "set.png").write_bytes(PNG)

    knowledge, warnings = tk.parse_task_dir(task_dir, category="one_qubit_coarse")

    assert knowledge is not None
    by_id = {example.id: example.parameters for example in knowledge.examples}
    assert json.loads(by_id["low"]) == {"date": "2026-01-02"}
    assert by_id["set"] == ""
    assert warnings == [
        "CheckRabi/examples/set.md: parameters hold a set value, which has no JSON form; ignored"
    ]
