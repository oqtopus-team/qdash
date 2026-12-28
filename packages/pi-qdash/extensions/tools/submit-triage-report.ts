/**
 * `qdash_submit_triage_report`: the structured verdict of a triage, one
 * finding per flagged target (`subject`: a qubit or a coupling), classified on
 * two closed axes: `cause` (what best explains the flag) and `status` (what
 * happened or comes next).
 *
 * The tool only validates the report and hands it back; it calls no QDash API
 * and has no side effect, so it is offered in read-only turns too. The agent
 * runtime forwards an accepted report on the call's `tool_end` as
 * `triage_report`, and QDash validates it again with the same rules before a
 * triage keeps it. Credentials written into the report are redacted first
 * (lib/query/credential-redaction.ts).
 *
 * The vocabularies, their definitions, and the bounds come from
 * `triage-report-contract.json`, generated from
 * `src/qdash/datamodel/triage_report.py` (`mise run generate`); this file keeps no
 * copy of them. The shared cases in `tests/fixtures/triage-report-cases.json`
 * run against this tool and against QDash's acceptance alike.
 */

import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { Type } from "typebox";

import { redactCredentials } from "../lib/query/credential-redaction.js";
import { toTextToolResult } from "../lib/query/results.js";
import contract from "./triage-report-contract.json" with { type: "json" };

export const SUBMIT_TRIAGE_REPORT_TOOL = "qdash_submit_triage_report";
export const TRIAGE_REPORT_CONTRACT = contract;
export const TRIAGE_REPORT_LIMITS = contract.limits;

type VocabularyEntry = { value: string; definition: string };
export type TriageMode = "triage_only" | "auto_recover";

export type TriageSubject = { kind: string; id: string };

export type TriageProposedAction = {
  kind: string;
  task_name?: string;
  task_id?: string;
  parameters?: Record<string, unknown>;
  rationale: string;
};

export type TriageFinding = {
  subject: TriageSubject;
  cause: string;
  status: string;
  confidence: string;
  primary_task_id?: string;
  evidence_task_ids?: string[];
  summary: string;
  evidence: string;
  next_step: string;
  evidence_gaps?: string[];
  proposed_action?: TriageProposedAction;
};

export type SubmitTriageReportParams = {
  mode?: TriageMode;
  expected_subject_ids?: string[];
  schema_version?: number;
  findings: TriageFinding[];
  overall_summary?: string;
};

export type TriageReport = {
  schema_version: number;
  findings: TriageFinding[];
  overall_summary?: string;
};

export type CheckedTriageReport = { report: TriageReport; warnings: string[] };

const L = TRIAGE_REPORT_LIMITS;
const RESOLVED_BY_RETRY = "resolved_by_retry";
const ACTION_PROPOSED = "action_proposed";

const values = (entries: readonly VocabularyEntry[]): string[] => entries.map((entry) => entry.value);

function definitions(entries: readonly VocabularyEntry[]): string {
  return entries.map((entry) => `${entry.value}: ${entry.definition}`).join(" ");
}

function oneOf(entries: readonly VocabularyEntry[], description: string) {
  return Type.Union(
    values(entries).map((value) => Type.Literal(value)),
    { description: `${description} One of: ${definitions(entries)}` },
  );
}

const ProposedActionSchema = Type.Object({
  kind: oneOf(contract.action_kinds, "The machine-executable follow-up."),
  task_name: Type.Optional(
    Type.String({
      maxLength: L.maxTaskNameChars,
      description: "Task to run, such as CheckQubitSpectroscopy; required for run_task.",
    }),
  ),
  task_id: Type.Optional(
    Type.String({
      maxLength: L.maxTaskIdChars,
      description: "Task result to reanalyze; reanalyze_result falls back to the finding's primary_task_id.",
    }),
  ),
  parameters: Type.Optional(
    Type.Record(Type.String(), Type.Unknown(), {
      description: "Parameter overrides the follow-up would use, for any task.",
    }),
  ),
  rationale: Type.String({ maxLength: L.maxRationaleChars, description: "Why this follow-up, from the evidence." }),
});

