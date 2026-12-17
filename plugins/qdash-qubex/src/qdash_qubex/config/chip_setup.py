"""Write the Qubex configuration directory of a new chip.

QDash keeps one directory per chip in the Qubex configuration tree and runs it with
``system_id == chip_id``::

    <config root>/<chip_id>/
      config/{chip,system,wiring,box}.yaml (+ skew.yaml and other hardware files)
      params/*.yaml
      calibration/calib_note.json

QDash validates a new chip, creates an empty staging directory in the tree, and calls
:meth:`QubexChipSetup.write_chip` or :meth:`QubexChipSetup.write_preset` through the
``ChipSetupSpec`` of the Qubex manifests to fill it:

* ``chip.yaml`` and ``system.yaml`` carry one entry keyed by the chip ID;
* hardware files (wiring, boxes, skew, ...) are copied from an existing system when one is
  named, so a chip installed on the same wiring starts runnable;
* without a source, the controller backend's config templates provide commented hardware
  examples to complete before running;
* ``params/`` is always new: the templates of the controller backend, with empty ``data``
  so calibration fills them. The readout and control frequency files list every qubit as
  ``null`` instead, so Qubex uses their ``meta.default``, set inside the box's band, and
  activates the qubits for the first box setup and spectroscopy;
* ``calibration/calib_note.json`` holds ``{}``.

A configuration preset writes a complete configuration for a virtual device instead: one
virtual QuEL-1 A box per MUX on documentation-only addresses, their wiring and skew, and the
operating parameters the preset generates for every qubit. Every generated file says it
describes virtual hardware.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from string import Template
from typing import TYPE_CHECKING, Any, Final

import yaml

from qdash.plugin_sdk import ChipSetupError, ChipSetupSource, ChipSetupSpec

if TYPE_CHECKING:
    from qdash.plugin_sdk import ChipSetupRequest, ConfigPreset

CHIP_TEMPLATES_DIR: Final = Path(__file__).resolve().parents[1] / "chip_templates"
"""Templates of a new chip: ``config/<controller backend>/`` and ``params/<group>/``."""

CONTROLLER_BACKENDS: Final = ("quel1", "quel3")
"""Control hardware families a new Qubex chip may run, each with its own templates."""

DEFAULT_CONTROLLER_BACKEND: Final = "quel1"

# Files that name the system and are rewritten for the new chip; every other file in the
# source's config/ is hardware description and copied verbatim.
_KEYED_FILES: Final = frozenset({"chip.yaml", "system.yaml", "wiring.yaml"})

# Qubex activates a qubit only when its readout and control frequencies resolve. A null
# entry resolves to the file's meta.default without recording a value. These are operating
# settings; measured qubit and resonator frequencies stay empty.
SEED_FREQUENCY_FILES: Final = ("readout_frequency.yaml", "control_frequency.yaml")

LOW_BAND_BOX_TYPES: Final = frozenset({"quel3", "quel1se-riken8"})
"""Box types whose readout band is 5.75-6.75 GHz in Qubex; every other type uses 9.75-10.75 GHz."""

BAND_FREQUENCY_DEFAULTS: Final[dict[str, dict[str, float]]] = {
    "high": {"readout_frequency.yaml": 10.25, "control_frequency.yaml": 8.0},
    "low": {"readout_frequency.yaml": 6.25, "control_frequency.yaml": 4.0},
}
"""Centers of Qubex's default readout and control spectroscopy ranges for each band, in GHz."""

