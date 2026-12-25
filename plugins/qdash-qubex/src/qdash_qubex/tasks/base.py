import math
import numbers
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any, Literal

import numpy as np
from typing_extensions import override

from qdash.plugin_sdk import (
    BaseTask,
    InputParameterModel,
    InputParameterSpec,
    ParameterModel,
    RunParameterSpec,
    RunResult,
    Unit,
    resolve_qid,
)
from qdash_qubex.config.constants import DEFAULT_READOUT_DURATION
from qdash_qubex.tasks._runtime import context_restore
from qdash_qubex.tasks._runtime.batch_errors import batch_note_save
from qdash_qubex.tasks._runtime.context_restore import (
    CR_CONTEXT_INPUTS,
    EF_RABI_CONTEXT_PARAMETERS,
    RABI_CONTEXT_PARAMETERS,
    ZX90_INPUTS,
)
from qdash_qubex.tasks._runtime.fit_quality import optional_r2
from qdash_qubex.tasks._runtime.input_loading import (
    RoleDataSources,
    coupling_role_data_sources,
    populate_input_parameters,
    qubit_role_data_sources,
    resolve_available_inputs,
)
from qdash_qubex.tasks._runtime.parameter_overrides import (
    modified_qubit_readout_frequencies,
    overridden_control_params,
    session_parameter_overrides,
)
from qdash_qubex.tasks._runtime.raw_data import extract_qubex_raw_data

if TYPE_CHECKING:
    from qdash_qubex.backend import QubexBackend

__all__ = [
    "EF_RABI_CONTEXT_PARAMETERS",
    "RABI_CONTEXT_PARAMETERS",
    "QubexTask",
    "readout_duration_run_parameter",
    "required_rabi_normalization_inputs",
]


def _finite_float(value: object, description: str) -> float:
    """Return ``value`` as a finite float, as ``BaseTask.run_float`` checks a value.

    Raises:
        TypeError: ``value`` is not a real number.
        ValueError: ``value`` is a bool (Python or NumPy) or not finite.
    """
    # A bool is refused as a value, not as a type, as the SDK accessors refuse it.
    is_bool = isinstance(value, (bool, np.bool_))
    if is_bool:
        raise ValueError(f"{description} must be a number, not a bool: {value!r}")
    if not isinstance(value, numbers.Real):
        raise TypeError(f"{description} must be a number: {value!r}")
    try:
        number = float(value)
    except OverflowError as e:
        raise ValueError(f"{description} must be finite: {value!r}") from e
    if not math.isfinite(number):
        raise ValueError(f"{description} must be finite: {value!r}")
    return number


def readout_duration_run_parameter() -> RunParameterSpec:
    """Declare the shared Qubex readout duration for a measurement task."""
    return RunParameterSpec(
        unit=Unit.ns,
        value_type="float",
        default=DEFAULT_READOUT_DURATION,
        description="Readout pulse duration shared by the Qubex calibration session.",
    )


def required_rabi_normalization_inputs(
    *,
    prefix: str = "",
    qid_role: Literal["self", "control", "target", "coupling"] = "self",
) -> dict[str, InputParameterSpec]:
    """Declare the persisted Rabi parameters required for signal normalization."""
    return {
        f"{prefix}{parameter.name}": InputParameterSpec.required_database(
            parameter_name=parameter.name,
            qid_role=qid_role,
            unit=parameter.unit,
            ui_group="Rabi normalization",
            ui_group_collapsed=True,
        )
        for parameter in RABI_CONTEXT_PARAMETERS
    }


