"""Task knowledge layered from ``KnowledgeSpec`` plugins and the local checkout."""

from __future__ import annotations

import json
import logging
import os
from typing import TYPE_CHECKING, Any

import pytest

from qdash.common.plugins import (
    collect_plugin_diagnostics,
    format_plugin_list,
    iter_knowledge_specs,
    register_plugin,
)
from qdash.datamodel import task_knowledge as tk
from qdash.plugin_sdk import PLUGIN_SDK_API_VERSION, KnowledgeSpec, PluginSpec

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from tests.qdash.common.plugins.conftest import PluginEnv

PNG = b"\x89PNG\r\n\x1a\nfake"


def _plugin(plugin_id: str, *knowledge: KnowledgeSpec) -> PluginSpec:
    return PluginSpec(
        id=plugin_id,
        name=plugin_id,
        version="1.0.0",
        sdk_api_version=PLUGIN_SDK_API_VERSION,
        knowledge=knowledge,
    )


def _entry(name: str, background: str, category: str = "one_qubit_coarse") -> dict[str, Any]:
    return {"name": name, "category": category, "background": background}


def _write_json(directory: Path, *entries: dict[str, Any]) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "task-knowledge.json"
    document = {"schema_version": 1, "tasks": {entry["name"]: entry for entry in entries}}
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


def _write_task(root: Path, name: str, background: str, *, category: str = "") -> Path:
    task_dir = root / category / name if category else root / name
    (task_dir / "examples").mkdir(parents=True)
    (task_dir / "task.md").write_text(
        f"# {name}\n\n{background}\n\n## Expected plot\n\nA good result: a curve.\n",
        encoding="utf-8",
    )
    (task_dir / "examples" / "e1.md").write_text(
        "# Example\n\n- outcome: expected\n\n![plot](e1.png)\n\nLooks right.\n", encoding="utf-8"
    )
    (task_dir / "examples" / "e1.png").write_bytes(PNG)
    return task_dir


@pytest.fixture
def knowledge_env(isolated_config_caches: None, plugin_env: PluginEnv) -> Iterator[PluginEnv]:
    tk.clear_task_knowledge_cache()
    yield plugin_env
    tk.clear_task_knowledge_cache()


def test_a_data_only_package_ships_json_knowledge_with_its_figures(
    knowledge_env: PluginEnv,
) -> None:
    package = knowledge_env.package_dir.name
    data = knowledge_env.package_dir / "knowledge"
    _write_json(data, _entry("CheckT1", "Measures T1."))
    (data / "one_qubit_coarse" / "CheckT1").mkdir(parents=True)
    (data / "one_qubit_coarse" / "CheckT1" / "decay.png").write_bytes(PNG)
    register_plugin(_plugin("lab", KnowledgeSpec(name="base", root=f"{package}.knowledge")))

    knowledge = tk.get_task_knowledge("CheckT1")

    assert knowledge is not None
    assert (knowledge.summary, knowledge.source, knowledge.backend) == (
        "Measures T1.",
        "plugin 'lab' knowledge 'base'",
        None,
    )
    assert knowledge.load_figure("decay.png") == (PNG, "image/png")
    assert tk.get_task_category_dir("CheckT1") == "one_qubit_coarse"


def test_a_markdown_directory_named_by_a_reference_is_parsed_in_core(
    knowledge_env: PluginEnv, tmp_path: Path
) -> None:
    root = tmp_path / "md-knowledge"
    _write_task(root, "CheckRabi", "Measures Rabi oscillation.", category="one_qubit_coarse")
    module = knowledge_env.module(
        "paths", f"from pathlib import Path\nROOT = Path({str(root)!r})\n"
    )
    register_plugin(_plugin("lab", KnowledgeSpec(name="md", root=f"{module}:ROOT")))

    knowledge = tk.get_task_knowledge("CheckRabi")

    assert knowledge is not None
    assert knowledge.category == "one_qubit_coarse"
    assert knowledge.examples[0].figures[0].path == "examples/e1.png"
    assert knowledge.load_figure("examples/e1.png") == (PNG, "image/png")


