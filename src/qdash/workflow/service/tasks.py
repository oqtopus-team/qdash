"""Default task list for calibration workflows.

Task Lists:
    BRINGUP_TASKS: MUX-level bring-up tasks (resonator spectroscopy, etc.), the
        calls a ``BringUp`` step runs by default

``OneQubit`` and ``TwoQubit`` steps have no default task list; each lists the
``TaskCall`` entries it runs.

Example:
    from qdash.calibration import BringUp, MuxTargets, OneQubit, TaskCall

    session.run(
        targets=MuxTargets([0, 1, 2, 3]),
        steps=[
            BringUp(),
            OneQubit(
                tasks=[
                    TaskCall(name="CheckRabi"),
                    TaskCall(name="CreateHPIPulse"),
                    TaskCall(name="CreatePIPulse"),
                ]
            ),
        ],
    )
"""

# The list lives in ``qdash.datamodel.calibration_pipeline`` so the API, which
# validates declarative pipeline specs without a Prefect runtime, resolves a
# BringUp step's default tasks exactly as the worker does. This module keeps the
# name templates import.
from qdash.datamodel.calibration_pipeline import BRINGUP_TASKS

__all__ = ["BRINGUP_TASKS"]
