"""The server's params updater module is the plugin SDK contract."""

from qdash.common.config import params_updater
from qdash.plugin_sdk import (
    ParamsApplyRecord,
    ParamsFieldUndo,
    ParamsFileUndo,
    ParamsRollbackResult,
    ParamsUpdater,
)


def test_server_module_re_exports_the_sdk_contract() -> None:
    assert params_updater.ParamsUpdater is ParamsUpdater
    assert params_updater.ParamsApplyRecord is ParamsApplyRecord
    assert params_updater.ParamsFileUndo is ParamsFileUndo
    assert params_updater.ParamsFieldUndo is ParamsFieldUndo
    assert params_updater.ParamsRollbackResult is ParamsRollbackResult
    assert sorted(params_updater.__all__) == sorted(
        [
            "ParamsApplyRecord",
            "ParamsFieldUndo",
            "ParamsFileUndo",
            "ParamsRollbackResult",
            "ParamsUpdater",
        ]
    )
