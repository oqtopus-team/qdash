"""Randomized benchmarking emulation for ``FakeExperiment``."""

# mypy: ignore-errors
# ruff: noqa

from __future__ import annotations

from collections.abc import Collection, Mapping
from types import SimpleNamespace
from typing import Any

from .qxsim import _simulation_dependencies, materialize_pulse_schedule_for_simulation
from .results import _FallbackExperimentResult


class _BenchmarkingMixin:
    """Randomized benchmarking emulation."""

    @property
    def clifford_generator(self) -> Any:
        """Return QUBEX's Clifford generator used by RB sequence builders."""
        from qubex.clifford import CliffordGenerator

        if self._clifford_generator is None:
            self._clifford_generator = CliffordGenerator()
        return self._clifford_generator

    @property
    def clifford(self) -> dict[str, Any]:
        """Return the QUBEX Clifford dictionary."""
        return self.clifford_generator.cliffords

    def rb_sequence(
        self,
        target: str,
        *,
        n: int,
        x90: Any | Mapping[str, Any] | None = None,
        zx90: Any | None = None,
        interleaved_waveform: Any | None = None,
        interleaved_clifford: Any | None = None,
        seed: int | None = None,
    ) -> Any:
        """Build a QUBEX-style randomized benchmarking pulse schedule."""
        if "-" in target:
            if x90 is not None and not isinstance(x90, Mapping):
                raise ValueError("x90 must be a mapping for 2Q RB.")
            return self._rb_sequence_2q(
                target,
                n=n,
                x90=x90,
                zx90=zx90,
                interleaved_waveform=interleaved_waveform,
                interleaved_clifford=interleaved_clifford,
                seed=seed,
            )
        if isinstance(x90, Mapping):
            x90 = x90.get(target)
        return self._rb_sequence_1q(
            target,
            n=n,
            x90=x90,
            interleaved_waveform=interleaved_waveform,
            interleaved_clifford=interleaved_clifford,
            seed=seed,
        )

    def randomized_benchmarking(
        self,
        targets: Collection[str] | str,
        *,
        n_cliffords_range: Any | None = None,
        n_trials: int | None = None,
        seeds: Any | None = None,
        max_n_cliffords: int | None = None,
        x90: Mapping[str, Any] | None = None,
        zx90: Mapping[str, Any] | None = None,
        plot: bool | None = True,
        include_decoherence: bool = False,
        **_: Any,
    ) -> Any:
        """Run pulse-schedule RB through qxsimulator with the QUBEX API shape."""
        try:
            return self._rb_experiment(
                targets,
                n_cliffords_range=n_cliffords_range,
                n_trials=n_trials,
                seeds=seeds,
                max_n_cliffords=max_n_cliffords,
                x90=x90,
                zx90=zx90,
                interleaved_clifford=None,
                interleaved_waveform=None,
                plot=plot,
                include_decoherence=include_decoherence,
            )
        except ImportError:
            return self._lightweight_rb_result(
                targets,
                n_cliffords_range=n_cliffords_range,
                max_n_cliffords=max_n_cliffords,
            )

    def interleaved_randomized_benchmarking(
        self,
        targets: Collection[str] | str,
        *,
        interleaved_clifford: str | Any,
        interleaved_waveform: Mapping[str, Any] | None = None,
        n_cliffords_range: Any | None = None,
        n_trials: int | None = None,
        seeds: Any | None = None,
        max_n_cliffords: int | None = None,
        x90: Mapping[str, Any] | None = None,
        zx90: Mapping[str, Any] | None = None,
        plot: bool | None = True,
        include_decoherence: bool = False,
        **_: Any,
    ) -> Any:
        """Run interleaved pulse-schedule RB through qxsimulator."""
        try:
            if isinstance(interleaved_clifford, str):
                interleaved_clifford = self.clifford[interleaved_clifford]
            return self._rb_experiment(
                targets,
                n_cliffords_range=n_cliffords_range,
                n_trials=n_trials,
                seeds=seeds,
                max_n_cliffords=max_n_cliffords,
                x90=x90,
                zx90=zx90,
                interleaved_clifford=interleaved_clifford,
                interleaved_waveform=interleaved_waveform,
                plot=plot,
                include_decoherence=include_decoherence,
            )
        except ImportError:
            return self._lightweight_rb_result(
                targets,
                n_cliffords_range=n_cliffords_range,
                max_n_cliffords=max_n_cliffords,
                interleaved_clifford=interleaved_clifford,
            )

    def benchmark_1q(self, targets: Collection[str] | str | None = None, **kwargs: Any) -> Any:
        return self.randomized_benchmarking(targets or self.qubit_labels[0], **kwargs)

    def benchmark_2q(self, targets: Collection[str] | str | None = None, **kwargs: Any) -> Any:
        pair = self.get_cr_pairs(targets)[0]
        return self.randomized_benchmarking(list(pair), **kwargs)

    def purity_benchmarking(self, *args: Any, **kwargs: Any) -> Any:
        return self.randomized_benchmarking(*args, **kwargs)

    def interleaved_purity_benchmarking(self, *args: Any, **kwargs: Any) -> Any:
        return self.interleaved_randomized_benchmarking(*args, **kwargs)

    def _rb_sequence_1q(
        self,
        target: str,
        *,
        n: int,
        x90: Any | None = None,
        interleaved_waveform: Any | None = None,
        interleaved_clifford: Any | None = None,
        seed: int | None = None,
    ) -> Any:
        np, _pd, qx, _qt, _Result, _StateClassifierGMM, _Control, _QuantumSimulator = (
            _simulation_dependencies()
        )
        x90 = x90 or self.x90(target)
        z90 = qx.pulse.VirtualZ(np.pi / 2)
        if interleaved_clifford is None:
            cliffords, inverse = self.clifford_generator.create_rb_sequences(
                n=n,
                type="1Q",
                seed=seed,
            )
        else:
            if interleaved_waveform is None:
                if interleaved_clifford.name == "X90":
                    interleaved_waveform = self.x90(target)
                elif interleaved_clifford.name == "X180":
                    interleaved_waveform = self.x180(target)
                else:
                    raise ValueError("interleaved_waveform must be provided.")
            cliffords, inverse = self.clifford_generator.create_irb_sequences(
                n=n,
                interleave=interleaved_clifford,
                type="1Q",
                seed=seed,
            )
        sequence = []

        def add_gate(gate: str) -> None:
            if gate == "X90":
                sequence.append(x90)
            elif gate == "Z90":
                sequence.append(z90)
            else:
                raise ValueError(f"Invalid 1Q Clifford gate {gate!r}.")

        for clifford in cliffords:
            for gate in clifford:
                add_gate(gate)
            if interleaved_waveform is not None:
                sequence.append(interleaved_waveform)
        for gate in inverse:
            add_gate(gate)
        with qx.PulseSchedule([target]) as schedule:
            schedule.add(target, qx.PulseArray(sequence))
        return schedule

    def _rb_sequence_2q(
        self,
        target: str,
        *,
        n: int,
        x90: Mapping[str, Any] | None = None,
        zx90: Any | None = None,
        interleaved_waveform: Any | None = None,
        interleaved_clifford: Any | None = None,
        seed: int | None = None,
    ) -> Any:
        np, _pd, qx, _qt, _Result, _StateClassifierGMM, _Control, _QuantumSimulator = (
            _simulation_dependencies()
        )
        control_qubit, target_qubit = target.split("-", 1)
        xi90 = x90.get(control_qubit) if x90 is not None else None
        ix90 = x90.get(target_qubit) if x90 is not None else None
        xi90 = xi90 or self.x90(control_qubit)
        ix90 = ix90 or self.x90(target_qubit)
        z90 = qx.pulse.VirtualZ(np.pi / 2)
        zx90 = zx90 or self.zx90(control_qubit, target_qubit)
        if interleaved_clifford is None:
            cliffords, inverse = self.clifford_generator.create_rb_sequences(
                n=n,
                type="2Q",
                seed=seed,
            )
        else:
            if interleaved_waveform is None:
                if interleaved_clifford.name == "ZX90":
                    interleaved_waveform = self.zx90(control_qubit, target_qubit)
                else:
                    raise ValueError("interleaved_waveform must be provided.")
            cliffords, inverse = self.clifford_generator.create_irb_sequences(
                n=n,
                interleave=interleaved_clifford,
                type="2Q",
                seed=seed,
            )
        with qx.PulseSchedule([control_qubit, target, target_qubit]) as schedule:

            def add_gate(gate: str) -> None:
                if gate == "XI90":
                    schedule.add(control_qubit, xi90)
                elif gate == "IX90":
                    schedule.add(target_qubit, ix90)
                elif gate == "ZI90":
                    schedule.add(control_qubit, z90)
                elif gate == "IZ90":
                    schedule.add(target_qubit, z90)
                    schedule.add(target, z90)
                elif gate == "ZX90":
                    schedule.barrier()
                    schedule.call(zx90)
                    schedule.barrier()
                else:
                    raise ValueError(f"Invalid 2Q Clifford gate {gate!r}.")

            for clifford in cliffords:
                for gate in clifford:
                    add_gate(gate)
                if interleaved_waveform is not None:
                    schedule.barrier()
                    schedule.call(interleaved_waveform)
                    schedule.barrier()
            for gate in inverse:
                add_gate(gate)
        return schedule

    def _rb_experiment(
        self,
        targets: Collection[str] | str,
        *,
        n_cliffords_range: Any | None,
        n_trials: int | None,
        seeds: Any | None,
        max_n_cliffords: int | None,
        x90: Mapping[str, Any] | None,
        zx90: Mapping[str, Any] | None,
        interleaved_clifford: Any | None,
        interleaved_waveform: Mapping[str, Any] | None,
        plot: bool | None,
        include_decoherence: bool,
    ) -> Any:
        np, pd, qx, _qt, Result, _StateClassifierGMM, _Control, QuantumSimulator = (
            _simulation_dependencies()
        )
        from qubex.analysis import fitting

        target_labels = [targets] if isinstance(targets, str) else list(targets)
        if n_trials is None:
            n_trials = 8
        if n_cliffords_range is None:
            max_n = 16 if max_n_cliffords is None else int(max_n_cliffords)
            n_cliffords_range = [0]
            n = 1
            while n <= max_n:
                n_cliffords_range.append(n)
                n *= 2
        n_cliffords_range = np.asarray(n_cliffords_range, dtype=int)
        if seeds is None:
            seeds = np.arange(n_trials, dtype=int)
        else:
            seeds = np.asarray(seeds, dtype=int)
            n_trials = len(seeds)

        simulator = QuantumSimulator(self._qx_system(include_decoherence=include_decoherence))
        data: dict[str, Any] = {}
        figures: dict[str, Any] = {}
        for target in target_labels:
            rows = []
            trials = []
            for n_cliffords in n_cliffords_range:
                values = []
                for seed in seeds:
                    sequence = self.rb_sequence(
                        target,
                        n=int(n_cliffords),
                        x90=x90,
                        zx90=zx90.get(target) if zx90 else None,
                        interleaved_waveform=interleaved_waveform.get(target)
                        if interleaved_waveform
                        else None,
                        interleaved_clifford=interleaved_clifford,
                        seed=int(seed),
                    )
                    values.append(
                        self._rb_survival_probability(
                            target,
                            sequence,
                            simulator=simulator,
                        )
                    )
                values_array = np.asarray(values, dtype=float)
                trials.append(values_array)
                rows.append(
                    {
                        "n_cliffords": int(n_cliffords),
                        "mean": float(np.mean(values_array)),
                        "std": float(np.std(values_array)),
                    }
                )
            df = pd.DataFrame(rows)
            dimension = 4 if "-" in target else 2
            fit_result = fitting.fit_rb(
                target=target,
                x=n_cliffords_range,
                y=df["mean"].to_numpy(),
                error_y=df["std"].to_numpy() if n_trials > 1 else None,
                dimension=dimension,
                bounds=((0.0, 0.0, 0.0), (1.0, 1.0, 1.0)),
                title="Interleaved randomized benchmarking"
                if interleaved_clifford
                else "Randomized benchmarking",
                xlabel="Number of Cliffords",
                ylabel="Survival probability",
                plot=False,
            )
            fit_payload = dict(fit_result) if getattr(fit_result, "data", None) else {}
            figure = fit_result.get_figure() if hasattr(fit_result, "get_figure") else None
            if plot:
                if figure is None:
                    figure = qx.viz.make_figure()
                    figure.add_scatter(
                        x=df["n_cliffords"],
                        y=df["mean"],
                        error_y={"type": "data", "array": df["std"]},
                        mode="lines+markers",
                        name=target,
                    )
                figure.update_layout(yaxis_range=[0, 1])
            if figure is not None:
                figures[target] = figure
            data[target] = {
                "n_cliffords": n_cliffords_range,
                "mean": df["mean"].to_numpy(),
                "std": df["std"].to_numpy(),
                "trials": np.vstack(trials),
                "seeds": np.asarray(seeds, dtype=int),
                "dataframe": df,
                "include_decoherence": include_decoherence,
                **fit_payload,
            }
        return Result(data=data, figures=figures, figure=next(iter(figures.values()), None))

    def _rb_survival_probability(
        self,
        target: str,
        sequence: Any,
        *,
        simulator: Any,
    ) -> float:
        np, _pd, _qx, _qt, _Result, _StateClassifierGMM, _Control, _QuantumSimulator = (
            _simulation_dependencies()
        )
        schedule = materialize_pulse_schedule_for_simulation(
            self._annotate_schedule_metadata(sequence)
        )
        pulse_ranges = schedule.get_pulse_ranges() if hasattr(schedule, "get_pulse_ranges") else {}
        has_active_pulse = any(
            pulse_range.start != pulse_range.stop
            for ranges in pulse_ranges.values()
            for pulse_range in ranges
        )
        if not has_active_pulse:
            return 1.0
        if "-" in target:
            control_qubit, target_qubit = target.split("-", 1)
            result = simulator.mesolve(
                schedule,
                initial_state={control_qubit: "0", target_qubit: "0"},
                n_samples=2,
            )
            probabilities = self._computational_probabilities(result)
            return float(probabilities["00"])
        result = simulator.mesolve(
            schedule,
            initial_state={target: "0"},
            n_samples=2,
        )
        populations = result._get_population(result.get_substates(target)[-1])
        return float(np.real(populations[0]))

    def _lightweight_rb_result(
        self,
        targets: Collection[str] | str,
        *,
        n_cliffords_range: Any | None,
        max_n_cliffords: int | None,
        interleaved_clifford: Any | None = None,
    ) -> Any:
        import numpy as np

        target_label = targets if isinstance(targets, str) else "-".join(targets)
        if n_cliffords_range is None:
            stop = max_n_cliffords or 1000
            n_cliffords = np.arange(0, stop + 1, max(stop // 10, 1))
        else:
            n_cliffords = np.asarray(list(n_cliffords_range), dtype=float)
        decay = np.exp(-n_cliffords / max(float(n_cliffords[-1] or 1.0), 1.0) * 0.1)
        data = {
            target_label: SimpleNamespace(
                target=target_label,
                n_cliffords=n_cliffords,
                survival_probability=decay,
                interleaved_clifford=interleaved_clifford,
                fidelity=float(decay[-1]),
                plot=lambda *args, **kwargs: None,
            )
        }
        return _FallbackExperimentResult(data=data, status="success")