# The virtual hardware a configuration preset writes: one QuEL-1 A box per MUX. The three
# RFC 5737 blocks (TEST-NET-1 192.0.2.0/24, TEST-NET-2 198.51.100.0/24, TEST-NET-3
# 203.0.113.0/24) are reserved for documentation and never routed, so a hardware backend cannot
# reach a real box with these addresses. Box IDs end in "A" because QDash's MUX schedulers read
# the box type from that suffix.
_VIRTUAL_CLOCK_MASTER: Final = "192.0.2.1"
# Host ranges boxes take in order, as (network prefix, first host, last host). The first range
# starts at .10 so MUX m keeps 192.0.2.{10 + m} for every MUX that fits in TEST-NET-1.
_VIRTUAL_BOX_ADDRESS_RANGES: Final = (
    ("192.0.2", 10, 254),
    ("198.51.100", 1, 254),
    ("203.0.113", 1, 254),
)
VIRTUAL_BOX_ADDRESS_CAPACITY: Final = sum(
    last - first + 1 for _, first, last in _VIRTUAL_BOX_ADDRESS_RANGES
)
"""The most MUXes a preset can describe: one documentation-only address per virtual box."""
# Port layout of a QuEL-1 A box serving one MUX, as legacy ``<box>-<port>`` specifiers, which
# both Qubex and QDash's MUX schedulers read.
_VIRTUAL_CTRL_PORTS: Final = (2, 4, 9, 11)
_VIRTUAL_READ_OUT_PORT: Final = 1
_VIRTUAL_READ_IN_PORT: Final = 0


def _virtual_box_id(mux: int) -> str:
    return f"EMU{mux:02d}A"


def _virtual_wiring(n_muxes: int) -> list[dict[str, Any]]:
    """One wiring row per MUX; MUX ``m`` drives qubits ``4m`` to ``4m + 3`` in ``ctrl`` order."""
    return [
        {
            "mux": mux,
            "ctrl": [f"{_virtual_box_id(mux)}-{port}" for port in _VIRTUAL_CTRL_PORTS],
            "read_out": f"{_virtual_box_id(mux)}-{_VIRTUAL_READ_OUT_PORT}",
            "read_in": f"{_virtual_box_id(mux)}-{_VIRTUAL_READ_IN_PORT}",
        }
        for mux in range(n_muxes)
    ]


def _virtual_box_addresses(n_muxes: int) -> list[str]:
    """One documentation-only IPv4 address per MUX, filling the RFC 5737 ranges in order."""
    if n_muxes < 0:
        raise ChipSetupError(f"A virtual chip needs a non-negative MUX count; got {n_muxes}")
    if n_muxes > VIRTUAL_BOX_ADDRESS_CAPACITY:
        raise ChipSetupError(
            f"A virtual chip supports at most {VIRTUAL_BOX_ADDRESS_CAPACITY} MUXes "
            f"(one RFC 5737 documentation address per box); got {n_muxes}"
        )
    addresses = [
        f"{prefix}.{host}"
        for prefix, first, last in _VIRTUAL_BOX_ADDRESS_RANGES
        for host in range(first, last + 1)
    ]
    return addresses[:n_muxes]


def _virtual_boxes(n_muxes: int, backend_label: str) -> dict[str, dict[str, str]]:
    return {
        _virtual_box_id(mux): {
            "name": f"Virtual QuEL-1 A for MUX {mux} ({backend_label} backend; no hardware)",
            "type": "quel1-a",
            "address": address,
            "adapter": f"virtual-emulator-adapter-{mux:02d}",
        }
        for mux, address in enumerate(_virtual_box_addresses(n_muxes))
    }


def _virtual_hardware_header(backend_label: str) -> str:
    """The notice every preset file carries, naming the backend that simulates the chip."""
    return (
        f"# VIRTUAL HARDWARE for the QDash {backend_label} backend: no physical device or box\n"
        f"# exists. The {backend_label} backend simulates this chip; the box address is a\n"
        "# documentation-only RFC 5737 address that no hardware backend can reach."
    )


def _load_yaml(path: Path) -> Any:
    if not path.exists():
        return None
    with path.open(encoding="utf-8") as f:
        return yaml.safe_load(f)


def _entry_for(payload: Any, system_id: str) -> Any:
    """The entry of ``payload`` for ``system_id``; never infer another system."""
    if not isinstance(payload, dict) or not payload:
        return None
    if system_id in payload:
        return payload[system_id]
    raise ChipSetupError(f"Cannot find system '{system_id}' in configuration entries")


