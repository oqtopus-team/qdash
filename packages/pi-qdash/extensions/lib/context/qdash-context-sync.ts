/** Keeping the QDash context persisted, shown in the status line, and pointed at a chip. */

import type { ExtensionAPI, Theme } from "@earendil-works/pi-coding-agent";

import {
  CONTEXT_ENTRY_TYPE,
  contextStatusLine,
  qdashContext,
  saveGlobalContext,
  setQDashContext,
} from "./qdash-context.js";
import { makeClient } from "../connection/qdash-client.js";

export type QDashContextUi = {
  ui: {
    theme?: Theme;
    setStatus: (key: string, value: string) => void;
    setWidget?: (key: string, lines: string[]) => void;
  };
};

export type QDashContextSync = {
  /** Record the current context in the session and in the global context file. */
  persistContext(): void;
  /** Show the current context in the status line. */
  refreshContextUi(ctx: QDashContextUi): void;
  /** Select the default chip when none is selected; true when one was selected. */
  ensureActiveChip(): Promise<boolean>;
};

export function createQDashContextSync(pi: ExtensionAPI): QDashContextSync {
  const persistContext = () => {
    const context = { ...qdashContext() };
    pi.appendEntry(CONTEXT_ENTRY_TYPE, context);
    saveGlobalContext(context);
  };

  const refreshContextUi = (ctx: QDashContextUi) => {
    ctx.ui.setStatus("qdash", contextStatusLine(ctx.ui.theme));
  };

  const ensureActiveChip = async () => {
    if (qdashContext().chipId) return false;
    const client = await makeClient({ profile: qdashContext().profile });
    setQDashContext({ ...qdashContext(), chipId: await client.getDefaultChipId() });
    return true;
  };

  return { persistContext, refreshContextUi, ensureActiveChip };
}