const FindingSchema = Type.Object({
  subject: Type.Object(
    {
      kind: oneOf(contract.subject_kinds, "What the finding is about."),
      id: Type.String({
        minLength: 1,
        maxLength: L.maxSubjectIdChars,
        description: 'The qid ("46") or coupling ID ("0-1"), as the triage names it.',
      }),
    },
    { description: "The flagged target." },
  ),
  cause: oneOf(contract.causes, "What best explains why the target was flagged."),
  status: oneOf(contract.statuses, "What happened or comes next."),
  confidence: oneOf(contract.confidences, "How strongly the evidence supports the finding."),
  primary_task_id: Type.Optional(
    Type.String({
      maxLength: L.maxTaskIdChars,
      description: "Full ID of the task result the finding is mainly about, usually the flagged one.",
    }),
  ),
  evidence_task_ids: Type.Optional(
    Type.Array(Type.String({ minLength: 1, maxLength: L.maxTaskIdChars }), {
      maxItems: L.maxEvidenceTaskIds,
      description: "Full IDs of the other task results relied on, most relevant first.",
    }),
  ),
  summary: Type.String({ maxLength: L.maxSummaryChars, description: "One-sentence cause." }),
  evidence: Type.String({ maxLength: L.maxEvidenceChars, description: "Concise facts from the figures and outputs." }),
  next_step: Type.String({ maxLength: L.maxNextStepChars, description: "Recommended next step, for a person." }),
  evidence_gaps: Type.Optional(
    Type.Array(Type.String({ maxLength: L.maxEvidenceGapChars }), {
      maxItems: L.maxEvidenceGaps,
      description:
        'Evidence that was missing, such as "No task knowledge for CheckCrossResonance" or "No figure saved".',
    }),
  ),
  proposed_action: Type.Optional(ProposedActionSchema),
});

const ParamsSchema = Type.Object({
  mode: Type.Optional(
    Type.Union([Type.Literal("triage_only"), Type.Literal("auto_recover")], {
      description:
        "The triage's mode as its opening states. Omitted, it is triage_only: resolved_by_retry needs auto_recover, where a retry actually ran.",
    }),
  ),
  expected_subject_ids: Type.Optional(
    Type.Array(Type.String(), {
      description:
        "Every flagged qid or coupling ID the report must cover; the result warns about any without a finding.",
    }),
  ),
  schema_version: Type.Optional(
    Type.Literal(contract.schema_version, {
      description: `The report's schema version; defaults to ${contract.schema_version}.`,
    }),
  ),
  findings: Type.Array(FindingSchema, {
    minItems: 1,
    maxItems: L.maxFindings,
    description: "One finding per flagged qubit or coupling, each subject once.",
  }),
  overall_summary: Type.Optional(
    Type.String({ maxLength: L.maxOverallSummaryChars, description: "A short summary across all findings." }),
  ),
});

function isRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

const present = (value: string | undefined): boolean => value !== undefined && value.trim() !== "";

/** Characters as QDash counts them (Python's `len`): Unicode code points, not UTF-16 units. */
export function codePointLength(value: string): number {
  return Array.from(value).length;
}

// Only safe integers (±(2**53 - 1)) are written and read back exactly: past them a double has
// gaps, and JSON.stringify may write a decimal QDash parses as another integer (-(2**63) becomes
// -9223372036854776000). An integral value is judged by its value, as QDash judges an int or an
// integral float.

/**
 * Why a number in `proposed_action.parameters` cannot be kept, or undefined when it can:
 * non-finite numbers and integral values outside the safe integers, at any depth.
 */
export function unstorableNumber(value: unknown): string | undefined {
  if (typeof value === "number") {
    if (!Number.isFinite(value)) return `${value} is not a finite number`;
    if (Number.isInteger(value) && !Number.isSafeInteger(value))
      return `${value} is an integer outside the safe integers ±(2**53 - 1)`;
    return undefined;
  }
  if (Array.isArray(value)) {
    for (const item of value) {
      const reason = unstorableNumber(item);
      if (reason !== undefined) return reason;
    }
    return undefined;
  }
  if (isRecord(value)) return unstorableNumber(Object.values(value));
  return undefined;
}

/** The report as compact JSON, in UTF-8 bytes: the size every bound of a report counts. */
export function triageReportBytes(report: unknown): number {
  return Buffer.byteLength(JSON.stringify(report), "utf8");
}