def _dump(path: Path, payload: Any, header: str) -> None:
    body = yaml.safe_dump(payload, sort_keys=False, allow_unicode=True)
    path.write_text(f"{header}\n{body}", encoding="utf-8")


def _readout_band(controller_backend: str, rows: list[Any], boxes: Any) -> str:
    """The band of the readout boxes in ``rows``; the controller backend's when none is known."""
    types: set[str] = set()
    for row in rows:
        port = row.get("read_out") if isinstance(row, dict) else None
        port_text = str(port) if port else ""
        box_id = port_text.split(":", 1)[0] if ":" in port_text else port_text.rsplit("-", 1)[0]
        box = boxes.get(box_id) if isinstance(boxes, dict) and port else None
        if isinstance(box, dict) and box.get("type"):
            types.add(str(box["type"]))
    if not types and isinstance(boxes, dict) and len(boxes) == 1:
        only_box = next(iter(boxes.values()))
        if isinstance(only_box, dict) and only_box.get("type"):
            types.add(str(only_box["type"]))
    if not types:
        return "low" if controller_backend in LOW_BAND_BOX_TYPES else "high"
    bands = {"low" if box_type in LOW_BAND_BOX_TYPES else "high" for box_type in types}
    if len(bands) > 1:
        raise ChipSetupError("Readout boxes of the wiring mix the high and low frequency bands")
    return bands.pop()


def _seed_frequencies(params_dir: Path, n_qubits: int, band: str) -> None:
    """List every qubit as null with an in-band default in the frequency files."""
    digits = len(str(n_qubits - 1))
    for name in SEED_FREQUENCY_FILES:
        path = params_dir / name
        payload = _load_yaml(path)
        if not isinstance(payload, dict):
            continue
        meta = payload.get("meta") or {}
        meta["default"] = BAND_FREQUENCY_DEFAULTS[band][name]
        payload["meta"] = meta
        payload["data"] = {f"Q{index:0{digits}d}": None for index in range(n_qubits)}
        path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")


def _seed_preset_params(params_dir: Path, preset: ConfigPreset, header: str) -> None:
    """Write the preset's parameter values for every qubit, keyed by Qubex label."""
    digits = len(str(preset.n_qubits - 1))
    for name, value in preset.param_value_generators:
        path = params_dir / name
        payload = _load_yaml(path)
        if not isinstance(payload, dict):
            raise ChipSetupError(f"Missing parameter template: {name}")
        payload["data"] = {f"Q{index:0{digits}d}": value(index) for index in range(preset.n_qubits)}
        _dump(path, payload, header)


def _make_chip_dirs(root: Path) -> tuple[Path, Path, Path]:
    dirs = (root / "config", root / "params", root / "calibration")
    for directory in dirs:
        directory.mkdir(parents=True)
    return dirs


