"""Box classification of MUXes, MUX target expansion, and spectroscopy batches."""

import pytest
import yaml

from qdash.plugin_sdk.wiring import channel_box_type
from qdash.workflow.execution.barriers.one_qubit_layout.grouping import build_mux_box_map
from qdash.workflow.execution.barriers.one_qubit_layout.scheduler import OneQubitScheduler
from qdash.workflow.execution.barriers.one_qubit_layout.types import (
    BOX_A,
    BOX_B,
    MuxBatchScheduleResult,
)


@pytest.fixture
def mock_wiring_config_64qv3():
    """Mock wiring configuration matching 64Qv3 structure."""
    return [
        # MUX 0: Uses B chassis (ctrl) and A chassis (read_out) → MIXED
        {
            "mux": 0,
            "ctrl": ["R21B-5", "R21B-0", "R21B-2", "R21B-6"],
            "read_out": "Q73A-1",
            "read_in": "Q73A-0",
            "pump": "Q73A-3",
        },
        # MUX 1: Uses A chassis only → Type A
        {
            "mux": 1,
            "ctrl": ["Q73A-2", "Q73A-4", "Q73A-9", "Q73A-11"],
            "read_out": "Q73A-8",
            "read_in": "Q73A-7",
            "pump": "Q73A-10",
        },
        # MUX 2: Uses A chassis only → Type A
        {
            "mux": 2,
            "ctrl": ["S159A-2", "S159A-4", "S159A-9", "S159A-11"],
            "read_out": "S159A-1",
            "read_in": "S159A-0",
            "pump": "S159A-3",
        },
        # MUX 3: Uses B chassis (ctrl) and A chassis (read_out) → MIXED
        {
            "mux": 3,
            "ctrl": ["U10B-5", "U10B-0", "U10B-2", "U10B-6"],
            "read_out": "S159A-8",
            "read_in": "S159A-7",
            "pump": "S159A-10",
        },
        # MUX 4: Uses B chassis (ctrl) and A chassis (read_out) → MIXED
        {
            "mux": 4,
            "ctrl": ["R21B-7", "R21B-11", "R21B-13", "R21B-8"],
            "read_out": "Q2A-8",
            "read_in": "Q2A-7",
            "pump": "Q2A-10",
        },
        # MUX 5: Uses A chassis only → Type A
        {
            "mux": 5,
            "ctrl": ["Q2A-2", "Q2A-4", "Q2A-9", "Q2A-11"],
            "read_out": "Q2A-1",
            "read_in": "Q2A-0",
            "pump": "Q2A-3",
        },
        # MUX 6: Uses A chassis only → Type A
        {
            "mux": 6,
            "ctrl": ["R20A-5", "R20A-6", "R20A-7", "R20A-8"],
            "read_out": "R20A-0",
            "read_in": "R20A-1",
            "pump": "R20A-2",
        },
        # MUX 7: Uses B chassis (ctrl) and A chassis (read_out) → MIXED
        {
            "mux": 7,
            "ctrl": ["U10B-7", "U10B-11", "U10B-13", "U10B-8"],
            "read_out": "R20A-13",
            "read_in": "R20A-12",
            "pump": "R20A-11",
        },
    ]


@pytest.fixture
def mock_wiring_config_simple():
    """Simple mock wiring configuration for basic testing."""
    return [
        # MUX 0: Type A only
        {
            "mux": 0,
            "ctrl": ["ModuleA-0", "ModuleA-1"],
            "read_out": "ReadA-0",
        },
        # MUX 1: Type B only
        {
            "mux": 1,
            "ctrl": ["ModuleB-0", "ModuleB-1"],
            "read_out": "ReadB-0",
        },
        # MUX 2: Mixed (A and B)
        {
            "mux": 2,
            "ctrl": ["ModuleA-2", "ModuleB-2"],
            "read_out": "ReadA-1",
        },
    ]


@pytest.fixture
def scheduler_64qv3(tmp_path, mock_wiring_config_64qv3):
    """Create OneQubitScheduler instance with 64Qv3-like configuration."""
    wiring_file = tmp_path / "wiring.yaml"
    wiring_file.write_text(yaml.dump({"64Qv3": mock_wiring_config_64qv3}))

    return OneQubitScheduler(chip_id="64Qv3", wiring_config_path=str(wiring_file))


@pytest.fixture
def scheduler_simple(tmp_path, mock_wiring_config_simple):
    """Create OneQubitScheduler instance with simple configuration."""
    wiring_file = tmp_path / "wiring.yaml"
    wiring_file.write_text(yaml.dump({"test_chip": mock_wiring_config_simple}))

    return OneQubitScheduler(chip_id="test_chip", wiring_config_path=str(wiring_file))