/**
 * The report a submission makes, with the warnings to show the agent; throws
 * with every problem found when the submission breaks the contract.
 *
 * The rules are QDash's (`validate_triage_report`): the schema's values and
 * bounds, each subject once, `action_proposed` exactly when a
 * `proposed_action` is given, a `task_name` for `run_task`, a task result for
 * `reanalyze_result`, no `resolved_by_retry` outside `auto_recover`, and at
 * most `maxReportBytes` of compact JSON. Like QDash, it redacts credentials
 * first and checks every bound on the redacted text.
 */
export function checkTriageReport(submission: SubmitTriageReportParams): CheckedTriageReport {
  // Redacted first, as QDash does: every bound applies to the text that is forwarded, so a
  // credential that expands to [redacted] counts at its redacted length on both sides.
  const params = redactCredentials(submission);
  const problems: string[] = [];
  const warnings: string[] = [];
  const mode: TriageMode = params.mode ?? "triage_only";
  if (mode !== "triage_only" && mode !== "auto_recover")
    problems.push(`mode must be triage_only or auto_recover, not ${JSON.stringify(params.mode)}.`);
  const schemaVersion = params.schema_version ?? contract.schema_version;
  if (schemaVersion !== contract.schema_version)
    problems.push(`schema_version must be ${contract.schema_version}, not ${JSON.stringify(params.schema_version)}.`);
  const findings: unknown[] = Array.isArray(params.findings) ? params.findings : [];
  if (findings.length === 0)
    problems.push("findings must hold at least one finding, one per flagged qubit or coupling.");
  if (findings.length > L.maxFindings)
    problems.push(`findings holds ${findings.length} findings; at most ${L.maxFindings} are accepted.`);

  const text = (where: string, value: unknown, max: number, required: boolean): string | undefined => {
    if (value === undefined || value === null) {
      if (required) problems.push(`${where} is required.`);
      return undefined;
    }
    if (typeof value !== "string") {
      problems.push(`${where} must be a string.`);
      return undefined;
    }
    const length = codePointLength(value);
    if (length > max) problems.push(`${where} has ${length} characters; at most ${max} are accepted.`);
    return value;
  };
  const member = (where: string, value: unknown, entries: readonly VocabularyEntry[]): string => {
    if (typeof value === "string" && values(entries).includes(value)) return value;
    problems.push(`${where} ${JSON.stringify(value)} is not one of ${values(entries).join(", ")}.`);
    return String(value);
  };
  const strings = (
    where: string,
    value: unknown,
    maxItems: number,
    maxChars: number,
    minChars = 0,
  ): string[] | undefined => {
    if (value === undefined || value === null) return undefined;
    if (!Array.isArray(value)) {
      problems.push(`${where} must be a list of strings.`);
      return undefined;
    }
    if (value.length > maxItems)
      problems.push(`${where} holds ${value.length} entries; at most ${maxItems} are accepted.`);
    return value.map((item, index) => {
      const checked = text(`${where}[${index}]`, item, maxChars, true) ?? "";
      if (codePointLength(checked) < minChars) problems.push(`${where}[${index}] must not be empty.`);
      return checked;
    });
  };

  const seen = new Map<string, number>();
  const checked: TriageFinding[] = findings.map((raw, index) => {
    const where = `findings[${index}]`;
    const finding = isRecord(raw) ? raw : {};
    if (!isRecord(raw)) problems.push(`${where} must be an object.`);
    const rawSubject = isRecord(finding.subject) ? finding.subject : {};
    if (!isRecord(finding.subject)) problems.push(`${where}.subject must be an object with kind and id.`);
    const subject: TriageSubject = {
      kind: member(`${where}.subject.kind`, rawSubject.kind, contract.subject_kinds),
      id: text(`${where}.subject.id`, rawSubject.id, L.maxSubjectIdChars, true) ?? "",
    };
    if (isRecord(finding.subject) && typeof rawSubject.id === "string" && rawSubject.id === "")
      problems.push(`${where}.subject.id must not be empty.`);
    const key = `${subject.kind} ${subject.id}`;
    const first = seen.get(key);
    if (first !== undefined)
      problems.push(
        `subject ${key} appears in findings[${first}] and ${where}; give each qubit or coupling exactly one finding.`,
      );
    else seen.set(key, index);

    const status = member(`${where}.status`, finding.status, contract.statuses);
    if (status === RESOLVED_BY_RETRY && mode !== "auto_recover") {
      problems.push(
        `${where} (subject ${key}) is resolved_by_retry, but this triage is ${mode}: it runs no hardware retry. Use action_proposed with a run_task proposed_action, or needs_human.`,
      );
    }
    const out: TriageFinding = {
      subject,
      cause: member(`${where}.cause`, finding.cause, contract.causes),
      status,
      confidence: member(`${where}.confidence`, finding.confidence, contract.confidences),
      summary: text(`${where}.summary`, finding.summary, L.maxSummaryChars, true) ?? "",
      evidence: text(`${where}.evidence`, finding.evidence, L.maxEvidenceChars, true) ?? "",
      next_step: text(`${where}.next_step`, finding.next_step, L.maxNextStepChars, true) ?? "",
    };
    const primary = text(`${where}.primary_task_id`, finding.primary_task_id, L.maxTaskIdChars, false);
    if (primary !== undefined) out.primary_task_id = primary;
    const evidenceTasks = strings(
      `${where}.evidence_task_ids`,
      finding.evidence_task_ids,
      L.maxEvidenceTaskIds,
      L.maxTaskIdChars,
      1,
    );
    if (evidenceTasks?.length) out.evidence_task_ids = evidenceTasks;
    const gaps = strings(`${where}.evidence_gaps`, finding.evidence_gaps, L.maxEvidenceGaps, L.maxEvidenceGapChars);
    if (gaps?.length) out.evidence_gaps = gaps;

    const rawAction = finding.proposed_action;
    const hasAction = rawAction !== undefined && rawAction !== null;
    if (status === ACTION_PROPOSED && !hasAction)
      problems.push(
        `${where} is action_proposed without a proposed_action; add the follow-up, or use needs_human with the guidance in next_step.`,
      );
    if (status !== ACTION_PROPOSED && hasAction)
      problems.push(`${where} is ${status} but has a proposed_action; a proposed_action needs status action_proposed.`);
    if (hasAction) {
      if (!isRecord(rawAction)) {
        problems.push(`${where}.proposed_action must be an object.`);
      } else {
        const action: TriageProposedAction = {
          kind: member(`${where}.proposed_action.kind`, rawAction.kind, contract.action_kinds),
          rationale: text(`${where}.proposed_action.rationale`, rawAction.rationale, L.maxRationaleChars, true) ?? "",
        };
        const taskName = text(`${where}.proposed_action.task_name`, rawAction.task_name, L.maxTaskNameChars, false);
        if (taskName !== undefined) action.task_name = taskName;
        const taskId = text(`${where}.proposed_action.task_id`, rawAction.task_id, L.maxTaskIdChars, false);
        if (taskId !== undefined) action.task_id = taskId;
        if (rawAction.parameters !== undefined && rawAction.parameters !== null) {
          if (isRecord(rawAction.parameters)) {
            action.parameters = rawAction.parameters;
            const reason = unstorableNumber(rawAction.parameters);
            if (reason !== undefined) problems.push(`${where}.proposed_action.parameters cannot be stored: ${reason}.`);
          } else {
            problems.push(`${where}.proposed_action.parameters must be an object.`);
          }
        }
        if (action.kind === "run_task" && !present(taskName))
          problems.push(`${where}.proposed_action run_task requires a task_name.`);
        if (action.kind === "reanalyze_result" && !present(taskId) && !present(primary)) {
          problems.push(
            `${where}.proposed_action reanalyze_result requires a task_id or the finding's primary_task_id.`,
          );
        }
        out.proposed_action = action;
      }
    }
    return out;
  });

  const overall = text("overall_summary", params.overall_summary, L.maxOverallSummaryChars, false);
  const report: TriageReport = {
    schema_version: contract.schema_version,
    findings: checked,
    ...(overall !== undefined ? { overall_summary: overall } : {}),
  };
  const bytes = triageReportBytes(report);
  if (bytes > L.maxReportBytes)
    problems.push(
      `the report is ${bytes} bytes as compact JSON; at most ${L.maxReportBytes} are accepted. Shorten the text fields.`,
    );
  if (problems.length > 0) {
    throw new Error(
      `${SUBMIT_TRIAGE_REPORT_TOOL} refused the report; fix every problem and call it again:\n- ${problems.join("\n- ")}`,
    );
  }

  if (Array.isArray(params.expected_subject_ids)) {
    const ids = new Set(checked.map((finding) => finding.subject.id));
    const expected = [
      ...new Set(
        params.expected_subject_ids
          .filter((id): id is string => typeof id === "string")
          .map((id) => id.trim())
          .filter(Boolean),
      ),
    ];
    const missing = expected.filter((id) => !ids.has(id));
    if (missing.length) {
      warnings.push(
        `No finding for expected subject(s) ${missing.join(", ")}. Add one finding for each and call ${SUBMIT_TRIAGE_REPORT_TOOL} again before finishing.`,
      );
    }
    const unexpected = [...ids].filter((id) => !expected.includes(id));
    if (unexpected.length) {
      warnings.push(
        `Finding subject(s) ${unexpected.join(", ")} are not among expected_subject_ids; check that each names a flagged qubit or coupling exactly as the triage does.`,
      );
    }
  }
  return { report, warnings };
}

