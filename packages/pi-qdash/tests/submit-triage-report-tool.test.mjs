import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

import {
  checkTriageReport,
  codePointLength,
  registerSubmitTriageReportTool,
  SUBMIT_TRIAGE_REPORT_TOOL,
  TRIAGE_REPORT_CONTRACT,
  TRIAGE_REPORT_LIMITS,
  triageReportBytes,
  unstorableNumber,
} from "../.test-dist/tools/submit-triage-report.js";
import { redactCredentialText, redactCredentials } from "../.test-dist/lib/query/credential-redaction.js";
import { applyToolPolicy } from "../.test-dist/lib/scripts/script-policy.js";
import {
  isDeferredTool,
  isNestedReadTool,
  isReviewedWriteTool,
  isSessionGrantedWriteTool,
} from "../.test-dist/lib/policy/tool-policy.js";

const fixture = (name) => JSON.parse(readFileSync(new URL(`./fixtures/${name}`, import.meta.url), "utf8"));

function registered() {
  const tools = new Map();
  registerSubmitTriageReportTool({
    registerTool(tool) {
      tools.set(tool.name, tool);
    },
  });
  return tools.get(SUBMIT_TRIAGE_REPORT_TOOL);
}

const finding = (id, extra = {}) => ({
  subject: { kind: "qubit", id },
  cause: "device",
  status: "no_action_needed",
  confidence: "high",
  summary: "Bare resonator without punch-out.",
  evidence: "Vertical bare line; no mapping response.",
  next_step: "Exclude the qubit.",
  ...extra,
});

/** The report a shared case submits, built as the fixture's description says. */
function caseReport(scenario) {
  if (!scenario.generate) return scenario.report;
  const { findings, fill, evidence_chars: evidenceChars, total_bytes: totalBytes } = scenario.generate;
  const L = TRIAGE_REPORT_LIMITS;
  const report = {
    schema_version: 1,
    findings: Array.from({ length: findings }, (_, index) => ({
      subject: { kind: "qubit", id: String(index) },
      cause: "inconclusive",
      status: "needs_human",
      confidence: "low",
      summary: fill.repeat(L.maxSummaryChars),
      evidence: fill.repeat(evidenceChars ?? L.maxEvidenceChars),
      next_step: fill.repeat(L.maxNextStepChars),
    })),
  };
  if (totalBytes !== undefined) {
    report.overall_summary = "";
    report.overall_summary = "x".repeat(totalBytes - triageReportBytes(report));
  }
  return report;
}

const literals = (schema) => schema.anyOf.map((member) => member.const);
const contractValues = (entries) => entries.map((entry) => entry.value);

for (const scenario of fixture("triage-report-cases.json").cases) {
  test(`shared case ${scenario.name}: ${scenario.expect}`, () => {
    const submit = () => checkTriageReport({ ...caseReport(scenario), mode: scenario.mode });
    if (scenario.expect === "accept") {
      const { report } = submit();
      // The exact text forwarded, which QDash's side of the same case accepts as written.
      if (scenario.serialized !== undefined) assert.equal(JSON.stringify(report), scenario.serialized);
    } else {
      assert.throws(submit, new RegExp(`${SUBMIT_TRIAGE_REPORT_TOOL} refused the report`));
    }
  });
}

test("the oversized shared case is refused for its size, within every per-field bound", () => {
  const scenario = fixture("triage-report-cases.json").cases.find((c) => c.name === "oversized_unicode_report");
  const report = caseReport(scenario);
  assert.ok(triageReportBytes(report) > TRIAGE_REPORT_LIMITS.maxReportBytes);
  assert.throws(() => checkTriageReport({ ...report, mode: "triage_only" }), /bytes as compact JSON; at most 200000/);
});

test("a report of exactly maxReportBytes is accepted and forwarded at that size", () => {
  const scenario = fixture("triage-report-cases.json").cases.find((c) => c.name === "unicode_report_at_the_byte_bound");
  const report = caseReport(scenario);
  assert.equal(triageReportBytes(report), TRIAGE_REPORT_LIMITS.maxReportBytes);
  const checked = checkTriageReport({ ...report, mode: "triage_only" });
  assert.equal(triageReportBytes(checked.report), TRIAGE_REPORT_LIMITS.maxReportBytes);
});

test("bounds apply to the redacted text, as QDash applies them", () => {
  const summary = "token=a ".repeat(50);
  assert.equal(summary.length, TRIAGE_REPORT_LIMITS.maxSummaryChars);
  assert.throws(
    () => checkTriageReport({ findings: [finding("46", { summary })] }),
    /findings\[0\]\.summary has 850 characters; at most 400/,
  );
});

