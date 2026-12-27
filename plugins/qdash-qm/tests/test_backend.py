"""QMBackend contract, capabilities, lifecycle, lazy imports, and qubit resolution."""

from __future__ import annotations

import ast
import importlib.util
import threading
from pathlib import Path

import pytest
from isolation import imported_modules

from qdash.plugin_sdk import (
    PLUGIN_SDK_API_VERSION,
    ConfigSyncCapability,
    ParameterExportCapability,
    SharedResourceCapability,
    WiringCapability,
)
from qdash.plugin_sdk.compatibility import is_sdk_api_compatible
from qdash_qm.backend import (
    MISSING_QM_MESSAGE,
    ClusterBusyError,
    ClusterLease,
    ClusterSession,
    QMBackend,
    SharedClusterCapability,
)
from qdash_qm.backend.config import QuamStateError
from qdash_qm.plugin import PLUGIN, REQUIRED_SDK_API_VERSION
from qdash_qm.tasks.one_qubit_coarse import CheckT1

SRC = Path(__file__).resolve().parents[1] / "src" / "qdash_qm"
HAS_QM = importlib.util.find_spec("qm") is not None
QM_MODULES = {"qm", "quam", "quam_builder"}


def test_backend_passes_the_registry_contract():
    registry = pytest.importorskip("qdash.workflow.backends.registry")
    assert registry.validate_backend_name(QMBackend.name) == "qm"
    assert registry.validate_backend_target("qm", QMBackend) is QMBackend
    # The backend inherits its plugin's contract version instead of repeating it.
    assert QMBackend.sdk_api_version is None
    assert PLUGIN.sdk_api_version == REQUIRED_SDK_API_VERSION == "1.3.0"
    assert is_sdk_api_compatible(REQUIRED_SDK_API_VERSION, current=PLUGIN_SDK_API_VERSION)


def test_importing_the_plugin_does_not_import_qm_or_quam():
    modules = imported_modules(
        """
        import qdash_qm
        import qdash_qm.plugin
        import qdash_qm.backend
        import qdash_qm.backend.runtime
        import qdash_qm.analysis.fitting
        import qdash_qm.analysis.plotting
        import qdash_qm.tasks
        import qdash_qm.tasks.registry
        import qdash_qm.tasks.qua_compat
        import qdash_qm.tasks.one_qubit_coarse.check_t1
        import qdash_qm.tasks.one_qubit_coarse.check_resonator_spectroscopy
        import qdash_qm.tasks.one_qubit_coarse.check_qubit_spectroscopy
        import qdash_qm.tasks.one_qubit_coarse.check_rabi
        import qdash_qm.tasks.one_qubit_coarse.check_ramsey
        import qdash_qm.tasks.one_qubit_coarse.check_t2_echo
        import qdash_qm.tasks.measurement.readout_classification
        """
    )
    assert "qdash_qm" in modules
    assert not modules & QM_MODULES


# Flow templates are user flow source the worker runs as a QDash flow, so they import the
# public flow authoring API; nothing in the plugin package imports them.
TEMPLATES_DIR = SRC / "templates"
TEMPLATE_QDASH_PACKAGES = ("qdash.calibration", "qdash.workflow")
# The task modules define their own QUA programs and import qm.qua inside the builders.
QM_IMPORTERS = {
    "backend/runtime.py",
    "tasks/qua_compat.py",
    "tasks/one_qubit_coarse/check_t1.py",
    "tasks/one_qubit_coarse/check_resonator_spectroscopy.py",
    "tasks/one_qubit_coarse/check_qubit_spectroscopy.py",
    "tasks/one_qubit_coarse/check_rabi.py",
    "tasks/one_qubit_coarse/check_ramsey.py",
    "tasks/one_qubit_coarse/check_t2_echo.py",
    "tasks/measurement/readout_classification.py",
}


