/**
 * Synthetic benchmark of the compact Task Results view's data path: preparing the first visible
 * rows, filtering while typing, and reading cached figure previews, with the size of the list
 * payloads and the heap the rows take. It measures the view's own modules in this process,
 * without a browser, network, or React, so it covers neither layout nor paint.
 *
 * Usage, from the repository root: bun run ui/scripts/bench-task-results.ts
 */
import { arch, cpus, release, totalmem, type } from "node:os";

import {
  FigurePreviewCache,
  type FigurePreviewVariant,
  figureVersion,
} from "../src/features/task-results/browse/figurePreviewCache";
import { type LoadedPage, mergeFreshest } from "../src/features/task-results/browse/loadedResults";
import {
  DEFAULT_CRITERIA,
  type TaskResultsCriteria,
  filterTaskResultsWithCounts,
} from "../src/features/task-results/browse/taskResultsFilter";
import type { TaskResultListItem } from "../src/schemas";

const DATASET_SIZES = [10_000, 100_000];
/** The first page, the largest local index, and every result, as the view may load them. */
const FIRST_PAGE_ROWS = 50;
const INDEX_ROWS = 5_000;
const PAGE_ROWS = 500;
/** Rows a tall window shows, with the table's overscan. */
const VISIBLE_ROWS = 30;
const FIRST_ROWS_RUNS = 15;
const FILTER_ROUNDS = 20;
const LOOKUPS = 50_000;
/** Lookups timed together, as one is shorter than the clock's resolution. */
const LOOKUP_BATCH = 100;
/** Typical encoded sizes of the two resized variants. */
const FIGURE_BYTES: Record<FigurePreviewVariant, number> = {
  thumbnail: 6 * 1024,
  preview: 60 * 1024,
};

const TASKS = ["CheckRabi", "CheckT1", "CheckT2Echo", "CheckRamsey", "CreateHPIPulse", "CheckCR"];
const STATUSES = ["completed", "completed", "completed", "failed", "running", "cancelled"];
const MESSAGES = [
  "",
  "Fit did not converge after 200 iterations",
  "R2 below threshold: 0.41 < 0.90",
  "Readout SNR is low; amplitude adjusted",
];
/** None, one, and many figures per row. */
const FIGURE_COUNTS = [0, 1, 1, 3, 24];

/** Results in the API's order, newest first; the same ones on every run. */
function createResults(count: number): TaskResultListItem[] {
  const newest = Date.UTC(2026, 9, 31);
  return Array.from({ length: count }, (_, index) => {
    const qubit = (index * 7) % 144;
    return {
      task_id: `00000000-0000-4000-8000-${index.toString(16).padStart(12, "0")}`,
      task_name: TASKS[index % TASKS.length],
      qid: index % 4 === 0 ? `${qubit}-${qubit + 1}` : String(qubit),
      chip_id: index % 3 === 0 ? "144Q" : "64Q",
      status: STATUSES[(index * 5) % STATUSES.length],
      execution_id: `202610${String(31 - (Math.floor(index / 400) % 31)).padStart(2, "0")}-${String(index % 40).padStart(3, "0")}`,
      username: index % 5 === 0 ? "operator" : "admin",
      message: MESSAGES[(index * 3) % MESSAGES.length],
      figure_count: FIGURE_COUNTS[index % FIGURE_COUNTS.length],
      start_at: new Date(newest - index * 30_000).toISOString(),
      elapsed_time: "0:00:12",
    };
  });
}

function typing(name: "qid" | "message" | "executionId" | "includeText", text: string) {
  return Array.from({ length: text.length }, (_, index) => ({ [name]: text.slice(0, index + 1) }));
}

const SCENARIOS: Array<{ name: string; steps: Array<Partial<TaskResultsCriteria>> }> = [
  { name: "typing a target", steps: typing("qid", "12-13") },
  { name: "typing a message", steps: typing("message", "converge") },
  { name: "typing an execution", steps: typing("executionId", "20261031-003") },
  { name: "typing part of a task id", steps: typing("includeText", "8000-0000") },
  { name: "typing include words", steps: typing("includeText", "rabi converge") },
  {
    name: "include + exclude + target",
    steps: typing("qid", "12").flatMap((target) => [
      { ...target, includeText: "check", excludeText: "t1 snr" },
      { ...target, includeText: "check fit", excludeText: "t1 snr", status: "failed" },
    ]),
  },
  {
    name: "status, task, and oldest first",
    steps: [
      { status: "failed" },
      { status: "failed", taskName: "CheckRamsey" },
      { status: "failed", taskName: "CheckRamsey", sortOrder: "asc" },
      { sortOrder: "asc" },
    ],
  },
];

