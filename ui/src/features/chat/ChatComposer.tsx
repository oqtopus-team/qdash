import { AppLink } from "@/components/ui/AppLink";

import React, {
  forwardRef,
  useCallback,
  useEffect,
  useId,
  useImperativeHandle,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import {
  ArrowUp,
  Check,
  ChevronDown,
  CornerDownRight,
  Cpu,
  Paperclip,
  Square,
  X,
  Brain,
  UserCog,
} from "lucide-react";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuTrigger,
} from "@/components/ui/DropdownMenu";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/Tooltip";
import {
  ACCEPT_ATTRIBUTE,
  MAX_ATTACHMENTS,
  acceptedImageFiles,
  pastedImageFiles,
  type StagedAttachment,
} from "@/lib/chatAttachments";
import {
  isAlwaysThinkingModel,
  supportedThinkingChoice,
  thinkingChoiceDescription,
  thinkingChoicesFor,
  type ChatThinkingChoice,
  type ChatThinkingLevel,
} from "@/lib/agentChat/chatThinking";
import { applySkill, matchSkills, skillToken, type ChatSkill } from "@/lib/chatSkills";
import { withQuote } from "@/lib/chatQuote";
import { SkillSlashMenu, skillOptionId } from "@/features/chat/SkillSlashMenu";
import type { ModelOption } from "@/lib/agentChat/agentModels";
import type { ChatModelListStatus } from "@/hooks/useChatModelSelection";

const MAX_HEIGHT_PX = 240;
const NO_SKILLS: readonly ChatSkill[] = [];

/** The thinking menu's button text: the choice, with what Auto resolves to. */
export function thinkingLabel(
  choice: ChatThinkingChoice,
  modelDefault: ChatThinkingLevel | null,
  compact = false,
): string {
  if (choice === "auto") {
    if (compact) return modelDefault ? `Auto · ${modelDefault}` : "Auto";
    return modelDefault ? `Thinking: Auto (${modelDefault})` : "Thinking: Auto";
  }
  const label = choice.charAt(0).toUpperCase() + choice.slice(1);
  return compact ? label : `Thinking: ${label}`;
}

interface ChatComposerProps {
  value: string;
  onChange: (value: string) => void;
  onSubmit: () => void;
  onStop: () => void;
  isStreaming: boolean;
  disabled?: boolean;
  /** Nothing can be sent now (a compaction holds the chat), though the text stays editable. */
  sendBlocked?: boolean;
  placeholder?: string;
  modelOptions: ModelOption[];
  selectedModelKey: string;
  onModelChange: (key: string) => void;
  /** Whether the configured model list has loaded; switching waits for it. */
  modelStatus?: ChatModelListStatus;
  /** How much the model thinks before answering; omitted on surfaces without the menu. */
  thinkingChoice?: ChatThinkingChoice;
  /** What "Auto" amounts to for the selected model. */
  thinkingModelDefault?: ChatThinkingLevel | null;
  onThinkingChange?: (choice: ChatThinkingChoice) => void;
  /** The user's own instructions apply to this chat; shows a link to edit them. */
  instructionsActive?: boolean;
  /** Figures staged for the next message; omit to hide attachments entirely. */
  attachments?: StagedAttachment[];
  isStaging?: boolean;
  attachmentNotice?: string;
  /** Files picked, pasted, or dropped; the owner stages them. */
  onAttach?: (files: File[]) => void;
  onRemoveAttachment?: (id: string) => void;
  /** Why the text is not kept as a draft, when it is not. */
  draftNotice?: string;
  /** Narrow surfaces: smaller type and a shorter model label. */
  compact?: boolean;
  /**
   * While an answer streams, a message can still be sent: the answer reads it after its
   * current step (`onSubmit` is called as usual). Figures cannot go with it.
   */
  steerable?: boolean;
  /**
   * Skills the runtime has loaded. Typing `/` at the start of a message or after a space
   * offers them; picking one starts the message with `/skill:<name> ` for the user to add
   * arguments.
   */
  skills?: readonly ChatSkill[];
}

