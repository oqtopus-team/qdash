import logging
from typing import ClassVar, cast, get_args

from qubex.typing import ConfigurationMode
from typing_extensions import override

from qdash.common.units import Unit
from qdash.datamodel.task import (
    InputParameterSpec,
    OutputParameterSpec,
    RunParameterSpec,
    TaskDocumentation,
)
from qdash.workflow.calibtasks.base import (
    PostProcessResult,
    RunResult,
)
from qdash.workflow.calibtasks.qubex.base import QubexTask
from qdash.workflow.engine.backend.qubex import QubexBackend
from qdash.workflow.engine.backend.qubex_params_overlay import prepare_qubex_params_overlay
from qdash.workflow.engine.backend.qubex_paths import get_qubex_paths
from qdash.workflow.logging_config import run_logger

logger = logging.getLogger(__name__)


class ConfigureAll(QubexTask):
    """Task to configure all boxes for the selected MUXes."""

    name: str = "ConfigureAll"
    task_type: str = "system"
    documentation: ClassVar[TaskDocumentation] = TaskDocumentation(
        description=(
            "System task that builds a Qubex experiment for the selected MUXes, reloads the "
            "system model, and pushes the settings of every target in those MUXes to the QuEL "
            "boxes. It measures nothing and writes no calibration values."
        ),
        when_to_use=(
            "Run it once at the start of a pipeline instead of per-qubit Configure; the "
            "ConfigureAll step type wraps this task and fills mux_ids from the step targets. "
            "Set configuration_mode to ge-ef-cr or ge-ef-fh when later steps need EF or FH "
            "targets."
        ),
        prerequisites=(
            (
                "mux_ids name MUXes defined by the chip topology; standalone qubits without a "
                "MUX cannot be targeted."
            ),
        ),
    )
    input_spec: ClassVar[dict[str, InputParameterSpec]] = {}
    run_spec: ClassVar[dict[str, RunParameterSpec]] = {
        "mux_ids": RunParameterSpec(
            unit=Unit.au,
            value_type="list",
            default=[],
            description="List of MUX IDs to configure",
        ),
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
        from qubex import Experiment

        chip_id = backend.config.get("chip_id")
        if chip_id is None:
            msg = "chip_id must be provided to run ConfigureAll"
            raise ValueError(msg)

        mux_ids = self.run_parameters["mux_ids"].get_value()
        if mux_ids is None:
            mux_ids = []
        mux_ids = list(mux_ids)
        # Older execution snapshots may not contain the newly added parameter.
        parameter = self.run_parameters.get("configuration_mode")
        mode = (
            parameter.get_value()
            if parameter is not None
            else self.run_spec["configuration_mode"].default
        )
        if not isinstance(mode, str) or mode not in get_args(ConfigurationMode):
            raise ValueError(f"Unsupported configuration_mode: {mode!r}")
        configuration_mode = cast("ConfigurationMode", mode)
        # This task builds its own Experiment, so it must run the backend's
        # MUX layout check itself before touching the boxes, and must not hand
        # Qubex a MUX that the chip topology does not define.
        mux_ids = backend.ensure_mux_mapping_compatible().check_mux_ids(mux_ids)

        qubex_paths = get_qubex_paths()
        config_dir = backend.config.get("config_dir", str(qubex_paths.config_dir(chip_id)))
        params_dir = backend.config.get("params_dir", str(qubex_paths.params_dir(chip_id)))

        run_logger(logger).info(
            f"[ConfigureAll] Loading system_manager for mux_ids={mux_ids} "
            f"(mode={configuration_mode})"
        )
        with prepare_qubex_params_overlay(
            config_dir, params_dir, chip_id=chip_id, muxes=mux_ids
        ) as overlay:
            exp = Experiment(
                chip_id=chip_id,
                muxes=mux_ids,
                config_dir=config_dir,
                params_dir=str(overlay.path),
                configuration_mode=configuration_mode,
            )
            exp.system_manager.load(
                chip_id=exp.chip_id,
                config_dir=exp.config_path,
                params_dir=exp.params_path,
                configuration_mode=configuration_mode,
            )
            # Experiment.targets is scoped to the qubits in the selected MUXes,
            # whereas system_manager.load rebuilds the complete system model.
            target_labels = sorted(exp.targets)
            run_logger(logger).info(
                f"[ConfigureAll] Pushing system_manager "
                f"(box_ids={exp.box_ids}, target_labels={target_labels})"
            )
            exp.system_manager.push(
                box_ids=exp.box_ids,
                confirm=False,
                parallel=False,
                target_labels=target_labels,
            )
        run_logger(logger).info("[ConfigureAll] Done")
        return RunResult(raw_result={"mux_ids": mux_ids, "box_ids": exp.box_ids})
