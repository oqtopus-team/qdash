/**
 * The tokens and cost of one chat turn: the sum of the `usage` every assistant
 * message the turn committed reports, over every run the turn started (tool
 * rounds, steers, a wrap-up). Read from the conversation's raw entries, which
 * keep what a compaction left behind, so a compacted turn still counts in full.
 */
import { UserEntry, type Cursor, type EntryId, type EntryRecord } from "@earendil-works/pi-durable";

import type { TurnUsage } from "../presentation/events.ts";

/** Entries read per page while summing a turn. */
const PAGE_SIZE = 200;

/** The usage fields of an assistant message, as Pi records them. */
interface MessageUsage {
  input?: unknown;
  output?: unknown;
  cacheRead?: unknown;
  cacheWrite?: unknown;
  totalTokens?: unknown;
  cost?: { total?: unknown };
}

/** A token count as the presentation contract carries it: a non-negative integer. */
function count(value: unknown): number {
  return typeof value === "number" && Number.isFinite(value) && value > 0 ? Math.round(value) : 0;
}

/**
 * Sum the usage of the assistant messages among `entries`. Undefined when none
 * reports any tokens or cost: a provider that reports nothing is not a free turn.
 */
export function sumTurnUsage(entries: Iterable<Pick<EntryRecord, "model">>): TurnUsage | undefined {
  let input = 0;
  let output = 0;
  let cacheRead = 0;
  let cacheWrite = 0;
  let total = 0;
  let cost = 0;
  let costReported = false;
  for (const entry of entries) {
    for (const message of entry.model ?? []) {
      if (message.role !== "assistant") continue;
      const usage = (message as { usage?: MessageUsage }).usage;
      if (!usage) continue;
      const parts =
        count(usage.input) + count(usage.output) + count(usage.cacheRead) + count(usage.cacheWrite);
      input += count(usage.input);
      output += count(usage.output);
      cacheRead += count(usage.cacheRead);
      cacheWrite += count(usage.cacheWrite);
      // A provider that leaves the total out still reports its parts.
      total += count(usage.totalTokens) || parts;
      if (typeof usage.cost?.total === "number" && Number.isFinite(usage.cost.total)) {
        cost += usage.cost.total;
        costReported = true;
      }
    }
  }
  if (total === 0 && cost === 0) return undefined;
  return {
    input_tokens: input,
    output_tokens: output,
    ...(cacheRead > 0 ? { cache_read_tokens: cacheRead } : {}),
    ...(cacheWrite > 0 ? { cache_write_tokens: cacheWrite } : {}),
    total_tokens: total,
    ...(costReported && cost > 0 ? { cost_usd: cost } : {}),
  };
}

/** What `turnUsage` reads: a conversation's raw, fork-aware history, as `Conversation.entries()`. */
interface EntryReader<C> {
  entries(
    query: { minEntryId?: EntryId; maxEntryId?: EntryId; order?: "ascending" | "descending" },
    limit: number,
    cursor: Cursor | undefined,
    context: C,
  ): Promise<{ readonly items: readonly EntryRecord[]; readonly next?: Cursor }>;
}

/**
 * The usage of a turn that answered with `answer`: the entries after `start`
 * (the turn's own message) through `answer`. Without `start` (a continue places
 * no message of its own), the turn began after the newest user input before
 * `answer`, so a retried request reads the same range as the first.
 */
export async function turnUsage<C>(
  conversation: EntryReader<C>,
  start: EntryId | undefined,
  answer: EntryId,
  context: C,
): Promise<TurnUsage | undefined> {
  const entries: EntryRecord[] = [];
  let cursor: Cursor | undefined;
  if (start !== undefined) {
    do {
      const page = await conversation.entries(
        cursor
          ? { minEntryId: start, maxEntryId: answer }
          : { minEntryId: start, maxEntryId: answer, order: "ascending" },
        PAGE_SIZE,
        cursor,
        context,
      );
      entries.push(...page.items.filter((entry) => entry.id !== start));
      cursor = page.next;
    } while (cursor);
    return sumTurnUsage(entries);
  }
  scan: do {
    const page = await conversation.entries(
      cursor ? { maxEntryId: answer } : { maxEntryId: answer, order: "descending" },
      PAGE_SIZE,
      cursor,
      context,
    );
    for (const entry of page.items) {
      if (UserEntry.is(entry)) break scan;
      entries.push(entry);
    }
    cursor = page.next;
  } while (cursor);
  return sumTurnUsage(entries);
}