def test_backends_keep_their_own_task_of_one_name(knowledge_env: PluginEnv, tmp_path: Path) -> None:
    knowledge_env.plugins_yaml("default_backend: qubex\nbackends: {qubex: {}}\n")
    qubex = _write_json(tmp_path / "qubex", _entry("CheckRabi", "Qubex Rabi."))
    emulator = _write_json(tmp_path / "emu", _entry("CheckRabi", "Emulator Rabi."))
    shared = _write_json(tmp_path / "shared", _entry("CheckT1", "Any T1."))
    module = knowledge_env.module(
        "roots",
        f"QUBEX = {str(qubex)!r}\nEMU = {str(emulator)!r}\n"
        f"def shared():\n    return {str(shared)!r}\n",
    )
    register_plugin(
        _plugin("qubex-knowledge", KnowledgeSpec(name="k", root=f"{module}:QUBEX", backend="qubex"))
    )
    register_plugin(
        _plugin(
            "emu-knowledge",
            KnowledgeSpec(name="k", root=f"{module}:EMU", backend="qibocal_emulator"),
            KnowledgeSpec(name="shared", root=f"{module}:shared"),
        )
    )

    def summary(name: str, backend: str | None) -> str | None:
        found = tk.get_task_knowledge(name, backend=backend)
        return None if found is None else found.summary

    assert summary("CheckRabi", "qubex") == "Qubex Rabi."
    assert summary("CheckRabi", "qibocal_emulator") == "Emulator Rabi."
    assert summary("CheckRabi", None) == "Qubex Rabi."
    assert summary("CheckRabi", "other") is None
    assert summary("CheckT1", "qibocal_emulator") == "Any T1."
    emulator_entry = tk.get_task_knowledge("CheckRabi", backend="qibocal_emulator")
    assert emulator_entry is not None
    assert emulator_entry.backend == "qibocal_emulator"
    assert sorted(k.summary for k in tk.list_all_task_knowledge(backend="qibocal_emulator")) == [
        "Any T1.",
        "Emulator Rabi.",
    ]
    assert sorted(k.summary for k in tk.list_all_task_knowledge()) == ["Any T1.", "Qubex Rabi."]


def test_a_task_of_another_backend_is_still_found_without_a_backend(
    knowledge_env: PluginEnv, tmp_path: Path
) -> None:
    knowledge_env.plugins_yaml("default_backend: qubex\nbackends: {qubex: {}}\n")
    emulator = _write_json(tmp_path / "emu", _entry("CheckChevron", "Emulator chevron."))
    module = knowledge_env.module("roots", f"EMU = {str(emulator)!r}\n")
    register_plugin(
        _plugin("emu", KnowledgeSpec(name="k", root=f"{module}:EMU", backend="qibocal_emulator"))
    )

    found = tk.get_task_knowledge("CheckChevron")

    assert found is not None
    assert found.summary == "Emulator chevron."
    assert tk.get_task_knowledge("CheckChevron", backend="qubex") is None


def test_priority_orders_plugin_layers_and_the_local_checkout_wins(
    knowledge_env: PluginEnv, tmp_path: Path
) -> None:
    base = _write_json(
        tmp_path / "base",
        _entry("CheckRabi", "Base Rabi."),
        _entry("CheckT1", "Base T1."),
        _entry("CheckT2", "Base T2."),
    )
    site = _write_json(
        tmp_path / "site", _entry("CheckRabi", "Site Rabi."), _entry("CheckT1", "Site T1.")
    )
    module = knowledge_env.module("roots", f"BASE = {str(base)!r}\nSITE = {str(site)!r}\n")
    # The site plugin's id sorts first, so only its priority puts it above the base layer.
    register_plugin(_plugin("a-site", KnowledgeSpec(name="k", root=f"{module}:SITE", priority=100)))
    register_plugin(
        _plugin("z-base", KnowledgeSpec(name="k", root=f"{module}:BASE", backend="qubex"))
    )
    _write_json(knowledge_env.config_dir / "task-knowledge", _entry("CheckRabi", "Local Rabi."))

    def summary(name: str) -> str | None:
        found = tk.get_task_knowledge(name, backend="qubex")
        return None if found is None else found.summary

    assert summary("CheckRabi") == "Local Rabi."
    assert summary("CheckT1") == "Site T1."
    assert summary("CheckT2") == "Base T2."