export function triageReportText(checked: CheckedTriageReport): string {
  const { report, warnings } = checked;
  const lines = [
    `Validated triage report for submission: ${report.findings.length} finding(s). QDash validates it again and keeps the last report it accepts, so a later call replaces it.`,
    ...report.findings.map(
      (finding) =>
        `- ${finding.subject.kind} ${finding.subject.id}: ${finding.cause} / ${finding.status} (${finding.confidence})`,
    ),
  ];
  if (warnings.length) lines.push("", "Warnings:", ...warnings.map((warning) => `- ${warning}`));
  lines.push(
    "",
    "Now finish with the written report the triage asked for; its table states the same cause and status.",
  );
  return lines.join("\n");
}

export function registerSubmitTriageReportTool(pi: Pick<ExtensionAPI, "registerTool">): void {
  pi.registerTool({
    name: SUBMIT_TRIAGE_REPORT_TOOL,
    label: "Submit Triage Report",
    description:
      "Submit the structured findings of a triage or diagnosis of flagged task results: one finding per flagged qubit or coupling (subject), classified on two closed axes. " +
      `subject.kind: ${definitions(contract.subject_kinds)} ` +
      `cause (what best explains why the target was flagged): ${definitions(contract.causes)} ` +
      `status (what happened or comes next): ${definitions(contract.statuses)} ` +
      `confidence: ${definitions(contract.confidences)} ` +
      `proposed_action.kind (only with status action_proposed): ${definitions(contract.action_kinds)} ` +
      "Use only these values; put a task-specific symptom in summary and evidence. Validates the report and changes nothing in QDash; a later call replaces an earlier report.",
    promptSnippet: "Submit a triage's structured findings (cause and status per flagged qubit or coupling)",
    promptGuidelines: [
      `When a triage or diagnosis asks for structured findings, call ${SUBMIT_TRIAGE_REPORT_TOOL} once every flagged qubit or coupling is classified, before the final answer, with the triage's mode and its flagged IDs as expected_subject_ids.`,
      "Classify from the evidence you gathered. When task knowledge, evaluation guidance, figures, or a reanalysis tool is missing and the evidence cannot separate the causes, use cause inconclusive (or confidence low) with status needs_human and list each missing piece in evidence_gaps.",
      `If ${SUBMIT_TRIAGE_REPORT_TOOL} refuses the report or warns about a missing subject, correct the findings and call it again.`,
    ],
    parameters: ParamsSchema,
    annotations: { readOnlyHint: true, destructiveHint: false, idempotentHint: true, openWorldHint: false },
    async execute(_toolCallId, params: SubmitTriageReportParams) {
      const checked = checkTriageReport(params);
      return toTextToolResult(
        triageReportText(checked),
        { triage_report: checked.report, warnings: checked.warnings },
        {
          tool: SUBMIT_TRIAGE_REPORT_TOOL,
          triage_report: checked.report,
        },
      );
    },
  });
}
