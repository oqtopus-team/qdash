import { defineAppHotkeys } from "@tanstack/react-hotkeys";

/**
 * Display groups for the keyboard shortcuts dialog, in the order it lists them. Each app hotkey's
 * `meta.group` holds one of these labels.
 */
export const HOTKEY_GROUPS = [
  "General",
  "Navigation",
  "Task Results",
  "Workflow editor",
  "Metric script editor",
  "Chat",
] as const;

/**
 * Every app-wide keyboard shortcut. Components register an entry with
 * `useHotkey(appHotkeys[id], callback)` where the action lives, and the keyboard shortcuts dialog
 * lists the same entries, so a binding, its platform label, and the cheat sheet never drift apart.
 *
 * Chords other than zoom use `requireReset` so a held key fires once, as the hand-written
 * listeners ignored `event.repeat`; zoom keeps repeating while held.
 */
export const appHotkeys = defineAppHotkeys({
  "palette.toggle": {
    hotkey: "Mod+K",
    meta: { name: "Open command palette", group: "General" },
    options: { requireReset: true },
  },
  "palette.commands": {
    hotkey: "Mod+Shift+K",
    meta: { name: "Open command palette in command mode", group: "General" },
    options: { requireReset: true },
  },
  "search.focus": {
    hotkey: "/",
    meta: { name: "Focus page search", group: "General" },
    options: { requireReset: true },
  },
  "sidebar.toggle": {
    hotkey: "[",
    meta: { name: "Toggle sidebar", group: "General" },
    options: { requireReset: true },
  },
  "help.toggle": {
    hotkey: "?",
    meta: { name: "Show keyboard shortcuts", group: "General" },
    options: { requireReset: true },
  },
  // Listed for the cheat sheet only: each dialog, panel, and search field closes on Escape
  // through its own handler, scoped to the overlay it dismisses.
  "overlay.close": {
    hotkey: "Escape",
    meta: { name: "Close dialog / clear search", group: "General" },
  },
  "nav.home": { hotkey: ["G", "H"], meta: { name: "Go to Home", group: "Navigation" } },
  "nav.overview": { hotkey: ["G", "O"], meta: { name: "Go to Overview", group: "Navigation" } },
  "nav.chip": { hotkey: ["G", "C"], meta: { name: "Go to Chip", group: "Navigation" } },
  "nav.metrics": { hotkey: ["G", "M"], meta: { name: "Go to Metrics", group: "Navigation" } },
  "nav.execution": { hotkey: ["G", "E"], meta: { name: "Go to Execution", group: "Navigation" } },
  "nav.taskResults": {
    hotkey: ["G", "T"],
    meta: { name: "Go to Task Results", group: "Navigation" },
  },
  "nav.analysis": { hotkey: ["G", "A"], meta: { name: "Go to Analysis", group: "Navigation" } },
  "nav.workflow": { hotkey: ["G", "W"], meta: { name: "Go to Workflow", group: "Navigation" } },
  "nav.forum": { hotkey: ["G", "F"], meta: { name: "Go to Forum", group: "Navigation" } },
  "nav.settings": { hotkey: ["G", "S"], meta: { name: "Go to Settings", group: "Navigation" } },
  // The Compact preview table. Keys that move the cursor repeat while held.
  "taskResults.nextRow": {
    hotkey: { default: "J", alternates: ["ArrowDown"] },
    meta: { name: "Next result", group: "Task Results" },
  },
  "taskResults.previousRow": {
    hotkey: { default: "K", alternates: ["ArrowUp"] },
    meta: { name: "Previous result", group: "Task Results" },
  },
  "taskResults.halfPageDown": {
    hotkey: { default: "Control+D", alternates: ["PageDown"] },
    meta: { name: "Half a page down", group: "Task Results" },
  },
  "taskResults.halfPageUp": {
    hotkey: { default: "Control+U", alternates: ["PageUp"] },
    meta: { name: "Half a page up", group: "Task Results" },
  },
  "taskResults.firstRow": {
    hotkey: { default: ["G", "G"], alternates: ["Home"] },
    meta: { name: "First result", group: "Task Results" },
    options: { timeout: 500 },
  },
  "taskResults.lastRow": {
    hotkey: { default: "Shift+G", alternates: ["End"] },
    meta: { name: "Last loaded result", group: "Task Results" },
  },
  "taskResults.openRow": {
    hotkey: { default: "Enter", alternates: ["O"] },
    meta: { name: "Preview result", group: "Task Results" },
    options: { requireReset: true },
  },
  "taskResults.previewFigure": {
    hotkey: "Space",
    meta: { name: "Enlarge or close figure", group: "Task Results" },
  },
  "taskResults.nextFigure": {
    hotkey: { default: "L", alternates: ["ArrowRight"] },
    meta: { name: "Next enlarged figure", group: "Task Results" },
  },
  "taskResults.previousFigure": {
    hotkey: { default: "H", alternates: ["ArrowLeft"] },
    meta: { name: "Previous enlarged figure", group: "Task Results" },
  },
  "workflow.commandPalette": {
    hotkey: "Mod+Shift+P",
    meta: { name: "Open editor command palette", group: "Workflow editor" },
  },
  "workflow.zoomIn": {
    // `Mod++` also matches the numpad plus and Shift+= on layouts that report `+`.
    hotkey: { default: "Mod+=", alternates: ["Mod++"] },
    meta: { name: "Zoom in", group: "Workflow editor" },
  },
  "workflow.zoomOut": {
    hotkey: "Mod+-",
    meta: { name: "Zoom out", group: "Workflow editor" },
  },
  "workflow.zoomReset": {
    hotkey: "Mod+0",
    meta: { name: "Reset zoom", group: "Workflow editor" },
  },
  "workflow.togglePanel": {
    hotkey: "Mod+`",
    meta: { name: "Toggle bottom panel", group: "Workflow editor" },
    options: { requireReset: true },
  },
  "metricScript.save": {
    hotkey: "Mod+S",
    meta: { name: "Save script", group: "Metric script editor" },
    options: { requireReset: true },
  },
  "chat.new": {
    hotkey: "Mod+Shift+O",
    meta: { name: "Start a new chat", group: "Chat" },
    options: { requireReset: true },
  },
});

declare module "@tanstack/react-hotkeys" {
  interface Register {
    appHotkeys: typeof appHotkeys;
  }
}