def test_at_equal_priority_a_backend_scoped_layer_wins(
    knowledge_env: PluginEnv, tmp_path: Path
) -> None:
    generic = _write_json(tmp_path / "generic", _entry("CheckRabi", "Generic."))
    scoped = _write_json(tmp_path / "scoped", _entry("CheckRabi", "Qubex."))
    module = knowledge_env.module("roots", f"G = {str(generic)!r}\nS = {str(scoped)!r}\n")
    register_plugin(
        _plugin("a-scoped", KnowledgeSpec(name="k", root=f"{module}:S", backend="qubex"))
    )
    register_plugin(_plugin("z-generic", KnowledgeSpec(name="k", root=f"{module}:G")))

    found = tk.get_task_knowledge("CheckRabi", backend="qubex")

    assert found is not None
    assert found.summary == "Qubex."


def test_a_broken_knowledge_plugin_is_skipped_once(
    knowledge_env: PluginEnv, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    good = _write_json(tmp_path / "good", _entry("CheckT1", "Good T1."))
    bad = tmp_path / "bad"
    bad.mkdir()
    (bad / "task-knowledge.json").write_text("{not json", encoding="utf-8")
    missing = tmp_path / "nowhere"
    module = knowledge_env.module(
        "roots", f"GOOD = {str(good)!r}\nBAD = {str(bad)!r}\nMISSING = {str(missing)!r}\n"
    )
    register_plugin(
        _plugin(
            "lab",
            KnowledgeSpec(name="good", root=f"{module}:GOOD"),
            KnowledgeSpec(name="bad-json", root=f"{module}:BAD"),
            KnowledgeSpec(name="no-module", root="qdash_missing_knowledge:ROOT"),
            KnowledgeSpec(name="no-dir", root=f"{module}:MISSING"),
        )
    )

    with caplog.at_level(logging.WARNING, logger="qdash.datamodel.task_knowledge_layers"):
        first = tk.get_task_knowledge("CheckT1")
        tk.list_all_task_knowledge()

    assert first is not None
    assert first.summary == "Good T1."
    skipped = [record.getMessage() for record in caplog.records]
    assert len(skipped) == 3
    assert any("knowledge 'bad-json'" in message for message in skipped)
    assert any("knowledge 'no-module'" in message for message in skipped)
    assert any("knowledge 'no-dir'" in message for message in skipped)


def test_a_disabled_plugin_contributes_no_knowledge(
    knowledge_env: PluginEnv, tmp_path: Path
) -> None:
    root = _write_json(tmp_path / "k", _entry("CheckT1", "Off."))
    module = knowledge_env.module("roots", f"ROOT = {str(root)!r}\n")
    knowledge_env.plugins_yaml("plugins: {off-lab: {enabled: false}}\nbackends: {}\n")
    register_plugin(_plugin("off-lab", KnowledgeSpec(name="k", root=f"{module}:ROOT")))

    assert tk.get_task_knowledge("CheckT1") is None
    assert iter_knowledge_specs() == ()
    assert len(iter_knowledge_specs(include_disabled=True)) == 1


def test_markdown_knowledge_reloads_when_a_task_changes(
    knowledge_env: PluginEnv, tmp_path: Path
) -> None:
    root = tmp_path / "md"
    task_dir = _write_task(root, "CheckT1", "Before.")
    module = knowledge_env.module("roots", f"ROOT = {str(root)!r}\n")
    register_plugin(_plugin("lab", KnowledgeSpec(name="md", root=f"{module}:ROOT")))
    before = tk.get_task_knowledge("CheckT1")
    assert before is not None
    assert before.summary == "Before."
    assert tk.get_task_knowledge("CheckT1") is before

    task_md = task_dir / "task.md"
    task_md.write_text(task_md.read_text(encoding="utf-8").replace("Before.", "After!"))
    stat = task_md.stat()
    os.utime(task_md, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000))

    after = tk.get_task_knowledge("CheckT1")
    assert after is not None
    assert after.summary == "After!"