def _imports(path: Path) -> list[tuple[ast.AST, str]]:
    tree = ast.parse(path.read_text(), filename=str(path))
    found: list[tuple[ast.AST, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.extend((node, alias.name) for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module is not None and node.level == 0:
            found.append((node, node.module))
    return found


def _within(module: str, packages: tuple[str, ...]) -> bool:
    return any(module == package or module.startswith(f"{package}.") for package in packages)


def test_plugin_modules_import_only_the_plugin_sdk_from_qdash():
    for path in SRC.rglob("*.py"):
        if path.is_relative_to(TEMPLATES_DIR):
            continue
        for _, name in _imports(path):
            if _within(name, ("qdash",)):
                assert _within(name, ("qdash.plugin_sdk",)), f"{path}: imports {name}"


def test_flow_templates_import_only_the_flow_authoring_api():
    templates = sorted(TEMPLATES_DIR.glob("*.py"))
    assert templates
    for path in templates:
        for _, name in _imports(path):
            if _within(name, ("qdash",)):
                assert _within(name, TEMPLATE_QDASH_PACKAGES), f"{path.name}: imports {name}"


def test_no_plugin_module_imports_the_flow_templates():
    for path in SRC.rglob("*.py"):
        if path.is_relative_to(TEMPLATES_DIR):
            continue
        for _, name in _imports(path):
            assert not _within(name, ("qdash_qm.templates",)), f"{path} imports {name}"


def test_only_the_runtime_and_the_task_programs_import_qm_or_quam():
    importers = {
        path.relative_to(SRC).as_posix()
        for path in SRC.rglob("*.py")
        for _, name in _imports(path)
        if name.split(".")[0] in QM_MODULES
    }
    assert importers == QM_IMPORTERS


def test_task_modules_import_qm_only_inside_their_program_builders():
    for relative in QM_IMPORTERS - {"backend/runtime.py"}:
        tree = ast.parse((SRC / relative).read_text())
        for node in tree.body:
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or ""]
            else:
                continue
            for name in names:
                assert name.split(".")[0] not in QM_MODULES, f"{relative}: {name}"


def test_backend_is_database_only_with_a_shared_cluster_capability(make_backend):
    backend = make_backend(lock_dir="/shared/locks", lock_scope="session")
    assert not any(
        isinstance(c, (ParameterExportCapability, ConfigSyncCapability, WiringCapability))
        for c in backend.get_capabilities()
    )
    capability = backend.get_capability(SharedClusterCapability)
    assert capability == SharedClusterCapability(
        resource_keys=("127.0.0.1/lab_cluster",),
        cluster_key="127.0.0.1/lab_cluster",
        lock_scope="session",
        lock_timeout_s=5.0,
        queue_timeout_s=600.0,
        cross_process=True,
    )
    assert backend.has_capability(SharedClusterCapability)
    assert backend.get_capability(SharedResourceCapability) == capability


def test_invalid_options_fail_at_construction():
    with pytest.raises(ValueError, match="Unknown qm backend_options"):
        QMBackend({"backend_options": {"cluster_mode": "dummy"}})


def test_connect_and_disconnect(make_backend, cluster):
    backend = make_backend()
    assert not backend.is_connected
    backend.connect()
    backend.connect()
    assert backend.is_connected
    assert cluster.opened == 1
    assert isinstance(backend.get_instance(), ClusterSession)
    assert backend.version() == "fake-qm 0.0"
    assert backend.quam_state.qubit_names == ("q0", "q1")
    backend.disconnect()
    backend.disconnect()
    assert not backend.is_connected
    assert cluster.closed == 1


def test_disconnect_without_connect_opens_nothing(make_backend, cluster):
    make_backend().disconnect()
    assert cluster.opened == 0


def test_get_instance_connects_lazily(make_backend):
    backend = make_backend()
    session = backend.get_instance()
    assert session.is_open
    assert backend.is_connected
    backend.disconnect()


def test_a_bad_quam_state_fails_at_connect(make_backend):
    backend = make_backend(quam_state={"no": "qubits"}, quam_wiring=None)
    with pytest.raises(QuamStateError, match="no 'qubits' mapping"):
        backend.connect()
    assert not backend.is_connected


def test_session_scope_connect_times_out_when_another_backend_holds_the_cluster(make_backend):
    holder = make_backend(lock_scope="session")
    holder.connect()
    try:
        waiter = make_backend(lock_scope="session", lock_timeout_s=0.1)
        with pytest.raises(ClusterBusyError):
            waiter.connect()
        assert not waiter.is_connected
    finally:
        holder.disconnect()


def test_resolve_qubit_checks_the_quam_state(make_backend):
    backend = make_backend(qubit_map={"5": "q1"})
    assert backend.resolve_qubit("0") == "q0"
    assert backend.resolve_qubit("5") == "q1"
    with pytest.raises(QuamStateError, match="qid '9' has no QuAM qubit"):
        backend.resolve_qubit("9")
    backend.disconnect()


@pytest.fixture
def lease_claims(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    claims: list[str] = []
    acquire = ClusterLease.acquire

    def record(self: ClusterLease) -> None:
        claims.append(self.cluster_key)
        acquire(self)

    monkeypatch.setattr(ClusterLease, "acquire", record)
    return claims


@pytest.mark.parametrize("lock_scope", ["execution", "session"])
def test_prepare_run_checks_the_target_without_connecting_or_claiming_the_cluster(
    make_backend, cluster, tmp_path, lease_claims, lock_scope
):
    backend = make_backend(lock_scope=lock_scope, lock_dir=str(tmp_path))

    assert backend.resolve_qubit("1") == "q1"
    CheckT1().prepare_run(backend, "0")
    with pytest.raises(QuamStateError, match="qid '9' has no QuAM qubit"):
        CheckT1().prepare_run(backend, "9")

    assert not backend.is_connected
    assert cluster.opened == 0
    assert lease_claims == []
    assert list(tmp_path.iterdir()) == []
    # Another backend can still claim the whole cluster for its session at once.
    other = make_backend(lock_scope="session", lock_timeout_s=0.1)
    other.connect()
    other.disconnect()


def test_prepare_run_reports_an_unreadable_quam_state_without_connecting(make_backend, cluster):
    backend = make_backend(quam_state={"no": "qubits"}, quam_wiring=None, lock_scope="session")
    with pytest.raises(QuamStateError, match="no 'qubits' mapping"):
        CheckT1().prepare_run(backend, "0")
    assert not backend.is_connected
    assert cluster.opened == 0


def test_concurrent_connects_open_one_session(make_backend, cluster):
    backend = make_backend()
    threads = [threading.Thread(target=backend.connect) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert cluster.opened == 1
    backend.disconnect()


@pytest.mark.skipif(HAS_QM, reason="qm-qua is installed")
def test_connecting_without_the_extra_names_it():
    backend = QMBackend(
        {"backend_options": {"host": "127.0.0.1", "quam_state": {"qubits": {"q0": {}}}}}
    )
    with pytest.raises(ImportError) as caught:
        backend.connect()
    assert str(caught.value) == MISSING_QM_MESSAGE
    assert not backend.is_connected
    assert backend.version() == "qm-qua (not installed)"


def test_capability_falls_back_to_the_options_when_the_state_cannot_load(make_backend):
    backend = make_backend(quam_state="/no/such/state.json")
    capability = backend.get_capability(SharedClusterCapability)
    assert capability is not None
    assert capability.cluster_key == "127.0.0.1/lab_cluster"


NETWORK_ONLY = {"host": None, "cluster_name": None}
QM_LAB_WIRING = {"wiring": {}, "network": {"host": "qm.lab", "cluster_name": "c1"}}


def test_a_cluster_named_by_quam_network_gets_the_same_key_as_by_options(make_backend):
    via_network = make_backend(**NETWORK_ONLY, quam_wiring=QM_LAB_WIRING)
    via_options = make_backend(host="qm.lab", cluster_name="c1", quam_wiring={"wiring": {}})
    assert via_network.cluster_target.key == via_options.cluster_target.key == "qm.lab/c1"
    for backend in (via_network, via_options):
        capability = backend.get_capability(SharedClusterCapability)
        assert capability is not None
        assert capability.cluster_key == "qm.lab/c1"


def test_backends_naming_one_cluster_differently_contend_for_its_lock(make_backend):
    holder = make_backend(lock_scope="session", **NETWORK_ONLY, quam_wiring=QM_LAB_WIRING)
    holder.connect()
    try:
        waiter = make_backend(
            lock_scope="session",
            lock_timeout_s=0.1,
            host="qm.lab",
            cluster_name="c1",
            quam_wiring={"wiring": {}},
        )
        with pytest.raises(ClusterBusyError, match=r"qm\.lab/c1"):
            waiter.connect()
        assert not waiter.is_connected
    finally:
        holder.disconnect()


def test_execution_scoped_runs_contend_across_the_two_spellings(make_backend, tmp_path):
    from fake_runner import t1_request

    from qdash_qm.backend import ClusterLease

    via_network = make_backend(
        **NETWORK_ONLY, quam_wiring=QM_LAB_WIRING, lock_dir=str(tmp_path), lock_timeout_s=0.1
    )
    via_network.connect()
    try:
        # Another worker that names the cluster through options holds its lock file.
        with ClusterLease("qm.lab/c1", timeout_s=1, poll_interval_s=0.01, lock_dir=tmp_path):
            request, _ = t1_request()
            with pytest.raises(ClusterBusyError):
                via_network.run_qua_program(request)
    finally:
        via_network.disconnect()
