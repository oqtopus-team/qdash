import { useHotkey } from "@tanstack/react-hotkeys";
import {
  Fragment,
  forwardRef,
  useCallback,
  useEffect,
  useImperativeHandle,
  useMemo,
  useRef,
  useState,
} from "react";
import { useGetAgentPreferences, useListAgentSkills } from "@/client/agent/agent";
import { ArrowDown, GitBranch, LayoutDashboard } from "lucide-react";
import { Panel, Group as PanelGroup, Separator as PanelResizeHandle } from "react-resizable-panels";
import { StickToBottom, useStickToBottomContext } from "use-stick-to-bottom";
import { useMediaQuery } from "@/hooks/useMediaQuery";
import { useChatScrollIntent } from "@/hooks/useChatScrollIntent";
import { useChatSuggestions, type ChatSuggestion } from "@/hooks/useChatSuggestions";
import { replyAfter, useAgentChat } from "@/hooks/useAgentChat";
import { useChatAttachments } from "@/hooks/useChatAttachments";
import { useChatDraft } from "@/hooks/useChatDraft";
import { useChatGreeting } from "@/hooks/useChatGreeting";
import { useAuth } from "@/contexts/AuthContext";
import { useChatPageSummary } from "@/contexts/ChatDockContext";
import { ChatFollowProvider } from "@/contexts/ChatFollowContext";
import { useFeatureAvailability } from "@/contexts/RuntimeCapabilitiesContext";
import { withViewTransition } from "@/lib/viewTransition";
import { ChatComposer, type ChatComposerHandle } from "@/features/chat/ChatComposer";
import { ChatContextBar } from "@/features/chat/ChatContextBar";
import { ChatContextMeter } from "@/features/chat/ChatContextMeter";
import { ChatCompactionBoundary, compactionIndex } from "@/features/chat/ChatCompactionBoundary";
import { ChatHandoffDialog } from "@/features/chat/ChatHandoffDialog";
import { ChatSandboxNotice } from "@/features/chat/ChatSandboxNotice";
import { compactCommand, useChatContext } from "@/features/chat/useChatContext";
import { ChatLinkPreviewProvider } from "@/features/chat/ChatLinkPreview";
import { ChatNotice, ChatPendingSteers } from "@/features/chat/ChatPendingSteers";
import { DetachedTurnRow } from "@/features/chat/ChatTurnStatus";
import { ChatAgentSessionStatus } from "@/features/chat/ChatAgentSessionStatus";
import { ChatCalibrationSessions } from "@/features/chat/ChatCalibrationSessions";
import { linkedAgentSessions } from "@/lib/chatAgentSession";
import { linkedCalibrationSessions } from "@/lib/agentChat/chatCalibrationSession";
import { FeatureUnavailableNotice } from "@/components/ui/FeatureUnavailableNotice";
import { QdashBotAvatar } from "@/components/ui/UserAvatar";
import { AssistantMessage, LiveAssistantMessage, UserMessage } from "@/features/chat/ChatMessages";
import {
  ChatArtifactDialog,
  ChatArtifactSidePanel,
  useChatArtifact,
} from "@/features/chat/ChatArtifactPanel";
import type { TaskChatContext } from "@/types/agentChat";

/**
 * - page: the /chat page, roomy, greeting centered with the composer
 * - panel: the docked sidebar
 * - compact: the floating window above modals
 */
type ChatThreadVariant = "page" | "panel" | "compact";

/** Room for the artifact panel beside the page's conversation; narrower shows it full screen. */
const ARTIFACT_SIDE_QUERY = "(min-width: 1024px)";

/**
 * Jump-to-latest control. It shows once the user scrolls away from the bottom,
 * which also stops the thread following new content; it, scrolling back down,
 * or sending a message resumes following.
 */
function ScrollToBottomButton({ followKey }: { followKey: number }) {
  const { isAtBottom, scrollToBottom } = useStickToBottomContext();
  useChatScrollIntent();
  const lastFollowKey = useRef(followKey);
  useEffect(() => {
    if (followKey === lastFollowKey.current) return;
    lastFollowKey.current = followKey;
    // What the user just sent is what they want to read the answer to.
    void scrollToBottom();
  }, [followKey, scrollToBottom]);
  if (isAtBottom) return null;
  return (
    <button
      type="button"
      onClick={() => scrollToBottom()}
      className="absolute bottom-3 left-1/2 -translate-x-1/2 btn btn-circle btn-sm bg-base-100 border border-base-300 shadow-md hover:bg-base-200 animate-fade-in-up"
      aria-label="Scroll to bottom"
    >
      <ArrowDown className="w-4 h-4" />
    </button>
  );
}