def test_diagnostics_list_knowledge_and_check_its_backend_and_root(
    knowledge_env: PluginEnv,
) -> None:
    package = knowledge_env.package_dir.name
    register_plugin(
        _plugin(
            "lab",
            KnowledgeSpec(name="pkg", root=f"{package}"),
            KnowledgeSpec(name="gone", root=f"{package}.missing_knowledge:ROOT", backend="nope"),
        )
    )

    report = collect_plugin_diagnostics(check_modules=True)

    [summary] = report.plugins
    assert summary.knowledge == ("pkg", "gone")
    assert "    knowledge: pkg, gone" in format_plugin_list(report)
    codes = {(issue.code, issue.severity) for issue in report.issues}
    assert ("knowledge_backend_missing", "warning") in codes
    assert ("module_not_found", "error") in codes
    missing = [issue for issue in report.issues if issue.code == "module_not_found"]
    assert [issue.source for issue in missing] == [
        "qdash.plugins plugin 'lab' knowledge 'gone' root"
    ]


@pytest.mark.parametrize(
    ("category", "name"),
    [("..", "outside"), ("", "../outside"), ("one_qubit_coarse", "/tmp"), ("", "..")],
)
def test_json_entries_cannot_reach_a_directory_outside_the_knowledge_root(
    knowledge_env: PluginEnv, tmp_path: Path, category: str, name: str
) -> None:
    root = tmp_path / "plugin" / "knowledge"
    _write_json(root, _entry(name, "Escaping.", category=category))
    (tmp_path / "plugin" / "outside").mkdir(parents=True)
    (tmp_path / "plugin" / "outside" / "secret.png").write_bytes(PNG)
    module = knowledge_env.module("roots", f"ROOT = {str(root)!r}\n")
    register_plugin(_plugin("lab", KnowledgeSpec(name="k", root=f"{module}:ROOT")))

    [entry] = tk.list_all_task_knowledge()

    assert entry.task_dir() is None
    assert entry.load_figure("secret.png") is None


