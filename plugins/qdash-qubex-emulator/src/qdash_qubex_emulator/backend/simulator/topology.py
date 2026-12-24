"""Device topology, label resolution, and emulator-model helpers for ``QubexEmulatorExperiment``."""

from __future__ import annotations

import json
import random
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

from qdash_qubex_emulator.device import emulator_device_value

from .labels import _label_to_qid, _qid_to_label
from .qxsim import build_qxsimulator_system

if TYPE_CHECKING:
    from collections.abc import Collection


class _TopologyMixin:
    """Device topology, label resolution, and emulator-model helpers."""

    @property
    def resonator_labels(self) -> list[str]:
        return [self.resolve_read_label(label) for label in self.qubit_labels]

    @property
    def mux_labels(self) -> list[str]:
        return list(self._mux_labels)

    @property
    def qubits(self) -> dict[str, Any]:
        return {label: self.get_target(label) for label in self.qubit_labels}

    @property
    def resonators(self) -> dict[str, Any]:
        return {label: self.get_target(label) for label in self.resonator_labels}

    @property
    def targets(self) -> dict[str, Any]:
        return self.available_targets

    @property
    def available_targets(self) -> dict[str, Any]:
        labels = list(self.qubit_labels) + self.resonator_labels + self.cr_labels
        return {label: self.get_target(label) for label in labels}

    @property
    def ge_targets(self) -> dict[str, Any]:
        return self.qubits

    @property
    def ef_targets(self) -> dict[str, Any]:
        return {}

    @property
    def cr_targets(self) -> dict[str, Any]:
        return {label: self.get_target(label) for label in self.cr_labels}

    @property
    def cr_labels(self) -> list[str]:
        return [f"{control}-{target}" for control, target in self.cr_pairs]

    @property
    def cr_pairs(self) -> list[tuple[str, str]]:
        if len(self.qubit_labels) < 2:
            return []
        return [(self.qubit_labels[0], self.qubit_labels[1])]

    @property
    def edge_pairs(self) -> list[tuple[str, str]]:
        return self.cr_pairs

    @property
    def edge_labels(self) -> list[str]:
        return self.cr_labels

    def model(self) -> dict[str, Any]:
        """Build the internal emulator model used by qxsimulator adapters."""
        qubits = [
            self._qubit_topology(index, label) for index, label in enumerate(self.qubit_labels)
        ]
        topology: dict[str, Any] = {
            "name": self.name,
            "device_id": self.device_id,
            "qubits": qubits,
            "couplings": [self._coupling_topology()] if len(self.qubit_labels) >= 2 else [],
        }
        if self.calibrated_at is not None:
            topology["calibrated_at"] = self.calibrated_at
        if self.metadata:
            topology["metadata"] = dict(self.metadata)
        return topology

    def write_model(
        self,
        path: str | Path,
    ) -> Path:
        """Write the internal emulator model as JSON."""
        output_path = Path(path)
        topology = self.model()
        output_path.write_text(
            json.dumps(topology, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        return output_path

    def get_qubit_label(self, index: int) -> str:
        physical_label = _qid_to_label(index, 10)
        if physical_label in self.qubit_labels:
            return physical_label
        if 0 <= index < len(self.qubit_labels):
            return self.qubit_labels[index]
        return physical_label

    def get_qubit(self, target: str) -> Any:
        label = self._ge_label(target)
        index = self.qubit_labels.index(label)
        return SimpleNamespace(
            label=label,
            frequency=self.qubit_frequencies[index],
            anharmonicity=self.qubit_anharmonicities[index],
        )

    def get_resonator_label(self, index: int) -> str:
        return self.resolve_read_label(self.get_qubit_label(index))

    def get_cr_label(
        self,
        control_qubit: str | int,
        target_qubit: str | int,
    ) -> str:
        control = (
            self.get_qubit_label(control_qubit)
            if isinstance(control_qubit, int)
            else str(control_qubit)
        )
        target = (
            self.get_qubit_label(target_qubit)
            if isinstance(target_qubit, int)
            else str(target_qubit)
        )
        return f"{control}-{target}"

    def get_cr_pairs(
        self,
        qubits: Collection[str] | str | None = None,
        *,
        directed: bool | None = True,
    ) -> list[tuple[str, str]]:
        pairs = list(self.cr_pairs)
        if not directed:
            pairs = pairs + [(target, control) for control, target in pairs]
        if qubits is None:
            return pairs
        selected = set(self._target_labels(qubits))
        return [pair for pair in pairs if pair[0] in selected or pair[1] in selected]

    def get_cr_labels(
        self,
        qubits: Collection[str] | str | None = None,
        *,
        directed: bool | None = True,
    ) -> list[str]:
        return [
            self.get_cr_label(control, target)
            for control, target in self.get_cr_pairs(qubits, directed=directed)
        ]

    def get_edge_pairs(self, qubits: Collection[str] | str | None = None) -> list[tuple[str, str]]:
        return self.get_cr_pairs(qubits, directed=False)

    def get_edge_labels(self, qubits: Collection[str] | str | None = None) -> list[str]:
        return [
            self.get_cr_label(control, target) for control, target in self.get_edge_pairs(qubits)
        ]

    def cr_pair(self, cr_label: str) -> tuple[str, str]:
        control, target = cr_label.split("-", 1)
        return control, target

    def get_spectators(self, targets: Collection[str] | str | None = None) -> list[str]:
        selected = set(self._target_labels(targets)) if targets is not None else set()
        return [label for label in self.qubit_labels if label not in selected]

    def resolve_read_label(self, target: str, allow_legacy: bool = False) -> str:
        return f"R{target}"

    def resolve_ef_label(self, target: str, allow_legacy: bool = False) -> str:
        """Return the EF-transition label of a qubit, as qubex's ``ctx.resolve_ef_label`` does."""
        del allow_legacy
        return f"{self._ge_label(target)}/ef"

    def get_target(self, label: str) -> Any:
        from types import SimpleNamespace

        if label in self.qubit_labels:
            index = self.qubit_labels.index(label)
            return SimpleNamespace(
                label=label,
                frequency=self.qubit_frequencies[index],
                object=SimpleNamespace(label=label),
            )
        if "-" in label:
            control, target = label.split("-", 1)
            target_index = self.qubit_labels.index(target)
            return SimpleNamespace(
                label=label,
                frequency=self.qubit_frequencies[target_index],
                object=SimpleNamespace(label=control),
            )
        if label.startswith("R") and label[1:] in self.qubit_labels:
            index = self.qubit_labels.index(label[1:])
            return SimpleNamespace(
                label=label,
                frequency=self.readout_frequencies[index],
                object=SimpleNamespace(label=label),
            )
        raise ValueError(label)

    def _qubit_topology(self, index: int, label: str) -> dict[str, Any]:
        t1, t2 = self._qubit_lifetime(index)
        x, y = self.positions[index]
        qubit = {
            "id": index,
            "physical_id": _label_to_qid(label),
            "label": label,
            "position": {"x": x, "y": y},
            "frequency": self.qubit_frequencies[index],
            "anharmonicity": self.qubit_anharmonicities[index],
            "readout_frequency": self.readout_frequencies[index],
            "mux": self._qubit_muxes.get(label),
            "qubit_lifetime": {"t1": t1, "t2": t2},
            "gate_duration": {
                "rz": 0,
                "sx": self.hpi_duration,
                "sxdg": self.hpi_duration,
                "x": self.pi_duration,
                "y": self.pi_duration,
                "measure": self.readout_duration,
            },
        }
        if self.single_qubit_fidelity is not None:
            qubit["fidelity"] = self.single_qubit_fidelity
        readout_assignment_error = self.readout_assignment_errors.get(
            label,
            self.readout_assignment_error,
        )
        if readout_assignment_error is not None:
            qubit["meas_error"] = {
                "prob_meas1_prep0": readout_assignment_error / 2,
                "prob_meas0_prep1": readout_assignment_error / 2,
                "readout_assignment_error": readout_assignment_error,
            }
        return qubit

    def _coupling_topology(self) -> dict[str, Any]:
        gate_duration = {}
        if self.rzx90_duration is not None:
            gate_duration["rzx90"] = self.rzx90_duration
        if self.cx_duration is not None:
            gate_duration["cx"] = self.cx_duration
        coupling = {
            "control": 0,
            "target": 1,
            "coupling_strength_mhz": self.coupling_strength * 1000.0,
        }
        if self.two_qubit_fidelity is not None:
            coupling["fidelity"] = self.two_qubit_fidelity
        if gate_duration:
            coupling["gate_duration"] = gate_duration
        return coupling

    def _target_labels(self, targets: Collection[str | int] | str | int | None) -> list[str]:
        if targets is None:
            return list(self.qubit_labels)
        if isinstance(targets, int):
            return [_qid_to_label(targets, 10)]
        if isinstance(targets, str):
            return list(self._normalize_qubit_labels([targets]) or (targets,))
        return list(self._normalize_qubit_labels(targets) or ())

    @staticmethod
    def _normalize_qubit_labels(
        values: Collection[str | int] | None,
    ) -> tuple[str, ...] | None:
        if values is None:
            return None
        labels = []
        for value in values:
            if isinstance(value, int):
                labels.append(_qid_to_label(value, 10))
            else:
                text = str(value)
                labels.append(_qid_to_label(int(text), 10) if text.isdigit() else text)
        return tuple(labels)

    @staticmethod
    def _normalize_mux_labels(
        values: Collection[str | int] | None,
    ) -> tuple[str, ...]:
        if values is None:
            return ()
        labels = []
        for value in values:
            if isinstance(value, int):
                labels.append(f"M{value:02}")
                continue
            text = str(value)
            labels.append(f"M{int(text):02}" if text.isdigit() else text)
        return tuple(labels)

    @classmethod
    def _qubit_labels_from_muxes(
        cls,
        muxes: Collection[str | int] | None,
    ) -> tuple[str, ...] | None:
        mux_labels = cls._normalize_mux_labels(muxes)
        if not mux_labels:
            return None
        labels = []
        for mux_label in mux_labels:
            digits = "".join(character for character in mux_label if character.isdigit())
            if not digits:
                continue
            mux_index = int(digits)
            labels.extend([_qid_to_label(2 * mux_index, 10), _qid_to_label(2 * mux_index + 1, 10)])
        return tuple(dict.fromkeys(labels)) or None

    @classmethod
    def _infer_mux_labels(cls, qubits: Collection[str]) -> tuple[str, ...]:
        mux_indices = []
        for qubit in qubits:
            digits = "".join(character for character in str(qubit) if character.isdigit())
            if digits:
                mux_indices.append(int(digits) // 2)
        return tuple(f"M{index:02}" for index in dict.fromkeys(mux_indices))

    @classmethod
    def _assign_qubit_muxes(
        cls,
        qubits: Collection[str],
        muxes: Collection[str],
    ) -> dict[str, str]:
        inferred = cls._infer_mux_labels(qubits)
        mux_labels = tuple(muxes) or inferred
        return {
            qubit: (
                mux_labels[index // 2] if index // 2 < len(mux_labels) else inferred[index // 2]
            )
            for index, qubit in enumerate(qubits)
            if inferred
        }

    @classmethod
    def _device_float_tuple(
        cls,
        values: Collection[float] | None,
        device: tuple[float, ...],
        labels: Collection[str],
    ) -> tuple[float, ...]:
        """Explicit ``values`` padded to ``labels``, or the device's value of each label."""
        if values:
            return cls._pad_float_tuple(values, device, len(labels))
        physical = []
        for position, label in enumerate(labels):
            try:
                physical.append(_label_to_qid(label))
            except ValueError:
                physical.append(position)
        return tuple(emulator_device_value(device, qubit) for qubit in physical)

    @staticmethod
    def _pad_float_tuple(
        values: Collection[float] | None,
        defaults: tuple[float, ...],
        size: int,
    ) -> tuple[float, ...]:
        source = tuple(float(value) for value in (values or defaults))
        if len(source) >= size:
            return source[:size]
        return source + tuple(source[-1] for _ in range(size - len(source)))

    def _resolve_rabi_label(self, label: str, transition: str | None = None) -> str:
        text = str(label)
        if transition == "ef" and not self._is_ef_label(text):
            return f"{text}/ef"
        if transition == "ge" and self._is_ef_label(text):
            return self._ge_label(text)
        return text

    @staticmethod
    def _is_ef_label(label: str) -> bool:
        return label.endswith(("/ef", ".ef")) or label.startswith("EF")

    @staticmethod
    def _ge_label(label: str) -> str:
        if label.endswith("/ef"):
            return label[:-3]
        if label.endswith(".ef"):
            return label[:-3]
        if label.startswith("EF"):
            return "Q" + label[2:]
        return label

    def _qubit_lifetime(self, index: int) -> tuple[float, float]:
        if self.qubit_lifetimes is not None:
            return self.qubit_lifetimes[index]
        t1_base, t2_base = self.qubit_lifetime
        qid_jitter = ((index % 5) - 2) * 0.03
        t1 = float(t1_base) * (1.0 + qid_jitter + random.uniform(-0.04, 0.04))  # noqa: S311
        t2 = float(t2_base) * (0.88 - qid_jitter * 0.5 + random.uniform(-0.04, 0.04))  # noqa: S311
        return (t1, t2)

    def _qx_system(self, *, include_decoherence: bool = True) -> Any:
        return build_qxsimulator_system(
            self.model(),
            qubit_dimension=3,
            include_decoherence=include_decoherence,
        )
