"""Extract Qubex-compatible NetCDF artifacts from task run results."""

from __future__ import annotations

import pickle
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import is_dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np
import numpy.typing as npt
from pydantic import Field
from qubex.core import DataModel
from qubex.measurement.classifiers import StateClassifier

from qdash.plugin_sdk import NDArray, NetCDFDataModel, PreFitRawData

if TYPE_CHECKING:
    from qdash.plugin_sdk import NetCDFArtifact


class StateClassifierRawData(NetCDFDataModel):
    """Snapshot of a trained Qubex state classifier stored as a NetCDF artifact.

    ``data`` holds the phase-aligned training shots per prepared state, shaped
    ``(n_states, n_shots)``. ``classifier_pickle`` is the exact byte stream written by
    Qubex ``StateClassifier.save`` (the format Qubex reads back from its classifier
    directory), packed into little-endian int64 words so NetCDF stores it compactly.
    Call :meth:`load_classifier` or write :meth:`classifier_bytes` to a ``.pkl`` file to
    reuse the classifier. The bytes are a pickle: only load artifacts from a trusted QDash
    deployment, with a scikit-learn version compatible with the one that trained them.
    """

    target: str
    source_type: str
    n_states: int
    data: npt.NDArray[Any]
    axes: dict[str, npt.NDArray[Any]] = Field(default_factory=dict)
    label_map: dict[str, int]
    confusion_matrix: npt.NDArray[Any]
    centers: npt.NDArray[Any]
    phase: float
    scale: float
    created_at: str
    classifier_pickle: npt.NDArray[Any]
    classifier_pickle_size: int

    @staticmethod
    def pack_bytes(payload: bytes) -> npt.NDArray[np.int64]:
        """Pack bytes into int64 words; the original length is stored separately."""
        padded = payload + b"\x00" * (-len(payload) % 8)
        return np.frombuffer(padded, dtype="<i8").astype(np.int64)

    def classifier_bytes(self) -> bytes:
        """Return the Qubex ``StateClassifier.save`` byte stream."""
        words = np.asarray(self.classifier_pickle, dtype="<i8")
        return words.tobytes()[: self.classifier_pickle_size]

    def load_classifier(self) -> Any:
        """Restore the Qubex ``StateClassifier`` exactly as ``StateClassifier.load`` does."""
        return pickle.loads(self.classifier_bytes())  # noqa: S301


class CRTomographyRawData(NetCDFDataModel):
    """CR Hamiltonian tomography history of one Qubex ``obtain_cr_params`` run.

    ``data`` holds the fitted Hamiltonian coefficients in GHz, shaped
    ``(n_terms, n_iterations)`` with rows in ``terms`` order. ``params_history`` holds
    the drive parameters of each iteration as Qubex reported them, including the CR
    time range in ns.
    """

    target: str
    source_type: str
    terms: list[str]
    data: NDArray
    axes: dict[str, NDArray] = Field(default_factory=dict)
    params_history: list[dict[str, Any]] = Field(default_factory=list)


def scan_raw_data(
    target: str, signal: Any, axes: Mapping[str, Any], source_type: str
) -> PreFitRawData | None:
    """Wrap one measured sweep as ``PreFitRawData``, or None when it holds no signal.

    An axis that is not one-dimensional, or whose length matches no dimension of the
    signal, is left out rather than stored against the wrong points.
    """
    if signal is None:
        return None
    data = np.asarray(signal)
    if data.size == 0 or data.dtype == object:
        return None
    kept_axes: dict[str, np.ndarray] = {}
    for name, values in axes.items():
        if values is None:
            continue
        axis = np.asarray(values)
        if axis.ndim == 1 and axis.shape[0] in data.shape:
            kept_axes[name] = axis
    return PreFitRawData(target=target, data=data, axes=kept_axes, source_type=source_type)