def test_a_symlinked_task_directory_cannot_leave_the_knowledge_root(
    knowledge_env: PluginEnv, tmp_path: Path
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.png").write_bytes(PNG)
    json_root = tmp_path / "json"
    _write_json(json_root, _entry("CheckT1", "Linked."))
    (json_root / "one_qubit_coarse").mkdir()
    (json_root / "one_qubit_coarse" / "CheckT1").symlink_to(outside, target_is_directory=True)
    md_root = tmp_path / "md"
    _write_task(md_root, "CheckRabi", "Rabi.")
    (md_root / "CheckRabi" / "leak.png").symlink_to(outside / "secret.png")
    module = knowledge_env.module("roots", f"JSON = {str(json_root)!r}\nMD = {str(md_root)!r}\n")
    register_plugin(
        _plugin(
            "lab",
            KnowledgeSpec(name="json", root=f"{module}:JSON"),
            KnowledgeSpec(name="md", root=f"{module}:MD"),
        )
    )

    linked = tk.get_task_knowledge("CheckT1")
    rabi = tk.get_task_knowledge("CheckRabi")

    assert linked is not None
    assert linked.load_figure("secret.png") is None
    assert rabi is not None
    assert rabi.load_figure("leak.png") is None
    assert rabi.load_figure("examples/e1.png") == (PNG, "image/png")


def test_adding_a_missing_figure_brings_its_example_back(
    knowledge_env: PluginEnv, tmp_path: Path
) -> None:
    root = tmp_path / "md"
    task_dir = _write_task(root, "CheckT1", "T1.")
    figure = task_dir / "examples" / "e1.png"
    figure.unlink()
    module = knowledge_env.module("roots", f"ROOT = {str(root)!r}\n")
    register_plugin(_plugin("lab", KnowledgeSpec(name="md", root=f"{module}:ROOT")))
    before = tk.get_task_knowledge("CheckT1")
    assert before is not None
    assert before.examples == []

    figure.write_bytes(PNG)

    after = tk.get_task_knowledge("CheckT1")
    assert after is not None
    assert [example.id for example in after.examples] == ["e1"]


def test_yaml_parameters_serialize_or_are_dropped_without_losing_the_layer(
    knowledge_env: PluginEnv, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    root = tmp_path / "md"
    examples = _write_task(root, "CheckT1", "T1.") / "examples"
    examples.joinpath("e1.md").write_text(
        "---\noutcome: expected\nparameters: {measured: 2026-01-02, at: 2026-01-02T03:04:05,"
        " 7: [1, {d: 2026-01-03}]}\n---\n# Dated\n\n![plot](e1.png)\n\nFine.\n",
        encoding="utf-8",
    )
    for stem, parameters in (("e2", "!!set {a, b}"), ("e3", "[1, 2]")):
        examples.joinpath(f"{stem}.md").write_text(
            f"---\noutcome: expected\nparameters: {parameters}\n---\n# {stem}\n\n"
            f"![plot]({stem}.png)\n\nFine.\n",
            encoding="utf-8",
        )
        examples.joinpath(f"{stem}.png").write_bytes(PNG)
    module = knowledge_env.module("roots", f"ROOT = {str(root)!r}\n")
    register_plugin(_plugin("lab", KnowledgeSpec(name="md", root=f"{module}:ROOT")))

    with caplog.at_level(logging.WARNING, logger="qdash.datamodel.task_knowledge_layers"):
        knowledge = tk.get_task_knowledge("CheckT1")

    assert knowledge is not None
    by_id = {example.id: example.parameters for example in knowledge.examples}
    assert json.loads(by_id["e1"]) == {
        "measured": "2026-01-02",
        "at": "2026-01-02T03:04:05",
        "7": [1, {"d": "2026-01-03"}],
    }
    assert (by_id["e2"], by_id["e3"]) == ("", "")
    messages = [record.getMessage() for record in caplog.records]
    assert any("e2.md: parameters hold a set value" in message for message in messages)
    assert any("e3.md: parameters must be a mapping" in message for message in messages)


def test_malformed_markdown_is_logged_once_at_warning(
    knowledge_env: PluginEnv, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    root = tmp_path / "md"
    _write_task(root, "CheckT1", "T1.")
    broken = root / "CheckT2"
    broken.mkdir()
    (broken / "task.md").write_text("---\n[unclosed\n---\n# CheckT2\n\nT2.\n", encoding="utf-8")
    module = knowledge_env.module("roots", f"ROOT = {str(root)!r}\n")
    register_plugin(_plugin("lab", KnowledgeSpec(name="md", root=f"{module}:ROOT")))

    with caplog.at_level(logging.WARNING, logger="qdash.datamodel.task_knowledge_layers"):
        assert tk.get_task_knowledge("CheckT2") is None
        # Rebuild the layer: the same problem is not logged again.
        tk._LAYER_CACHE.clear()
        tk._REGISTRY_CACHE = (None, {})
        assert tk.get_task_knowledge("CheckT1") is not None

    broken_messages = [
        record.getMessage()
        for record in caplog.records
        if record.levelno == logging.WARNING and "CheckT2" in record.getMessage()
    ]
    assert len(broken_messages) == 1
    assert "invalid YAML frontmatter" in broken_messages[0]
    tk.clear_task_knowledge_cache()
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="qdash.datamodel.task_knowledge_layers"):
        tk.get_task_knowledge("CheckT1")
    assert any("CheckT2" in record.getMessage() for record in caplog.records)
