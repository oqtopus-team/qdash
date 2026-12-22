import { useCallback } from "react";
import {
  appendArgsDelta,
  appendDelta,
  appendLiveBlock,
  endTool,
  failedTurnPayload,
  startDraft,
  startTool,
  stoppedBlocks,
  toPersistedTrace,
} from "@/lib/agentChat/agentChatStream";
import {
  advanceSteer,
  patchSteer,
  placeLateSteer,
  settleOpenSteers,
} from "@/lib/agentChat/agentSteer";
import { forgetStoredTurn, patchStoredTurn } from "@/lib/agentChat/agentTurnStore";
import { activitySnapshot, sameActivity } from "@/lib/agentChat/chatActivity";
import type {
  AgentBlocksResult,
  ChatEventKind,
  ChatMessage,
  ChatTurnEvent,
  LiveTurn,
  TurnActivitySnapshot,
  TurnConnection,
} from "@/types/agentChat";
import {
  CONNECTION_LOST_MESSAGE,
  DETACHED,
  EXPERT_REQUEST_TOOL,
  EXPERT_WAIT_TOOL,
  MAX_REATTACH_ATTEMPTS,
  POINTER_REFRESH_MS,
  SERVER_SAVE_FAILED_MESSAGE,
  TRANSCRIPT_CONFLICT,
  TURN_NOT_FOUND_MESSAGE,
  TURN_RUNNING,
} from "@/contexts/agentChat/constants";
import { announceTurn, apiGetSession } from "@/contexts/agentChat/api";
import { returnChatDraft } from "@/lib/chatDrafts";
import {
  TranscriptConflict,
  abortableDelay,
  answerEventKind,
  reattachDelay,
  resultToBlocks,
  serverMessageToLocal,
  withLocalAttachments,
} from "@/contexts/agentChat/wire";
import { lostUnlessAborted, openTurnStream } from "@/contexts/agentChat/turnStream";
import type { ChatStore } from "@/contexts/agentChat/store";
import type { UpdateSessionMessages } from "@/contexts/agentChat/useSessions";
import type { ServerMessage, TurnPlan } from "@/contexts/agentChat/types";

/**
 * Stream one turn into its session: the turn's own request, or a reattach to a
 * turn this tab started before the provider watched it (a reload, a remount, a
 * project switch back). Every stream of the turn names the project it was sent
 * from, so a reattach after the user switched projects is never sent under the
 * other project.
 */