class TestBoxTypeExtraction:
    """Test box type extraction from module names."""

    def test_extract_box_a(self):
        """Test detection of Box A modules."""
        assert channel_box_type("Q73A-1") == BOX_A
        assert channel_box_type("R20A-5") == BOX_A
        assert channel_box_type("S159A-2") == BOX_A
        assert channel_box_type("ModuleA-0") == BOX_A

    def test_extract_box_b(self):
        """Test detection of Box B modules."""
        assert channel_box_type("R21B-5") == BOX_B
        assert channel_box_type("U10B-0") == BOX_B
        assert channel_box_type("U13B-7") == BOX_B
        assert channel_box_type("ModuleB-0") == BOX_B

    def test_extract_without_channel(self):
        """Test detection works without channel suffix."""
        assert channel_box_type("Q73A") == BOX_A
        assert channel_box_type("R21B") == BOX_B

    def test_extract_unrecognized(self):
        """Test handling of unrecognized module names."""
        assert channel_box_type("Unknown-1") is None
        assert channel_box_type("Module1-0") is None
        assert channel_box_type("") is None


class TestMuxBoxMapping:
    """Test MUX to box type mapping."""

    def test_build_mux_box_map_simple(self, mock_wiring_config_simple):
        """Test MUX box mapping with simple configuration."""
        mux_box_map = build_mux_box_map(mock_wiring_config_simple)

        # MUX 0: Box A only
        assert mux_box_map[0] == {BOX_A}

        # MUX 1: Box B only
        assert mux_box_map[1] == {BOX_B}

        # MUX 2: Mixed
        assert mux_box_map[2] == {BOX_A, BOX_B}

    def test_build_mux_box_map_64qv3(self, mock_wiring_config_64qv3):
        """Test MUX box mapping with 64Qv3 configuration."""
        mux_box_map = build_mux_box_map(mock_wiring_config_64qv3)

        # MUX 0: ctrl=R21B (B), read_out=Q73A (A) → Mixed
        assert BOX_A in mux_box_map[0]
        assert BOX_B in mux_box_map[0]

        # MUX 1: All A
        assert mux_box_map[1] == {BOX_A}

        # MUX 2: All A
        assert mux_box_map[2] == {BOX_A}

        # MUX 6: All A
        assert mux_box_map[6] == {BOX_A}


class TestParallelBatchFromMux:
    """``generate_parallel_batch_from_mux`` expands MUXes to their qubits."""

    def test_disjoint_boxes_share_a_stage_without_the_excluded_qubits(self, scheduler_simple):
        schedule = scheduler_simple.generate_parallel_batch_from_mux(
            [0, 1], max_workers=1, exclude_qids=["2", "3", "5"]
        )

        [stage] = schedule.stages
        assert stage.chunks[0].parallel_groups == [["0", "1"], ["4", "6", "7"]]
        assert schedule.metadata["total_qubits"] == 5

    def test_a_wholly_excluded_mux_leaves_the_schedule(self, scheduler_simple):
        schedule = scheduler_simple.generate_parallel_batch_from_mux(
            [0, 1], max_workers=1, exclude_qids=["0", "1", "2", "3"]
        )

        assert [stage.box_type for stage in schedule.stages] == [BOX_B]
        assert schedule.metadata["box_a_count"] == 0
        assert schedule.metadata["box_b_count"] == 4

    def test_excluding_every_qubit_is_refused(self, scheduler_simple):
        with pytest.raises(ValueError, match="All qubits were excluded"):
            scheduler_simple.generate_parallel_batch_from_mux(
                [0], max_workers=1, exclude_qids=["0", "1", "2", "3"]
            )

    def test_no_targets_are_refused(self, scheduler_simple):
        with pytest.raises(ValueError, match="No MUX IDs provided"):
            scheduler_simple.generate_parallel_batch_from_mux([], max_workers=1)
        with pytest.raises(ValueError, match="No qubits provided"):
            scheduler_simple.generate_parallel_batch([], max_workers=1)


