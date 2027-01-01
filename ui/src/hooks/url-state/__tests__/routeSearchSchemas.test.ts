import { describe, expect, it } from "vite-plus/test";
import type { z } from "zod";

import { parseSearch } from "@/lib/router/search";

import {
  SESSION_LIST_SEARCH_DEFAULTS,
  sessionListSearchSchema,
} from "../useCalibrationSessionListUrlState";
import {
  DASHBOARD_LIST_SEARCH_DEFAULTS,
  dashboardListSearchSchema,
} from "../useDashboardListUrlState";
import { DASHBOARD_SEARCH_DEFAULTS, dashboardSearchSchema } from "../useDashboardUrlState";
import {
  EVALUATION_COMPARE_SEARCH_DEFAULTS,
  evaluationCompareSearchSchema,
} from "../useEvaluationCompareUrlState";
import {
  EXECUTION_DETAIL_SEARCH_DEFAULTS,
  executionDetailSearchSchema,
} from "../useExecutionDetailUrlState";
import { NEW_FLOW_SEARCH_DEFAULTS, newFlowSearchSchema } from "../useNewFlowUrlState";
import {
  SESSION_RETURN_SEARCH_DEFAULTS,
  sessionReturnSearchSchema,
} from "../useSessionReturnUrlState";
import { TASKS_SEARCH_DEFAULTS, tasksSearchSchema } from "../useTasksUrlState";

interface SchemaCase {
  name: string;
  schema: z.ZodObject;
  defaults: Record<string, unknown>;
  /** A URL with every field set to a valid value, and what the schema reads from it. */
  url: string;
  read: Record<string, unknown>;
  /** A URL with every field invalid or repeated. */
  invalidUrl: string;
}

const CASES: SchemaCase[] = [
  {
    name: "calibration session list",
    schema: sessionListSearchSchema,
    defaults: SESSION_LIST_SEARCH_DEFAULTS,
    url: "?status=closed&origin=manual&mine=true&chip=64Qv3&page=2",
    read: { status: "closed", origin: "manual", mine: true, chip: "64Qv3", page: 2 },
    invalidUrl: "?status=bogus&origin=nope&mine=maybe&chip=a&chip=b&page=0",
  },
  {
    name: "calibration session page",
    schema: sessionReturnSearchSchema,
    defaults: SESSION_RETURN_SEARCH_DEFAULTS,
    url: "?from=executions&status=open&origin=automatic&mine=TRUE&chip=64Qv3&date=20261120&flat=true&page=3",
    read: {
      from: "executions",
      status: "open",
      origin: "automatic",
      mine: true,
      chip: "64Qv3",
      date: "20261120",
      flat: true,
      page: 3,
    },
    invalidUrl: "?from=https://evil.example&status=x&date=20261340&flat=no&page=-4&mine=1",
  },
  {
    name: "execution page",
    schema: executionDetailSearchSchema,
    defaults: EXECUTION_DETAIL_SEARCH_DEFAULTS,
    url: "?date=20261120&flat=true&page=2&tab=topology&call=%5B%22task%22%2Cnull%2C%22CheckT1%22%5D&target=0-1&q=mux0&failed=true",
    read: {
      date: "20261120",
      flat: true,
      page: 2,
      tab: "topology",
      call: '["task",null,"CheckT1"]',
      target: "0-1",
      q: "mux0",
      failed: true,
    },
    invalidUrl:
      "?date=tomorrow&flat=no&page=abc&tab=graph&call=a&call=b&target=a&target=b&q=a&q=b&failed=maybe",
  },
  {
    name: "dashboards",
    schema: dashboardListSearchSchema,
    defaults: DASHBOARD_LIST_SEARCH_DEFAULTS,
    url: "?tab=scripts",
    read: { tab: "scripts" },
    invalidUrl: "?tab=panels",
  },
  {
    name: "dashboard page",
    schema: dashboardSearchSchema,
    defaults: DASHBOARD_SEARCH_DEFAULTS,
    url: "?chip=64Qv3",
    read: { chip: "64Qv3" },
    invalidUrl: "?chip=a&chip=b",
  },
  {
    name: "evaluation compare",
    schema: evaluationCompareSearchSchema,
    defaults: EVALUATION_COMPARE_SEARCH_DEFAULTS,
    url: "?a=evr_a&b=evr_b",
    read: { a: "evr_a", b: "evr_b" },
    invalidUrl: "?a=1&a=2&b=3&b=4",
  },
  {
    name: "tasks",
    schema: tasksSearchSchema,
    defaults: TASKS_SEARCH_DEFAULTS,
    url: "?sourceTaskId=t-1&backend=qubex&task=CheckRabi&chip=64Qv3&target=0-1&execution=e-1&executionChip=64Qv3&executionTarget=0-1",
    read: {
      sourceTaskId: "t-1",
      backend: "qubex",
      task: "CheckRabi",
      chip: "64Qv3",
      target: "0-1",
      execution: "e-1",
      executionChip: "64Qv3",
      executionTarget: "0-1",
    },
    invalidUrl: "?task=a&task=b",
  },
  {
    name: "new flow",
    schema: newFlowSearchSchema,
    defaults: NEW_FLOW_SEARCH_DEFAULTS,
    url: "?chip_id=64Qv3&backend=qubex_emulator&template=t-1&journey=first-calibration",
    read: {
      chip_id: "64Qv3",
      backend: "qubex_emulator",
      template: "t-1",
      journey: "first-calibration",
    },
    invalidUrl: "?chip_id=a&chip_id=b",
  },
];

describe.each(CASES)("the $name search schema", ({ schema, defaults, url, read, invalidUrl }) => {
  it("reads every field from the URL", () => {
    expect(schema.parse(parseSearch(url))).toEqual({ ...defaults, ...read });
  });

  it.each(["", invalidUrl])("reads %j as the defaults instead of failing", (search) => {
    expect(schema.parse(parseSearch(search))).toEqual(defaults);
  });

  it("keeps a param it does not own out of its output", () => {
    expect(schema.parse(parseSearch("?project=lab-a"))).toEqual(defaults);
  });

  it.each([
    ["the defaults", defaults],
    ["a full search", { ...defaults, ...read }],
  ])("reads its own output for %s unchanged, as a navigation hands it back", (_, search) => {
    expect(schema.safeParse(search)).toEqual({ success: true, data: search });
  });

  it("accepts each default as a valid value, not as a caught failure", () => {
    for (const [key, value] of Object.entries(defaults)) {
      const field = schema.shape[key] as z.ZodCatch<z.ZodType>;
      expect(field.unwrap().safeParse(value).success).toBe(true);
    }
  });
});

describe("the execution page search schema's failed flag", () => {
  it.each([
    ["1", true],
    ["true", true],
    ["0", false],
    ["yes", false],
  ])("reads failed=%s as %s", (value, failed) => {
    expect(executionDetailSearchSchema.parse(parseSearch(`?failed=${value}`)).failed).toBe(failed);
  });
});
