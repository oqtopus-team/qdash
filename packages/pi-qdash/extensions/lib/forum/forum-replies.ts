/** Forum replies built from task-result evidence or local analysis images. */

import type { ForumPostResponse, QDashConnection } from "../connection/qdash-connection.js";
import { taskFigurePaths } from "../figures/figures.js";
import {
  forumImageReplyContent,
  forumImageReplyPreview,
  loadLocalForumImages,
  type LocalForumImage,
} from "./forum-images.js";
import { executionPagePath, qdashWebUrl } from "../render/links.js";
import { arrayFromPayload, firstString } from "../render/payload.js";

export type ForumEvidenceReplyParams = {
  parentPostId: string;
  taskId: string;
  interpretation: string;
  title?: string;
  includeFigures?: boolean;
  maxFigures?: number;
  includeHistory?: boolean;
  historyLimit?: number;
};

function filenameFromFigurePath(path: string): string {
  return path.split("/").filter(Boolean).pop() ?? "figure.png";
}

function figureApiUrl(path: string): string {
  return `/api/executions/figure?path=${encodeURIComponent(path)}`;
}

export type ForumImageReplyParams = {
  parentPostId: string;
  imagePaths: string[];
  interpretation: string;
  title?: string;
};

export type PreparedForumImageReply = {
  parent: ForumPostResponse;
  images: LocalForumImage[];
  title: string;
  preview: string;
};

export async function prepareForumImageReply(
  client: QDashConnection,
  params: ForumImageReplyParams,
): Promise<PreparedForumImageReply> {
  const parent = await client.getForumPost(params.parentPostId);
  const images = loadLocalForumImages(params.imagePaths);
  const title = params.title ?? `${new Date().toISOString().slice(0, 10)} 追加分析画像`;
  const preview = forumImageReplyPreview(title, images, params.interpretation);
  return { parent, images, title, preview };
}

export async function createForumImageReply(
  client: QDashConnection,
  params: ForumImageReplyParams,
  prepared: PreparedForumImageReply,
) {
  const uploaded = [];
  for (const image of prepared.images) {
    const result = await client.uploadForumImage(image.blob, image.filename);
    uploaded.push({ ...image, url: result.url });
  }
  const content = forumImageReplyContent(prepared.title, uploaded, params.interpretation);
  const parent = prepared.parent;
  const request = {
    category: parent.category || "other",
    title: null,
    content,
    content_blocks: [],
    parent_id: params.parentPostId,
    chip_id: parent.chip_id || undefined,
    target_type: parent.target_type || undefined,
    target_id: parent.target_id || undefined,
    cooldown_id: parent.cooldown_id || undefined,
    status: parent.status || "open",
  };
  const reply = await client.createForumPost(request as never);
  return {
    reply,
    content,
    images: uploaded.map(({ blob: _blob, ...image }) => image),
  };
}

export async function buildForumEvidenceReply(client: QDashConnection, params: ForumEvidenceReplyParams) {
  const [parent, task] = await Promise.all([
    client.getForumPost(params.parentPostId),
    client.getTaskResult(params.taskId),
  ]);
  const taskName = task.task_name || "task";
  const qid = task.qid || undefined;
  const target = qid ? `Q${qid}` : "target";
  const executionId = task.execution_id || undefined;
  const message = task.message ?? "";
  const chipId = task.chip_id || parent.chip_id || undefined;
  const category = parent.category || "qubit";
  const targetType = parent.target_type || (qid ? "qubit" : undefined);
  const targetId = parent.target_id || qid;
  const title = params.title ?? `${new Date().toISOString().slice(0, 10)} 追加観測: ${target} ${taskName}`;
  const taskUrl = qdashWebUrl(client, `/task-results/${encodeURIComponent(params.taskId)}`);
  const executionUrl = executionId ? qdashWebUrl(client, executionPagePath(executionId, chipId)) : undefined;
  const figures = params.includeFigures === false ? [] : taskFigurePaths(task, params.maxFigures ?? 2);
  const figureMarkdown = figures
    .map((path) => `![${filenameFromFigurePath(path)}](${figureApiUrl(path)})`)
    .join("\n\n");
  const history =
    params.includeHistory === false
      ? []
      : arrayFromPayload(
          await client.listTaskResults({
            chipId,
            taskName,
            qid,
            limit: params.historyLimit ?? 5,
          }),
        ).filter((item): item is Record<string, unknown> => Boolean(item) && typeof item === "object");
  const historyLines = history
    .filter((item) => firstString(item, ["task_id", "taskId"]) !== params.taskId)
    .slice(0, Math.max(0, (params.historyLimit ?? 5) - 1))
    .map((item) => {
      const historyTaskId = firstString(item, ["task_id", "taskId"]);
      const status = firstString(item, ["status"]) ?? "unknown";
      const start = firstString(item, ["start_at", "startAt"])?.slice(0, 16) ?? "time unknown";
      const msg = firstString(item, ["message"]);
      return historyTaskId
        ? `- ${start} ${status}: [${historyTaskId}](${qdashWebUrl(client, `/task-results/${encodeURIComponent(historyTaskId)}`)})${msg ? ` — ${msg}` : ""}`
        : undefined;
    })
    .filter((line): line is string => Boolean(line));
  const content = [
    `## ${title}`,
    "",
    `${target} の \`${taskName}\` から evidence を追加します。`,
    "",
    `- [task](${taskUrl})`,
    ...(executionUrl ? [`- [execution](${executionUrl})`] : []),
    ...(message ? [`- message: \`${message}\``] : []),
    ...(figures.length > 0 ? ["", figureMarkdown] : []),
    ...(historyLines.length > 0 ? ["", `### Recent ${taskName} history`, "", ...historyLines] : []),
    "",
    params.interpretation,
    "",
    "— 🤖 by pi-qdash",
  ].join("\n");
  // Keep content_blocks empty so QDash renders the markdown `content` directly.
  // The current forum UI reliably renders markdown links and images, while BlockNote
  // link inline objects can appear blank in some deployed versions.
  const request = {
    category,
    title: null,
    content,
    content_blocks: [],
    parent_id: params.parentPostId,
    chip_id: chipId,
    target_type: targetType,
    target_id: targetId,
    status: parent.status || "open",
  };
  return { request, preview: content, parent, task, figures };
}
