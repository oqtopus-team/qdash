"""Topology configuration loader.

A topology template is QDash's own description of a chip: qubit positions,
couplings and MUX membership. The canonical format lists MUXes at top level::

    qubits: {0: {row: 0, col: 0}, ...}
    couplings: [[0, 1], ...]
    muxes:
      0: [0, 1, 2, 3]
      1: [4, 5]
    visualization: {show_mux_boundaries: true, region_size: 4}

``muxes`` maps the hardware MUX ID to its member qubits. The array index of a
member is its local slot in that MUX (the index of its control port in
``wiring.yaml``); the order of the MUX keys carries no meaning. Known qubits
that no MUX lists are standalone (not multiplexed), and ``muxes: {}`` declares
a chip without any MUX. ``muxes`` is required so that an empty declaration
cannot be confused with an accidentally omitted one.

Older templates with a ``mux:`` block are still read and normalized here:

* ``mux: {enabled: false}`` means no MUX (every qubit is standalone).
* ``mux: {enabled: true, groups: {id: {qids: [...]}}}`` lists the MUXes.
* ``mux: {enabled: true}`` without groups keeps the historical convention:
  MUX ``qid // 4`` on local slot ``qid % 4``, bounded to the defined qubits.

A template with both ``mux`` and ``muxes`` is ambiguous and rejected.
"""

from __future__ import annotations

import logging
import threading
from functools import lru_cache
from typing import TYPE_CHECKING, Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, model_validator

from qdash.common.config.loader import ConfigLoader

if TYPE_CHECKING:
    from pathlib import Path


# Legacy convention for ``mux: {enabled: true}`` templates without groups (and
# for chips without a topology): MUX N owns qubits 4N..4N+3 and qubit q sits
# on local slot q % 4.
LEGACY_QUBITS_PER_MUX = 4

MuxesSource = Literal["muxes", "legacy_groups", "legacy_qid_div_4", "legacy_disabled"]
"""Where a topology's MUX membership came from.

``muxes`` is the canonical format; the ``legacy_*`` values name the old
``mux:`` block variants that were normalized into ``muxes``.
"""


class QubitPosition(BaseModel):
    """Position of a qubit in the grid."""

    row: int
    col: int


class VisualizationConfig(BaseModel):
    """Visualization settings for UI rendering.

    ``show_mux_boundaries`` only controls whether the UI draws MUX outlines;
    MUX membership itself always comes from ``muxes``.
    """

    show_mux_boundaries: bool = False
    region_size: int = Field(default=4, description="Grid region size for zoom")


class _LegacyMuxGroup(BaseModel):
    model_config = ConfigDict(extra="forbid")

    qids: list[StrictInt]


class _LegacyMuxConfig(BaseModel):
    """The old ``mux:`` block; only read to normalize it into ``muxes``."""

    model_config = ConfigDict(extra="forbid")

    enabled: StrictBool = False
    size: StrictInt | None = None
    groups: dict[StrictInt, _LegacyMuxGroup] | None = None