export function useRunTurn(store: ChatStore, updateSessionMessages: UpdateSessionMessages) {
  return useCallback(
    (plan: TurnPlan) => {
      const { sessionId, controller, history, continuing, original } = plan;
      const { setRun, updateSteers, setNotice } = store;
      const turnRequestId = plan.requestId;
      // The server records the turn (its messages carry `turnRequestId`): this window shows
      // what it folds and, once the stream ends, takes the turn's run as the server saved it
      // (the `transcript` event). Only when the server did not report it does the window that
      // started the turn save its own copy, which the server merges under what it recorded.
      // A followed turn is never saved here.
      const save = !plan.observe;
      let serverRun: ChatMessage[] | null = null;
      let serverSaveFailed = false;
      let savedByServer = false;
      // What precedes the live answer: the history, the user's message, and the parts of
      // the answer that steers closed off, each followed by the steer, in transcript order.
      let shown = plan.shown;
      // Where this turn's user message is in `shown`; steers of earlier turns go before it.
      let userAt = plan.userAt;
      store.turnAnchors.current.set(sessionId, {
        start: history.length,
        userText: continuing ? null : (shown[userAt]?.content ?? null),
      });
      store.turnRequests.current.set(sessionId, turnRequestId);
      store.turnProjects.current.set(sessionId, plan.projectId);
      // The user the turn's pointer is stored for; nothing is written for anyone else.
      const owner = store.ownerRef.current;

      // The live turn is folded locally and mirrored into state, so the final
      // message is built from what was streamed even if renders lag behind.
      let turn: LiveTurn = { steps: [], startedAt: plan.startedAt };
      let connection: TurnConnection = {
        state: plan.reattach ? "reconnecting" : "live",
        lastUpdateAt: plan.lastUpdateAt,
        attempt: 0,
      };
      let statusMessage: string | null = null;
      store.setRuns((prev) => ({
        ...prev,
        [sessionId]: { turn, statusMessage: null, connection },
      }));

      // Keep the turn's pointer told what it last did, for a chat restored after a
      // reload: only when the activity changes, or every POINTER_REFRESH_MS.
      let storedActivity: TurnActivitySnapshot | null = null;
      let storedAt = 0;
      const remember = () => {
        if (plan.observe || typeof owner !== "string" || owner !== store.ownerRef.current) return;
        const activity = activitySnapshot(turn.steps, statusMessage);
        if (
          sameActivity(activity, storedActivity) &&
          connection.lastUpdateAt - storedAt < POINTER_REFRESH_MS
        ) {
          return;
        }
        storedActivity = activity;
        storedAt = connection.lastUpdateAt;
        patchStoredTurn(owner, sessionId, turnRequestId, {
          activity,
          lastUpdateAt: connection.lastUpdateAt,
        });
      };
      // Each notable moment is raised once per turn: a reattach or a restore replays the
      // turn's events from its start, and the pointer remembers what was raised before.
      const notified = new Set<ChatEventKind>(plan.notified ?? []);
      const notify = (kind: ChatEventKind, detail?: string) => {
        // The window that started a followed turn raises its notifications.
        if (plan.observe || notified.has(kind) || owner !== store.ownerRef.current) return;
        notified.add(kind);
        if (typeof owner === "string") {
          patchStoredTurn(owner, sessionId, turnRequestId, { notified: [...notified] });
        }
        const event: ChatTurnEvent = {
          kind,
          sessionId,
          requestId: turnRequestId,
          owner,
          projectId: plan.projectId,
          chatTitle: store.sessionsRef.current.find((s) => s.id === sessionId)?.title ?? "Chat",
          ...(detail ? { detail } : {}),
        };
        // Listeners run inside this stream's loop. A notification is a side channel: one that
        // throws (a toast renderer, a sound) must not end the turn it reports on, or replace
        // its answer with an error. Only listeners such as ChatNotifier act while the chat is
        // hidden, so without this a hidden chat alone would fail on it.
        for (const listener of [...store.chatEventListeners.current]) {
          try {
            listener(event);
          } catch (error) {
            console.error("A chat event listener failed", error);
          }
        }
      };
      const setConnection = (patch: Partial<TurnConnection>) => {
        connection = { ...connection, ...patch };
        const next = connection;
        setRun(sessionId, (run) => ({ ...run, connection: next }));
        if (patch.lastUpdateAt !== undefined) remember();
      };
      const updateTurn = (fold: (t: LiveTurn) => LiveTurn) => {
        turn = fold(turn);
        const next = turn;
        statusMessage = null;
        // New streamed activity supersedes a status such as context compaction.
        setRun(sessionId, (run) => ({ ...run, turn: next, statusMessage: null }));
        remember();
      };
      /** Close off what streamed so far: the live answer starts again empty. */
      const resetTurn = (startedAt: number) => {
        turn = { steps: [], startedAt };
        const next = turn;
        setRun(sessionId, (run) => ({ ...run, turn: next }));
      };
      /** An assistant message for a closed-off part of the answer, or null when nothing streamed. */
      const segmentMessage = (result: unknown, now: number): ChatMessage | null => {
        const trace = toPersistedTrace(turn, now);
        const segment = result
          ? resultToBlocks(result as Record<string, unknown>)
          : { blocks: [], assessment: null };
        if (!segment.blocks.length && !trace) return null;
        return {
          role: "assistant",
          content: JSON.stringify(trace ? { ...segment, trace } : segment),
          turnRequestId,
        };
      };

      const finish = (result: AgentBlocksResult, entryId?: string) => {
        const trace = toPersistedTrace(turn, Date.now());
        const assistantMsg: ChatMessage = {
          role: "assistant",
          content: JSON.stringify(trace ? { ...result, trace } : result),
          // The answer's runtime entry, kept with the message so it can be branched from.
          ...(entryId ? { entryId } : {}),
          turnRequestId,
        };
        updateSessionMessages(sessionId, [...shown, assistantMsg], { save: false });
      };

      // Where the answer of a run recovered from an earlier request goes: after
      // the last steer it placed before this turn's message, or (none) right
      // before that message.
      let recoveredAt: number | null = null;
      const placedSteers = new Set<string>();

      /**
       * A steer landed in the transcript: the answer so far becomes a message, the
       * steer follows it, and the answer goes on from there. Once per request ID.
       */
      const placeSteer = (payload: {
        request_id?: unknown;
        text?: unknown;
        result?: unknown;
        entry_id?: unknown;
        before_turn?: unknown;
      }) => {
        if (typeof payload.request_id !== "string") return;
        const requestId = payload.request_id;
        if (placedSteers.has(requestId) || shown.some((m) => m.steer?.requestId === requestId)) {
          return;
        }
        placedSteers.add(requestId);
        const pending = (store.steersRef.current[sessionId] ?? []).find(
          (s) => s.requestId === requestId,
        );
        const text =
          typeof payload.text === "string" && payload.text ? payload.text : pending?.text;
        const entryId = typeof payload.entry_id === "string" ? payload.entry_id : null;
        const now = Date.now();
        const segment = segmentMessage(payload.result, now);
        const before: ChatMessage[] = segment ? [segment] : [];
        if (payload.before_turn === true && userAt >= 0) {
          // A run recovered after the runtime died placed this steer before this
          // turn's message: it belongs to an earlier turn. Put it in the turn it was
          // sent to if the chat remembers it, else just before this turn's message.
          // Either way the answer it interrupted is not split here: approximate.
          // What that run streamed before it goes before it, in the same turn.
          const anchor =
            pending?.anchor && pending.anchor.start < history.length ? pending.anchor : undefined;
          const placed =
            anchor && text ? placeLateSteer(shown, { requestId, text, entryId, anchor }) : null;
          if (placed) {
            userAt += placed.length - shown.length;
            shown = placed;
          } else if (text) {
            const steerMessage: ChatMessage = {
              role: "user",
              content: text,
              steer: { requestId, entryId, placement: "approximate" },
              turnRequestId,
            };
            shown = [...shown.slice(0, userAt), steerMessage, ...shown.slice(userAt)];
            userAt += 1;
          }
          const at = shown.findIndex((m) => m.steer?.requestId === requestId);
          const into = at >= 0 ? at : userAt;
          shown = [...shown.slice(0, into), ...before, ...shown.slice(into)];
          if (into <= userAt) userAt += before.length;
          // The recovered run's answer to it follows it, up to this turn's own message.
          recoveredAt = (at >= 0 ? at + before.length : into + before.length - 1) + 1;
        } else {
          shown = [...shown, ...before];
          if (text) {
            shown = [
              ...shown,
              {
                role: "user",
                content: text,
                steer: { requestId, entryId, placement: "exact" },
                turnRequestId,
              },
            ];
          }
        }
        if (save) {
          // Kept, out of sight, until a save holding it is acknowledged.
          updateSteers(sessionId, (list) =>
            patchSteer(advanceSteer(list, requestId, "delivered", undefined, entryId), requestId, {
              saving: true,
            }),
          );
        } else {
          // Saved by the server with the turn: shown here, nothing left to place.
          updateSteers(sessionId, (list) => list.filter((s) => s.requestId !== requestId));
        }
        updateSessionMessages(sessionId, shown, { save: false });
        resetTurn(now);
        store.steerStreams.current.delete(requestId);
        store.toReconcile.current.delete(`${sessionId}\0${requestId}`);
      };
      // Where the turn began, for a reattached stream that replays it from there.
      const turnStart = { shown, userAt };

      /**
       * A reattached stream replays the turn from its start: fold it again from
       * there. Steers it places are placed again; nothing is saved until it does.
       */
      const restartFold = () => {
        shown = turnStart.shown;
        userAt = turnStart.userAt;
        recoveredAt = null;
        placedSteers.clear();
        turn = { steps: [], startedAt: turn.startedAt };
        const next = turn;
        setRun(sessionId, (run) => ({ ...run, turn: next, statusMessage: null }));
      };

      /**
       * The stream ended: keep the turn. The server's saved run replaces what was folded
       * here (with this window's attachment thumbnails); without it, the window that
       * started the turn saves its own copy, which the server merges under what it
       * recorded, and loads the saved chat again shortly after.
       */
      const keep = () => {
        const local = store.sessionsRef.current.find((s) => s.id === sessionId)?.messages ?? shown;
        if (serverRun) {
          savedByServer = true;
          const run = serverRun;
          updateSessionMessages(sessionId, withLocalAttachments([...history, ...run], local), {
            save: false,
          });
          const saved = new Set(run.flatMap((m) => (m.steer ? [m.steer.requestId] : [])));
          updateSteers(sessionId, (list) => list.filter((s) => !saved.has(s.requestId)));
          return;
        }
        if (serverSaveFailed) setNotice(sessionId, SERVER_SAVE_FAILED_MESSAGE);
        if (save) updateSessionMessages(sessionId, local);
      };

      /**
       * This turn's own message was placed: what streamed so far was a run
       * recovered from an earlier request, answering a steer of an earlier turn.
       * It is closed off and kept with that turn, before this turn's message.
       */
      const startTurn = (payload: { result?: unknown }) => {
        if (userAt < 0) return;
        const now = Date.now();
        const message = segmentMessage(payload.result, now);
        if (!message) return;
        const into = Math.min(recoveredAt ?? userAt, userAt);
        shown = [...shown.slice(0, into), message, ...shown.slice(into)];
        userAt += 1;
        recoveredAt = null;
        updateSessionMessages(sessionId, shown, { save: false });
        resetTurn(now);
      };

      (async () => {
        // What the turn's pointer becomes when this stream ends: `ended` once the
        // turn's end is saved; kept while the turn may run on unwatched.
        // `forget`: a restored turn the chat cannot follow; it is not tried again.
        let outcome: "ended" | "not_found" | "watching" | "lost" | "forget" = "ended";
        let announced = false;
        try {
          await store.awaitCreate(sessionId);
          let gotResult = false;
          // The turn failed: read on, as the server reports what it saved after it.
          let failure: string | null = null;

          /** Fold one server-sent event of the turn into the chat. */
          const handleEvent = (evt: { event: string; data: string }): "lost" | void => {
            const payload = JSON.parse(evt.data);
            if (evt.event === "delta") {
              updateTurn((t) => ({ ...t, steps: appendDelta(t.steps, "text", payload.text) }));
            } else if (evt.event === "thinking") {
              updateTurn((t) => ({ ...t, steps: appendDelta(t.steps, "thinking", payload.text) }));
            } else if (evt.event === "tool_draft") {
              updateTurn((t) => ({ ...t, steps: startDraft(t.steps, payload) }));
            } else if (evt.event === "tool_args_delta") {
              updateTurn((t) => ({ ...t, steps: appendArgsDelta(t.steps, payload) }));
            } else if (evt.event === "tool_start") {
              updateTurn((t) => ({ ...t, steps: startTool(t.steps, payload) }));
              if (payload.tool === EXPERT_WAIT_TOOL) notify("expert");
            } else if (evt.event === "tool_end") {
              updateTurn((t) => ({ ...t, steps: endTool(t.steps, payload) }));
              if (payload.tool === EXPERT_REQUEST_TOOL && payload.is_error === false) {
                notify("expert");
              }
            } else if (evt.event === "ui") {
              updateTurn((t) => appendLiveBlock(t, payload));
            } else if (evt.event === "status") {
              statusMessage = payload.message ?? null;
              const status = statusMessage;
              setRun(sessionId, (run) => ({ ...run, statusMessage: status }));
              remember();
            } else if (evt.event === "turn_start") {
              startTurn(payload);
            } else if (evt.event === "steer") {
              if (payload.status === "applied") placeSteer(payload);
              else if (typeof payload.request_id === "string") {
                const requestId = payload.request_id;
                updateSteers(sessionId, (list) =>
                  advanceSteer(list, requestId, "withdrawn", payload.reason || undefined),
                );
              }
            } else if (evt.event === "restart") {
              // The server attached to the turn again: it replays from its start.
              restartFold();
            } else if (evt.event === "transcript") {
              if (payload.saved === true && Array.isArray(payload.messages)) {
                serverRun = (payload.messages as ServerMessage[]).map(serverMessageToLocal);
              } else {
                serverSaveFailed = true;
              }
            } else if (evt.event === "noop") {
              // The last answer was complete: nothing was asked of the model or added.
              gotResult = true;
              updateSessionMessages(sessionId, original, { save: false });
              setNotice(sessionId, "Nothing to continue: the last answer is complete.");
            } else if (evt.event === "result") {
              gotResult = true;
              const { entry_id: entryId, ...result } = payload as Record<string, unknown>;
              const blocks = resultToBlocks(result);
              finish(blocks, typeof entryId === "string" && entryId ? entryId : undefined);
              notify(answerEventKind(blocks));
            } else if (evt.event === "error") {
              // Lost, or a turn whose end the store does not settle yet: attach again.
              if (payload.code === "stream_lost" || payload.code === "turn_boundary_unknown") {
                return "lost";
              }
              if (payload.code === "turn_not_found") throw new Error(TURN_NOT_FOUND_MESSAGE);
              if (payload.code === TRANSCRIPT_CONFLICT || payload.code === TURN_RUNNING) {
                throw new TranscriptConflict(payload.detail);
              }
              failure = typeof payload.detail === "string" ? payload.detail : "Request failed";
            }
          };

          /**
           * One stream of the turn. Resolves `lost` when the stream ended or went silent
           * before the turn did, so the turn may still be running; throws for an answer
           * that failed, and when the user stopped the turn.
           */
          const streamOnce = async (reattach: boolean): Promise<"done" | "lost"> => {
            failure = null;
            const ended = await openTurnStream({
              url: plan.url,
              body: plan.body,
              projectId: plan.projectId,
              controller,
              reattach,
              onOpen: () => {
                if (reattach) restartFold();
                setConnection({ state: "live", attempt: 0 });
                // The server started the turn (or this window reattached to it): the user's
                // other windows showing the chat follow it now.
                if (!plan.observe && !announced && typeof owner === "string") {
                  announced = true;
                  announceTurn(owner, sessionId);
                }
              },
              // Heartbeats carry no event: only the turn's own events count as an update.
              onChunk: (count) => {
                if (count > 0) setConnection({ lastUpdateAt: Date.now() });
              },
              onEvent: handleEvent,
            });
            if (ended === "lost") return "lost";
            if (failure !== null) throw new Error(failure);
            return gotResult ? "done" : lostUnlessAborted(controller);
          };

          // Reattach after a dropped stream, never resending: the runtime replays
          // the turn from its start, or says it never got the message.
          let reattach = plan.reattach;
          for (let attempt = 1; (await streamOnce(reattach)) === "lost"; attempt++) {
            if (attempt > MAX_REATTACH_ATTEMPTS) {
              outcome = "lost";
              throw new Error(CONNECTION_LOST_MESSAGE);
            }
            setConnection({ state: "reconnecting", attempt });
            await abortableDelay(reattachDelay(attempt), controller.signal);
            reattach = true;
          }
          keep();
        } catch (err) {
          if (controller.signal.aborted) {
            // Keep whatever had streamed, like ChatGPT/Claude do on Stop. The server records
            // the turn's end as stopped too; this copy is replaced by it once loaded.
            if (controller.signal.reason === "stop") {
              finish({
                blocks: stoppedBlocks(turn),
                assessment: null,
                stopped: true,
              });
              keep();
            } else {
              // Nobody watches here any more (signed out, another project, the
              // provider gone), but the turn runs on: its pointer stays.
              outcome = "watching";
            }
            return;
          }
          const message = err instanceof Error ? err.message : "Request failed";
          if (err instanceof TranscriptConflict) {
            // Nothing was sent: the saved chat changed in another window, or another answer
            // runs. Show the chat as saved, and give the message back to write again.
            outcome = "forget";
            if (plan.draft) returnChatDraft(sessionId, plan.draft);
            setNotice(sessionId, message);
            updateSessionMessages(sessionId, original, { save: false });
            void apiGetSession(sessionId)
              .then((detail) => {
                if (store.controllers.current.has(sessionId)) return;
                const local =
                  store.sessionsRef.current.find((s) => s.id === sessionId)?.messages ?? [];
                updateSessionMessages(
                  sessionId,
                  withLocalAttachments(detail.messages.map(serverMessageToLocal), local),
                  { save: false },
                );
              })
              .catch(() => {
                /* the next check loads it */
              });
            return;
          }
          if (message === TURN_NOT_FOUND_MESSAGE) outcome = "not_found";
          if (continuing && turn.steps.length === 0 && shown.length === history.length) {
            // A refused continue changed nothing: show the chat as it was, and why.
            updateSessionMessages(sessionId, original, { save: false });
            setNotice(sessionId, message);
            return;
          }
          if (plan.restored && outcome !== "not_found" && outcome !== "lost") {
            // A restored turn the chat could not follow: the saved chat stays as it
            // was, nothing is claimed about the turn, and the notice says why.
            updateSessionMessages(sessionId, original, { save: false });
            outcome = "forget";
            setNotice(sessionId, `Could not reconnect to the answer: ${message}`);
            return;
          }
          // What streamed before the failure stays, as an unfinished answer ahead of the error.
          const partial = failedTurnPayload(turn, Date.now());
          updateSessionMessages(
            sessionId,
            [
              ...shown,
              ...(partial
                ? [{ role: "assistant" as const, content: JSON.stringify(partial), turnRequestId }]
                : []),
              { role: "assistant", content: `Error: ${message}`, turnRequestId },
            ],
            { save: false },
          );
          keep();
          notify("failed", message);
        } finally {
          if (store.controllers.current.get(sessionId) === controller) {
            store.controllers.current.delete(sessionId);
            setRun(sessionId, null);
          }
          if (store.turnRequests.current.get(sessionId) === turnRequestId) {
            store.turnRequests.current.delete(sessionId);
            store.turnAnchors.current.delete(sessionId);
            store.turnProjects.current.delete(sessionId);
          }
          // The stream ended without saying where these steers landed: a stop or a dropped
          // connection may have come just after the answer read one. Ask the runtime.
          updateSteers(sessionId, settleOpenSteers);
          store.afterStream.current(sessionId, controller);
          if (plan.observe) {
            store.observed.current.delete(sessionId);
            // The server's saved run is shown already; otherwise it replaces what was
            // folded here once a saved copy holds it.
            if (!savedByServer) store.unconfirmedFold.current.add(sessionId);
            if (outcome !== "watching" && !savedByServer) store.afterObserved.current(sessionId);
            // Left unwatched here (another project, signed out): followed again when asked.
            else if (store.followedTurns.current.get(sessionId) === turnRequestId) {
              store.followedTurns.current.delete(sessionId);
            }
          } else if (typeof owner === "string" && owner === store.ownerRef.current) {
            if (outcome === "not_found" || outcome === "forget" || savedByServer) {
              // The server holds the turn's end: a reload has nothing of it left to restore.
              forgetStoredTurn(owner, sessionId, turnRequestId);
            } else if (outcome === "ended") {
              // Forgotten once the transcript holding the turn's end is saved.
              patchStoredTurn(owner, sessionId, turnRequestId, { ended: true });
              store.endedTurns.current.set(sessionId, {
                requestId: turnRequestId,
                seq: store.transcriptSeq.current.get(sessionId) ?? 0,
              });
              // What the server recorded replaces this window's copy once it is loaded.
              store.afterObserved.current(sessionId);
            }
          }
          // Followed again once the user is back in the turn's project.
          if (outcome === "watching" && controller.signal.reason === DETACHED) {
            store.setResumeTick((tick) => tick + 1);
          }
        }
      })();
    },
    [store, updateSessionMessages],
  );
}
