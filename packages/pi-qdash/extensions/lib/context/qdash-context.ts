/**
 * The QDash context of a pi session: the selected profile, chip, target and
 * agent session, which tools default to, the status line that shows them, and
 * their persistence in the session and in the global context file.
 */

import { dirname } from "node:path";
import { existsSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";

import type { Theme } from "@earendil-works/pi-coding-agent";

import { activeQDashConnectionScope } from "../connection/connection-scope.js";
import { selectedProfile, shouldUseEnv } from "../connection/connection.js";
import { qdashContextPath } from "./context-path.js";
import { validateInvestigationContext, type TimeseriesInvestigationContext } from "./investigation-context.js";
import { shortId } from "../render/payload.js";

export type QDashContextState = {
  profile?: string;
  chipId?: string;
  agentSessionId?: string;
  qid?: string;
  couplingId?: string;
  taskName?: string;
  lastExecutionId?: string;
  lastTaskId?: string;
  investigation?: TimeseriesInvestigationContext;
};

export const CONTEXT_ENTRY_TYPE = "qdash-context";
let globalContext: QDashContextState = {};

/** The current QDash context: the connection scope's when a host opened one, else the session's. */
export function qdashContext(): QDashContextState {
  return activeQDashConnectionScope()?.context ?? globalContext;
}

/** Replace the current QDash context (the connection scope's inside one). */
export function setQDashContext(context: QDashContextState): void {
  const scope = activeQDashConnectionScope();
  if (scope) scope.context = context;
  else globalContext = context;
}

export function applyQDashContext<T extends { profile?: string; chipId?: string; sessionId?: string }>(params: T): T {
  const currentContext = qdashContext();
  return {
    ...params,
    profile: params.profile ?? currentContext.profile,
    chipId: params.chipId ?? currentContext.chipId,
    sessionId: params.sessionId ?? currentContext.agentSessionId,
  };
}

export function contextSummary(): string {
  const currentContext = qdashContext();
  const profile = currentContext.profile ?? "env/default";
  const chip = currentContext.chipId ?? "auto-chip";
  const session = currentContext.agentSessionId ? ` session:${shortId(currentContext.agentSessionId)}` : "";
  const target = currentContext.qid
    ? ` q${currentContext.qid}`
    : currentContext.couplingId
      ? ` c${currentContext.couplingId}`
      : "";
  const investigation = currentContext.investigation?.name ? ` investigation:${currentContext.investigation.name}` : "";
  return `qdash ${profile} ${chip}${target}${session}${investigation}`;
}

export function contextStatusLine(theme?: Theme): string {
  const currentContext = qdashContext();
  const accent = (value: string) => (theme ? theme.fg("accent", value) : value);
  const dim = (value: string) => (theme ? theme.fg("dim", value) : value);
  const success = (value: string) => (theme ? theme.fg("success", value) : value);
  const warn = (value: string) => (theme ? theme.fg("warning", value) : value);
  const profile = currentContext.profile ?? (shouldUseEnv({}) ? "env" : selectedProfile({}));
  const chip = currentContext.chipId ?? "auto";
  const session = currentContext.agentSessionId ? shortId(currentContext.agentSessionId, 8) : "none";
  const target = currentContext.qid
    ? `q${currentContext.qid}`
    : currentContext.couplingId
      ? `c${currentContext.couplingId}`
      : "none";
  const profileText = `${dim("profile")} ${success(profile)}`;
  const chipText = `${dim("chip")} ${currentContext.chipId ? success(chip) : warn(chip)}`;
  const targetText = `${dim("target")} ${currentContext.qid || currentContext.couplingId ? success(target) : dim(target)}`;
  const sessionText = `${dim("agent")} ${currentContext.agentSessionId ? success(session) : dim(session)}`;
  return [`${accent("◆")} ${accent("QDash")}`, profileText, `${accent("▣")} ${chipText}`, targetText, sessionText].join(
    dim("  │  "),
  );
}

export function isQDashContextState(value: unknown): value is QDashContextState {
  if (!value || typeof value !== "object") return false;
  const context = value as QDashContextState;
  const stringsValid = [
    context.profile,
    context.chipId,
    context.agentSessionId,
    context.qid,
    context.couplingId,
    context.taskName,
    context.lastExecutionId,
    context.lastTaskId,
  ].every((item) => item === undefined || typeof item === "string");
  if (!stringsValid) return false;
  if (context.investigation === undefined) return true;
  try {
    validateInvestigationContext(context.investigation);
    return true;
  } catch {
    return false;
  }
}

export function loadGlobalContext(): QDashContextState {
  try {
    const path = qdashContextPath();
    if (!existsSync(path)) return {};
    const data = JSON.parse(readFileSync(path, "utf8"));
    return isQDashContextState(data) ? data : {};
  } catch {
    return {};
  }
}

export function saveGlobalContext(context: QDashContextState): void {
  const { investigation: _investigation, ...globalContext } = context;
  const path = qdashContextPath();
  mkdirSync(dirname(path), { recursive: true });
  writeFileSync(path, `${JSON.stringify(globalContext, null, 2)}\n`, "utf8");
}

export function adoptContextFromToolInput(input: unknown): boolean {
  if (!input || typeof input !== "object") return false;
  const params = input as {
    profile?: unknown;
    chipId?: unknown;
    sessionId?: unknown;
    qid?: unknown;
    couplingId?: unknown;
    taskName?: unknown;
    taskId?: unknown;
    executionId?: unknown;
    useEnv?: unknown;
  };
  let currentContext = qdashContext();
  let changed = false;

  if (typeof params.profile === "string" && params.profile.trim()) {
    const profile = params.profile.trim();
    if (currentContext.profile !== profile) {
      const { chipId: _chipId, ...rest } = currentContext;
      currentContext = { ...rest, profile };
      changed = true;
    }
  } else if (params.useEnv === true && currentContext.profile !== undefined) {
    const { profile: _profile, chipId: _chipId, ...rest } = currentContext;
    currentContext = rest;
    changed = true;
  }

  if (typeof params.chipId === "string" && params.chipId.trim() && currentContext.chipId !== params.chipId.trim()) {
    currentContext = { ...currentContext, chipId: params.chipId.trim() };
    changed = true;
  }

  if (
    typeof params.sessionId === "string" &&
    params.sessionId.trim() &&
    currentContext.agentSessionId !== params.sessionId.trim()
  ) {
    currentContext = { ...currentContext, agentSessionId: params.sessionId.trim() };
    changed = true;
  }

  if (typeof params.qid === "string" && params.qid.trim() && currentContext.qid !== params.qid.trim()) {
    const { couplingId: _couplingId, ...rest } = currentContext;
    currentContext = { ...rest, qid: params.qid.trim() };
    changed = true;
  }

  if (
    typeof params.couplingId === "string" &&
    params.couplingId.trim() &&
    currentContext.couplingId !== params.couplingId.trim()
  ) {
    const { qid: _qid, ...rest } = currentContext;
    currentContext = { ...rest, couplingId: params.couplingId.trim() };
    changed = true;
  }

  if (
    typeof params.taskName === "string" &&
    params.taskName.trim() &&
    currentContext.taskName !== params.taskName.trim()
  ) {
    currentContext = { ...currentContext, taskName: params.taskName.trim() };
    changed = true;
  }

  if (typeof params.taskId === "string" && params.taskId.trim() && currentContext.lastTaskId !== params.taskId.trim()) {
    currentContext = { ...currentContext, lastTaskId: params.taskId.trim() };
    changed = true;
  }

  if (
    typeof params.executionId === "string" &&
    params.executionId.trim() &&
    currentContext.lastExecutionId !== params.executionId.trim()
  ) {
    currentContext = { ...currentContext, lastExecutionId: params.executionId.trim() };
    changed = true;
  }

  if (changed) setQDashContext(currentContext);
  return changed;
}
