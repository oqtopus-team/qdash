import { API_BASE_URL } from "@/lib/api/baseUrl";

export const BASE_URL = API_BASE_URL;
export const SESSIONS_PATH = "/agent/chat/sessions";

/**
 * How long a turn's stream may stay silent before the chat takes it for dropped.
 * The runtime sends a heartbeat every 15 seconds (`CHAT_PING_MS`), also while a
 * tool waits on an expert or a measurement, so silence this long is a connection
 * a proxy or the network stopped, not a quiet turn.
 */
export const STREAM_SILENCE_MS = 60_000;
/** The abort reason of a stream that went silent; the chat then reattaches. */
export const STALE_STREAM = "stale";
/** The abort reason when the provider unmounts: nothing is shown or saved any more. */
export const UNMOUNTED = "unmounted";
/**
 * The abort reason when the user switched to another project: the chat stops showing the
 * turn, which runs on, and follows it again once the user is back in its project.
 */
export const DETACHED = "detached";
/** How often a quiet turn's pointer is told its last update time again. */
export const POINTER_REFRESH_MS = 15_000;
export const RESTORE_UNPLACEABLE_MESSAGE =
  "An answer to this chat was running when the page reloaded, but the server has no record of it and it no longer runs, so it cannot be shown here.";
/**
 * How long after a turn was sent its start may still be on its way to the server: a
 * reload in that moment finds neither the saved start nor the running turn yet.
 */
export const RESTORE_GRACE_MS = 10_000;
/**
 * How long a turn the server records as running may go unreported by the runtime
 * before the chat takes it for orphaned (its API process restarted mid-turn) and
 * reattaches to it, so the server records its end.
 */
export const ORPHANED_TURN_MS = 60_000;
/**
 * Same-browser windows announce a turn they start, so the others follow it at once.
 * The legacy Copilot-era name is kept so windows on either side of a reload still hear each other.
 */
export const TURN_CHANNEL = "qdash.copilot.turns.v1";
/** Answers a proxy or a restarting API gives while the turn may run on. */
export const STREAM_LOST_STATUS = new Set([502, 503, 504]);
/** Reattach attempts before the chat stops trying and says so (about 10 minutes). */
export const MAX_REATTACH_ATTEMPTS = 25;
export const TURN_NOT_FOUND_MESSAGE =
  "The connection dropped before the assistant received this message. Send it again.";
export const CONNECTION_LOST_MESSAGE =
  "Lost the connection to the assistant. It may still be working on this message: reopen the chat later, or stop it before sending again.";
export const SERVER_SAVE_FAILED_MESSAGE =
  "The server could not save this answer. This window saved its own copy; reload later to check it.";
/** SSE `error` code: the saved chat changed in another window, so nothing was sent. */
export const TRANSCRIPT_CONFLICT = "transcript_conflict";
/** SSE `error` code: another turn of the chat still runs, so nothing was sent. */
export const TURN_RUNNING = "turn_running";

/**
 * How often the open chat asks whether another window started a turn in it. Only the
 * discovery: once found, the turn's events stream live. Windows of the same browser
 * are told at once (`TURN_CHANNEL`); this catches the others (another browser, a device).
 */
export const ACTIVE_TURN_POLL_MS = 15_000;
/** When a followed turn ended, how long to wait before each reload of the saved chat. */
export const OBSERVED_REFRESH_DELAYS_MS = [1_500, 5_000];
/**
 * When a running turn's start is not saved yet (its window saves it as the turn goes
 * out), how long to wait before each lookup again; then the next regular check.
 */
export const FOLLOW_RETRY_DELAYS_MS = [1_000, 2_000, 4_000];
/**
 * When it is not known whether a restored turn runs (the runtime or the API could
 * not say), how long to wait before each lookup again; then the next restore.
 */
export const UNKNOWN_RETRY_DELAYS_MS = [2_000, 5_000, 10_000];

/** Tools whose call means the turn now waits for an expert. */
export const EXPERT_WAIT_TOOL = "qdash_wait_agent_intervention";
export const EXPERT_REQUEST_TOOL = "qdash_request_agent_human";

export const DEFAULT_TITLE = "New Chat";

/** How long to wait before asking again about a steer the runtime still holds queued. */
export const STEER_CHECK_DELAYS_MS = [300, 1000, 2000, 4000, 8000];