test("the schema and description take every value and definition from the generated contract", () => {
  const tool = registered();
  const item = tool.parameters.properties.findings.items;
  assert.deepEqual(
    literals(item.properties.subject.properties.kind),
    contractValues(TRIAGE_REPORT_CONTRACT.subject_kinds),
  );
  assert.deepEqual(literals(item.properties.cause), contractValues(TRIAGE_REPORT_CONTRACT.causes));
  assert.deepEqual(literals(item.properties.status), contractValues(TRIAGE_REPORT_CONTRACT.statuses));
  assert.deepEqual(literals(item.properties.confidence), contractValues(TRIAGE_REPORT_CONTRACT.confidences));
  assert.deepEqual(
    literals(item.properties.proposed_action.properties.kind),
    contractValues(TRIAGE_REPORT_CONTRACT.action_kinds),
  );
  for (const vocabulary of ["subject_kinds", "causes", "statuses", "confidences", "action_kinds"]) {
    for (const { value, definition } of TRIAGE_REPORT_CONTRACT[vocabulary]) {
      assert.ok(tool.description.includes(`${value}: ${definition}`), value);
    }
  }
  assert.ok(tool.parameters.required.includes("findings"));
  assert.ok(item.required.includes("confidence"));
  assert.equal(item.properties.summary.maxLength, TRIAGE_REPORT_LIMITS.maxSummaryChars);
  assert.equal(tool.parameters.properties.findings.maxItems, TRIAGE_REPORT_LIMITS.maxFindings);
});

test("it is a read-only, model-only tool that a read-only turn keeps", () => {
  const tool = registered();
  assert.equal(tool.annotations.readOnlyHint, true);
  assert.equal(tool.annotations.destructiveHint, false);
  assert.equal(isReviewedWriteTool(SUBMIT_TRIAGE_REPORT_TOOL), false);
  assert.equal(isSessionGrantedWriteTool(SUBMIT_TRIAGE_REPORT_TOOL), false);
  assert.equal(isDeferredTool(SUBMIT_TRIAGE_REPORT_TOOL), false);
  assert.equal(isNestedReadTool(SUBMIT_TRIAGE_REPORT_TOOL), false);
  const policed = applyToolPolicy(tool);
  assert.equal(policed.exposure, "model-only");
  assert.equal(policed.annotations.readOnlyHint, true);
});

test("an accepted report comes back in the details the runtime forwards", async () => {
  const result = await registered().execute("c1", {
    mode: "triage_only",
    expected_subject_ids: ["46", "0-1"],
    findings: [
      finding("46", { primary_task_id: "map-46", evidence_task_ids: ["spec-46"] }),
      {
        ...finding("0-1", { cause: "parameter", status: "action_proposed", confidence: "medium" }),
        subject: { kind: "coupling", id: "0-1" },
        proposed_action: {
          kind: "run_task",
          task_name: "CheckCrossResonance",
          parameters: { shots: 2048 },
          rationale: "Too few shots.",
        },
      },
    ],
    overall_summary: "One dead qubit, one retry proposed.",
  });

  assert.equal(result.details.tool, SUBMIT_TRIAGE_REPORT_TOOL);
  const report = result.details.triage_report;
  assert.equal(report.schema_version, 1);
  assert.equal(report.overall_summary, "One dead qubit, one retry proposed.");
  assert.deepEqual(
    report.findings.map((f) => f.subject),
    [
      { kind: "qubit", id: "46" },
      { kind: "coupling", id: "0-1" },
    ],
  );
  assert.deepEqual(report.findings[0].evidence_task_ids, ["spec-46"]);
  assert.deepEqual(report.findings[1].proposed_action.parameters, { shots: 2048 });
  // Control parameters are not part of the forwarded report.
  for (const key of ["mode", "expected_subject_ids"]) assert.equal(key in report, false, key);
  assert.deepEqual(result.details.data.warnings, []);
  assert.match(result.content[0].text, /^Validated triage report for submission: 2 finding\(s\)/);
  assert.match(result.content[0].text, /- qubit 46: device \/ no_action_needed \(high\)/);
  assert.match(result.content[0].text, /- coupling 0-1: parameter \/ action_proposed \(medium\)/);
});

test("refusals name every rule the submission broke", () => {
  assert.throws(
    () => checkTriageReport({ findings: [finding("46", { cause: "telegraph_noise" })] }),
    (error) => /findings\[0\]\.cause "telegraph_noise" is not one of false_alarm, device/.test(error.message),
  );
  assert.throws(
    () => checkTriageReport({ findings: [finding("46"), finding("47"), finding("46")] }),
    (error) => error.message.includes("subject qubit 46 appears in findings[0] and findings[2]"),
  );
  assert.throws(
    () => checkTriageReport({ findings: [finding("46", { status: "action_proposed" })] }),
    /action_proposed without a proposed_action/,
  );
  assert.throws(
    () =>
      checkTriageReport({
        findings: [
          finding("46", {
            status: "needs_human",
            proposed_action: { kind: "run_task", task_name: "T", rationale: "r" },
          }),
        ],
      }),
    /is needs_human but has a proposed_action/,
  );
  assert.throws(
    () => checkTriageReport({ findings: [finding("46", { status: "resolved_by_retry" })] }),
    (error) =>
      /is resolved_by_retry, but this triage is triage_only/.test(error.message) &&
      /Use action_proposed with a run_task proposed_action, or needs_human/.test(error.message),
  );
});