function EmptyState({
  variant,
  context,
  hasSandbox,
  suggestions,
  onPick,
}: {
  variant: ChatThreadVariant;
  context: TaskChatContext | null;
  /** Whether the Agent can run code in its workspace. */
  hasSandbox: boolean;
  suggestions: ChatSuggestion[];
  onPick: (text: string) => void;
}) {
  const large = variant === "page";
  const { user, username } = useAuth();
  const greeting = useChatGreeting(user?.display_name?.trim() || username);
  const title = context ? "Ask about this result" : greeting;

  if (large) {
    return (
      <div className="w-full text-center px-4">
        <QdashBotAvatar size={64} unframed className="mx-auto mb-5 chat-avatar-hero" />
        <h2 className="text-xl font-medium break-words">{title}</h2>
      </div>
    );
  }

  return (
    <div className={`w-full mx-auto px-1 ${variant === "panel" ? "text-center" : ""}`}>
      {variant === "panel" && <QdashBotAvatar size={80} unframed className="mb-4" />}
      <h2 className="text-sm font-medium mb-1 break-words">{title}</h2>
      <p className="text-xs text-base-content/50 mb-4 mx-auto max-w-64">
        {context
          ? "The result figures are attached to your first question."
          : hasSandbox
            ? "I can fetch parameters, analyze trends, run Python and plot charts."
            : "I can fetch parameters, analyze trends, and plot charts."}
      </p>
      <div
        className={
          variant === "panel" ? "flex flex-col items-center gap-2 mt-5" : "flex flex-wrap gap-1.5"
        }
      >
        {(variant === "compact" ? suggestions.slice(0, 3) : suggestions).map(({ text, Icon }) => (
          <button
            key={text}
            type="button"
            onClick={() => onPick(text)}
            className={
              variant === "panel"
                ? "btn btn-ghost btn-sm h-auto min-h-8 max-w-full bg-base-200/60 px-3 py-1.5 text-base-content/60 font-normal"
                : "chat-suggestion-pill group"
            }
          >
            {variant !== "panel" && (
              <Icon className="w-3.5 h-3.5 text-base-content/40 group-hover:text-primary transition-colors shrink-0" />
            )}
            <span className="text-xs leading-snug">{text}</span>
          </button>
        ))}
      </div>
    </div>
  );
}

const NO_SUGGESTIONS: ChatSuggestion[] = [];

/** Suggestion pills under the composer on the page. */
function SuggestionPills({
  suggestions,
  onPick,
}: {
  suggestions: ChatSuggestion[];
  onPick: (text: string) => void;
}) {
  return (
    <div className="flex flex-wrap justify-center gap-2 mt-4 animate-fade-in-up">
      {suggestions.map(({ text, Icon }) => (
        <button
          key={text}
          type="button"
          onClick={() => onPick(text)}
          className="chat-suggestion-pill group"
        >
          <Icon className="w-3.5 h-3.5 text-base-content/40 group-hover:text-primary transition-colors shrink-0" />
          <span className="text-xs leading-snug">{text}</span>
        </button>
      ))}
    </div>
  );
}

/** Above a branched chat: where it came from, and what it shares with that chat. */
function BranchOrigin({ hasSandbox }: { hasSandbox: boolean }) {
  return (
    <p className="flex items-start gap-1.5 text-xs text-base-content/55">
      <GitBranch className="w-3.5 h-3.5 shrink-0 mt-px" aria-hidden="true" />
      <span>
        {hasSandbox
          ? "Branched from another chat at one of its answers. It shares that chat's workspace files as they are now, and only one of them answers at a time."
          : "Branched from another chat at one of its answers. Only one of them answers at a time."}
      </span>
    </p>
  );
}

export interface ChatThreadHandle {
  focus: () => void;
}

interface ChatThreadProps {
  variant: ChatThreadVariant;
  /** Defaults to the active session. */
  sessionId?: string | null;
}

