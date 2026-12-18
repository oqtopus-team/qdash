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
    ConfigPersistenceCapability,
    WiringCapability,
)
from qdash.plugin_sdk.compatibility import is_sdk_api_compatible
from qdash_qm.backend import (
    MISSING_QM_MESSAGE,
    ClusterBusyError,
    ClusterSession,
    QMBackend,
    SharedClusterCapability,
)
from qdash_qm.config import QuamStateError
from qdash_qm.plugin import PLUGIN, REQUIRED_SDK_API_VERSION

SRC = Path(__file__).resolve().parents[1] / "src" / "qdash_qm"
HAS_QM = importlib.util.find_spec("qm") is not None
QM_MODULES = {"qm", "quam", "quam_builder"}


def test_backend_passes_the_registry_contract():
    registry = pytest.importorskip("qdash.workflow.backends.registry")
    assert registry.validate_backend_name(QMBackend.name) == "qm"
    assert registry.validate_backend_target("qm", QMBackend) is QMBackend
    # The backend inherits its plugin's contract version instead of repeating it.
    assert QMBackend.sdk_api_version is None
    assert PLUGIN.sdk_api_version == REQUIRED_SDK_API_VERSION == "1.0.0"
    assert is_sdk_api_compatible(REQUIRED_SDK_API_VERSION, current=PLUGIN_SDK_API_VERSION)


def test_importing_the_plugin_does_not_import_qm_or_quam():
    modules = imported_modules(
        """
        import qdash_qm
        import qdash_qm.plugin
        import qdash_qm.backend
        import qdash_qm.backend.runtime
        import qdash_qm.backend.qua_programs
        import qdash_qm.tasks
        """
    )
    assert "qdash_qm" in modules
    assert not modules & QM_MODULES


def test_plugin_modules_import_only_the_plugin_sdk_from_qdash():
    for path in SRC.rglob("*.py"):
        tree = ast.parse(path.read_text(), filename=str(path))
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module is not None and node.level == 0:
                names = [node.module]
            for name in names:
                if name == "qdash" or name.startswith("qdash."):
                    assert name.startswith("qdash.plugin_sdk"), f"{path}: imports {name}"


def test_only_runtime_and_qua_programs_mention_qm_and_quam():
    allowed = {"runtime.py", "qua_programs.py"}
    for path in SRC.rglob("*.py"):
        tree = ast.parse(path.read_text(), filename=str(path))
        for node in ast.walk(tree):
            module = None
            if isinstance(node, ast.ImportFrom) and node.level == 0:
                module = node.module
            elif isinstance(node, ast.Import):
                module = node.names[0].name
            if module is not None and module.split(".")[0] in QM_MODULES:
                assert path.name in allowed, f"{path} imports {module}"


def test_backend_is_database_only_with_a_shared_cluster_capability(make_backend):
    backend = make_backend(lock_dir="/shared/locks", lock_scope="session")
    assert not any(
        isinstance(c, (ConfigPersistenceCapability, WiringCapability))
        for c in backend.get_capabilities()
    )
    capability = backend.get_capability(SharedClusterCapability)
    assert capability == SharedClusterCapability(
        cluster_key="127.0.0.1/lab_cluster",
        lock_scope="session",
        lock_timeout_s=5.0,
        queue_timeout_s=600.0,
        cross_process=True,
    )
    assert backend.has_capability(SharedClusterCapability)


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
    from qdash_qm.backend import ClusterLease
    from qdash_qm.experiments import T1Experiment

    via_network = make_backend(
        **NETWORK_ONLY, quam_wiring=QM_LAB_WIRING, lock_dir=str(tmp_path), lock_timeout_s=0.1
    )
    via_network.connect()
    try:
        # Another worker that names the cluster through options holds its lock file.
        with ClusterLease("qm.lab/c1", timeout_s=1, poll_interval_s=0.01, lock_dir=tmp_path):
            experiment = T1Experiment(
                qubit="q0", delays_ns=(16, 1016, 2016, 3016), n_avg=1, relaxation_ns=16
            )
            with pytest.raises(ClusterBusyError):
                via_network.run_experiment(experiment)
    finally:
        via_network.disconnect()