test("a missing or unexpected subject is a warning the agent can fix by calling again", async () => {
  const checked = checkTriageReport({
    expected_subject_ids: ["46", "47", "0-1"],
    findings: [finding("46"), finding("Q47")],
  });
  assert.deepEqual(checked.warnings, [
    `No finding for expected subject(s) 47, 0-1. Add one finding for each and call ${SUBMIT_TRIAGE_REPORT_TOOL} again before finishing.`,
    "Finding subject(s) Q47 are not among expected_subject_ids; check that each names a flagged qubit or coupling exactly as the triage does.",
  ]);
  const result = await registered().execute("c1", { expected_subject_ids: ["46", "47"], findings: [finding("46")] });
  assert.match(result.content[0].text, /Warnings:\n- No finding for expected subject\(s\) 47/);
  assert.equal(result.details.triage_report.findings.length, 1);
});

test("credentials written into a finding never leave the tool", async () => {
  const result = await registered().execute("c1", {
    findings: [
      finding("46", {
        summary: "Login failed with token=t-42 in the log.",
        evidence: "The task log shows Authorization: Bearer abc.def-ghi and x-api-key: k-123456.",
        next_step: "Rotate sk-proj-ABCDEFGHIJKLMNOP1234 before retrying.",
        cause: "parameter",
        status: "action_proposed",
        proposed_action: {
          kind: "run_task",
          task_name: "CheckRabi",
          rationale: 'Retry with password: "s3cret pass" removed.',
          parameters: { api_token: "t-1", header: "Authorization: Basic dXNlcjpwYXNz", shots: 1024 },
        },
      }),
    ],
  });

  const serialized = JSON.stringify(result);
  for (const secret of [
    "t-42",
    "abc.def-ghi",
    "k-123456",
    "sk-proj-ABCDEFGHIJKLMNOP1234",
    "s3cret",
    "dXNlcjpwYXNz",
    '"t-1"',
  ]) {
    assert.equal(serialized.includes(secret), false, secret);
  }
  const [reported] = result.details.triage_report.findings;
  assert.equal(reported.summary, "Login failed with token=[redacted] in the log.");
  // A bare value runs to the next space, so the closing period goes with the credential.
  assert.equal(reported.evidence, "The task log shows Authorization: [redacted] and x-api-key: [redacted]");
  assert.equal(reported.next_step, "Rotate [redacted] before retrying.");
  assert.deepEqual(reported.proposed_action.parameters, {
    api_token: "[redacted]",
    header: "Authorization: [redacted]",
    shots: 1024,
  });
  assert.deepEqual(result.details.data.triage_report, result.details.triage_report);
});

test("text is redacted exactly as QDash's API redacts it", () => {
  const { cases } = fixture("credential-redaction-cases.json");
  for (const [text, expected] of cases) assert.equal(redactCredentialText(text), expected, text);
  assert.deepEqual(redactCredentials({ list: ["token=a1"], nested: { clientSecret: "x", n: 1 } }), {
    list: ["token=[redacted]"],
    nested: { clientSecret: "[redacted]", n: 1 },
  });
});

test("non-finite numbers and integers past the safe integers are refused in proposed_action.parameters, at any depth", () => {
  for (const bad of [
    Number.NaN,
    Number.POSITIVE_INFINITY,
    Number.NEGATIVE_INFINITY,
    1e20,
    2 ** 63,
    -(2 ** 63),
    2 ** 53,
    -(2 ** 53),
    1e300,
  ]) {
    assert.notEqual(unstorableNumber({ nested: [{ bad }] }), undefined, String(bad));
    assert.throws(
      () =>
        checkTriageReport({
          findings: [
            finding("46", {
              cause: "parameter",
              status: "action_proposed",
              proposed_action: {
                kind: "run_task",
                task_name: "CheckRabi",
                parameters: { sweep: [1, { bad }] },
                rationale: "r",
              },
            }),
          ],
        }),
      /proposed_action\.parameters cannot be stored/,
      String(bad),
    );
  }
  for (const ok of [Number.MIN_SAFE_INTEGER, Number.MAX_SAFE_INTEGER, 7.1e9, 0.5, -3])
    assert.equal(unstorableNumber({ ok }), undefined, String(ok));
  // Why the bound is the safe integers: past them the decimal written is another integer.
  assert.equal(JSON.stringify(-(2 ** 63)), "-9223372036854776000");
});

test("lengths count Unicode code points, as QDash does, not UTF-16 units", () => {
  assert.equal(codePointLength("𝔸".repeat(400)), 400);
  assert.equal("𝔸".repeat(400).length, 800);
  const summary = "𝔸".repeat(TRIAGE_REPORT_LIMITS.maxSummaryChars);
  checkTriageReport({ findings: [finding("46", { summary })] });
  assert.throws(
    () => checkTriageReport({ findings: [finding("46", { summary: `${summary}𝔸` })] }),
    /summary has 401 characters; at most 400/,
  );
});
