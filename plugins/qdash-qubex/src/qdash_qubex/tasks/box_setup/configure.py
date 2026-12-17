import logging
from typing import ClassVar, get_args

from qubex.typing import ConfigurationMode
from typing_extensions import override

from qdash.plugin_sdk import (
    InputParameterSpec,
    OutputParameterSpec,
    PostProcessResult,
    RawDataPolicy,
    RunParameterSpec,
    RunResult,
    TaskDocumentation,
    run_logger,
)
from qdash_qubex.backend import QubexBackend
from qdash_qubex.tasks.base import QubexTask

logger = logging.getLogger(__name__)


class Configure(QubexTask):
    """Task to configure the box."""

    name: str = "Configure"
    task_type: str = "qubit"
    # Configures or inspects the setup; the run measures nothing to save as raw data.
    raw_data_policy: ClassVar[RawDataPolicy] = "none"
    documentation: ClassVar[TaskDocumentation] = TaskDocumentation(
        description=(
            "Reloads the Qubex system model from the chip's config and params files and pushes "
            "the control and readout settings of one qubit to its QuEL boxes. It measures "
            "nothing and writes no calibration values."
        ),
        when_to_use=(
            "Run it before measurements whose frequencies or amplitudes changed in the params "
            "files, or to apply a different channel layout; templates call it before and "
            "between pulse stages. Prefer ConfigureAll to configure every selected MUX at once."
        ),
        prerequisites=(
            (
                "The chip's Qubex config and params files exist. configuration_mode defaults to"
                " ge-cr-cr; ge-ef-cr and ge-ef-fh add EF and FH drive targets."
            ),
        ),
    )
    input_spec: ClassVar[dict[str, InputParameterSpec]] = {}
    run_spec: ClassVar[dict[str, RunParameterSpec]] = {
        "configuration_mode": RunParameterSpec(
            value_type="str",
            default="ge-cr-cr",
            description="Control layout: ge-cr-cr, ge-ef-cr, or ge-ef-fh.",
        ),
    }
    output_spec: ClassVar[dict[str, OutputParameterSpec]] = {}

    @override
    def postprocess(
        self, backend: QubexBackend, execution_id: str, run_result: RunResult, qid: str
    ) -> PostProcessResult:
        return PostProcessResult(output_parameters={})

    @override
    def run(self, backend: QubexBackend, qid: str) -> RunResult:
        exp = self.get_experiment(backend)

        # Older execution snapshots may not contain the newly added parameter.
        parameter = self.run_parameters.get("configuration_mode")
        mode = (
            parameter.value
            if parameter is not None
            else self.run_spec["configuration_mode"].default
        )
        if not isinstance(mode, str) or mode not in get_args(ConfigurationMode):
            raise ValueError(f"Unsupported configuration_mode: {mode!r}")

        label = self.get_qubit_label(backend, qid)
        run_logger(logger).info(
            f"[{self.name}] Loading system_manager for {label} (qid={qid}, mode={mode})"
        )
        resonator_label = exp.get_resonator_label(int(qid))
        port = exp.targets[resonator_label].channel.port
        labels = [
            t.label
            for t in exp.experiment_system.read_out_targets
            if port.id == t.channel.port.id and t.label != resonator_label
        ]

        load_kwargs: dict[str, object] = {
            "chip_id": exp.chip_id,
            "config_dir": exp.config_path,
            "params_dir": exp.params_path,
            "targets_to_exclude": labels,
            "configuration_mode": mode,
        }
        exp.system_manager.load(**load_kwargs)
        # Resolve from the reloaded model so the requested GE/EF/FH layout is used.
        target_labels = sorted(
            target.label
            for target in exp.experiment_system.gen_targets.values()
            if target.qubit == label and target.channel.port.box_id in exp.box_ids
        )
        run_logger(logger).info(
            f"[{self.name}] Pushing system_manager for {label} "
            f"(box_ids={exp.box_ids}, target_labels={target_labels})"
        )
        exp.system_manager.push(
            box_ids=exp.box_ids,
            confirm=False,
            parallel=False,
            target_labels=target_labels,
        )
        run_logger(logger).info(f"[{self.name}] Done for {label}")
        self.save_calibration(backend)
        return RunResult(raw_result=None)


class ConfigureEF(Configure):
    """Configure GE and EF drive channels before EF calibration in the same session."""

    name: str = "ConfigureEF"
    task_type: str = "qubit"
    documentation: ClassVar[TaskDocumentation] = TaskDocumentation(
        description=(
            "Same as Configure, but only accepts an EF-capable channel layout (ge-ef-cr by "
            "default, or ge-ef-fh) so the session gains GE and EF drive targets."
        ),
        when_to_use=(
            "Run it in the same session before EF tasks such as CheckAdaptiveEFChevron, "
            "CheckEFRabi, and EFReadoutClassification, which refuse to run without EF targets. "
            "Use ge-ef-fh before CheckAdaptiveFHChevron."
        ),
        prerequisites=("The chip's Qubex config and params files exist.",),
    )
    run_spec: ClassVar[dict[str, RunParameterSpec]] = {
        "configuration_mode": RunParameterSpec(
            value_type="str",
            default="ge-ef-cr",
            description="EF control layout: ge-ef-cr or ge-ef-fh.",
        ),
    }

    @override
    def run(self, backend: QubexBackend, qid: str) -> RunResult:
        mode = self.run_parameters["configuration_mode"].value
        if mode not in ("ge-ef-cr", "ge-ef-fh"):
            raise ValueError("ConfigureEF requires configuration_mode ge-ef-cr or ge-ef-fh")
        return super().run(backend, qid)