export interface ChatComposerHandle {
  focus: () => void;
  /** Add a Markdown blockquote after the text and focus the field below it. */
  appendQuote: (quote: string) => void;
}

export const ChatComposer = forwardRef<ChatComposerHandle, ChatComposerProps>(function ChatComposer(
  {
    value,
    onChange,
    onSubmit,
    onStop,
    isStreaming,
    disabled = false,
    sendBlocked = false,
    placeholder = "Ask a question",
    modelOptions,
    selectedModelKey,
    onModelChange,
    modelStatus = "ready",
    thinkingChoice,
    thinkingModelDefault,
    onThinkingChange,
    instructionsActive = false,
    attachments,
    isStaging = false,
    attachmentNotice,
    onAttach,
    onRemoveAttachment,
    draftNotice,
    compact = false,
    steerable = false,
    skills = NO_SKILLS,
  },
  ref,
) {
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const [dragging, setDragging] = useState(false);
  const [notice, setNotice] = useState("");
  // Where the caret is in the text it was read from; text set from outside puts it at the end.
  const [caret, setCaret] = useState({ value, at: value.length });
  const caretAt = caret.value === value ? caret.at : value.length;
  // Where to put the caret once text set here renders.
  const pendingCaret = useRef<number | null>(null);

  const replaceText = useCallback(
    (next: string, at: number) => {
      pendingCaret.current = at;
      setCaret({ value: next, at });
      onChange(next);
      textareaRef.current?.focus();
    },
    [onChange],
  );

  const syncCaret = useCallback((e: React.SyntheticEvent<HTMLTextAreaElement>) => {
    const { value: text, selectionStart: at } = e.currentTarget;
    setCaret((prev) => (prev.value === text && prev.at === at ? prev : { value: text, at }));
  }, []);

  useLayoutEffect(() => {
    const el = textareaRef.current;
    const at = pendingCaret.current;
    if (!el || at === null || el.value !== value) return;
    pendingCaret.current = null;
    el.setSelectionRange(at, at);
  }, [value]);

  useImperativeHandle(
    ref,
    () => ({
      focus: () => textareaRef.current?.focus(),
      appendQuote: (quote: string) => {
        const next = withQuote(value, quote);
        replaceText(next, next.length);
      },
    }),
    [replaceText, value],
  );

  // Grow with the content up to MAX_HEIGHT_PX, then scroll.
  const fitHeight = useCallback(() => {
    const el = textareaRef.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, MAX_HEIGHT_PX)}px`;
  }, []);

  useEffect(fitHeight, [value, fitHeight]);

  // The height depends on the width too: the docked sidebar mounts the composer while
  // it slides open from zero width, where even the placeholder wraps to the height cap.
  // Measure again whenever the width settles somewhere new.
  useEffect(() => {
    const el = textareaRef.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    let width = el.clientWidth;
    const observer = new ResizeObserver(() => {
      if (el.clientWidth === width) return;
      width = el.clientWidth;
      fitHeight();
    });
    observer.observe(el);
    return () => observer.disconnect();
  }, [fitHeight]);

  const canAttach = Boolean(onAttach) && !isStreaming && !disabled;
  const attachmentsFull = (attachments?.length ?? 0) >= MAX_ATTACHMENTS;
  const hasText = value.trim().length > 0;
  const canSteer = isStreaming && steerable && hasText && !disabled && !(attachments?.length ?? 0);
  const canSend =
    !sendBlocked && ((hasText && !isStreaming && !disabled && !isStaging) || canSteer);

  // The skill menu: open while the caret is in a `/command` in a focused, idle composer.
  // A steer is read as plain text, so the menu stays closed while an answer streams.
  const skillListId = useId();
  const [focused, setFocused] = useState(false);
  // Escape closes the menu for the text it was pressed on; typing reopens it.
  const [dismissedValue, setDismissedValue] = useState<string | null>(null);
  const [active, setActive] = useState({ query: "", index: 0 });
  const token = skills.length && !isStreaming && !disabled ? skillToken(value, caretAt) : null;
  const query = token?.query ?? null;
  const skillMatches = useMemo(
    () => (query === null ? [] : matchSkills(skills, query)),
    [query, skills],
  );
  const skillMenuOpen = focused && skillMatches.length > 0 && dismissedValue !== value;
  // A new query starts at the top match.
  const activeIndex = active.query === query ? Math.min(active.index, skillMatches.length - 1) : 0;
  const activeOptionId = skillOptionId(skillListId, activeIndex);

  useEffect(() => {
    if (!skillMenuOpen) return;
    document.getElementById(activeOptionId)?.scrollIntoView?.({ block: "nearest" });
  }, [activeOptionId, skillMenuOpen]);

  const selectSkill = useCallback(
    (skill: ChatSkill) => {
      // Inserted, not sent: the user adds arguments and sends as usual.
      if (!token) return;
      const next = applySkill(value, token, skill.name);
      replaceText(next.value, next.caret);
    },
    [replaceText, token, value],
  );

  const handleKeyDown = useCallback(
    (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
      if (e.nativeEvent.isComposing) return;
      if (skillMenuOpen) {
        const count = skillMatches.length;
        if (e.key === "ArrowDown" || e.key === "ArrowUp") {
          e.preventDefault();
          const step = e.key === "ArrowDown" ? 1 : -1;
          setActive({ query: query ?? "", index: (activeIndex + step + count) % count });
          return;
        }
        if ((e.key === "Enter" && !e.shiftKey) || e.key === "Tab") {
          e.preventDefault();
          selectSkill(skillMatches[activeIndex]);
          return;
        }
        if (e.key === "Escape") {
          e.preventDefault();
          setDismissedValue(value);
          return;
        }
      }
      if (e.key === "Enter" && !e.shiftKey) {
        e.preventDefault();
        if (canSend) onSubmit();
      }
    },
    [activeIndex, canSend, onSubmit, query, selectSkill, skillMatches, skillMenuOpen, value],
  );

  // Screenshots pasted from the clipboard arrive as files; text pastes as usual.
  const handlePaste = useCallback(
    (e: React.ClipboardEvent<HTMLTextAreaElement>) => {
      if (!canAttach) return;
      const files = pastedImageFiles(e.clipboardData);
      if (files.length === 0) return;
      e.preventDefault();
      setNotice("");
      onAttach?.(files);
    },
    [canAttach, onAttach],
  );

  const handleDrop = useCallback(
    (e: React.DragEvent<HTMLFormElement>) => {
      e.preventDefault();
      setDragging(false);
      if (!e.dataTransfer.files.length) return;
      if (!canAttach) {
        setNotice("Images cannot be attached while this chat is busy.");
        return;
      }
      const files = acceptedImageFiles(e.dataTransfer.files);
      setNotice(
        files.length < e.dataTransfer.files.length
          ? "Only PNG and JPEG images can be attached."
          : "",
      );
      if (files.length) onAttach?.(files);
    },
    [canAttach, onAttach],
  );

  const handleFilesPicked = useCallback(
    (e: React.ChangeEvent<HTMLInputElement>) => {
      const files = acceptedImageFiles(e.target.files);
      // Reset so picking the same file again fires a change event.
      e.target.value = "";
      setNotice("");
      if (canAttach && files.length) onAttach?.(files);
    },
    [canAttach, onAttach],
  );

  const selected = modelOptions.find((o) => o.key === selectedModelKey) ?? modelOptions[0];
  const selectedIdentity = selected?.resolvedModel ?? selected?.model;
  const alwaysThinking = isAlwaysThinkingModel(selectedIdentity?.name);
  const displayedThinking =
    thinkingChoice && supportedThinkingChoice(thinkingChoice, alwaysThinking);
  const thinkingChoices = thinkingChoicesFor(alwaysThinking);

  return (
    <form
      className={`chat-composer @container ${dragging ? "ring-2 ring-primary/40" : ""}`}
      onSubmit={(e) => {
        e.preventDefault();
        if (canSend) onSubmit();
      }}
      onDragOver={(e) => {
        e.preventDefault();
        setDragging(canAttach);
      }}
      onDragLeave={() => setDragging(false)}
      onDrop={handleDrop}
    >
      {(notice || attachmentNotice) && (
        <p role="alert" className="text-xs text-error px-1 pb-2">
          {notice || attachmentNotice}
        </p>
      )}
      {draftNotice && (
        <p role="status" className="text-xs text-base-content/60 px-1 pb-2">
          {draftNotice}
        </p>
      )}
      {isStaging && (
        <p role="status" className="text-xs text-base-content/60 px-1 pb-2">
          Preparing images…
        </p>
      )}
      {attachments && attachments.length > 0 && (
        <div className="flex flex-wrap gap-2 px-1 pb-2" aria-label="Attached figures">
          {attachments.map((attachment) => (
            <div key={attachment.id} className="relative group/thumb">
              <img
                src={attachment.previewUrl}
                alt={attachment.name}
                title={attachment.name}
                className="h-16 w-16 rounded-lg object-cover border border-base-300 bg-base-200"
              />
              {onRemoveAttachment && (
                <button
                  type="button"
                  onClick={() => onRemoveAttachment(attachment.id)}
                  className="absolute -top-1.5 -right-1.5 btn btn-circle btn-xs bg-base-content text-base-100 border-none opacity-0 group-hover/thumb:opacity-100 focus:opacity-100"
                  aria-label={`Remove ${attachment.name}`}
                >
                  <X className="w-3 h-3" />
                </button>
              )}
            </div>
          ))}
        </div>
      )}
      <div className="relative">
        {skillMenuOpen && (
          <SkillSlashMenu
            id={skillListId}
            skills={skillMatches}
            activeIndex={activeIndex}
            onActivate={(index) => setActive({ query: query ?? "", index })}
            onPick={selectSkill}
          />
        )}
        <textarea
          ref={textareaRef}
          value={value}
          disabled={disabled}
          onChange={(e) => {
            setCaret({ value: e.target.value, at: e.target.selectionStart });
            onChange(e.target.value);
          }}
          // The caret also moves with arrow keys and clicks, which change no text.
          onSelect={syncCaret}
          onKeyUp={syncCaret}
          onClick={syncCaret}
          onKeyDown={handleKeyDown}
          onPaste={handlePaste}
          onFocus={() => setFocused(true)}
          onBlur={() => setFocused(false)}
          placeholder={
            isStreaming && steerable ? "Add a note; it is read after the current step" : placeholder
          }
          rows={1}
          aria-label="Message"
          {...(skills.length
            ? {
                role: "combobox",
                "aria-autocomplete": "list" as const,
                "aria-expanded": skillMenuOpen,
                "aria-controls": skillMenuOpen ? skillListId : undefined,
                "aria-activedescendant": skillMenuOpen ? activeOptionId : undefined,
              }
            : {})}
          className="w-full max-h-[40dvh] resize-none bg-transparent border-none outline-none focus:ring-0 leading-6 px-1 pt-1 text-base sm:text-sm placeholder:text-base-content/35"
        />
      </div>
      <div className="flex items-center gap-2 pt-1">
        {/* The selectors share the room left of the send controls and truncate there,
            so a narrow composer never pushes them past its edge. */}
        <div
          role="group"
          aria-label="Message options"
          className="flex min-w-0 flex-1 items-center gap-1 @md:gap-2"
        >
          {onAttach && (
            <>
              <input
                ref={fileInputRef}
                type="file"
                accept={ACCEPT_ATTRIBUTE}
                multiple
                hidden
                onChange={handleFilesPicked}
              />
              <Tooltip>
                <TooltipTrigger asChild>
                  <button
                    type="button"
                    disabled={!canAttach || attachmentsFull}
                    onClick={() => fileInputRef.current?.click()}
                    className="btn btn-ghost btn-sm btn-circle shrink-0 text-base-content/60"
                    aria-label="Attach a figure"
                  >
                    <Paperclip className="w-3.5 h-3.5" />
                  </button>
                </TooltipTrigger>
                <TooltipContent>
                  {attachmentsFull
                    ? `Up to ${MAX_ATTACHMENTS} figures per message`
                    : "Attach a figure (PNG/JPEG, or paste a screenshot)"}
                </TooltipContent>
              </Tooltip>
            </>
          )}
          {selected && (
            <ModelControl
              options={modelOptions}
              selected={selected}
              status={modelStatus}
              onChange={onModelChange}
              disabled={isStreaming || disabled}
              compact={compact}
            />
          )}
          {thinkingChoice && onThinkingChange && (
            <DropdownMenu>
              <DropdownMenuTrigger asChild>
                <button
                  type="button"
                  disabled={isStreaming || disabled}
                  className="btn btn-ghost btn-sm min-w-0 max-w-[45%] shrink font-normal text-base-content/60"
                  aria-label="Thinking level"
                  title="How much the model thinks before answering"
                >
                  <Brain data-icon="inline-start" className="shrink-0" />
                  {compact ? (
                    <span className="truncate">
                      {thinkingLabel(
                        displayedThinking ?? thinkingChoice,
                        thinkingModelDefault ?? null,
                        true,
                      )}
                    </span>
                  ) : (
                    <>
                      {/* The full label needs a wide composer; a phone gets the short one. */}
                      <span className="truncate @md:hidden">
                        {thinkingLabel(
                          displayedThinking ?? thinkingChoice,
                          thinkingModelDefault ?? null,
                          true,
                        )}
                      </span>
                      <span className="hidden truncate @md:inline">
                        {thinkingLabel(
                          displayedThinking ?? thinkingChoice,
                          thinkingModelDefault ?? null,
                        )}
                      </span>
                    </>
                  )}
                  <ChevronDown data-icon="inline-end" className="shrink-0" />
                </button>
              </DropdownMenuTrigger>
              <DropdownMenuContent align="start" side="top">
                {thinkingChoices.map((choice) => (
                  <DropdownMenuItem
                    key={choice.value}
                    onSelect={() => onThinkingChange(choice.value)}
                  >
                    <span className="flex-1">
                      <span className="block">
                        {choice.value === "auto" && thinkingModelDefault
                          ? `Auto (${thinkingModelDefault})`
                          : choice.label}
                      </span>
                      <span className="block text-xs text-base-content/50">
                        {thinkingChoiceDescription(choice, alwaysThinking)}
                      </span>
                    </span>
                    {choice.value === displayedThinking && (
                      <Check className="w-3.5 h-3.5 text-primary" />
                    )}
                  </DropdownMenuItem>
                ))}
              </DropdownMenuContent>
            </DropdownMenu>
          )}
          {instructionsActive && (
            <Tooltip>
              <TooltipTrigger asChild>
                <AppLink
                  href="/settings?tab=agent"
                  className="btn btn-ghost btn-sm shrink-0 gap-1 font-normal text-base-content/60"
                  aria-label="Your instructions apply"
                >
                  <UserCog className="w-3.5 h-3.5 shrink-0" />
                  {!compact && <span className="hidden @lg:inline">Your instructions</span>}
                </AppLink>
              </TooltipTrigger>
              <TooltipContent>Your instructions from Settings apply to this chat</TooltipContent>
            </Tooltip>
          )}
        </div>
        <div className="flex shrink-0 items-center gap-2">
          {isStreaming && steerable && hasText && (
            <Tooltip>
              <TooltipTrigger asChild>
                <button
                  type="submit"
                  disabled={!canSteer}
                  className="btn btn-circle btn-sm btn-primary disabled:bg-base-content/15 disabled:text-base-100"
                  aria-label="Send to the answer in progress"
                >
                  <CornerDownRight className="w-4 h-4" />
                </button>
              </TooltipTrigger>
              <TooltipContent>Send now: read after the current step (Enter)</TooltipContent>
            </Tooltip>
          )}
          {isStreaming ? (
            <Tooltip>
              <TooltipTrigger asChild>
                <button
                  type="button"
                  onClick={onStop}
                  className="btn btn-circle btn-sm bg-base-content text-base-100 hover:bg-base-content/80 border-none"
                  aria-label="Stop generating"
                >
                  <Square className="w-3 h-3 fill-current" />
                </button>
              </TooltipTrigger>
              <TooltipContent>Stop (Esc)</TooltipContent>
            </Tooltip>
          ) : (
            <button
              type="submit"
              disabled={!canSend}
              className="btn btn-circle btn-sm btn-primary disabled:bg-base-content/15 disabled:text-base-100"
              aria-label="Send message"
            >
              <ArrowUp className="w-4 h-4" />
            </button>
          )}
        </div>
      </div>
    </form>
  );
});

/** Why the model cannot be switched, when it cannot. */
function fixedModelReason(status: ChatModelListStatus, optionCount: number): string | null {
  if (status === "loading") return "Loading the configured chat models";
  if (status === "error") return "Could not load the chat models; the configured default answers";
  if (status === "none") return "No chat model has its API key set";
  if (optionCount < 2) return "Only one chat model is configured";
  return null;
}

/**
 * The model the next message goes to, with a menu of the configured chat models.
 * It names the model the default resolves to rather than an opaque "Default", and
 * says why it cannot be switched when only one model is configured.
 */
function ModelControl({
  options,
  selected,
  status,
  onChange,
  disabled,
  compact,
}: {
  options: ModelOption[];
  selected: ModelOption;
  status: ChatModelListStatus;
  onChange: (key: string) => void;
  disabled: boolean;
  compact: boolean;
}) {
  const name = status === "loading" ? "Loading models…" : selected.label;
  const fixedReason = fixedModelReason(status, options.length);
  const content = (
    <>
      <Cpu data-icon="inline-start" aria-hidden="true" />
      <span className="truncate">{name}</span>
      {!compact && selected.isConfiguredDefault && status === "ready" && (
        <span className="hidden shrink-0 text-base-content/40 @md:inline">default</span>
      )}
    </>
  );
  const className =
    "btn btn-ghost btn-sm min-w-0 max-w-[60%] shrink font-normal text-base-content/60";

  if (fixedReason) {
    return (
      <Tooltip>
        <TooltipTrigger asChild>
          <button
            type="button"
            aria-disabled="true"
            aria-label={`Chat model: ${name}. ${fixedReason}`}
            className={`${className} cursor-default hover:bg-transparent`}
          >
            {content}
          </button>
        </TooltipTrigger>
        <TooltipContent>{fixedReason}</TooltipContent>
      </Tooltip>
    );
  }

  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <button
          type="button"
          disabled={disabled}
          className={className}
          aria-label={`Chat model: ${name}`}
          title="Model for your next message"
        >
          {content}
          <ChevronDown data-icon="inline-end" aria-hidden="true" />
        </button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="start" side="top">
        <DropdownMenuLabel className="text-xs font-normal text-base-content/50">
          Model for your next message
        </DropdownMenuLabel>
        {options.map((option) => (
          <DropdownMenuItem key={option.key} onSelect={() => onChange(option.key)}>
            <span className="flex-1 min-w-0">
              <span className="block truncate">{option.label}</span>
              <span className="block text-xs text-base-content/50">
                {[option.resolvedModel?.provider, option.isConfiguredDefault ? "default" : null]
                  .filter(Boolean)
                  .join(" · ")}
              </span>
            </span>
            {option.key === selected.key && <Check className="w-3.5 h-3.5 text-primary" />}
          </DropdownMenuItem>
        ))}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