/** Messages, live answer and composer of one chat, shared by every chat surface. */
export const ChatThread = forwardRef<ChatThreadHandle, ChatThreadProps>(function ChatThread(
  { variant, sessionId },
  ref,
) {
  const {
    session,
    messages,
    isLoadingMessages,
    isStreaming,
    liveTurn,
    statusMessage,
    connection,
    detachedTurn,
    model,
    thinking,
    send,
    decide,
    stop,
    retryLast,
    canRetryLast,
    canEditMessage,
    editMessage,
    rateAnswer,
    steers,
    steer,
    resendSteer,
    checkSteer,
    dismissSteer,
    notice: chatNotice,
    dismissNotice,
    continueLast,
    canContinue,
    branchFrom,
    canBranchAt,
    branchingIndex,
    startChat,
  } = useAgentChat(sessionId);
  // Without the runtime a stored chat stays readable, but nothing that starts a turn is offered.
  const agent = useFeatureAvailability("agent_runtime");
  // Without the sandbox chat works, but the agent has no shell or file tools.
  const agentSandbox = useFeatureAvailability("agent_sandbox");
  const { data: preferences } = useGetAgentPreferences({ query: { staleTime: 60_000 } });
  // Offered after `/` in the composer; without the runtime the menu simply stays closed.
  const { data: skillList } = useListAgentSkills({
    query: { enabled: agent.available, staleTime: 5 * 60_000, retry: false },
  });
  const { username } = useAuth();
  // Unsent text stays with its chat across switches and reloads; a send forgets it.
  const {
    text: input,
    setText: setInput,
    stored: draftStored,
    setTextOf: setDraftOf,
  } = useChatDraft(session?.id, username ?? "");
  const { attachments, attach, remove, clear, isStaging, notice, isPending } = useChatAttachments(
    session?.id,
  );
  const composerRef = useRef<ChatComposerHandle>(null);
  useImperativeHandle(ref, () => ({ focus: () => composerRef.current?.focus() }), []);

  const context = session?.context ?? null;
  // Subscribed, so the shown page follows navigation and the editor registering, loading, or
  // switching panes; a send still reads the dock's current page at that moment.
  const page = useChatPageSummary();
  const generalSuggestions = useChatSuggestions(Boolean(context));
  // A page with its own starter requests (a dashboard draft) offers those in a general chat;
  // picking one sends it, like any suggestion.
  const pageSuggestions = page?.suggestions;
  const suggestions = useMemo<ChatSuggestion[]>(
    () =>
      !agent.available
        ? NO_SUGGESTIONS
        : !context && pageSuggestions?.length
          ? pageSuggestions.map((text) => ({ text, Icon: LayoutDashboard }))
          : generalSuggestions,
    [agent.available, context, generalSuggestions, pageSuggestions],
  );
  const isEmpty = messages.length === 0 && !liveTurn && !detachedTurn && steers.length === 0;
  // The agent session this chat's own tool calls last acted on, if any.
  const liveSteps = liveTurn?.steps;
  const agentSessionId = useMemo(
    () => linkedAgentSessions(messages, liveSteps).slice(-1)[0] ?? null,
    [messages, liveSteps],
  );
  // The calibration sessions (objectives) this chat's tool calls named, oldest first.
  const calibrationSessionIds = useMemo(
    () => linkedCalibrationSessions(messages, liveSteps),
    [messages, liveSteps],
  );
  const chatTurn = isStreaming ? "live" : detachedTurn ? "detached" : "none";
  const lastIndex = messages.length - 1;
  // While a turn streams here, the messages it will end in start at the current count:
  // those answer it, not the chat as loaded. Only how a message mounts reads it.
  const [streamed, setStreamed] = useState<{ session?: string; from: number } | null>(null);
  const streaming = liveTurn !== null;
  const messageCount = messages.length;
  const sessionKey = session?.id;
  useEffect(() => {
    if (streaming && !isLoadingMessages) setStreamed({ session: sessionKey, from: messageCount });
  }, [streaming, isLoadingMessages, messageCount, sessionKey]);
  const streamedFrom = streamed && streamed.session === sessionKey ? streamed.from : null;
  const sentCount = messages.filter((m) => m.role === "user").length + steers.length;
  const {
    selected: pinned,
    toggle: togglePinned,
    close: unpin,
    opener: pinnedOpener,
  } = useChatArtifact(sessionKey, messages);
  const wide = useMediaQuery(ARTIFACT_SIDE_QUERY);
  // Only the page has room beside the conversation; the dock and the floating window go full screen.
  const artifactBeside = variant === "page" && wide;

  const chatContext = useChatContext({
    available: agent.available,
    sessionId: session?.id,
    hasMessages: messageCount > 0,
    isStreaming,
    messageCount,
  });
  const { compact, handoff, isCompacting } = chatContext;
  const latestCompaction = chatContext.usage?.latest_compaction ?? null;
  const boundaryIndex = latestCompaction ? compactionIndex(messages, latestCompaction) : null;
  const [handoffOpen, setHandoffOpen] = useState(false);
  const startHandoff = useCallback(
    async (goal: string | undefined) => {
      const brief = await handoff(goal);
      // The new chat opens with the brief as its draft, for the user to review and send.
      setDraftOf(startChat(brief.title), brief.prompt);
      setHandoffOpen(false);
    },
    [handoff, setDraftOf, startChat],
  );

  // Focus the composer on session switch
  useEffect(() => {
    composerRef.current?.focus();
  }, [session?.id]);

  // Esc stops the answer that is streaming here. A global Escape yields to an open dialog, menu,
  // or popover that holds focus, and skips a press an overlay already handled.
  useHotkey("Escape", stop, {
    enabled: isStreaming,
    ignoreDefaultPrevented: true,
    conflictBehavior: "allow",
  });

  const submit = useCallback(
    (text: string) => {
      const trimmed = text.trim();
      // A compaction holds the chat's store: a turn would be refused until it ends.
      if (!agent.available || !trimmed || isLoadingMessages || isCompacting || isPending()) return;
      const focus = compactCommand(trimmed);
      if (focus !== null) {
        // `/compact [focus]` compacts this chat's context; it is never sent as a message.
        if (!isStreaming) setInput("");
        void compact(focus || undefined);
        return;
      }
      if (isStreaming) {
        // The answer in progress reads it after its current step; figures wait for a new message.
        if (attachments.length === 0 && steer(trimmed)) setInput("");
        return;
      }
      const images = attachments.map(({ data, mimeType }) => ({ data, mimeType }));
      // The first send turns the greeting into a thread; morph the mark and
      // the composer into their new places instead of swapping layouts.
      withViewTransition(() => {
        if (isPending() || !send(trimmed, images)) return;
        setInput("");
        clear();
      });
    },
    [
      agent.available,
      attachments,
      clear,
      compact,
      isCompacting,
      isLoadingMessages,
      isPending,
      isStreaming,
      send,
      setInput,
      steer,
    ],
  );

  // Both views return focus to the control that opened them; the composer takes it when that is gone.
  const focusComposer = useCallback(() => composerRef.current?.focus(), []);
  const quote = useCallback((text: string) => composerRef.current?.appendQuote(text), []);

  const composer = (
    <>
      {!agent.available && (
        <FeatureUnavailableNotice
          title="Agent is not available"
          reason={agent.reason}
          className="mb-2"
        />
      )}
      {agent.available && !agentSandbox.available && (
        <ChatSandboxNotice reason={agentSandbox.reason} />
      )}
      <div className="flex items-start gap-1">
        <div className="min-w-0 flex-1">
          <ChatContextBar context={context} investigation={session?.investigation} page={page} />
        </div>
        {chatContext.usage && (
          <div className="pb-2">
            <ChatContextMeter
              usage={chatContext.usage}
              isStreaming={isStreaming}
              isCompacting={isCompacting}
              onCompact={() => void compact()}
              onHandoff={() => setHandoffOpen(true)}
            />
          </div>
        )}
      </div>
      <ChatHandoffDialog
        open={handoffOpen}
        onOpenChange={setHandoffOpen}
        onHandoff={startHandoff}
      />
      <ChatComposer
        ref={composerRef}
        value={input}
        onChange={setInput}
        onSubmit={() => submit(input)}
        onStop={stop}
        isStreaming={isStreaming}
        disabled={!agent.available || isLoadingMessages || model.status === "none"}
        sendBlocked={isCompacting}
        placeholder={
          !agent.available
            ? "Agent is not available"
            : model.status === "none"
              ? "No chat model is available"
              : context
                ? "Ask about this result"
                : "Ask a question"
        }
        attachments={attachments}
        onAttach={attach}
        onRemoveAttachment={remove}
        isStaging={isStaging}
        attachmentNotice={notice}
        draftNotice={
          draftStored
            ? undefined
            : "Not kept as a draft: too long, or no browser storage left. Reloading loses it."
        }
        modelOptions={model.options}
        selectedModelKey={model.selected.key}
        onModelChange={model.select}
        modelStatus={model.status}
        thinkingChoice={thinking.choice}
        thinkingModelDefault={thinking.modelDefault}
        onThinkingChange={thinking.select}
        instructionsActive={Boolean(preferences?.data.instructions)}
        compact={variant !== "page"}
        steerable
        skills={skillList?.data.skills}
      />
    </>
  );

  const pad = variant === "page" ? "px-3 sm:px-4" : "px-3";
  const density =
    variant === "page" ? "" : variant === "panel" ? "chat-compact" : "chat-compact chat-compact-xs";

  if (isEmpty && !isLoadingMessages) {
    return (
      <div
        className={`flex-1 min-h-0 flex flex-col overflow-y-auto ${
          variant === "page" ? "chat-page-thread items-center justify-center pb-[10vh]" : ""
        } ${density}`}
      >
        {variant === "page" ? (
          <div className="w-full max-w-3xl px-3 sm:px-4">
            <EmptyState
              variant={variant}
              context={context}
              hasSandbox={agentSandbox.available}
              suggestions={suggestions}
              onPick={submit}
            />
            <div className="mt-8">{composer}</div>
            <SuggestionPills suggestions={suggestions} onPick={submit} />
          </div>
        ) : (
          <>
            <div className={`flex-1 flex items-center ${pad} py-4`}>
              <EmptyState
                variant={variant}
                context={context}
                hasSandbox={agentSandbox.available}
                suggestions={suggestions}
                onPick={submit}
              />
            </div>
            <div className={`${pad} pb-3`}>{composer}</div>
          </>
        )}
      </div>
    );
  }

  const thread = (
    <div
      className={`flex-1 min-h-0 flex flex-col ${variant === "page" ? "chat-page-thread" : ""} ${density}`}
    >
      <StickToBottom className="relative flex-1 min-h-0" resize="smooth" initial="instant">
        <ChatFollowProvider>
          <StickToBottom.Content
            className={`${variant === "page" ? "max-w-3xl mx-auto px-4 pt-6 pb-10 space-y-7" : `${pad} pt-3 pb-6 space-y-5`}`}
          >
            {session?.branch && <BranchOrigin hasSandbox={agentSandbox.available} />}
            {isLoadingMessages && (
              <div className="space-y-6 pt-4" aria-label="Loading messages">
                <div className="ml-auto h-10 w-1/2 rounded-3xl bg-base-content/5 animate-pulse" />
                <div className="h-24 w-5/6 rounded-[var(--radius-box)] bg-base-content/5 animate-pulse" />
              </div>
            )}
            {latestCompaction && boundaryIndex === -1 && (
              <ChatCompactionBoundary
                compaction={latestCompaction}
                count={chatContext.usage?.compaction_count ?? 1}
              />
            )}
            {messages.map((msg, idx) => (
              <Fragment key={idx}>
                {msg.role === "user" ? (
                  <UserMessage
                    message={msg}
                    canEdit={
                      agent.available && !isLoadingMessages && !isCompacting && canEditMessage(idx)
                    }
                    onEdit={(text) => editMessage(idx, text)}
                  />
                ) : (
                  <AssistantMessage
                    message={msg}
                    isLast={idx === lastIndex && !liveTurn}
                    // Also offers the answer's questions and approvals, which start a turn.
                    canRetry={agent.available && canRetryLast && !isCompacting}
                    onRetry={retryLast}
                    answer={replyAfter(messages, idx)}
                    onAnswer={submit}
                    onDecide={decide}
                    onOther={focusComposer}
                    onRate={(feedback) => rateAnswer(idx, feedback)}
                    canContinue={agent.available && canContinue && !isCompacting}
                    onContinue={continueLast}
                    canBranch={agent.available && canBranchAt(idx)}
                    branching={idx === branchingIndex}
                    onBranch={() => branchFrom(idx)}
                    finishedHere={streamedFrom !== null && idx >= streamedFrom}
                    onQuote={quote}
                    onOpenUi={(blockIndex) => togglePinned(idx, blockIndex)}
                    openUiIndex={pinned?.messageIndex === idx ? pinned.blockIndex : null}
                  />
                )}
                {latestCompaction && idx === boundaryIndex && (
                  <ChatCompactionBoundary
                    compaction={latestCompaction}
                    count={chatContext.usage?.compaction_count ?? 1}
                  />
                )}
              </Fragment>
            ))}
            {liveTurn && (
              <LiveAssistantMessage
                turn={liveTurn}
                statusMessage={statusMessage}
                connection={connection}
              />
            )}
            {!liveTurn && detachedTurn && <DetachedTurnRow turn={detachedTurn} />}
            <ChatPendingSteers
              steers={steers}
              isStreaming={isStreaming}
              onResend={resendSteer}
              onCheck={checkSteer}
              onDismiss={dismissSteer}
            />
            {chatNotice && <ChatNotice text={chatNotice} onDismiss={dismissNotice} />}
            {isCompacting && (
              <p role="status" className="text-xs text-base-content/60">
                <span className="loading loading-spinner loading-xs mr-2 align-middle" />
                Compacting context…
              </p>
            )}
            {chatContext.notice && (
              <ChatNotice text={chatContext.notice.text} onDismiss={chatContext.dismissNotice} />
            )}
          </StickToBottom.Content>
        </ChatFollowProvider>
        <ScrollToBottomButton followKey={sentCount} />
      </StickToBottom>

      <div className={`shrink-0 ${pad} pb-3`}>
        <div className={variant === "page" ? "max-w-3xl mx-auto" : ""}>
          {calibrationSessionIds.length > 0 && (
            <div className="mb-2">
              <ChatCalibrationSessions calibrationSessionIds={calibrationSessionIds} />
            </div>
          )}
          {agentSessionId && (
            <div className="mb-2">
              <ChatAgentSessionStatus
                agentSessionId={agentSessionId}
                chatTurn={chatTurn}
                // An explicit, ordinary message: the user's model and approvals apply.
                onContinue={
                  !agent.available || isLoadingMessages || isCompacting
                    ? undefined
                    : () => submit(`Continue agent session ${agentSessionId}.`)
                }
              />
            </div>
          )}
          {composer}
          {variant === "page" && (
            <p className="text-xs text-base-content/35 text-center mt-2">
              AI can make mistakes. Verify important calibration values.
            </p>
          )}
        </div>
      </div>
    </div>
  );

  return (
    <ChatLinkPreviewProvider>
      {variant === "page" ? (
        // The thread keeps its place in the tree as the panel opens and closes, so its
        // scroll position and composer survive.
        <PanelGroup orientation="horizontal" style={{ flex: 1, minHeight: 0, overflow: "hidden" }}>
          <Panel
            id="chat-thread"
            minSize="35%"
            className="flex h-full min-h-0 flex-col"
            // Each side scrolls on its own; the panel's wrapper must not add a scrollbar.
            style={{ overflow: "hidden" }}
          >
            {thread}
          </Panel>
          {artifactBeside && pinned && (
            <>
              <PanelResizeHandle
                aria-label="Resize pinned view"
                className="w-1 cursor-col-resize bg-base-300 transition-colors hover:bg-primary/50 focus-visible:bg-primary/50 focus-visible:outline-none"
              />
              <Panel
                id="chat-artifact"
                defaultSize="45%"
                minSize="25%"
                className="h-full min-h-0"
                style={{ overflow: "hidden" }}
              >
                <ChatArtifactSidePanel
                  artifact={pinned}
                  opener={pinnedOpener}
                  onClose={unpin}
                  onRestoreFocusFallback={focusComposer}
                />
              </Panel>
            </>
          )}
        </PanelGroup>
      ) : (
        thread
      )}
      {!artifactBeside && pinned && (
        <ChatArtifactDialog
          artifact={pinned}
          opener={pinnedOpener}
          onClose={unpin}
          onRestoreFocusFallback={focusComposer}
        />
      )}
    </ChatLinkPreviewProvider>
  );
});
