import type { ChatThinkingLevel } from "@/lib/agentChat/chatThinking";
import type { ModelOverride } from "@/lib/agentChat/agentModels";
import type { PendingSteer } from "@/lib/agentChat/agentSteer";
import type {
  AnswerFeedback,
  ChatBranchOrigin,
  ChatEventKind,
  ChatImageAttachment,
  ChatMessage,
  ChatTurnEvent,
  DetachedTurn,
  InvestigationTarget,
  LiveTurn,
  PageContext,
  TaskChatContext,
  TurnConnection,
} from "@/types/agentChat";

export interface AgentChatSession {
  id: string;
  title: string;
  /** Set when the chat is about one calibration result. */
  context: TaskChatContext | null;
  /**
   * Set when the chat investigates a failed execution or task. Every turn
   * names it, so a retried first turn still opens with the failure's logs.
   */
  investigation?: InvestigationTarget | null;
  messages: ChatMessage[];
  createdAt: number;
  updatedAt: number;
  /** True once the server-stored messages have been fetched for this session. */
  messagesLoaded: boolean;
  /** Set on a chat branched from an answer of another one. */
  branch?: ChatBranchOrigin | null;
}

/** A turn that is streaming in one session. */
export interface SessionRun {
  turn: LiveTurn;
  /** One-line progress from backends that do not stream deltas. */
  statusMessage: string | null;
  /** Whether the turn's stream is live, and when the turn last sent something. */
  connection?: TurnConnection;
}

export interface SendOptions {
  sessionId?: string;
  /** Messages before this turn; a retry passes them without the replaced exchange. */
  history?: ChatMessage[];
  modelOverride?: ModelOverride | null;
  /** Thinking level for this turn; omitted to keep the model's configured default. */
  thinkingLevel?: ChatThinkingLevel;
  /** Figures the user attached to this message. */
  images?: ChatImageAttachment[];
  /** The user's decision on the write operation the last answer asked approval for. */
  approval?: { id: string; approve: boolean };
  /** The page the user has open, from the chat dock; the assistant is told every turn. */
  page?: PageContext | null;
  /**
   * Continue the last run, which ended without an answer, instead of sending `text`: no
   * user message is added. `history` is what stays shown before the continuation.
   */
  continueRun?: boolean;
}

export interface NewSessionOptions {
  title?: string;
  investigation?: InvestigationTarget | null;
}

export interface AgentChatSessionContextValue {
  sessions: AgentChatSession[];
  /** True until the session list has been fetched (or failed to be). */
  isLoadingSessions: boolean;
  /** Fetch the session list if it has not been asked for yet; a no-op afterwards. */
  requestSessions: () => void;
  activeSessionId: string | null;
  activeSession: AgentChatSession | null;
  runs: Record<string, SessionRun>;

  switchSession: (sessionId: string | null) => void;
  createNewSession: (context?: TaskChatContext | null, options?: NewSessionOptions) => string;
  /** Whether the session exists now, including one created in this same event handler. */
  hasSession: (sessionId: string) => boolean;
  deleteSession: (sessionId: string) => void;
  renameSession: (sessionId: string, title: string) => void;
  /** Rate the assistant message at `index`; null clears the rating. */
  setMessageFeedback: (sessionId: string, index: number, feedback: AnswerFeedback | null) => void;
  findSessionByContext: (context: TaskChatContext) => AgentChatSession | null;

  sendMessage: (text: string, options?: SendOptions) => boolean;
  stop: (sessionId: string) => void;

  /** Messages sent while an answer was streaming, until the stream says where they landed. */
  steers: Record<string, PendingSteer[]>;
  /** Send `text` to the answer streaming in this session; false when none is. */
  steer: (sessionId: string, text: string) => boolean;
  /** Ask the runtime again where an unconfirmed steer stands; never sends it. */
  checkSteer: (sessionId: string, requestId: string) => void;
  dismissSteer: (sessionId: string, requestId: string) => void;
  /**
   * Whether the steers a reload left unresolved are restored. Until then the chat
   * cannot tell whether one is hidden, so it does not offer Continue.
   */
  steersReady: boolean;
  /** A one-line notice for the session, such as a continue that found nothing to do. */
  notices: Record<string, string>;
  dismissNotice: (sessionId: string) => void;
  /**
   * Start a new chat from the saved answer `entryId` of this session and switch to
   * it. Resolves with the new session's ID, or null when it failed; the reason is
   * the session's notice. A second call while one runs joins it.
   */
  branchFrom: (sessionId: string, entryId: string) => Promise<string | null>;
  /** The answer being branched from, by session, while its request runs. */
  branching: Record<string, string>;
  /**
   * Turns of this tab the chat does not stream now, by session: being restored after a
   * reload or a remount, or sent from another project. Each says what the chat last saw.
   */
  detachedTurns: Record<string, DetachedTurn>;
  /**
   * Hear the notable moments of turns this tab streams (an answer ready, input needed, an
   * expert awaited, a failure), each once per turn, also across reattaches and restores.
   * Never raised for history loaded from the server. Returns the unsubscribe function.
   */
  subscribeChatEvents: (listener: (event: ChatTurnEvent) => void) => () => void;
}

