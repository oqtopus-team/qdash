import type { PluginHookSetting } from "@/schemas";

type EventInfo = { label: string; description: string; isFailure?: boolean };

/** Lifecycle events QDash emits, in display order; plugins may declare others. */
const EVENT_INFO: Record<string, EventInfo> = {
  "task.failed": {
    label: "Task failed",
    description: "A calibration task ended with an error",
    isFailure: true,
  },
  "task.completed": { label: "Task completed", description: "A calibration task finished" },
  "execution.started": { label: "Execution started", description: "A calibration run started" },
  "execution.completed": {
    label: "Execution finished",
    description: "A calibration run ended, whatever its status",
  },
  "parameters.updated": {
    label: "Parameters updated",
    description: "Parameters were changed outside a task run",
  },
  "forum.post.created": { label: "New thread", description: "A Forum thread was created" },
  "forum.reply.created": { label: "New reply", description: "A Forum thread got a reply" },
  "forum.status.changed": {
    label: "Status changed",
    description: "The status of a Forum thread changed",
  },
  "agent.intervention": {
    label: "Intervention",
    description: "An agent asked for help, or its request was answered",
  },
  "agent.session": { label: "Session", description: "An agent session started or ended" },
};

const EVENT_ORDER = Object.keys(EVENT_INFO);

const CATEGORIES = [
  { label: "Execution & tasks", prefixes: ["execution", "task", "parameters"] },
  { label: "Forum", prefixes: ["forum"] },
  { label: "Agent", prefixes: ["agent"] },
];
const OTHER = "Other";

export type HookEventCategory = {
  label: string;
  events: (Partial<EventInfo> & { name: string })[];
};

function categoryOf(event: string): string {
  const [prefix = ""] = event.split(".");
  return CATEGORIES.find(({ prefixes }) => prefixes.includes(prefix))?.label ?? OTHER;
}

function displayRank(event: string): number {
  const index = EVENT_ORDER.indexOf(event);
  return index === -1 ? EVENT_ORDER.length : index;
}

/** Events an admin can choose: the subscribed ones, and any other a catch-all hook's override names. */
export function selectableEvents(hook: PluginHookSetting): string[] {
  const extra = hook.subscribes_to_all ? (hook.events ?? []) : [];
  return [...new Set([...hook.subscribed_events, ...extra])];
}

/**
 * The stored `events` override without events the hook no longer receives, such as those a plugin
 * upgrade removed: the API rejects a save that names them. Null and an empty list stay as they are.
 */
export function currentEvents(hook: PluginHookSetting): string[] | null {
  if (hook.events === null || hook.subscribes_to_all) return hook.events;
  return hook.events.filter((event) => hook.subscribed_events.includes(event));
}

/** Groups events by category, leaving out empty categories. */
export function groupHookEvents(events: string[]): HookEventCategory[] {
  const sorted = [...events].sort((a, b) => displayRank(a) - displayRank(b));
  return [...CATEGORIES.map(({ label }) => label), OTHER]
    .map((label) => ({
      label,
      events: sorted
        .filter((name) => categoryOf(name) === label)
        .map((name) => ({ name, ...EVENT_INFO[name] })),
    }))
    .filter((category) => category.events.length > 0);
}

/**
 * The `events` override after turning `changed` on or off. Selecting every event gives null,
 * which leaves the choice to the plugin again, so events it adds later are delivered too.
 */
export function withEventsSelected(
  hook: PluginHookSetting,
  changed: string[],
  selected: boolean,
): string[] | null {
  const all = selectableEvents(hook);
  const next = all.filter((event) =>
    changed.includes(event) ? selected : (hook.events?.includes(event) ?? true),
  );
  return next.length === all.length ? null : next;
}