class TestSimultaneousSpectroscopyMuxBatchScheduling:
    """Tests for MUX-batch scheduling used by simultaneous qubit spectroscopy."""

    def test_generate_simultaneous_spectroscopy_batches_basic(self, scheduler_simple):
        """Generate local-index steps across selected MUXes."""
        schedule = scheduler_simple.generate_simultaneous_spectroscopy_batches(
            qids=["0", "1", "4", "5", "8", "9"]
        )

        assert isinstance(schedule, MuxBatchScheduleResult)
        assert schedule.total_steps == 2
        assert schedule.total_batches == 2
        assert [step.step_index for step in schedule.steps] == [0, 1]
        assert schedule.steps[0].parallel_batches == [["0", "4", "8"]]
        assert schedule.steps[1].parallel_batches == [["1", "5", "9"]]

    def test_generate_simultaneous_spectroscopy_batches_keeps_mux_batches_parallel(
        self, scheduler_64qv3
    ):
        """Same local index from multiple MUXes is batched together."""
        schedule = scheduler_64qv3.generate_simultaneous_spectroscopy_batches(
            qids=["4", "5", "8", "9", "20", "21"]
        )

        assert schedule.total_steps == 2
        assert [step.step_index for step in schedule.steps] == [0, 1]
        assert schedule.steps[0].parallel_batches == [["4", "8", "20"]]
        assert schedule.steps[1].parallel_batches == [["5", "9", "21"]]

    def test_generate_simultaneous_spectroscopy_batches_uses_four_local_index_steps(
        self, scheduler_64qv3
    ):
        """Full 64Q MUX set is split into four local-index steps."""
        schedule = scheduler_64qv3.generate_simultaneous_spectroscopy_batches(
            qids=[str(qid) for qid in range(64)]
        )

        assert schedule.total_steps == 4
        assert [step.step_index for step in schedule.steps] == [0, 1, 2, 3]
        assert schedule.steps[0].parallel_batches == [
            [
                "0",
                "4",
                "8",
                "12",
                "16",
                "20",
                "24",
                "28",
                "32",
                "36",
                "40",
                "44",
                "48",
                "52",
                "56",
                "60",
            ]
        ]
        assert schedule.steps[1].parallel_batches == [
            [
                "1",
                "5",
                "9",
                "13",
                "17",
                "21",
                "25",
                "29",
                "33",
                "37",
                "41",
                "45",
                "49",
                "53",
                "57",
                "61",
            ]
        ]
        assert schedule.steps[2].parallel_batches == [
            [
                "2",
                "6",
                "10",
                "14",
                "18",
                "22",
                "26",
                "30",
                "34",
                "38",
                "42",
                "46",
                "50",
                "54",
                "58",
                "62",
            ]
        ]
        assert schedule.steps[3].parallel_batches == [
            [
                "3",
                "7",
                "11",
                "15",
                "19",
                "23",
                "27",
                "31",
                "35",
                "39",
                "43",
                "47",
                "51",
                "55",
                "59",
                "63",
            ]
        ]

    def test_generate_simultaneous_spectroscopy_batches_all_mode(self, scheduler_simple):
        """All mode batches every selected qid into one spectroscopy step."""
        schedule = scheduler_simple.generate_simultaneous_spectroscopy_batches(
            qids=["5", "0", "4", "1"],
            mode="all",
        )

        assert schedule.total_steps == 1
        assert schedule.total_batches == 1
        assert schedule.steps[0].step_index == 0
        assert schedule.steps[0].box_type == "ALL"
        assert schedule.steps[0].parallel_batches == [["0", "1", "4", "5"]]
        assert schedule.metadata["strategy"] == "simultaneous_spectroscopy_all"
        assert schedule.metadata["schedule_mode"] == "all"

    def test_generate_simultaneous_spectroscopy_batches_rejects_unknown_mode(
        self, scheduler_simple
    ):
        """Unknown simultaneous spectroscopy modes fail early."""
        with pytest.raises(ValueError, match="Unsupported simultaneous spectroscopy schedule mode"):
            scheduler_simple.generate_simultaneous_spectroscopy_batches(
                qids=["0", "1"],
                mode="unknown",
            )

    def test_generate_simultaneous_spectroscopy_batches_from_mux_with_exclude(
        self, scheduler_simple
    ):
        """MUX input expands to qids and preserves exclusions."""
        schedule = scheduler_simple.generate_simultaneous_spectroscopy_batches_from_mux(
            mux_ids=[0, 1],
            exclude_qids=["2", "5"],
        )

        assert schedule.total_steps == 4
        assert schedule.steps[0].parallel_batches == [["0", "4"]]
        assert schedule.steps[1].parallel_batches == [["1"]]
        assert schedule.steps[2].parallel_batches == [["6"]]
        assert schedule.steps[3].parallel_batches == [["3", "7"]]
        assert schedule.metadata["total_qubits"] == 6
        assert schedule.metadata["strategy"] == "simultaneous_spectroscopy_local_index"
        assert schedule.metadata["schedule_mode"] == "local_index"
