import { z } from "zod";

/** Name and description limits mirror `ProjectCreate` and `ProjectUpdate` in the API. */
export const projectFormSchema = z.object({
  name: z.string().trim().min(1, "Enter a project name.").max(100, "Use at most 100 characters."),
  description: z.string().trim().max(500, "Use at most 500 characters."),
});

export type ProjectFormInput = z.input<typeof projectFormSchema>;
export type ProjectFormData = z.output<typeof projectFormSchema>;
