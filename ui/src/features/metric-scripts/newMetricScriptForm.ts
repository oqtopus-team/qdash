import { z } from "zod";

import { MetricScriptCreateRequestVisibility, type MetricScriptCreateRequest } from "@/schemas";

/** Source of a blank script: one qubit metric that reads a catalog value. */
const BLANK_SCRIPT = `from qdash_metrics import metric


@metric(title="T1", unit="us")
def t1(qid, ctx):
    # Latest T1 within the period, in microseconds.
    return ctx.data["t1"][qid].latest().to("us")
`;

/** Radio value for the Blank script choice, which copies no template. */
export const BLANK_TEMPLATE_ID = "";

/**
 * Name and description limits mirror `MetricScriptCreateRequest` in the API. The template ID is
 * one the server listed, or `BLANK_TEMPLATE_ID`.
 */
export const newMetricScriptFormSchema = z.object({
  name: z.string().trim().min(1, "Enter a script name.").max(120, "Use at most 120 characters."),
  description: z.string().trim().max(2000, "Use at most 2000 characters."),
  visibility: z.enum(MetricScriptCreateRequestVisibility),
  templateId: z.string(),
});

/** Raw form field values. */
export type NewMetricScriptFormInput = z.input<typeof newMetricScriptFormSchema>;

/** Trimmed and validated form values. */
export type NewMetricScriptFormData = z.output<typeof newMetricScriptFormSchema>;

/** Convert validated form data to the generated create request. */
export function toMetricScriptCreateRequest(
  data: NewMetricScriptFormData,
): MetricScriptCreateRequest {
  return {
    name: data.name,
    description: data.description,
    visibility: data.visibility,
    ...(data.templateId ? { template_id: data.templateId } : { source: BLANK_SCRIPT }),
  };
}