class QubexTask(BaseTask):
    """Base class for Qubex-based tasks.

    This class provides common functionality for all tasks that use the Qubex backend.
    It eliminates code duplication by providing shared helper methods and default implementations.
    """

    backend: str = "qubex"
    # No Prefect task timeout: hardware runs such as a multi-MUX parallel_batch
    # legitimately take hours, and a timeout cannot interrupt a blocking hardware
    # call anyway; it only abandons the run while the hardware keeps measuring.
    timeout = None
    # name is empty to prevent registration in BaseTask.registry
    # Only concrete subclasses with a name should be registered

    @override
    def resolve_inputs(self, backend: "QubexBackend", qid: str) -> None:
        """Resolve the declared inputs from the stored calibration, as ``BaseTask`` does.

        This keeps its own resolver instead of ``BaseTask.resolve_inputs`` because Qubex
        tasks rely on behavior the SDK default does not have: a coupling task's
        ``control`` and ``target`` inputs fall back to the coupling record, a missing
        ``database_required`` input raises here (which the executor defers until input
        overrides are applied), a malformed optional record is ignored, legacy
        ``ParameterModel`` declarations still resolve, and nothing is read without a
        project and chip. A system task, a call without a qid, a task without inputs,
        and a re-execution with a complete snapshot read nothing.

        Args:
        ----
            backend: Qubex backend object
            qid: Qubit ID (or "control-target" for coupling tasks)

        """
        reads_calibration = self.task_type != "system" and qid != ""
        if reads_calibration and self.input_parameters and not self.input_parameters_from_snapshot:
            self._load_parameters_from_db(backend, qid)

    @override
    def resolve_run_parameters(self, backend: "QubexBackend", qid: str) -> None:
        """Resolve and verify the session-scoped readout duration."""
        parameter = self.run_parameters.get("readout_duration")
        declaration = self.run_spec.get("readout_duration")
        if parameter is None and declaration is not None:
            # Snapshots created before readout_duration became a run parameter do not
            # contain it. Restore the declaration so the effective session value is
            # still recorded on re-execution.
            parameter = declaration.create_model()
            self.run_parameters["readout_duration"] = parameter
        if parameter is None:
            return
        exp = self.get_experiment(backend)
        session_duration = float(exp.readout_duration)
        if parameter.value is None:
            parameter.value = session_duration
            return
        requested_duration = float(parameter.get_value())
        if not math.isfinite(requested_duration) or requested_duration <= 0:
            raise ValueError("readout_duration must be finite and positive")
        if not math.isclose(requested_duration, session_duration):
            raise ValueError(
                "readout_duration is session-scoped in Qubex; configure it through shared "
                "default_run_parameters so the task value matches the Qubex session"
            )

    @override
    def prepare_run(self, backend: "QubexBackend", qid: str) -> None:
        """Synchronize final effective QDash inputs into the Qubex context."""
        self._restore_calibration_context(backend, qid)

    def _resolved_input_values(self, names: tuple[str, ...]) -> dict[str, float] | None:
        """Return a complete group of numeric inputs, or None when it is undeclared."""
        return context_restore.resolved_input_values(self.name, self.input_parameters, names)

    def _restore_rabi_context(self, backend: "QubexBackend", qid: str) -> None:
        """Restore Qubex Rabi context from successful QDash calibration inputs."""
        rabi_params: dict[str, Any] = {}
        for prefix, role_qid in context_restore.role_qids(qid).items():
            names = context_restore.rabi_input_names(prefix)
            values = self._resolved_input_values(names)
            if values is None:
                continue
            label = self.get_qubit_label(backend, role_qid)
            context_restore.require_rabi_r2(self.name, prefix, values[f"{prefix}rabi_r2"])
            self._validate_rabi_readout_duration(backend, prefix, role_qid, names)
            rabi_params[label] = context_restore.rabi_param_from_inputs(label, values, prefix)
        if rabi_params:
            self.get_experiment(backend).store_rabi_params(rabi_params)

    def _restore_ef_rabi_context(self, backend: "QubexBackend", qid: str) -> None:
        """Restore an EF Rabi fit persisted as transition-specific QDash inputs."""
        names = context_restore.ef_rabi_input_names()
        values = self._resolved_input_values(names)
        if values is None:
            return
        context_restore.require_rabi_r2(self.name, "ef_", values["ef_rabi_r2"])
        self._validate_rabi_readout_duration(backend, "ef_", qid, names)
        exp = self.get_experiment(backend)
        ef_label = exp.ctx.resolve_ef_label(self.get_qubit_label(backend, qid))
        exp.store_rabi_params(
            {ef_label: context_restore.ef_rabi_param_from_inputs(ef_label, values)}
        )

    def _validate_rabi_readout_duration(
        self,
        backend: "QubexBackend",
        prefix: str,
        role_qid: str,
        names: tuple[str, ...],
    ) -> None:
        """Verify that restored Rabi parameters match the active readout duration."""
        labels = context_restore.rabi_context_labels(prefix)
        source_task_id = context_restore.rabi_source_task_id(
            self.name, labels, self.input_parameters, prefix, role_qid, names
        )
        project_id = backend.config.get("project_id")
        if not project_id:
            raise ValueError(
                f"{self.name} cannot validate {labels.context_name} readout duration "
                "without project_id"
            )
        source_task = backend.get_task_result_parameters(source_task_id)
        if source_task is None:
            raise ValueError(
                f"{self.name} cannot find source {labels.context_name} task {source_task_id} "
                f"for qid {role_qid}"
            )
        source_duration = context_restore.recorded_readout_duration(
            self.name, source_task_id, source_task
        )
        context_restore.require_matching_readout_duration(
            self.name,
            labels,
            role_qid,
            source_duration,
            float(self.get_experiment(backend).readout_duration),
        )

    def _restore_qubit_pulse_context(self, backend: "QubexBackend", qid: str) -> None:
        """Restore pulse parameters consumed implicitly by Qubex experiment methods."""
        if not context_restore.has_pulse_inputs(self.input_parameters):
            return
        exp = self.get_experiment(backend)
        role_labels = {
            prefix: self.get_qubit_label(backend, role_qid)
            for prefix, role_qid in context_restore.role_qids(qid).items()
        }
        context_restore.restore_qubit_pulse_params(
            exp, role_labels, self._resolved_input_values, self.__class__.input_spec
        )

    def _resolved_zx90_kwargs(self) -> dict[str, float]:
        """Return the resolved CR parameters accepted directly by Qubex ``zx90``."""
        values = self._resolved_input_values(ZX90_INPUTS)
        if values is None:
            raise ValueError(f"{self.name} does not declare the inputs required to build ZX90")
        return values

    def _restore_cr_context(self, backend: "QubexBackend", qid: str) -> None:
        """Restore CR parameters consumed implicitly by Qubex two-qubit methods."""
        if "-" not in qid:
            return
        values = self._resolved_input_values(CR_CONTEXT_INPUTS)
        if values is None:
            return
        exp = self.get_experiment(backend)
        context_restore.restore_cr_param(
            exp.calib_note, self.get_coupling_label(backend, qid), values
        )

    def _restore_calibration_context(self, backend: "QubexBackend", qid: str) -> None:
        """Synchronize resolved task inputs into the Qubex in-memory context."""
        self._restore_rabi_context(backend, qid)
        self._restore_ef_rabi_context(backend, qid)
        self._restore_qubit_pulse_context(backend, qid)
        self._restore_cr_context(backend, qid)

    def _load_parameters_from_db(self, backend: "QubexBackend", qid: str) -> None:
        """Load declared input values from the QDash calibration database.

        Coupling tasks (qid like "0-1") search the control and target QubitDocuments
        for their respective roles, falling back to the CouplingDocument. Qubit tasks
        search a single QubitDocument. See ``populate_input_parameters`` for how each
        declaration's ``resolution`` treats found and missing values.
        """
        project_id = backend.config.get("project_id")
        chip_id = backend.config.get("chip_id")
        if not project_id or not chip_id:
            return

        if "-" in qid:
            control_data = backend.get_qubit_calibration_data(resolve_qid(qid, "control"))
            target_data = backend.get_qubit_calibration_data(resolve_qid(qid, "target"))
            coupling_data = backend.get_coupling_calibration_data(qid)
            role_data_sources = coupling_role_data_sources(control_data, target_data, coupling_data)
        else:
            role_data_sources = qubit_role_data_sources(backend.get_qubit_calibration_data(qid))
        self._populate_parameters(role_data_sources)

    @override
    def resolve_distributed_inputs(
        self, backend: "QubexBackend", qid: str
    ) -> dict[str, InputParameterModel]:
        """Resolve one MUX member's inputs from its own stored calibration.

        Uses the same lookup, fallback names, and unit conversion as
        ``resolve_inputs`` but into fresh models, so the representative's
        ``input_parameters`` stay unchanged. Explicit input overrides are not
        applied: they set the representative's inputs, not each member's.
        """
        declarations = self.__class__.input_spec
        project_id = backend.config.get("project_id")
        chip_id = backend.config.get("chip_id")
        if not declarations or not project_id or not chip_id or not qid or "-" in qid:
            return {}
        return resolve_available_inputs(
            declarations, qubit_role_data_sources(backend.get_qubit_calibration_data(qid))
        )

    def _input_declarations(self) -> Mapping[str, InputParameterSpec | ParameterModel | None]:
        """Return the class input_spec, or the instance parameters of a legacy task.

        Legacy declarations may hold None entries, which the resolver still accepts.
        """
        return self.__class__.input_spec or self.input_parameters

    def _populate_parameters(self, role_data_sources: RoleDataSources) -> None:
        """Populate input_parameters from the data sources matching each ``qid_role``."""
        populate_input_parameters(
            self.input_parameters, self._input_declarations(), role_data_sources
        )

    @contextmanager
    def _modified_qubit_readout_frequencies(
        self,
        exp: Any,
        *,
        qubit_label: str,
        frequency_overrides: dict[str, float],
        resonator_label: str | None = None,
    ) -> Generator[None, None, None]:
        """Apply Qubex backend settings and logical frequency overrides together."""
        with modified_qubit_readout_frequencies(
            exp,
            qubit_label=qubit_label,
            frequency_overrides=frequency_overrides,
            resonator_label=resonator_label,
        ):
            yield

    @override
    def extract_raw_data(
        self, backend: "QubexBackend", qid: str, run_result: RunResult
    ) -> list[Any]:
        """Return NetCDF-serializable artifacts from the unprocessed Qubex result."""
        return extract_qubex_raw_data(run_result.raw_result)

    def batch_raw_data_by_qid(
        self, backend: "QubexBackend", qids: list[str], run_result: RunResult
    ) -> dict[str, list[Any]]:
        """Return NetCDF artifacts grouped by the qid represented in a batch result.

        The Qubex batch runners extract a batch's raw data with this, unless the task
        gives its runner its own extraction step.
        """
        raw_result = run_result.raw_result
        result_by_label = raw_result if isinstance(raw_result, Mapping) else None
        if result_by_label is None:
            nested_data = getattr(raw_result, "data", None)
            if isinstance(nested_data, Mapping):
                result_by_label = nested_data

        artifacts: dict[str, list[Any]] = {}
        for qid in qids:
            label = self.get_qubit_label(backend, qid)
            if result_by_label is not None and label in result_by_label:
                artifacts[qid] = extract_qubex_raw_data(result_by_label[label])
            elif len(qids) == 1 and not self._keyed_by_qubit_labels(backend, result_by_label):
                artifacts[qid] = extract_qubex_raw_data(raw_result)
            else:
                artifacts[qid] = []
        return artifacts

    def _keyed_by_qubit_labels(
        self, backend: "QubexBackend", result_by_label: Mapping[str, Any] | None
    ) -> bool:
        """Whether a batch result is keyed by qubit labels, so it belongs to other qubits.

        The executor extracts qid by qid when a batch extraction fails; a one-qid call
        must then not claim the other qubits' results as its own.
        """
        if result_by_label is None:
            return False
        labels = getattr(self.get_experiment(backend), "qubit_labels", None)
        if not isinstance(labels, (list, tuple, set, frozenset)):
            return False
        return any(key in labels for key in result_by_label)

    def get_experiment(self, backend: "QubexBackend") -> Any:
        """Get the experiment session from QubexBackend.

        Args:
        ----
            backend: Qubex backend object

        Returns:
        -------
            The underlying experiment session

        """
        return backend.get_instance()

    def get_qubit_label(self, backend: "QubexBackend", qid: str) -> str:
        """Get the qubit label for a given qubit ID.

        Args:
        ----
            backend: Qubex backend object
            qid: Qubit ID (as string)

        Returns:
        -------
            The qubit label string

        """
        exp = self.get_experiment(backend)
        return str(exp.get_qubit_label(int(qid)))

    def fit_r2(self, backend: "QubexBackend", qid: str, result: Any) -> float | None:
        """``qid``'s fit R² in the Qubex ``result`` of a run, or ``None`` when it has none.

        ``result`` is ``run``'s raw result, or in a batch the result of the group that
        measured ``qid``. The default reads ``result.data[label].r2``; a task whose
        result keeps its R² elsewhere overrides it. Only a ``postprocess`` decorated
        with :func:`~qdash_qubex.tasks._runtime.fit_quality.reports_fit_r2` reports it.
        """
        label = self.get_qubit_label(backend, qid)
        return optional_r2(result.data[label].r2)

    def get_resonator_label(self, backend: "QubexBackend", qid: str) -> str:
        """Get the resonator label for a given qubit ID.

        Args:
        ----
            backend: Qubex backend object
            qid: Qubit ID (as string)

        Returns:
        -------
            The resonator label string

        """
        exp = self.get_experiment(backend)
        return str(exp.get_resonator_label(int(qid)))

    def get_coupling_labels(self, backend: "QubexBackend", qid: str) -> tuple[str, str]:
        """Return the ``(control, target)`` qubit labels of a coupling ID such as ``"0-1"``."""
        control_qid, separator, target_qid = qid.partition("-")
        if not separator or not control_qid or not target_qid or "-" in target_qid:
            raise ValueError(f"Coupling ID must look like 'control-target', got {qid!r}")
        return (
            self.get_qubit_label(backend, control_qid),
            self.get_qubit_label(backend, target_qid),
        )

    def get_coupling_label(self, backend: "QubexBackend", qid: str) -> str:
        """Return the Qubex coupling label, such as ``"Q00-Q01"``, of a coupling ID."""
        return "-".join(self.get_coupling_labels(backend, qid))

    def save_calibration(self, backend: "QubexBackend") -> None:
        """Save calibration notes after task execution.

        Within a one-qubit batch's ``measured_batch_scope`` every save follows a
        completed measurement, so a failed write becomes ``CalibrationNoteSaveError``,
        which QDash does not retry MUX by MUX. Elsewhere the error passes as raised.

        Args:
        ----
            backend: Qubex backend object

        """
        with batch_note_save(self, self.name):
            exp = self.get_experiment(backend)
            exp.calib_note.save()

    def _get_calibration_value(self, param_name: str) -> float:
        """Return calibration input ``param_name`` as a finite float.

        Raises:
        ------
            KeyError: The task declares no input parameter ``param_name``.
            ValueError: The input is missing, a bool, or not finite.
            TypeError: The value is not a number.

        """
        value = self.input_float(param_name)
        if value is None:
            raise ValueError(f"Parameter {param_name} not found or not loaded")
        return value

    def _run_value(self, name: str) -> Any:
        """A run parameter's value, or its declared default when the snapshot lacks it.

        Re-executions replay snapshots recorded before a run parameter existed, so a
        missing key falls back to the ``run_spec`` default. A blank value is ``None``.
        """
        parameter = self.run_parameters.get(name)
        if parameter is None:
            parameter = self.run_spec[name].create_model()
        return None if parameter.value is None else parameter.get_value()

    def _run_optional_float(self, name: str) -> float | None:
        """Float run parameter ``name``, or ``None`` when blank so Qubex uses its default.

        Raises:
            TypeError: The value is not a number.
            ValueError: The value is a bool or not finite.
        """
        return None if self._run_model(name).value is None else self.run_float(name)

    def _run_float_list(self, name: str) -> tuple[float, ...]:
        """List run parameter ``name`` as finite floats; a blank value reads as ``()``.

        Raises:
            TypeError: The value is not a list, or an item is not a number.
            ValueError: An item is a bool or not finite.
        """
        value = self._run_model(name).value
        description = f"{self.name or type(self).__name__} run parameter {name!r}"
        if value is None:
            return ()
        if not isinstance(value, (list, tuple)):
            raise TypeError(f"{description} must be a list of numbers: {value!r}")
        return tuple(_finite_float(item, f"{description} item") for item in value)

    def _is_frequency_overridden(self, backend: "QubexBackend", qid: str) -> bool:
        """Check if control_frequency was explicitly overridden from default.

        This method compares the current control_frequency in input_parameters
        with the default frequency from the quantum system. If they differ,
        it indicates that the user explicitly provided a custom frequency.

        Args:
        ----
            backend: Qubex backend object
            qid: Qubit ID

        Returns:
        -------
            True if frequency was explicitly provided (differs from default)

        """
        # If control_frequency is not in input_parameters, there's no override
        if "control_frequency" not in self.input_parameters:
            return False

        exp = self.get_experiment(backend)
        label = self.get_qubit_label(backend, qid)

        # Get current frequency from input_parameters
        current_freq = self._get_calibration_value("control_frequency")

        # Get default frequency from quantum system
        default_freq = exp.experiment_system.quantum_system.get_qubit(label).frequency

        # Check if they differ (with small tolerance for floating point comparison)
        return bool(abs(float(current_freq) - float(default_freq)) > 1e-9)

    @contextmanager
    def _apply_parameter_overrides(
        self, backend: "QubexBackend", qid: str
    ) -> Generator[None, None, None]:
        """Apply readout_amplitude, control_amplitude, and control_frequency overrides.

        Overrides are declared on the workflow ``TaskCall`` input and applied to
        ``input_parameters`` by TaskExecutor after resolve_inputs. Modified amplitudes are
        restored on exit, even if an exception occurs.

        readout_frequency is not handled here because ``resonator.frequency`` is
        read-only in qubex; pass it as a method argument instead (for example
        ``exp.qubit_spectroscopy(readout_frequency=...)``).

        Example:
        -------
            ```python
            with self._apply_parameter_overrides(backend, qid):
                result = exp.chevron_pattern(...)
            ```

        """
        exp = self.get_experiment(backend)
        label = self.get_qubit_label(backend, qid)
        readout_amplitude = (
            self._get_calibration_value("readout_amplitude")
            if "readout_amplitude" in self.input_parameters
            else None
        )
        control_amplitude = (
            self._get_calibration_value("control_amplitude")
            if "control_amplitude" in self.input_parameters
            else None
        )
        control_frequency = (
            self._get_calibration_value("control_frequency")
            if self._is_frequency_overridden(backend, qid)
            else None
        )
        with overridden_control_params(
            exp,
            label,
            readout_amplitude=readout_amplitude,
            control_amplitude=control_amplitude,
            control_frequency=control_frequency,
        ):
            yield

    def _control_frequency_override(self, backend: "QubexBackend", qid: str) -> dict[str, float]:
        """Return ``{label: control_frequency}`` when the input differs from Qubex, else ``{}``.

        Pass the result as ``frequencies`` to :meth:`session_overrides`.
        """
        if not self._is_frequency_overridden(backend, qid):
            return {}
        return {
            self.get_qubit_label(backend, qid): self._get_calibration_value("control_frequency")
        }

    @contextmanager
    def session_overrides(
        self,
        backend: "QubexBackend",
        *,
        readout_amplitude: Mapping[str, float] | None = None,
        control_amplitude: Mapping[str, float] | None = None,
        frequencies: Mapping[str, float] | None = None,
    ) -> Generator[None, None, None]:
        """Apply per-label Qubex session parameters for one block, then restore them.

        ``readout_amplitude`` and ``control_amplitude`` map Qubex labels to the
        amplitudes written into ``exp.params``; ``frequencies`` map target labels to
        frequencies (GHz) applied through Qubex ``modified_frequencies``. Every change
        is undone on exit, also when the block raises, and a label the session did not
        have before is removed again.

        Example:
        -------
            ```python
            with self.session_overrides(
                backend,
                readout_amplitude={label: self._get_calibration_value("readout_amplitude")},
                frequencies={ef_label: ef_frequency},
            ):
                result = exp.ef_rabi_experiment(...)
            ```

        """
        with session_parameter_overrides(
            self.get_experiment(backend),
            readout_amplitude=readout_amplitude,
            control_amplitude=control_amplitude,
            frequencies=frequencies,
            context=f"the {self.name} session overrides",
        ):
            yield
