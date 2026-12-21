import React, { memo, useCallback, useEffect, useId, useRef, useState } from "react";
import {
  AlertTriangle,
  Bug,
  Check,
  CheckCircle2,
  CircleSlash,
  Copy,
  Download,
  ExternalLink,
  GitBranch,
  ImageIcon,
  LoaderCircle,
  Pencil,
  RotateCcw,
  Square,
  StepForward,
  ThumbsDown,
  ThumbsUp,
  XCircle,
} from "lucide-react";
import { ExpandablePlotlyChart } from "@/components/charts/ExpandablePlotlyChart";
import { ChatUiBlock } from "@/features/chat/ChatUiBlock";
import { ChatMarkdown } from "@/features/chat/ChatMarkdown";
import { ChatTraceSummary, LiveTrace, TurnActivity } from "@/features/chat/ChatTrace";
import { FigureStrip, figuresInSteps } from "@/features/chat/ChatFigures";
import {
  ApprovalCard,
  AskCard,
  EditProposalCard,
  type InteractionState,
} from "@/features/chat/ChatInteractionCards";
import { useOptionalChatDock } from "@/contexts/ChatDockContext";
import { editTargetCode } from "@/lib/agentEditTarget";
import { ImagePreviewDialog } from "@/components/ui/ImagePreviewDialog";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/Tooltip";
import { useToast } from "@/components/ui/Toast";
import { API_BASE_URL } from "@/lib/api/baseUrl";
import { copyText } from "@/lib/utils/clipboard";
import { BUG_REPORT_URL, buildChatErrorReport, classifyChatError } from "@/lib/chatErrorReport";
import {
  answerFileName,
  answerMarkdown,
  downloadText,
  hasAnswerMarkdown,
  writtenFiles,
  type WrittenFile,
} from "@/lib/chatDownloads";
import { answerStartIndex } from "@/lib/agentChat/agentChatStream";
import { parseBlocksContent, uiPayload } from "@/lib/agentChat/chatBlocks";
import { answerFeedback } from "@/hooks/useAgentChat";
import type {
  AnswerFeedback,
  BlocksResult,
  ChatMessage as AgentMessage,
  AgentBlocksResult,
  LiveTurn,
  TurnConnection,
} from "@/types/agentChat";

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

/** Plain text of an assistant message, for copying; a composed UI contributes its fallback text. */
export function messageText(content: string): string {
  const parsed = parseBlocksContent(content);
  if (!parsed) return content;
  return parsed.blocks
    .map((b) => {
      if (b.type === "text") return b.content;
      if (b.type === "ui") return typeof b.ui?.fallback === "string" ? b.ui.fallback : b.content;
      return null;
    })
    .filter((text): text is string => typeof text === "string" && text.length > 0)
    .join("\n\n");
}

function isErrorMessage(message: AgentMessage): boolean {
  return message.role === "assistant" && message.content.startsWith("Error: ");
}

// ---------------------------------------------------------------------------
// Small pieces
// ---------------------------------------------------------------------------

function ActionButton({
  label,
  hint,
  onClick,
  active,
  disabled = false,
  children,
}: {
  label: string;
  /** What the action does, shown under the label before the user clicks. */
  hint?: string;
  onClick: () => void;
  /** A toggle and whether it is on, e.g. the rating the user gave; unset for a plain action. */
  active?: boolean;
  disabled?: boolean;
  children: React.ReactNode;
}) {
  const hintId = useId();
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <button
          type="button"
          onClick={onClick}
          disabled={disabled}
          className={`btn btn-ghost btn-xs btn-square ${
            active ? "text-primary" : "text-base-content/45 hover:text-base-content"
          }`}
          aria-label={label}
          aria-pressed={active}
          aria-describedby={hint ? hintId : undefined}
        >
          {children}
        </button>
      </TooltipTrigger>
      <TooltipContent>
        {hint ? (
          <>
            <span className="block font-medium">{label}</span>
            <span className="block text-base-content/70">{hint}</span>
          </>
        ) : (
          label
        )}
      </TooltipContent>
      {hint && (
        // The description stays in the page for assistive technology while the tooltip is closed.
        <span id={hintId} className="sr-only">
          {hint}
        </span>
      )}
    </Tooltip>
  );
}