/** Where one turn's stream starts, for `runTurn`. */
export interface TurnPlan {
  sessionId: string;
  controller: AbortController;
  /** The turn's own request ID: every stream of the turn, and its Stop, names it. */
  requestId: string;
  /** The project the turn was sent from. */
  projectId: string | null;
  /** The messages before the turn. */
  history: ChatMessage[];
  /** What precedes the live answer when the turn starts: the history and the user's message. */
  shown: ChatMessage[];
  /** Where the turn's own message is in `shown`; -1 for a continue. */
  userAt: number;
  continuing: boolean;
  /** The text the user wrote, given back to the composer if the server refuses the message. */
  draft?: string;
  /** The chat as it was, shown again when a continue or a restore changes nothing. */
  original: ChatMessage[];
  startedAt: number;
  lastUpdateAt: number;
  url: string;
  body: Record<string, unknown>;
  /** The first stream is a reattach: nothing is submitted. */
  reattach: boolean;
  /** Restored from the turn's pointer after a reload, a remount, or a project switch. */
  restored: boolean;
  /** Notifications the turn already raised (from its pointer), so a replay raises none again. */
  notified?: ChatEventKind[];
  /**
   * A turn another window or tab started, followed here by reattaching: this window
   * shows it but saves nothing, stores no pointer, and raises no notification. The
   * server records the turn; this window takes the run it saved when the stream ends.
   */
  observe?: boolean;
}

export interface ServerMessage {
  role: string;
  content: string;
  /**
   * Server-side this is base64 image data, but the frontend only carries a
   * boolean indicator (the image bytes are not retained client side after
   * send). We round-trip presence-only via the truthy-string trick.
   */
  attached_image?: string | null;
  steer?: {
    request_id: string;
    entry_id?: string | null;
    placement?: "exact" | "approximate";
  } | null;
  /** An assistant answer's runtime entry; only such an answer can be branched from. */
  entry_id?: string | null;
  /** The turn the message belongs to; the server records that turn's messages itself. */
  turn_request_id?: string | null;
  created_at?: string | null;
}

export interface ServerSessionSummary {
  session_id: string;
  title: string;
  /** A task chat's context, or `{ investigation }` for an investigation. */
  context?: TaskChatContext | { investigation: InvestigationTarget } | null;
  message_count: number;
  branch?: { source_session_id: string; source_entry_id: string } | null;
  created_at: string;
  updated_at: string;
}

export interface ServerSessionDetail extends ServerSessionSummary {
  messages: ServerMessage[];
  /**
   * The latest turn the server records for the chat (see `parseRecordedTurn`); named
   * only to a request made in the project the turn was sent from.
   */
  turn?: unknown;
}

/** A session as loaded, with the project it was asked from (which `turn` depends on). */
export type LoadedSessionDetail = ServerSessionDetail & { askedProject: string | null };

/** The turn running a chat now, as the runtime reports it to its own user. */
export interface ActiveTurnReply {
  running: boolean;
  turn_request_id?: string | null;
  continuing?: boolean;
  started_at?: number | null;
  turn_start?: unknown;
  other_project?: boolean;
  /** The runtime could not be asked or answered unexpectedly: a turn may still run. */
  unavailable?: boolean;
}

export type BranchReply =
  | { ok: true; session: ServerSessionDetail }
  | {
      ok: false;
      message: string;
      /**
       * No answer from the server, a server error, or a conflict (the branch is still
       * being created, or the chat is busy): the branch may have been made or may still
       * be, so a retry sends the same target ID and gets that branch. Otherwise nothing
       * was made.
       */
      retryable: boolean;
    };
