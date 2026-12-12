import { describe, expect, it } from "vite-plus/test";

import {
  diagnosisBundleFilename,
  evaluationVerdictLabel,
  formatDelta,
  formatEvidenceValue,
  summarizeTriageContext,
} from "../executionDiagnosisBundle";

describe("summarizeTriageContext", () => {
  it("reads each qubit's provenance, missing parameters, and the cooldown", () => {
    const summary = summarizeTriageContext({
      flagged_qids: ["46", "45"],
      qids_omitted: ["45"],
      qubits: [
        {
          qid: "46",
          flagged: [{ flag: "failed", name: "CheckResonatorQubitMapping" }],
          provenance: {
            status: "ok",
            parameter_history: [
              {
                status: "ok",
                parameter_name: "resonator_frequency",
                total_versions: 1,
                versions: [{ value: 10.3, unit: "GHz" }],
                latest_value: 10.3,
              },
              { status: "failed", error: "boom" },
            ],
            missing_parameters: ["t1"],
            lineage: [],
          },
          figure_handles: [],
        },
        { qid: "45", provenance: { status: "not_applicable", reason: "Disabled" } },
        { provenance: {} },
      ],
      cooldown: { status: "not_configured", reason: "No cooldown is configured" },
    });

    expect(summary?.flaggedQids).toEqual(["46", "45"]);
    expect(summary?.omittedQids).toEqual(["45"]);
    expect(summary?.cooldown).toEqual({
      status: "not_configured",
      label: "No cooldown is configured",
    });
    expect(summary?.qubits.map((qubit) => qubit.qid)).toEqual(["46", "45"]);
    const [q46, q45] = summary?.qubits ?? [];
    expect(q46.parameters).toEqual([
      { name: "resonator_frequency", status: "ok", versions: 1, latest: 10.3, unit: "GHz" },
      { name: "parameter", status: "failed", error: "boom" },
    ]);
    expect(q46.missingParameters).toEqual(["t1"]);
    expect(q46.flagged).toEqual(["failed CheckResonatorQubitMapping"]);
    expect(q45.provenanceStatus).toBe("not_applicable");
    expect(q45.provenanceNote).toBe("Disabled");
  });

  it("keeps the previous value's own unit when it differs", () => {
    const summary = summarizeTriageContext({
      qubits: [
        {
          qid: "3",
          provenance: {
            status: "ok",
            parameter_history: [
              {
                status: "ok",
                parameter_name: "qubit_frequency",
                total_versions: 2,
                versions: [
                  { value: 5.2, unit: "GHz" },
                  { value: 5200, unit: "MHz" },
                ],
                latest_value: 5.2,
                previous_value: 5200,
                previous_unit: "MHz",
                delta_from_previous: 0,
              },
            ],
          },
        },
      ],
    });
    expect(summary?.qubits[0].parameters[0]).toMatchObject({
      unit: "GHz",
      previous: 5200,
      previousUnit: "MHz",
      delta: 0,
    });
  });

  it("reads each flagged task's input lineage and the execution's chip", () => {
    const summary = summarizeTriageContext({
      execution: { chip_id: "144Qv2" },
      qubits: [
        {
          qid: "46",
          provenance: {
            status: "ok",
            input_lineage: [
              {
                status: "ok",
                task_id: "map-46",
                task_name: "CheckResonatorQubitMapping",
                task_status: "failed",
                inputs: [
                  {
                    depth: 3,
                    parameter_name: "readout_amplitude",
                    value: 0.04,
                    task_name: "CheckReadoutAmplitude",
                    task_id: "amp-46",
                    execution_id: "exec-0",
                    same_execution: false,
                    producer_status: "completed",
                    version: 1,
                  },
                  { depth: 1 },
                ],
                inputs_omitted: 2,
                dropped_other_chip: 0,
              },
              {
                status: "not_applicable",
                task_name: "CheckRabi",
                task_id: "rabi-46",
                reason: "No provenance activity is recorded",
              },
              {},
            ],
          },
        },
      ],
    });

    expect(summary?.chipId).toBe("144Qv2");
    const [mapping, rabi, unnamed] = summary?.qubits[0].inputLineage ?? [];
    expect(mapping).toEqual({
      taskId: "map-46",
      taskName: "CheckResonatorQubitMapping",
      taskStatus: "failed",
      status: "ok",
      omitted: 2,
      inputs: [
        {
          depth: 3,
          parameterName: "readout_amplitude",
          value: 0.04,
          version: 1,
          taskName: "CheckReadoutAmplitude",
          taskId: "amp-46",
          executionId: "exec-0",
          sameExecution: false,
          producerStatus: "completed",
        },
      ],
    });
    expect(rabi).toMatchObject({
      status: "not_applicable",
      note: "No provenance activity is recorded",
    });
    expect(unnamed).toEqual({ taskName: "task", status: "unknown", inputs: [] });
  });

  it("is null without a context object", () => {
    expect(summarizeTriageContext(null)).toBeNull();
    expect(summarizeTriageContext([1])).toBeNull();
    expect(summarizeTriageContext({})?.cooldown).toEqual({
      status: "unknown",
      label: "Not reported",
    });
  });
});

describe("bundle formatting", () => {
  it("formats values, deltas, verdicts, and the download name", () => {
    expect(formatEvidenceValue(0.050000000000000711)).toBe("0.05");
    expect(formatEvidenceValue("8.0")).toBe("8.0");
    expect(formatEvidenceValue({ a: 1 })).toBe('{"a":1}');
    expect(formatDelta(0.05)).toBe("+0.05");
    expect(formatDelta(-1.2)).toBe("-1.2");
    expect(evaluationVerdictLabel({ status: "SUCCESS", fit_reliability: "reliable" })).toBe(
      "status SUCCESS · fit reliable",
    );
    expect(evaluationVerdictLabel({ model: "m" })).toBeNull();
    expect(diagnosisBundleFilename("exec 1/2", "etr_1")).toBe("diagnosis-exec_1_2-etr_1.json");
  });
});
