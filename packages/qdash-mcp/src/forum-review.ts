/** Only these MCP tools publish new forum content. Edits and grants keep the standard form. */
export function isForumCreation(toolName: string): boolean {
  return toolName === "qdash_create_forum_post" || toolName === "qdash_create_forum_evidence_reply";
}

/** Render the approval snapshot without dropping extra fields or interpreting arbitrary keys as labels. */
export function forumReview(toolName: string, args: Record<string, unknown>): string {
  const evidence = toolName === "qdash_create_forum_evidence_reply";
  const { request, ...outer } = args;
  const wrapped =
    !evidence && request !== null && typeof request === "object" && !Array.isArray(request);
  const fields = wrapped ? ({ ...request } as Record<string, unknown>) : { ...args };
  const action = evidence
    ? "Publish a forum evidence reply"
    : fields.parent_id
      ? "Publish a forum reply"
      : "Publish a forum post";
  const lines = [action, ""];
  const labels: Record<string, string> = evidence
    ? {
        parentPostId: "Parent post",
        taskId: "Task",
        title: "Title",
        includeFigures: "Include figures",
        maxFigures: "Maximum figures",
        includeHistory: "Include history",
        historyLimit: "History limit",
      }
    : {
        chip_id: "Chip",
        target_type: "Target type",
        target_id: "Target ID",
        category: "Category",
        labels: "Labels",
        parent_id: "Parent post",
        task_id: "Task",
        title: "Title",
      };
  for (const [key, label] of Object.entries(labels)) {
    if (!Object.hasOwn(fields, key)) continue;
    const value = fields[key];
    lines.push(
      `${label}: ${typeof value === "string" && value && !/[\r\n]/.test(value) ? value : JSON.stringify(value)}`,
    );
    delete fields[key];
  }
  const bodyKey = evidence ? "interpretation" : "content";
  const body = fields[bodyKey];
  if (typeof body === "string") delete fields[bodyKey];
  if (Object.keys(fields).length)
    lines.push("", "Additional fields", JSON.stringify(fields, null, 2));
  if (wrapped && Object.keys(outer).length)
    lines.push("", "Tool options", JSON.stringify(outer, null, 2));
  if (typeof body === "string") lines.push("", evidence ? "Interpretation" : "Content", body);
  return lines.join("\n");
}