class QubexChipSetup:
    """The files of a new chip's directory in the Qubex configuration tree.

    Args:
        templates_dir: Directory holding ``config/<controller backend>/`` and
            ``params/common/`` plus ``params/<controller backend>/`` templates; defaults to
            the templates this package ships.
    """

    def __init__(self, templates_dir: Path | None = None) -> None:
        self._templates = templates_dir or CHIP_TEMPLATES_DIR

    def spec(self, presets: tuple[ConfigPreset, ...] = ()) -> ChipSetupSpec:
        """The ``ChipSetupSpec`` capability of a Qubex manifest offering ``presets``."""
        return ChipSetupSpec(
            writer=self.write_chip,
            source_describer=self.describe_source,
            preset_writer=self.write_preset,
            controller_backends=CONTROLLER_BACKENDS,
            default_controller_backend=DEFAULT_CONTROLLER_BACKEND,
            presets=presets,
        )

    def describe_source(self, directory: Path) -> ChipSetupSource | None:
        """How a system directory serves as a new chip's source; ``None`` without wiring."""
        config_dir = directory / "config"
        if not (config_dir / "wiring.yaml").is_file():
            return None
        system_id = directory.name
        rows = _entry_for(_load_yaml(config_dir / "wiring.yaml"), system_id)
        system = self._source_system_entry(directory)
        files = sorted(
            path.name
            for path in config_dir.iterdir()
            if path.is_file() and path.name not in {"chip.yaml", "system.yaml"}
        )
        return ChipSetupSource(
            system_id=system_id,
            controller_backend=str(system.get("backend", DEFAULT_CONTROLLER_BACKEND)),
            mux_count=len(rows) if isinstance(rows, list) else 0,
            files=tuple(files),
        )

    @staticmethod
    def _source_system_entry(directory: Path) -> dict[str, Any]:
        """The source's ``system.yaml`` entry, or one built from a legacy ``chip.yaml``."""
        config_dir = directory / "config"
        entry = _entry_for(_load_yaml(config_dir / "system.yaml"), directory.name)
        if isinstance(entry, dict) and entry.get("backend"):
            return dict(entry)
        chip = _entry_for(_load_yaml(config_dir / "chip.yaml"), directory.name)
        system: dict[str, Any] = {"backend": DEFAULT_CONTROLLER_BACKEND}
        if isinstance(chip, dict) and chip.get("clock_master"):
            system[DEFAULT_CONTROLLER_BACKEND] = {"clock_master": chip["clock_master"]}
        return system

    def _plan_hardware(
        self, source: Path | None, controller_backend: str | None
    ) -> tuple[dict[str, Any], list[Any], list[Path]]:
        if source is None:
            return {"backend": controller_backend or DEFAULT_CONTROLLER_BACKEND}, [], []
        source_system_id = source.name
        if not (source / "config" / "wiring.yaml").is_file():
            raise ChipSetupError(f"System '{source_system_id}' has no config/wiring.yaml")
        system = self._source_system_entry(source)
        if controller_backend is not None and controller_backend != system["backend"]:
            raise ChipSetupError(
                f"System '{source_system_id}' uses backend '{system['backend']}', "
                f"not '{controller_backend}'"
            )
        rows = _entry_for(_load_yaml(source / "config" / "wiring.yaml"), source_system_id)
        if not isinstance(rows, list):
            raise ChipSetupError(
                f"Cannot find the wiring of '{source_system_id}' in its wiring.yaml"
            )
        hardware = [
            path
            for path in sorted((source / "config").iterdir())
            if path.is_file() and path.name not in _KEYED_FILES
        ]
        return system, rows, hardware

    def write_chip(self, root: Path, request: ChipSetupRequest) -> str:
        """Write a new chip's directory into ``root``; return its controller backend."""
        system, rows, hardware = self._plan_hardware(request.source_dir, request.controller_backend)
        controller_backend = str(system["backend"])
        if controller_backend not in CONTROLLER_BACKENDS:
            raise ChipSetupError(
                f"Backend '{controller_backend}' has no parameter templates "
                f"(supported: {', '.join(CONTROLLER_BACKENDS)})"
            )
        chip_id = request.chip_id
        config_dir, params_dir, calibration_dir = _make_chip_dirs(root)

        origin = (
            f"wiring copied from {request.source_dir.name}"
            if request.source_dir is not None
            else "configuration template; edit hardware settings before running"
        )
        header = f"# Generated by QDash for {chip_id} (system_id == chip_id; {origin})."
        system_entry = {"chip_id": chip_id, **{k: v for k, v in system.items() if k != "chip_id"}}
        _dump(
            config_dir / "chip.yaml",
            {chip_id: {"name": chip_id, "n_qubits": request.n_qubits}},
            header,
        )
        _dump(config_dir / "system.yaml", {chip_id: system_entry}, header)
        _dump(config_dir / "wiring.yaml", {chip_id: rows}, header)
        for path in hardware:
            shutil.copy2(path, config_dir / path.name)
        if not (config_dir / "box.yaml").exists():
            _dump(config_dir / "box.yaml", {}, header)

        if request.source_dir is None:
            self._write_config_templates(config_dir, chip_id, controller_backend, header)

        for template in self._param_templates(controller_backend):
            shutil.copy2(template, params_dir / template.name)
        band = _readout_band(controller_backend, rows, _load_yaml(config_dir / "box.yaml"))
        _seed_frequencies(params_dir, request.n_qubits, band)
        (calibration_dir / "calib_note.json").write_text("{}\n", encoding="utf-8")
        return controller_backend

    def write_preset(self, root: Path, request: ChipSetupRequest, preset: ConfigPreset) -> str:
        """Write the complete configuration of the virtual device ``preset`` describes."""
        chip_id = request.chip_id
        n_muxes = preset.mux_count
        # Built before any directory exists so an oversized preset leaves nothing behind.
        boxes = _virtual_boxes(n_muxes, request.backend_label)
        config_dir, params_dir, calibration_dir = _make_chip_dirs(root)
        header = (
            f"# Generated by QDash for {chip_id} "
            f"(system_id == chip_id; {preset.preset_id} preset).\n"
            f"{_virtual_hardware_header(request.backend_label)}"
        )
        _dump(
            config_dir / "chip.yaml",
            {chip_id: {"name": chip_id, "n_qubits": preset.n_qubits}},
            header,
        )
        _dump(
            config_dir / "system.yaml",
            {
                chip_id: {
                    "chip_id": chip_id,
                    "backend": DEFAULT_CONTROLLER_BACKEND,
                    DEFAULT_CONTROLLER_BACKEND: {"clock_master": _VIRTUAL_CLOCK_MASTER},
                }
            },
            header,
        )
        _dump(config_dir / "wiring.yaml", {chip_id: _virtual_wiring(n_muxes)}, header)
        _dump(config_dir / "box.yaml", boxes, header)
        _dump(
            config_dir / "skew.yaml",
            {
                "box_setting": {
                    _virtual_box_id(mux): {"slot": mux, "wait": 0} for mux in range(n_muxes)
                }
            },
            header,
        )
        for template in self._param_templates(DEFAULT_CONTROLLER_BACKEND):
            shutil.copy2(template, params_dir / template.name)
        _seed_preset_params(params_dir, preset, header)
        (calibration_dir / "calib_note.json").write_text("{}\n", encoding="utf-8")
        return DEFAULT_CONTROLLER_BACKEND

    def _write_config_templates(
        self, config_dir: Path, chip_id: str, controller_backend: str, header: str
    ) -> None:
        """Render editable hardware examples, preserving their instructional comments."""
        names: tuple[str, ...] = ("system.yaml", "wiring.yaml", "box.yaml")
        if controller_backend == "quel1":
            names += ("skew.yaml",)
        for name in names:
            template = self._templates / "config" / controller_backend / name
            if not template.is_file():
                raise ChipSetupError(f"Missing configuration template: {template}")
            body = Template(template.read_text(encoding="utf-8")).substitute(
                chip_id=json.dumps(chip_id)
            )
            (config_dir / name).write_text(f"{header}\n{body}", encoding="utf-8")

    def _param_templates(self, controller_backend: str) -> list[Path]:
        """Common templates plus the controller backend's, which win on a name clash."""
        params_root = self._templates / "params"
        templates: dict[str, Path] = {}
        for group in ("common", controller_backend):
            directory = params_root / group
            if not directory.is_dir():
                continue
            for path in sorted(directory.glob("*.yaml")):
                templates[path.name] = path
        if not templates:
            raise ChipSetupError(f"No parameter templates found in {params_root}")
        return [templates[name] for name in sorted(templates)]


def qubex_chip_setup_spec(presets: tuple[ConfigPreset, ...] = ()) -> ChipSetupSpec:
    """The ``ChipSetupSpec`` of a Qubex manifest that writes the shipped templates."""
    return QubexChipSetup().spec(presets)


__all__ = [
    "BAND_FREQUENCY_DEFAULTS",
    "CHIP_TEMPLATES_DIR",
    "CONTROLLER_BACKENDS",
    "DEFAULT_CONTROLLER_BACKEND",
    "LOW_BAND_BOX_TYPES",
    "SEED_FREQUENCY_FILES",
    "QubexChipSetup",
    "qubex_chip_setup_spec",
]