function percentile(samples: number[], fraction: number): number {
  const sorted = [...samples].sort((a, b) => a - b);
  return sorted[Math.min(sorted.length - 1, Math.ceil(sorted.length * fraction) - 1)];
}

function time(run: () => unknown): number {
  const start = performance.now();
  run();
  return performance.now() - start;
}

const ms = (value: number) => `${value.toFixed(value < 0.1 ? 5 : 2)} ms`;
const mib = (bytes: number) => `${(bytes / 1024 / 1024).toFixed(2)} MiB`;

function report(label: string, samples: number[]): void {
  const p50 = ms(percentile(samples, 0.5)).padStart(11);
  const p95 = ms(percentile(samples, 0.95)).padStart(11);
  const max = ms(Math.max(...samples)).padStart(11);
  console.log(`  ${label.padEnd(34)} p50 ${p50}   p95 ${p95}   max ${max}   n=${samples.length}`);
}

function pagesOf(results: TaskResultListItem[]): LoadedPage[] {
  return Array.from({ length: Math.ceil(results.length / PAGE_ROWS) }, (_, page) => ({
    items: results.slice(page * PAGE_ROWS, (page + 1) * PAGE_ROWS),
    total: results.length,
    skip: page * PAGE_ROWS,
    limit: PAGE_ROWS,
    status_counts: {},
    requestedAt: page,
  }));
}

const size = (bytes: number) =>
  bytes < 1024 * 1024 ? `${(bytes / 1024).toFixed(1)} KiB` : mib(bytes);

/** The JSON the rows take, uncompressed. */
function reportPayload(label: string, results: TaskResultListItem[]): void {
  const bytes = new TextEncoder().encode(JSON.stringify(results)).length;
  const perRow = Math.round(bytes / results.length);
  console.log(
    `  ${label.padEnd(34)} ${size(bytes).padStart(11)}   ${perRow} bytes/row   ${results.length.toLocaleString("en-US")} rows`,
  );
}

function heapUsed(): number {
  if (process.versions.bun) Bun.gc(true);
  else globalThis.gc?.();
  return process.memoryUsage().heapUsed;
}

/**
 * The heap that parsed rows, their merged map, and their prepared filter text take. The report
 * reads each of them after the second measurement, so none is collected before it; the JSON must
 * stay as well, as it is part of the first.
 */
function reportHeap(label: string, results: TaskResultListItem[]): void {
  const body = JSON.stringify(pagesOf(results));
  const before = heapUsed();
  const pages = JSON.parse(body) as LoadedPage[];
  const merged = mergeFreshest(pages);
  // The prepared filter text lives as long as this array.
  const rows = Array.from(merged.values(), ({ item }) => item);
  const shown = filterTaskResultsWithCounts(rows, DEFAULT_CRITERIA).items;
  const after = heapUsed();
  const held = [merged.size, rows.length, shown.length].map((count) =>
    count.toLocaleString("en-US"),
  );
  console.log(
    `  ${label.padEnd(34)} ${mib(after - before).padStart(11)}   ${held[0]} merged, ${held[1]} prepared, and ${held[2]} shown rows held from ${pages.length} pages (${size(body.length)} of JSON)`,
  );
}

function benchFilters(results: TaskResultListItem[]): void {
  // A new array each time, so the lowercased and sorted rows are prepared again.
  const firstRows = Array.from({ length: FIRST_ROWS_RUNS }, () => {
    const loaded = [...results];
    return time(() =>
      filterTaskResultsWithCounts(loaded, DEFAULT_CRITERIA).items.slice(0, VISIBLE_ROWS),
    );
  });
  report("first visible rows (cold index)", firstRows);

  filterTaskResultsWithCounts(results, DEFAULT_CRITERIA);
  const all: number[] = [];
  for (const { name, steps } of SCENARIOS) {
    const samples: number[] = [];
    for (let round = 0; round < FILTER_ROUNDS; round += 1) {
      for (const step of steps) {
        const criteria = { ...DEFAULT_CRITERIA, ...step };
        samples.push(
          time(() => filterTaskResultsWithCounts(results, criteria).items.slice(0, VISIBLE_ROWS)),
        );
      }
    }
    report(`filter: ${name}`, samples);
    all.push(...samples);
  }
  report("filter: all scenarios", all);
}