/** What branching does, shown before the user branches. */
const BRANCH_HINT =
  "Starts a new chat with this conversation up to this answer. It shares this chat's workspace " +
  "files as they are now, not as they were then, and only one of the two can answer at a time.";

/** One assistant turn: full-width text, no avatar, like ChatGPT and Claude. */
function AssistantRow({ className = "", children, ...rest }: React.HTMLAttributes<HTMLDivElement>) {
  return (
    <div className={`chat-assistant-row ${className}`} {...rest}>
      {children}
    </div>
  );
}

function CopyButton({ text }: { text: string }) {
  const toast = useToast();
  const [copied, setCopied] = useState(false);
  const copy = useCallback(() => {
    copyText(text).then(
      () => {
        setCopied(true);
        setTimeout(() => setCopied(false), 1500);
      },
      () => {
        setCopied(false);
        toast.error("Failed to copy to clipboard");
      },
    );
  }, [text, toast]);
  return (
    <ActionButton label={copied ? "Copied" : "Copy"} onClick={copy}>
      {copied ? <Check className="w-3.5 h-3.5 text-success" /> : <Copy className="w-3.5 h-3.5" />}
    </ActionButton>
  );
}

function AssessmentBadge({ assessment }: { assessment: string | null }) {
  const styles = {
    good: {
      cls: "bg-success/10 text-success border-success/20",
      Icon: CheckCircle2,
      label: "Good",
    },
    warning: {
      cls: "bg-warning/10 text-warning border-warning/20",
      Icon: AlertTriangle,
      label: "Warning",
    },
    bad: { cls: "bg-error/10 text-error border-error/20", Icon: XCircle, label: "Bad" },
  } as const;
  const style = assessment ? styles[assessment as keyof typeof styles] : undefined;
  if (!style) return null;
  const { cls, Icon, label } = style;
  return (
    <span
      className={`inline-flex items-center gap-1.5 text-xs font-medium px-2.5 py-1 rounded-full border ${cls}`}
    >
      <Icon className="w-3.5 h-3.5" />
      {label}
    </span>
  );
}

function ImageSentBadge({ imagesSent }: { imagesSent: BlocksResult["images_sent"] }) {
  const [previewSrc, setPreviewSrc] = useState<string | null>(null);

  if (!imagesSent) return null;
  const { experiment_figure, experiment_figure_paths, expected_images, task_name } = imagesSent;
  if (!experiment_figure && expected_images.length === 0) return null;

  const parts: string[] = [];
  if (experiment_figure) parts.push("実験結果画像");
  if (expected_images.length > 0) parts.push(`参照画像${expected_images.length}枚`);

  const sources = [
    ...(experiment_figure
      ? experiment_figure_paths.map((fp) => ({
          key: fp,
          alt: "実験結果",
          src: `${API_BASE_URL}/executions/figure?path=${encodeURIComponent(fp)}`,
        }))
      : []),
    ...expected_images.map((img) => ({
      key: `expected-${img.index}`,
      alt: img.alt_text,
      src: `${API_BASE_URL}/agent/expected-image?task_name=${encodeURIComponent(task_name)}&index=${img.index}`,
    })),
  ];

  return (
    <div className="mb-2">
      <div className="flex items-center gap-1.5 text-xs text-base-content/50 mb-2">
        <ImageIcon className="w-3.5 h-3.5" />
        <span>{parts.join(" + ")}を送信</span>
      </div>
      <div className="flex gap-2 overflow-x-auto pb-1">
        {sources.map(({ key, alt, src }) => (
          <button
            key={key}
            type="button"
            onClick={() => setPreviewSrc(src)}
            className="flex-shrink-0 rounded-lg border border-base-300 overflow-hidden hover:border-primary/50 transition-colors cursor-pointer"
          >
            <img
              src={src}
              alt={alt}
              className="h-16 w-auto object-contain bg-base-200"
              loading="lazy"
            />
          </button>
        ))}
      </div>
      <ImagePreviewDialog src={previewSrc} onClose={() => setPreviewSrc(null)} />
    </div>
  );
}

/**
 * Downloads of what the answer's `write` calls wrote, from the content the chat
 * holds. Labeled as the original write: the workspace file may have changed since.
 */