def cr_tomography_raw_data(
    target: str,
    coeffs_history: Mapping[str, Any],
    params_history: Sequence[Mapping[str, Any]],
    source_type: str,
) -> CRTomographyRawData | None:
    """Return the tomography history as one artifact, or None when no iteration ran."""
    terms = sorted(coeffs_history)
    rows = [np.asarray(coeffs_history[term], dtype=float).ravel() for term in terms]
    if not rows or any(row.size == 0 for row in rows) or len({row.size for row in rows}) != 1:
        return None
    data = np.stack(rows)
    return CRTomographyRawData(
        target=target,
        source_type=source_type,
        terms=terms,
        data=data,
        axes={"iteration": np.arange(1, data.shape[1] + 1)},
        params_history=[dict(params) for params in params_history],
    )


_AXIS_NAMES = (
    "sweep_range",
    "time_range",
    "frequency_range",
    "amplitude_range",
    "detuning_range",
)


def extract_qubex_raw_data(value: Any) -> list[NetCDFArtifact]:
    """Extract canonical Qubex or QDash models, or legacy pre-fit target data, recursively."""
    artifacts: list[NetCDFArtifact] = []
    seen: set[int] = set()

    def visit(item: Any) -> None:
        if item is None or isinstance(item, (str, bytes, int, float, bool, np.generic)):
            return

        item_id = id(item)
        if item_id in seen:
            return
        seen.add(item_id)

        if isinstance(item, (DataModel, NetCDFDataModel)):
            artifacts.append(item)
            return

        if is_dataclass(item) and hasattr(item, "target"):
            data = getattr(item, "data", getattr(item, "raw", None))
            if isinstance(data, np.ndarray):
                axes = {
                    name: np.asarray(getattr(item, name))
                    for name in _AXIS_NAMES
                    if getattr(item, name, None) is not None
                }
                artifacts.append(
                    PreFitRawData(
                        target=str(getattr(item, "target", "")),
                        data=np.asarray(data),
                        axes=axes,
                        source_type=f"{type(item).__module__}.{type(item).__name__}",
                    )
                )
                return

        if isinstance(item, Mapping):
            for nested in item.values():
                visit(nested)
            return

        if isinstance(item, Sequence) and not isinstance(item, np.ndarray):
            for nested in item:
                visit(nested)
            return

        nested_data = getattr(item, "data", None)
        if isinstance(nested_data, Mapping):
            visit(nested_data)

    visit(value)
    return artifacts


def state_classifier_raw_data(target: str, classifier: StateClassifier) -> StateClassifierRawData:
    """Snapshot a trained Qubex classifier with the serializer Qubex itself uses."""
    # Serialize through StateClassifier.save so the stored bytes match the shared
    # classifier file Qubex writes and reads, independent of later overwrites.
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / f"{target}.pkl"
        classifier.save(path)
        payload = path.read_bytes()

    states = sorted(classifier.dataset)
    training_shots = np.stack(
        [
            np.asarray(classifier.dataset[state])[:, 0]
            + 1j * np.asarray(classifier.dataset[state])[:, 1]
            for state in states
        ]
    )
    centers = classifier.centers
    return StateClassifierRawData(
        target=target,
        source_type=f"{type(classifier).__module__}.{type(classifier).__name__}",
        n_states=len(states),
        data=training_shots,
        axes={"state": np.asarray(states, dtype=np.int64)},
        label_map={str(key): int(value) for key, value in classifier.label_map.items()},
        confusion_matrix=np.asarray(classifier.confusion_matrix),
        centers=np.asarray([complex(centers[state]) for state in states]),
        phase=float(classifier.phase),
        scale=float(getattr(classifier, "scale", 1.0)),
        created_at=str(classifier.created_at),
        classifier_pickle=StateClassifierRawData.pack_bytes(payload),
        classifier_pickle_size=len(payload),
    )


def extract_state_classifier_raw_data(value: Any) -> list[StateClassifierRawData]:
    """Return snapshots of the classifiers in a Qubex ``build_classifier`` result."""
    data = getattr(value, "data", value)
    classifiers = data.get("classifiers") if isinstance(data, Mapping) else None
    if not isinstance(classifiers, Mapping):
        return []
    return [
        state_classifier_raw_data(str(target), classifier)
        for target, classifier in classifiers.items()
        if isinstance(classifier, StateClassifier)
    ]