def _normalize_mux_input(data: Any) -> Any:
    """Turn the raw template's MUX declaration into canonical ``muxes``."""
    if not isinstance(data, dict):
        return data
    data = dict(data)
    if "muxes_source" in data:
        raise ValueError("muxes_source is derived by QDash and cannot be set in a template")
    has_mux = "mux" in data
    has_muxes = "muxes" in data
    if has_mux and has_muxes:
        raise ValueError("The template declares both 'mux' (legacy) and 'muxes'; keep only 'muxes'")
    if has_muxes:
        if not isinstance(data["muxes"], dict):
            raise ValueError(
                "'muxes' must be a mapping of MUX ID to member qubit IDs; use 'muxes: {}' for a chip without MUX"
            )
        data["muxes_source"] = "muxes"
        return data
    if not has_mux:
        raise ValueError(
            "The template does not declare 'muxes'. List each MUX as "
            "'muxes: {<mux_id>: [<qid>, ...]}', or write 'muxes: {}' when no qubit is multiplexed"
        )
    legacy = _LegacyMuxConfig.model_validate(data.pop("mux") or {})
    if not legacy.enabled:
        if legacy.groups is not None and len(legacy.groups) > 0:
            raise ValueError("mux.groups requires mux.enabled: true")
        data["muxes"] = {}
        data["muxes_source"] = "legacy_disabled"
        return data
    if legacy.groups is not None:
        data["muxes"] = {mux_id: list(group.qids) for mux_id, group in legacy.groups.items()}
        data["muxes_source"] = "legacy_groups"
        return data
    qubits = data.get("qubits")
    if not isinstance(qubits, dict):
        # Let the field validation report the malformed qubits.
        data["muxes"] = {}
        data["muxes_source"] = "legacy_qid_div_4"
        return data
    derived: dict[int, list[int]] = {}
    for qid in sorted(q for q in qubits if isinstance(q, int) and q >= 0):
        derived.setdefault(qid // LEGACY_QUBITS_PER_MUX, []).append(qid)
    data["muxes"] = derived
    data["muxes_source"] = "legacy_qid_div_4"
    return data


class TopologyDefinition(BaseModel):
    """A topology definition with explicit qubit positions, couplings and MUXes."""

    id: str
    name: str
    description: str = ""
    grid_size: int
    num_qubits: int
    layout_type: str = Field(default="grid", description="Layout type: grid, hex, linear")
    direction_convention: str = Field(
        default="unspecified",
        description="Coupling direction convention: 'checkerboard_cr' means [control, target] order based on (row+col)%2 parity",
    )
    qubits: dict[StrictInt, QubitPosition]
    couplings: list[list[int]]
    muxes: dict[StrictInt, list[StrictInt]] = Field(
        description=(
            "MUX ID to member qubit IDs. A member's array index is its local slot; "
            "qubits no MUX lists are standalone"
        ),
    )
    muxes_source: MuxesSource = Field(
        default="muxes",
        description="Derived: canonical 'muxes' or the legacy 'mux' variant it was read from",
    )
    visualization: VisualizationConfig = Field(default_factory=VisualizationConfig)

    @model_validator(mode="before")
    @classmethod
    def _normalize_mux(cls, data: Any) -> Any:
        return _normalize_mux_input(data)

    @model_validator(mode="after")
    def _validate_layout(self) -> TopologyDefinition:
        for qid, position in self.qubits.items():
            if qid < 0:
                raise ValueError(f"Qubit IDs must be non-negative: {qid}")
            if not (0 <= position.row < self.grid_size and 0 <= position.col < self.grid_size):
                raise ValueError(
                    f"Qubit {qid} at ({position.row}, {position.col}) is outside "
                    f"grid_size {self.grid_size}"
                )
        owner: dict[int, int] = {}
        for mux_id, members in self.muxes.items():
            if mux_id < 0:
                raise ValueError(f"MUX IDs must be non-negative: {mux_id}")
            if not members:
                raise ValueError(
                    f"MUX {mux_id} has no qubits; remove it, or list its qubits in slot order"
                )
            for qid in members:
                if qid < 0:
                    raise ValueError(f"MUX {mux_id} lists a negative qubit ID: {qid}")
                if qid in owner:
                    where = "twice" if owner[qid] == mux_id else f"in MUX {owner[qid]} too"
                    raise ValueError(f"MUX {mux_id} lists qubit {qid} {where}")
                owner[qid] = mux_id
        unknown = sorted(set(owner) - set(self.qubits))
        if unknown:
            raise ValueError(f"muxes references qubits not in qubits: {unknown}")
        return self

    def mux_slots(self) -> dict[int, int]:
        """Qubit -> local slot for every multiplexed qubit.

        The slot is the member's array index, except for templates normalized
        from the legacy ``qid // 4`` convention, where it stays ``qid % 4``.
        """
        if self.muxes_source == "legacy_qid_div_4":
            return {
                qid: qid % LEGACY_QUBITS_PER_MUX
                for members in self.muxes.values()
                for qid in members
            }
        return {qid: slot for members in self.muxes.values() for slot, qid in enumerate(members)}

    def standalone_qubits(self) -> list[int]:
        """Known qubits that no MUX lists, in ascending order."""
        assigned = {qid for members in self.muxes.values() for qid in members}
        return sorted(qid for qid in self.qubits if qid not in assigned)


TOPOLOGIES_DIR = "domain/topologies"
TOPOLOGY_SUFFIXES = (".yaml", ".yml")

logger = logging.getLogger(__name__)


def _get_config_dir() -> Path:
    """Get the configuration directory path using ConfigLoader."""
    return ConfigLoader.get_config_dir()


def _topologies_dir() -> Path:
    return _get_config_dir() / TOPOLOGIES_DIR


def _core_topology_dirs() -> list[Path]:
    """The core topology directories, base first, then the override layer's when present.

    A topology in the override layer adds an ID or replaces the base topology with the
    same file stem; base topologies it does not name stay available.
    """
    dirs = [_topologies_dir()]
    override_dir = ConfigLoader.get_config_override_dir()
    if override_dir is not None:
        dirs.append(override_dir / TOPOLOGIES_DIR)
    return dirs


def _core_topology_files() -> dict[str, Path]:
    """Every core topology file by stem; the override layer wins over the base.

    An override file whose ``id`` differs from its file name is skipped, as in a plugin
    directory: it would be listed under an ID that :func:`load_topology` cannot find.
    """
    files: dict[str, Path] = {}
    base, *overrides = _core_topology_dirs()
    if base.is_dir():
        files.update(_topology_files(base))
    for directory in overrides:
        if directory.is_dir():
            files.update(_topology_files(directory, check_id=True))
    return files


def _topology_files(directory: Path, *, check_id: bool = False) -> dict[str, Path]:
    """Return each topology file in ``directory`` by its stem; ``.yaml`` wins over ``.yml``.

    With ``check_id`` a file whose ``id`` differs from its stem is skipped, so a sibling
    with the other suffix can still count.
    """
    files: dict[str, Path] = {}
    for suffix in TOPOLOGY_SUFFIXES:
        for path in sorted(directory.glob(f"*{suffix}")):
            if path.stem in files or not path.is_file():
                continue
            if check_id and not _declares_its_stem(path):
                continue
            files[path.stem] = path
    return files


def _declares_its_stem(path: Path) -> bool:
    """Whether a topology file's ``id`` equals its stem.

    A file that cannot be read or parsed passes, so loading it reports the real error.
    """
    try:
        with path.open(encoding="utf-8") as f:
            data = yaml.safe_load(f)
    except (OSError, UnicodeDecodeError, yaml.YAMLError, ValueError):
        return True
    if not isinstance(data, dict) or "id" not in data or data["id"] == path.stem:
        return True
    logger.warning(
        "Skipping override topology %s: its id %r must equal the file name %r",
        path,
        data["id"],
        path.stem,
    )
    return False


def _core_topology_path(topology_id: str) -> Path | None:
    return _core_topology_files().get(topology_id)


def _read_topology(path: Path) -> TopologyDefinition:
    with path.open(encoding="utf-8") as f:
        data = yaml.safe_load(f)
    return TopologyDefinition(**data)


def _plugin_topology_dirs() -> list[tuple[str, Path]]:
    """Return ``(backend name, directory)`` for every enabled backend contributing topologies.

    A resolver that raises or returns a missing directory is logged and skipped, so one
    broken plugin never hides the core topologies or another plugin's.
    """
    # Imported here: ``qdash.common.plugins`` imports ``qdash.common.config`` while loading.
    from qdash.common.plugins import iter_backend_specs

    dirs: list[tuple[str, Path]] = []
    for _spec, backend in iter_backend_specs():
        manifest = backend.manifest
        if manifest is None:
            continue
        try:
            directory = manifest.resolve_topologies_dir()
        except Exception:
            logger.warning(
                "Backend %r topologies directory could not be resolved",
                manifest.name,
                exc_info=True,
            )
            continue
        if directory is None:
            continue
        if not directory.is_dir():
            logger.warning(
                "Backend %r topologies directory not found: %s", manifest.name, directory
            )
            continue
        dirs.append((manifest.name, directory))
    return dirs


def _read_plugin_directory(backend_name: str, directory: Path) -> dict[str, TopologyDefinition]:
    """Return the valid topologies of one plugin directory by ID; log and skip the rest.

    ``.yaml`` is tried before ``.yml`` for each file name, and a sibling counts only once
    an earlier one failed to load. A file that resolves outside ``directory``, such as
    through a symlink, does not parse, fails validation, or whose ``id`` differs from its
    file name is skipped.
    """
    try:
        root = directory.resolve()
    except (OSError, RuntimeError) as exc:
        logger.warning(
            "Skipping backend %r topologies directory %s: %s", backend_name, directory, exc
        )
        return {}
    topologies: dict[str, TopologyDefinition] = {}
    for suffix in TOPOLOGY_SUFFIXES:
        for path in sorted(directory.glob(f"*{suffix}")):
            topology_id = path.stem
            if topology_id in topologies:
                continue
            try:
                # strict: a dangling link or a symlink loop raises instead of resolving.
                resolved = path.resolve(strict=True)
            except (OSError, RuntimeError) as exc:
                logger.warning("Skipping backend %r topology %s: %s", backend_name, path, exc)
                continue
            if not resolved.is_relative_to(root):
                logger.warning(
                    "Skipping backend %r topology %s: it resolves outside %s",
                    backend_name,
                    path,
                    root,
                )
                continue
            if not resolved.is_file():
                continue
            try:
                topology = _read_topology(path)
            except Exception as exc:
                # Plugin data: one broken file must not break the topology list.
                logger.warning(
                    "Skipping invalid backend %r topology %s: %s", backend_name, path, exc
                )
                continue
            if topology.id != topology_id:
                logger.warning(
                    "Skipping backend %r topology %s: its id %r must equal the file name %r",
                    backend_name,
                    path,
                    topology.id,
                    topology_id,
                )
                continue
            topologies[topology_id] = topology
    return topologies


@lru_cache(maxsize=1)
def _plugin_topologies() -> dict[str, TopologyDefinition]:
    """Return every valid plugin-contributed topology by ID, core IDs excluded.

    Plugins are read in plugin id order and the first backend to declare an ID keeps it.
    """
    core_ids = set(_core_topology_files())
    owners: dict[str, str] = {}
    topologies: dict[str, TopologyDefinition] = {}
    for backend_name, directory in _plugin_topology_dirs():
        for topology_id, topology in _read_plugin_directory(backend_name, directory).items():
            if topology_id in core_ids:
                logger.warning(
                    "Ignoring backend %r topology %r: a core topology has the same ID",
                    backend_name,
                    topology_id,
                )
                continue
            if topology_id in owners:
                logger.warning(
                    "Ignoring backend %r topology %r: backend %r already declares it",
                    backend_name,
                    topology_id,
                    owners[topology_id],
                )
                continue
            owners[topology_id] = backend_name
            topologies[topology_id] = topology
    return topologies


@lru_cache(maxsize=32)
def load_topology(topology_id: str) -> TopologyDefinition:
    """Load a topology definition from the core directories, else from a plugin backend.

    The override layer's ``domain/topologies`` is searched before the base directory.

    Raises:
        FileNotFoundError: Neither the core directory nor an enabled plugin has it.
        ValueError: The core template is invalid.
    """
    core_path = _core_topology_path(topology_id)
    if core_path is not None:
        return _read_topology(core_path)
    plugin_topology = _plugin_topologies().get(topology_id)
    if plugin_topology is not None:
        return plugin_topology
    msg = f"Topology file not found: {_topologies_dir() / f'{topology_id}.yaml'}"
    raise FileNotFoundError(msg)


def clear_topology_cache() -> None:
    """Forget loaded topologies so core and plugin templates are read again.

    A listing that started reading before the clear does not publish its result.
    """
    global _core_summary_cache, _core_summary_generation
    load_topology.cache_clear()
    _plugin_topologies.cache_clear()
    with _core_summary_lock:
        _core_summary_generation += 1
        _core_summary_cache = None


_FileStamp = tuple[int, int, int, int] | None
"""``(inode, mtime_ns, ctime_ns, size)`` of a file, or ``None`` when it cannot be stat'ed."""
_CoreSnapshot = tuple[tuple[str, str, _FileStamp], ...]
_core_summary_cache: tuple[_CoreSnapshot, dict[str, dict[str, Any]]] | None = None
_core_summary_generation = 0
_core_summary_lock = threading.Lock()


def _core_snapshot(files: dict[str, Path]) -> _CoreSnapshot:
    """Identify the core topology files by path, inode, modification times and size.

    ``ctime_ns`` changes on every write or replacement and cannot be set back, so a
    rewrite is seen even when it keeps the size and ``mtime_ns``.
    """
    snapshot: list[tuple[str, str, _FileStamp]] = []
    for stem, path in sorted(files.items()):
        try:
            stat = path.stat()
        except OSError:
            snapshot.append((stem, str(path), None))
            continue
        stamp = (stat.st_ino, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size)
        snapshot.append((stem, str(path), stamp))
    return tuple(snapshot)


def _read_core_summaries(files: dict[str, Path]) -> tuple[dict[str, dict[str, Any]], bool]:
    """Parse the ``id``, ``name`` and ``num_qubits`` of each core topology file by stem.

    Also return whether the result may be cached: a file that could not be read, unlike
    one whose content is invalid, may be readable on the next call without changing.
    """
    summaries: dict[str, dict[str, Any]] = {}
    cacheable = True
    for stem, path in files.items():
        try:
            with path.open(encoding="utf-8") as f:
                data = yaml.safe_load(f)
        except OSError:
            logger.warning("Skipping unreadable topology file: %s", path)
            cacheable = False
            continue
        except Exception:
            logger.warning("Skipping invalid topology file: %s", path)
            continue
        if not isinstance(data, dict):
            logger.warning("Skipping invalid topology file: %s", path)
            continue
        summaries[stem] = {
            "id": data.get("id", stem),
            "name": data.get("name", stem),
            "num_qubits": data.get("num_qubits", 0),
        }
    return summaries, cacheable


def _core_summaries() -> dict[str, dict[str, Any]]:
    """Return the core topology summaries, reparsed only when a file changes.

    The cache is keyed by each file's path, inode, modification times and size, so
    editing, adding or removing a file reads the directory again. A result is not kept
    when it misses an unreadable file, when a file changed while it was read, or when
    it was read before :func:`clear_topology_cache`.
    """
    global _core_summary_cache
    with _core_summary_lock:
        generation = _core_summary_generation
        cached = _core_summary_cache
    files = _core_topology_files()
    snapshot = _core_snapshot(files)
    if cached is not None and cached[0] == snapshot:
        return cached[1]
    summaries, cacheable = _read_core_summaries(files)
    if cacheable and _core_snapshot(files) == snapshot:
        with _core_summary_lock:
            if generation == _core_summary_generation:
                _core_summary_cache = (snapshot, summaries)
    return summaries


def list_topologies(size: int | None = None) -> list[dict[str, Any]]:
    """List the core and plugin-contributed topology definitions, sorted by ID."""
    topologies = {stem: dict(summary) for stem, summary in _core_summaries().items()}
    for topology_id, topology in _plugin_topologies().items():
        topologies.setdefault(
            topology_id,
            {"id": topology.id, "name": topology.name, "num_qubits": topology.num_qubits},
        )
    return sorted(
        (item for item in topologies.values() if size is None or item["num_qubits"] == size),
        key=lambda item: item["id"],
    )