function WrittenFiles({ files }: { files: WrittenFile[] }) {
  return (
    <div role="group" aria-label="Files written in this answer" className="mt-2">
      <p className="mb-1 text-xs text-base-content/50">
        Original write content from this answer. Later changes to these files are not included.
      </p>
      <div className="flex flex-wrap gap-1">
        {files.map((file) => (
          <button
            key={file.path}
            type="button"
            className="btn btn-ghost btn-sm"
            title={file.path}
            aria-label={`Download original write content of ${file.path}`}
            onClick={() => downloadText(file.fileName, file.content)}
          >
            <Download data-icon="inline-start" aria-hidden="true" />
            <span className="max-w-60 truncate font-mono">{file.fileName}</span>
          </button>
        ))}
      </div>
    </div>
  );
}

/**
 * Whether an answer's work is history behind it: the answer ended and has text of
 * its own, apart from the updates in its work. Partial text of an answer that was
 * stopped, cut off, or still runs is not an answer to fold the work behind.
 */
function workIsHistory(blocks: AgentBlocksResult): boolean {
  if (blocks.in_progress || blocks.stopped || blocks.interrupted) return false;
  return blocks.blocks.some((b) => b.type === "text" && Boolean(b.content?.trim()));
}

function BlocksContent({
  blocks,
  interaction,
  finishedHere = false,
  onOpenUi,
  openUiIndex = null,
}: {
  blocks: AgentBlocksResult;
  interaction: InteractionState;
  /** The answer of a turn this view streamed, now ended. */
  finishedHere?: boolean;
  /** Opens (or closes) the answer's composed UI at this block index in the artifact panel. */
  onOpenUi?: (blockIndex: number) => void;
  /** The block index of this answer the artifact panel shows, if any. */
  openUiIndex?: number | null;
}) {
  const figures = blocks.trace ? figuresInSteps(blocks.trace.steps) : [];
  const files = writtenFiles(blocks.trace?.steps);
  // Preview only the proposal's target; the dock checks again when applying it.
  const dock = useOptionalChatDock();
  const state: InteractionState = dock?.canApplyCode
    ? {
        ...interaction,
        applyCode: dock.applyCode,
        currentCode: (edit) => editTargetCode(edit, dock.currentPage()),
      }
    : interaction;
  return (
    <>
      {blocks.trace && (
        // With an answer of its own, the work and its updates are history behind it.
        <ChatTraceSummary
          trace={blocks.trace}
          foldable={workIsHistory(blocks)}
          finishedHere={finishedHere}
        />
      )}
      {figures.length > 0 && <FigureStrip paths={figures} className="mb-3" />}
      <ImageSentBadge imagesSent={blocks.images_sent} />
      {blocks.assessment && (
        <div className="mb-2">
          <AssessmentBadge assessment={blocks.assessment} />
        </div>
      )}
      {blocks.blocks.map((block, i) => {
        if (block.type === "text" && block.content) {
          return <ChatMarkdown key={i}>{block.content}</ChatMarkdown>;
        }
        if (block.type === "ask" && block.ask) {
          return <AskCard key={i} ask={block.ask} state={interaction} />;
        }
        if (block.type === "approval" && block.approval) {
          return <ApprovalCard key={i} approval={block.approval} state={interaction} />;
        }
        if (block.type === "edit" && block.edit) {
          return <EditProposalCard key={i} edit={block.edit} state={state} />;
        }
        if (block.type === "ui") {
          return (
            <ChatUiBlock
              key={i}
              ui={uiPayload(block)}
              onOpenInPanel={onOpenUi && (() => onOpenUi(i))}
              openInPanel={openUiIndex === i}
            />
          );
        }
        if (block.type === "chart" && block.chart) {
          return (
            <div
              key={i}
              className="my-3 rounded-[var(--radius-box)] border border-base-300/60 overflow-hidden"
            >
              <ExpandablePlotlyChart
                data={block.chart.data as Record<string, unknown>[]}
                layout={block.chart.layout as Record<string, unknown>}
              />
            </div>
          );
        }
        return null;
      })}
      {files.length > 0 && <WrittenFiles files={files} />}
      {blocks.stopped && (
        <div className="mt-2 inline-flex items-center gap-1.5 text-xs text-base-content/45">
          <Square className="w-3 h-3" />
          Stopped
        </div>
      )}
      {blocks.in_progress && !blocks.stopped && (
        <div className="mt-2 inline-flex items-center gap-1.5 text-xs text-base-content/45">
          <LoaderCircle className="w-3 h-3" />
          Answer in progress, saved by the server
        </div>
      )}
      {blocks.interrupted && !blocks.stopped && (
        <div className="mt-2 inline-flex items-center gap-1.5 text-xs text-base-content/45">
          <CircleSlash className="w-3 h-3" />
          Interrupted before it ended
        </div>
      )}
    </>
  );
}