async function benchFigureCache(results: TaskResultListItem[]): Promise<void> {
  const scopeKey = "bench";
  let nextUrl = 0;
  const cache = new FigurePreviewCache({
    fetchFigure: ({ variant }) =>
      Promise.resolve(new Blob([new Uint8Array(FIGURE_BYTES[variant])])),
    createObjectUrl: () => `blob:bench/${(nextUrl += 1)}`,
    revokeObjectUrl: () => undefined,
  });
  cache.setScope(scopeKey);

  // Scroll through more figures than the caches hold, then look up those still cached.
  const figures = results.slice(0, 2_000).flatMap((item) =>
    Array.from({ length: Math.min(item.figure_count ?? 0, 4) }, (_, figureIndex) => ({
      taskId: item.task_id,
      version: figureVersion(item),
      figureIndex,
    })),
  );
  for (const variant of ["thumbnail", "preview"] as const) {
    for (const figure of figures) {
      await new Promise<void>((resolve) => {
        const release = cache.subscribe(scopeKey, { ...figure, variant }, () => {
          release();
          resolve();
        });
      });
    }
    const cached = figures
      .map((figure) => ({ ...figure, variant }))
      .filter((request) => cache.getSnapshot(scopeKey, request).status === "ready");
    const samples: number[] = [];
    for (let done = 0; done < LOOKUPS; done += LOOKUP_BATCH) {
      const elapsed = time(() => {
        for (let index = 0; index < LOOKUP_BATCH; index += 1) {
          cache.getSnapshot(scopeKey, cached[(done + index) % cached.length]);
        }
      });
      samples.push(elapsed / LOOKUP_BATCH);
    }
    report(`warm ${variant} lookup`, samples);
  }
  const { thumbnail, preview } = cache.stats();
  console.log(
    `  estimated image memory after ${figures.length} figures: thumbnails ${thumbnail.entries} / ${mib(thumbnail.bytes)}, previews ${preview.entries} / ${mib(preview.bytes)}, total ${mib(thumbnail.bytes + preview.bytes)}`,
  );
}

const runtime = process.versions.bun ? `Bun ${process.versions.bun}` : `Node ${process.version}`;
console.log("Task Results compact view: synthetic benchmark");
console.log(
  `Environment: ${type()} ${release()} ${arch()}, ${cpus()[0]?.model ?? "unknown CPU"} x${cpus().length}, ${mib(totalmem())} RAM, ${runtime}`,
);
console.log(
  `Figures: synthetic, ${FIGURE_BYTES.thumbnail / 1024} KiB thumbnails and ${FIGURE_BYTES.preview / 1024} KiB previews; memory counts encoded bytes, not decoded pixels`,
);

console.log(
  "Measured in this process: every figure below. Not measured, needs a browser: network and compressed transfer size, React rendering, layout, paint, scrolling, and image decoding",
);

for (const count of DATASET_SIZES) {
  const results = createResults(count);
  const withFigures = results.filter((item) => (item.figure_count ?? 0) > 0).length;
  console.log(
    `\n${count.toLocaleString("en-US")} results (${withFigures.toLocaleString("en-US")} with figures, up to ${Math.max(...FIGURE_COUNTS)} each)`,
  );
  console.log(" List payload [in-process estimate: synthetic rows as uncompressed JSON]");
  reportPayload("first page", results.slice(0, FIRST_PAGE_ROWS));
  reportPayload("full local index", results.slice(0, INDEX_ROWS));
  reportPayload("every result", results);
  console.log(` JS heap [in-process: ${runtime} heapUsed after collection, not a browser's heap]`);
  reportHeap("full local index", results.slice(0, INDEX_ROWS));
  reportHeap("every result", results);
  console.log(" Filtering [in-process: data path only, before React renders]");
  benchFilters(results);
  const pages = pagesOf(results);
  report(
    "merging every loaded page",
    Array.from({ length: FIRST_ROWS_RUNS }, () => time(() => mergeFreshest(pages))),
  );
  console.log(" Figure cache [in-process: synthetic images, no decoding]");
  await benchFigureCache(results);
}
