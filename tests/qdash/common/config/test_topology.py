from __future__ import annotations

import logging
import os
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

import qdash.common.config.topology as topology_module
import qdash.common.plugins as plugins_module
from qdash.common.config.loader import ConfigLoader
from qdash.common.config.topology import clear_topology_cache, list_topologies, load_topology
from qdash.plugin_sdk import PLUGIN_SDK_API_VERSION, BackendManifest, BackendSpec, PluginSpec

if TYPE_CHECKING:
    from collections.abc import Iterator

pytestmark = pytest.mark.usefixtures("reset_topology_config_caches")


def _write_topology(path, topology_id: str, num_qubits: int = 2) -> None:
    path.write_text(
        f"""
id: {topology_id}
name: Test Topology
grid_size: 2
num_qubits: {num_qubits}
muxes: {{}}
qubits:
  0:
    row: 0
    col: 0
  1:
    row: 0
    col: 1
couplings:
  - [0, 1]
"""
    )


def test_load_topology_reads_domain_topologies(monkeypatch, tmp_path):
    topologies_dir = tmp_path / "domain" / "topologies"
    topologies_dir.mkdir(parents=True)
    _write_topology(topologies_dir / "test-topology.yaml", "test-topology")
    monkeypatch.setattr(ConfigLoader, "_CONFIG_DIR", tmp_path)
    load_topology.cache_clear()

    topology = load_topology("test-topology")

    assert topology.id == "test-topology"
    assert topology.num_qubits == 2

    load_topology.cache_clear()


def test_list_topologies_reads_domain_topologies(monkeypatch, tmp_path):
    topologies_dir = tmp_path / "domain" / "topologies"
    topologies_dir.mkdir(parents=True)
    _write_topology(topologies_dir / "test-topology.yaml", "test-topology", num_qubits=4)
    monkeypatch.setattr(ConfigLoader, "_CONFIG_DIR", tmp_path)

    assert list_topologies(size=4) == [
        {"id": "test-topology", "name": "Test Topology", "num_qubits": 4}
    ]


def test_builtin_16q_square_lattice_mux_topology(monkeypatch):
    monkeypatch.setattr(ConfigLoader, "_CONFIG_DIR", ConfigLoader.LOCAL_CONFIG_DIR)
    load_topology.cache_clear()

    topology = load_topology("square-lattice-mux-16")

    assert topology.grid_size == 4
    assert topology.num_qubits == 16
    assert len(topology.qubits) == 16
    assert len(topology.couplings) == 24
    assert topology.muxes == {
        0: [0, 1, 2, 3],
        1: [4, 5, 6, 7],
        2: [8, 9, 10, 11],
        3: [12, 13, 14, 15],
    }
    assert topology.visualization.show_mux_boundaries is True

    load_topology.cache_clear()


def test_legacy_mux_template_is_normalized_on_load(monkeypatch, tmp_path):
    """Old ``mux:`` templates stay loadable; they are normalized on load."""
    topologies_dir = tmp_path / "domain" / "topologies"
    topologies_dir.mkdir(parents=True)
    (topologies_dir / "old.yaml").write_text(
        "id: old\nname: Old\ngrid_size: 2\nnum_qubits: 2\nmux:\n  enabled: true\n  size: 2\n"
        "qubits:\n  0: {row: 0, col: 0}\n  1: {row: 0, col: 1}\ncouplings: [[0, 1]]\n"
    )
    monkeypatch.setattr(ConfigLoader, "_CONFIG_DIR", tmp_path)
    load_topology.cache_clear()

    topology = load_topology("old")

    assert topology.muxes_source == "legacy_qid_div_4"
    assert topology.muxes == {0: [0, 1]}
    load_topology.cache_clear()