// ---------------------------------------------------------------------------
// Messages
// ---------------------------------------------------------------------------

export const UserMessage = memo(function UserMessage({
  message,
  canEdit,
  onEdit,
}: {
  message: AgentMessage;
  /** Nothing is streaming, so the message can be edited and resent. */
  canEdit: boolean;
  onEdit: (text: string) => void;
}) {
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(message.content);
  const textareaRef = useRef<HTMLTextAreaElement>(null);

  const startEdit = useCallback(() => {
    setDraft(message.content);
    setEditing(true);
  }, [message.content]);

  const cancelEdit = useCallback(() => setEditing(false), []);

  const submitEdit = useCallback(() => {
    const trimmed = draft.trim();
    if (!trimmed) return;
    setEditing(false);
    if (trimmed !== message.content) onEdit(trimmed);
  }, [draft, message.content, onEdit]);

  useEffect(() => {
    if (!editing) return;
    const el = textareaRef.current;
    if (!el) return;
    el.focus();
    el.setSelectionRange(el.value.length, el.value.length);
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, 320)}px`;
  }, [editing, draft]);

  if (editing) {
    return (
      <div className="chat-user-edit animate-fade-in-up">
        <textarea
          ref={textareaRef}
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          onKeyDown={(e) => {
            if (e.nativeEvent.isComposing) return;
            if (e.key === "Escape") {
              e.preventDefault();
              cancelEdit();
            } else if (e.key === "Enter" && !e.shiftKey) {
              e.preventDefault();
              submitEdit();
            }
          }}
          rows={1}
          aria-label="Edit message"
          className="w-full resize-none bg-transparent border-none outline-none focus:ring-0 text-sm leading-6"
        />
        <div className="flex items-center justify-end gap-2 mt-2">
          <button type="button" onClick={cancelEdit} className="btn btn-ghost btn-sm">
            Cancel
          </button>
          <button
            type="button"
            onClick={submitEdit}
            disabled={!draft.trim()}
            className="btn btn-primary btn-sm"
          >
            Send
          </button>
        </div>
      </div>
    );
  }

  return (
    <div className="group flex flex-col items-end gap-1 animate-fade-in-up">
      {message.attachments?.length ? (
        <div className="flex flex-wrap justify-end gap-1.5 max-w-[85%]">
          {message.attachments.map((src, i) => (
            <img
              key={i}
              src={src}
              alt={`Attached figure ${i + 1}`}
              className="h-24 max-w-[200px] rounded-[var(--radius-box)] object-contain border border-base-300 bg-base-200"
            />
          ))}
        </div>
      ) : (
        message.attachedImage && (
          <span className="inline-flex items-center gap-1 text-xs text-base-content/45">
            <ImageIcon className="w-3 h-3" />
            Figures attached
          </span>
        )
      )}
      <div className="chat-bubble-user-soft rounded-3xl px-4 py-2.5 max-w-[85%] text-sm leading-relaxed whitespace-pre-wrap break-words">
        {message.content}
      </div>
      {message.steer?.placement === "approximate" && (
        <span className="text-xs text-base-content/55">
          Sent while the answer above was written; it read this during or after that answer
        </span>
      )}
      <div className="flex items-center gap-0.5 opacity-0 group-hover:opacity-100 focus-within:opacity-100 transition-opacity">
        <CopyButton text={message.content} />
        {canEdit && (
          <ActionButton label="Edit message" onClick={startEdit}>
            <Pencil className="w-3.5 h-3.5" />
          </ActionButton>
        )}
      </div>
    </div>
  );
});

/**
 * A bug-report draft for the last answer that ended with an application error. The user
 * reads and copies it and opens the repository's bug form themselves; nothing is sent.
 */
function ChatErrorReport({ error }: { error: string }) {
  const toast = useToast();
  const [open, setOpen] = useState(false);
  const draftId = useId();
  const draft = open
    ? buildChatErrorReport({ message: error, path: window.location.pathname })
    : "";
  const copy = () =>
    copyText(draft).then(
      () => toast.success("Report draft copied"),
      () => toast.error("Failed to copy to clipboard"),
    );
  return (
    <div className="flex w-full flex-col gap-2">
      <button
        type="button"
        onClick={() => setOpen((value) => !value)}
        className="btn btn-ghost btn-sm self-start"
        aria-expanded={open}
        aria-controls={draftId}
      >
        <Bug data-icon="inline-start" />
        Report this error
      </button>
      {open && (
        <div id={draftId} className="flex flex-col gap-2">
          <p className="text-xs text-base-content/60">
            This looks like an application fault. Review the draft, remove anything private, and
            post it yourself; QDash does not file issues.
          </p>
          <textarea
            readOnly
            value={draft}
            aria-label="Bug report draft"
            className="textarea textarea-sm h-48 w-full font-mono"
          />
          <div className="flex flex-wrap gap-1">
            <button type="button" onClick={copy} className="btn btn-ghost btn-sm">
              <Copy data-icon="inline-start" />
              Copy draft
            </button>
            <a
              href={BUG_REPORT_URL}
              target="_blank"
              rel="noopener noreferrer"
              className="btn btn-ghost btn-sm"
            >
              Open the GitHub bug form
              <ExternalLink data-icon="inline-end" />
            </a>
          </div>
        </div>
      )}
    </div>
  );
}

export const AssistantMessage = memo(function AssistantMessage({
  message,
  isLast,
  canRetry,
  onRetry,
  answer,
  onAnswer,
  onDecide,
  onOther,
  onRate,
  canContinue = false,
  onContinue,
  canBranch = false,
  branching = false,
  onBranch,
  finishedHere = false,
  onOpenUi,
  openUiIndex = null,
}: {
  message: AgentMessage;
  isLast: boolean;
  /** Opens (or closes) one of this answer's composed UIs in the artifact panel. */
  onOpenUi?: (blockIndex: number) => void;
  /** The block index of this answer the artifact panel shows, if any. */
  openUiIndex?: number | null;
  /** The answer of a turn this view streamed, now ended, rather than one loaded with the chat. */
  finishedHere?: boolean;
  canRetry: boolean;
  onRetry: () => void;
  /** The answer stopped or failed and can go on from where it ended, without a new message. */
  canContinue?: boolean;
  onContinue?: () => void;
  /** A new chat can start from this answer: it is complete, saved with its runtime entry, and nothing runs. */
  canBranch?: boolean;
  /** A branch from this answer is being created. */
  branching?: boolean;
  onBranch?: () => void;
  /** The user message that follows this answer, if any. */
  answer?: string;
  onAnswer: InteractionState["onAnswer"];
  onDecide: InteractionState["onDecide"];
  onOther: InteractionState["onOther"];
  onRate: (feedback: AnswerFeedback) => void;
}) {
  if (isErrorMessage(message)) {
    return (
      <AssistantRow className="animate-fade-in-up">
        <div className="flex items-start gap-2 text-sm text-error bg-error/5 rounded-[var(--radius-box)] px-4 py-3 border border-error/20">
          <XCircle className="w-4 h-4 flex-shrink-0 mt-0.5" />
          <span className="break-words min-w-0">{message.content.slice("Error: ".length)}</span>
        </div>
        <div className="flex flex-wrap items-center gap-1 mt-2">
          {isLast && canContinue && onContinue && (
            <button
              type="button"
              onClick={onContinue}
              className="btn btn-ghost btn-sm"
              title="Go on from where the answer ended, without sending your message again"
            >
              <StepForward data-icon="inline-start" />
              Continue
            </button>
          )}
          {isLast && canRetry && (
            <button type="button" onClick={onRetry} className="btn btn-ghost btn-sm">
              <RotateCcw data-icon="inline-start" />
              Retry
            </button>
          )}
          {/* Only the latest error, and only one that looks like a fault, offers a report. */}
          {isLast && classifyChatError(message.content.slice("Error: ".length)).reportable && (
            <ChatErrorReport error={message.content.slice("Error: ".length)} />
          )}
        </div>
      </AssistantRow>
    );
  }

  const blocks = parseBlocksContent(message.content);
  const feedback = answerFeedback(message);
  return (
    <AssistantRow className="group">
      {blocks ? (
        <BlocksContent
          blocks={blocks}
          interaction={{ active: isLast && canRetry, answer, onAnswer, onDecide, onOther }}
          finishedHere={finishedHere}
          onOpenUi={onOpenUi}
          openUiIndex={openUiIndex}
        />
      ) : (
        <ChatMarkdown>{message.content}</ChatMarkdown>
      )}
      <div
        className={`mt-1.5 -ml-1.5 flex items-center gap-0.5 transition-opacity ${
          isLast || feedback || branching
            ? "opacity-100"
            : "opacity-0 group-hover:opacity-100 focus-within:opacity-100"
        }`}
      >
        <CopyButton text={messageText(message.content)} />
        {!blocks?.in_progress && !blocks?.stopped && hasAnswerMarkdown(message.content) && (
          <ActionButton
            label="Save as Markdown"
            onClick={() =>
              downloadText(answerFileName(message.content), answerMarkdown(message.content))
            }
          >
            <Download className="w-3.5 h-3.5" />
          </ActionButton>
        )}
        <ActionButton
          label={feedback === "up" ? "Rated helpful" : "Helpful"}
          active={feedback === "up"}
          onClick={() => onRate("up")}
        >
          <ThumbsUp className="w-3.5 h-3.5" />
        </ActionButton>
        <ActionButton
          label={feedback === "down" ? "Rated not helpful" : "Not helpful"}
          active={feedback === "down"}
          onClick={() => onRate("down")}
        >
          <ThumbsDown className="w-3.5 h-3.5" />
        </ActionButton>
        {isLast && canContinue && onContinue && (
          <ActionButton label="Continue" onClick={onContinue}>
            <StepForward className="w-3.5 h-3.5" />
          </ActionButton>
        )}
        {onBranch && (canBranch || branching) && (
          <ActionButton
            label={branching ? "Creating branch" : "Branch from here"}
            hint={BRANCH_HINT}
            onClick={onBranch}
            disabled={branching}
          >
            {branching ? (
              <span className="loading loading-spinner loading-xs" aria-hidden="true" />
            ) : (
              <GitBranch className="w-3.5 h-3.5" />
            )}
          </ActionButton>
        )}
        {isLast && canRetry && (
          <ActionButton label="Regenerate" onClick={onRetry}>
            <RotateCcw className="w-3.5 h-3.5" />
          </ActionButton>
        )}
      </div>
    </AssistantRow>
  );
});

/** The answer that is still streaming. */
export function LiveAssistantMessage({
  turn,
  statusMessage,
  connection = null,
}: {
  turn: LiveTurn;
  statusMessage: string | null;
  /** The stream's health, shown apart from what the turn does. */
  connection?: TurnConnection | null;
}) {
  const split = answerStartIndex(turn.steps);
  const work = turn.steps.slice(0, split);
  const answer = turn.steps
    .slice(split)
    .map((s) => (s.kind === "text" ? s.text : ""))
    .join("");
  const busy = turn.steps.some(
    (s) =>
      (s.kind === "tool" && (s.status === "running" || s.status === "drafting")) ||
      (s.kind === "thinking" && s.endedAt === undefined),
  );
  const idle = !answer && !busy;
  const figures = answer ? figuresInSteps(work) : [];

  return (
    // The activity footer is the live region; the streaming text itself is not announced.
    <AssistantRow className="animate-fade-in-up" aria-busy="true">
      <LiveTrace steps={work} figuresOutside={figures.length > 0} />
      {figures.length > 0 && <FigureStrip paths={figures} className="mb-3" />}
      {turn.blocks?.map((block, i) =>
        block.type === "ui" ? (
          <ChatUiBlock key={i} ui={block.ui} />
        ) : block.content ? (
          <ChatMarkdown key={i}>{block.content}</ChatMarkdown>
        ) : null,
      )}
      {answer && <ChatMarkdown streaming>{answer}</ChatMarkdown>}
      {/* Drawn only when no trace row already shows the activity; always announced. */}
      <TurnActivity
        steps={turn.steps}
        startedAt={turn.startedAt}
        statusMessage={statusMessage}
        connection={connection}
        className={`h-7 gap-2.5 ${idle ? "text-sm" : "mt-1"}`}
      />
    </AssistantRow>
  );
}