def _plugin_backends(monkeypatch: pytest.MonkeyPatch, *manifests: BackendManifest) -> None:
    """Make ``manifests`` the enabled plugin backends, one plugin each, in order."""
    specs = tuple(
        (
            PluginSpec(
                id=f"plugin-{manifest.name}",
                name=manifest.name,
                version="0.1.0",
                sdk_api_version=PLUGIN_SDK_API_VERSION,
                backends=(
                    BackendSpec(name=manifest.name, adapter="pkg:Backend", manifest=manifest),
                ),
            ),
            BackendSpec(name=manifest.name, adapter="pkg:Backend", manifest=manifest),
        )
        for manifest in manifests
    )
    monkeypatch.setattr(plugins_module, "iter_backend_specs", lambda: specs)
    clear_topology_cache()


@pytest.fixture
def core_dir(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[Path]:
    topologies_dir = tmp_path / "config" / "domain" / "topologies"
    topologies_dir.mkdir(parents=True)
    monkeypatch.setattr(ConfigLoader, "_CONFIG_DIR", tmp_path / "config")
    clear_topology_cache()
    yield topologies_dir
    clear_topology_cache()


def _plugin_dir(tmp_path: Path, name: str) -> Path:
    directory = tmp_path / name
    directory.mkdir()
    return directory


def test_plugin_topologies_are_listed_and_loaded(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, core_dir: Path
) -> None:
    _write_topology(core_dir / "core-2q.yaml", "core-2q")
    lab_dir = _plugin_dir(tmp_path, "lab")
    _write_topology(lab_dir / "lab-2q.yaml", "lab-2q")
    _write_topology(lab_dir / "lab-yml.yml", "lab-yml", num_qubits=3)
    _plugin_backends(
        monkeypatch, BackendManifest(name="lab", topologies_dir_resolver=lambda: lab_dir)
    )

    assert [item["id"] for item in list_topologies()] == ["core-2q", "lab-2q", "lab-yml"]
    assert list_topologies(size=3) == [{"id": "lab-yml", "name": "Test Topology", "num_qubits": 3}]
    topology = load_topology("lab-2q")
    assert topology.id == "lab-2q"
    assert topology.muxes == {}
    assert topology.standalone_qubits() == [0, 1]


def test_core_topology_wins_over_a_plugin_topology_with_the_same_id(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    core_dir: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _write_topology(core_dir / "shared.yaml", "shared", num_qubits=2)
    lab_dir = _plugin_dir(tmp_path, "lab")
    _write_topology(lab_dir / "shared.yaml", "shared", num_qubits=5)
    _plugin_backends(
        monkeypatch, BackendManifest(name="lab", topologies_dir_resolver=lambda: lab_dir)
    )

    with caplog.at_level(logging.WARNING, logger="qdash.common.config.topology"):
        listed = list_topologies()

    assert listed == [{"id": "shared", "name": "Test Topology", "num_qubits": 2}]
    assert load_topology("shared").num_qubits == 2
    assert "a core topology has the same ID" in caplog.text


def test_the_first_plugin_keeps_a_topology_id_two_plugins_declare(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    core_dir: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    first, second = _plugin_dir(tmp_path, "first"), _plugin_dir(tmp_path, "second")
    _write_topology(first / "clash.yaml", "clash", num_qubits=2)
    _write_topology(second / "clash.yaml", "clash", num_qubits=4)
    _plugin_backends(
        monkeypatch,
        BackendManifest(name="first", topologies_dir_resolver=lambda: first),
        BackendManifest(name="second", topologies_dir_resolver=lambda: second),
    )

    with caplog.at_level(logging.WARNING, logger="qdash.common.config.topology"):
        topology = load_topology("clash")

    assert topology.num_qubits == 2
    assert "backend 'first' already declares it" in caplog.text


def test_a_broken_plugin_topology_is_skipped_without_hiding_the_others(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    core_dir: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _write_topology(core_dir / "core-2q.yaml", "core-2q")
    lab_dir = _plugin_dir(tmp_path, "lab")
    _write_topology(lab_dir / "good.yaml", "good")
    (lab_dir / "unparsable.yaml").write_text("id: [unclosed\n", encoding="utf-8")
    (lab_dir / "invalid.yaml").write_text("id: invalid\nname: Invalid\n", encoding="utf-8")
    _write_topology(lab_dir / "renamed.yaml", "other-id")

    def broken() -> Path:
        raise RuntimeError("resolver failed")

    _plugin_backends(
        monkeypatch,
        BackendManifest(name="lab", topologies_dir_resolver=lambda: lab_dir),
        BackendManifest(name="broken", topologies_dir_resolver=broken),
        BackendManifest(name="missing", topologies_dir_resolver=lambda: tmp_path / "absent"),
        BackendManifest(name="plain"),
    )

    with caplog.at_level(logging.WARNING, logger="qdash.common.config.topology"):
        listed = [item["id"] for item in list_topologies()]

    assert listed == ["core-2q", "good"]
    for topology_id in ("unparsable", "invalid", "renamed", "other-id"):
        with pytest.raises(FileNotFoundError):
            load_topology(topology_id)
    assert "Skipping invalid backend 'lab' topology" in caplog.text
    assert "must equal the file name 'renamed'" in caplog.text
    assert "Backend 'broken' topologies directory could not be resolved" in caplog.text
    assert "Backend 'missing' topologies directory not found" in caplog.text


def test_clear_topology_cache_rereads_plugin_topologies(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, core_dir: Path
) -> None:
    lab_dir = _plugin_dir(tmp_path, "lab")
    _plugin_backends(
        monkeypatch, BackendManifest(name="lab", topologies_dir_resolver=lambda: lab_dir)
    )
    assert list_topologies() == []

    _write_topology(lab_dir / "late.yaml", "late")
    assert list_topologies() == []

    clear_topology_cache()
    assert [item["id"] for item in list_topologies()] == ["late"]
    assert load_topology("late").id == "late"


def test_a_plugin_topology_symlinked_outside_its_directory_is_skipped(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    core_dir: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    lab_dir = _plugin_dir(tmp_path, "lab")
    _write_topology(lab_dir / "inside.yaml", "inside")
    _write_topology(tmp_path / "escape.yaml", "escape")
    (lab_dir / "escape.yaml").symlink_to(tmp_path / "escape.yaml")
    _plugin_backends(
        monkeypatch, BackendManifest(name="lab", topologies_dir_resolver=lambda: lab_dir)
    )

    with caplog.at_level(logging.WARNING, logger="qdash.common.config.topology"):
        listed = [item["id"] for item in list_topologies()]

    assert listed == ["inside"]
    with pytest.raises(FileNotFoundError):
        load_topology("escape")
    assert "resolves outside" in caplog.text


def test_a_malformed_yaml_file_leaves_its_valid_yml_sibling_loadable(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, core_dir: Path
) -> None:
    lab_dir = _plugin_dir(tmp_path, "lab")
    (lab_dir / "dupe.yaml").write_text("id: [unclosed\n", encoding="utf-8")
    _write_topology(lab_dir / "dupe.yml", "dupe", num_qubits=3)
    _write_topology(lab_dir / "both.yaml", "both", num_qubits=2)
    _write_topology(lab_dir / "both.yml", "both", num_qubits=4)
    _plugin_backends(
        monkeypatch, BackendManifest(name="lab", topologies_dir_resolver=lambda: lab_dir)
    )

    assert load_topology("dupe").num_qubits == 3
    assert load_topology("both").num_qubits == 2
    assert [item["id"] for item in list_topologies()] == ["both", "dupe"]


def test_a_plugin_topology_symlink_loop_is_skipped(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    core_dir: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _write_topology(core_dir / "core-2q.yaml", "core-2q")
    lab_dir = _plugin_dir(tmp_path, "lab")
    _write_topology(lab_dir / "healthy.yaml", "healthy")
    (lab_dir / "loop.yaml").symlink_to(lab_dir / "loop.yaml")
    (lab_dir / "dangling.yml").symlink_to(lab_dir / "absent.yml")
    _plugin_backends(
        monkeypatch, BackendManifest(name="lab", topologies_dir_resolver=lambda: lab_dir)
    )

    with caplog.at_level(logging.WARNING, logger="qdash.common.config.topology"):
        listed = [item["id"] for item in list_topologies()]

    assert listed == ["core-2q", "healthy"]
    with pytest.raises(FileNotFoundError):
        load_topology("loop")
    assert "Skipping backend 'lab' topology" in caplog.text


def _count_yaml_loads(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """Record every ``yaml.safe_load`` call made by the topology loader."""
    calls: list[Any] = []
    original = topology_module.yaml.safe_load

    def counting_safe_load(stream: Any) -> Any:
        calls.append(stream)
        return original(stream)

    monkeypatch.setattr(topology_module.yaml, "safe_load", counting_safe_load)
    return calls


def _touch(path: Path, mtime_ns: int) -> None:
    """Give ``path`` a distinct modification time, whatever the filesystem's resolution."""
    os.utime(path, ns=(mtime_ns, mtime_ns))


def test_list_topologies_reuses_parsed_summaries(
    monkeypatch: pytest.MonkeyPatch, core_dir: Path
) -> None:
    _write_topology(core_dir / "a.yaml", "a")
    _write_topology(core_dir / "b.yaml", "b", num_qubits=4)
    loads = _count_yaml_loads(monkeypatch)

    first = list_topologies()
    parsed = len(loads)
    second = list_topologies()

    assert parsed == 2
    assert len(loads) == parsed
    assert (
        first
        == second
        == [
            {"id": "a", "name": "Test Topology", "num_qubits": 2},
            {"id": "b", "name": "Test Topology", "num_qubits": 4},
        ]
    )


def test_list_topologies_returns_copies_of_cached_summaries(core_dir: Path) -> None:
    _write_topology(core_dir / "a.yaml", "a")

    list_topologies()[0]["name"] = "mutated"
    list_topologies().clear()

    assert list_topologies() == [{"id": "a", "name": "Test Topology", "num_qubits": 2}]


def test_list_topologies_rereads_a_modified_file(
    monkeypatch: pytest.MonkeyPatch, core_dir: Path
) -> None:
    path = core_dir / "a.yaml"
    _write_topology(path, "a")
    _touch(path, 1_000_000_000)
    assert list_topologies() == [{"id": "a", "name": "Test Topology", "num_qubits": 2}]
    loads = _count_yaml_loads(monkeypatch)

    _write_topology(path, "a", num_qubits=8)
    _touch(path, 2_000_000_000)

    assert list_topologies() == [{"id": "a", "name": "Test Topology", "num_qubits": 8}]
    assert len(loads) == 1


def test_list_topologies_sees_added_and_removed_files(core_dir: Path) -> None:
    _write_topology(core_dir / "a.yaml", "a")
    assert [item["id"] for item in list_topologies()] == ["a"]

    _write_topology(core_dir / "b.yml", "b")
    assert [item["id"] for item in list_topologies()] == ["a", "b"]

    (core_dir / "a.yaml").unlink()
    assert [item["id"] for item in list_topologies()] == ["b"]


def test_list_topologies_skips_invalid_files_and_filters_by_size_from_the_cache(
    monkeypatch: pytest.MonkeyPatch, core_dir: Path, caplog: pytest.LogCaptureFixture
) -> None:
    _write_topology(core_dir / "two.yaml", "two")
    _write_topology(core_dir / "four.yaml", "four", num_qubits=4)
    (core_dir / "broken.yaml").write_text("id: [unclosed\n", encoding="utf-8")
    (core_dir / "list.yaml").write_text("- not a mapping\n", encoding="utf-8")

    with caplog.at_level(logging.WARNING, logger="qdash.common.config.topology"):
        assert [item["id"] for item in list_topologies()] == ["four", "two"]
    assert "Skipping invalid topology file" in caplog.text
    loads = _count_yaml_loads(monkeypatch)

    assert list_topologies(size=4) == [{"id": "four", "name": "Test Topology", "num_qubits": 4}]
    assert list_topologies(size=2) == [{"id": "two", "name": "Test Topology", "num_qubits": 2}]
    assert list_topologies(size=3) == []
    assert loads == []


def test_list_topologies_skips_a_file_removed_while_listing_and_sees_it_return(
    monkeypatch: pytest.MonkeyPatch, core_dir: Path, caplog: pytest.LogCaptureFixture
) -> None:
    _write_topology(core_dir / "a.yaml", "a")
    gone = core_dir / "gone.yaml"
    files_with_gone = {**topology_module._core_topology_files(), "gone": gone}
    monkeypatch.setattr(topology_module, "_core_topology_files", lambda: files_with_gone)

    with caplog.at_level(logging.WARNING, logger="qdash.common.config.topology"):
        assert [item["id"] for item in list_topologies()] == ["a"]
    assert "Skipping unreadable topology file" in caplog.text

    _write_topology(gone, "gone")
    assert [item["id"] for item in list_topologies()] == ["a", "gone"]


def test_list_topologies_rereads_a_file_that_could_not_be_opened(
    monkeypatch: pytest.MonkeyPatch, core_dir: Path, caplog: pytest.LogCaptureFixture
) -> None:
    _write_topology(core_dir / "a.yaml", "a")
    locked = core_dir / "locked.yaml"
    _write_topology(locked, "locked")
    original_open = Path.open

    def denied_open(self: Path, *args: Any, **kwargs: Any) -> Any:
        if self == locked:
            raise PermissionError(13, "Permission denied", str(self))
        return original_open(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", denied_open)
    with caplog.at_level(logging.WARNING, logger="qdash.common.config.topology"):
        assert [item["id"] for item in list_topologies()] == ["a"]
    assert "Skipping unreadable topology file" in caplog.text

    monkeypatch.setattr(Path, "open", original_open)
    assert [item["id"] for item in list_topologies()] == ["a", "locked"]


def test_a_listing_read_before_a_cache_clear_is_not_kept(
    monkeypatch: pytest.MonkeyPatch, core_dir: Path
) -> None:
    _write_topology(core_dir / "a.yaml", "a")
    original_read = topology_module._read_core_summaries

    def read_then_clear(files: dict[str, Path]) -> tuple[dict[str, dict[str, Any]], bool]:
        result = original_read(files)
        clear_topology_cache()
        return result

    monkeypatch.setattr(topology_module, "_read_core_summaries", read_then_clear)
    assert [item["id"] for item in list_topologies()] == ["a"]
    monkeypatch.setattr(topology_module, "_read_core_summaries", original_read)
    loads = _count_yaml_loads(monkeypatch)

    assert [item["id"] for item in list_topologies()] == ["a"]
    assert len(loads) == 1


def test_list_topologies_rereads_a_rewrite_that_keeps_size_and_mtime(core_dir: Path) -> None:
    path = core_dir / "a.yaml"
    _write_topology(path, "a", num_qubits=2)
    _touch(path, 1_000_000_000)
    assert list_topologies() == [{"id": "a", "name": "Test Topology", "num_qubits": 2}]
    size = path.stat().st_size
    ctime_ns = path.stat().st_ctime_ns

    _write_topology(path, "a", num_qubits=4)
    _touch(path, 1_000_000_000)
    for _ in range(100):
        if path.stat().st_ctime_ns != ctime_ns:
            break
        time.sleep(0.01)
        _touch(path, 1_000_000_000)

    assert path.stat().st_size == size
    assert list_topologies() == [{"id": "a", "name": "Test Topology", "num_qubits": 4}]


def test_a_listing_whose_file_changed_while_reading_is_not_kept(
    monkeypatch: pytest.MonkeyPatch, core_dir: Path
) -> None:
    path = core_dir / "a.yaml"
    _write_topology(path, "a", num_qubits=2)
    original_read = topology_module._read_core_summaries

    def read_then_rewrite(files: dict[str, Path]) -> tuple[dict[str, dict[str, Any]], bool]:
        result = original_read(files)
        _write_topology(path, "a", num_qubits=4)
        return result

    monkeypatch.setattr(topology_module, "_read_core_summaries", read_then_rewrite)
    assert list_topologies() == [{"id": "a", "name": "Test Topology", "num_qubits": 2}]

    assert topology_module._core_summary_cache is None
