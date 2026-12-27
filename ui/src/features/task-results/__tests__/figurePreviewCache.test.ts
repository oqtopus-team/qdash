import { beforeEach, describe, expect, it, vi } from "vite-plus/test";

import {
  FIGURE_CACHE_LIMITS,
  FigurePreviewCache,
  type FigurePreviewCacheOptions,
  type FigurePreviewVariant,
  type FigureRequest,
  figureVersion,
  resultScopeKey,
} from "../browse/figurePreviewCache";

interface PendingFetch {
  request: FigureRequest;
  projectId: string | null;
  signal: AbortSignal;
  resolve: (blob: Blob | null) => void;
  reject: (error: Error) => void;
}

const SCOPE = "project-a:session";
let fetches: PendingFetch[];
let revoked: string[];
let now: number;

function createCache(options: Partial<FigurePreviewCacheOptions> = {}) {
  let created = 0;
  const cache = new FigurePreviewCache({
    fetchFigure: (request, signal, projectId) =>
      new Promise((resolve, reject) =>
        fetches.push({ request, signal, projectId, resolve, reject }),
      ),
    createObjectUrl: () => `blob:${(created += 1)}`,
    revokeObjectUrl: (url) => revoked.push(url),
    now: () => now,
    ...options,
  });
  cache.setScope(SCOPE);
  return cache;
}

const figure = (
  taskId: string,
  variant: FigurePreviewVariant = "thumbnail",
  version = "1:completed:",
): FigureRequest => ({ taskId, version, figureIndex: 0, variant });
const png = (bytes = 10) => new Blob([new Uint8Array(bytes)], { type: "image/png" });
const noop = () => undefined;

/** Let the cache handle the fetches settled so far. */
const settle = () => new Promise<void>((resolve) => setImmediate(resolve));

/** Load a figure and leave it cached without a subscriber. */
async function loadOffScreen(cache: FigurePreviewCache, request: FigureRequest, bytes = 10) {
  const release = cache.subscribe(SCOPE, request, noop);
  fetches[fetches.length - 1].resolve(png(bytes));
  await settle();
  release();
}

beforeEach(() => {
  fetches = [];
  revoked = [];
  now = 0;
});

describe("FigurePreviewCache", () => {
  it("bounds each variant as the compact view documents", () => {
    expect(FIGURE_CACHE_LIMITS).toEqual({
      thumbnail: { maxEntries: 250, maxBytes: 20 * 1024 * 1024 },
      preview: { maxEntries: 60, maxBytes: 30 * 1024 * 1024 },
    });
  });

  it("evicts the least recently used figure and revokes its URL", async () => {
    const limits = { maxEntries: 2, maxBytes: 1000 };
    const cache = createCache({ limits: { thumbnail: limits, preview: limits } });
    await loadOffScreen(cache, figure("a"));
    await loadOffScreen(cache, figure("b"));
    // Viewing "a" again makes "b" the oldest.
    cache.subscribe(SCOPE, figure("a"), noop)();
    await loadOffScreen(cache, figure("c"));

    expect(revoked).toEqual(["blob:2"]);
    expect(cache.getSnapshot(SCOPE, figure("a"))).toEqual({ status: "ready", url: "blob:1" });
    expect(cache.getSnapshot(SCOPE, figure("b"))).toEqual({ status: "loading" });
    expect(cache.stats().thumbnail).toEqual({ entries: 2, bytes: 20 });
  });

  it("evicts by size and keeps the variants apart", async () => {
    const limits = { maxEntries: 10, maxBytes: 100 };
    const cache = createCache({ limits: { thumbnail: limits, preview: limits } });
    await loadOffScreen(cache, figure("a", "preview"), 90);
    await loadOffScreen(cache, figure("a"), 60);
    await loadOffScreen(cache, figure("b"), 60);

    expect(revoked).toEqual(["blob:2"]);
    expect(cache.stats()).toEqual({
      thumbnail: { entries: 1, bytes: 60 },
      preview: { entries: 1, bytes: 90 },
    });
  });

  it("never evicts a figure on screen, and reports one that does not fit", async () => {
    const limits = { maxEntries: 1, maxBytes: 100 };
    const cache = createCache({ limits: { thumbnail: limits, preview: limits } });
    cache.subscribe(SCOPE, figure("a"), noop);
    cache.subscribe(SCOPE, figure("b"), noop);
    fetches[0].resolve(png());
    await settle();
    fetches[1].resolve(png());
    await settle();

    expect(revoked).toEqual([]);
    expect(cache.getSnapshot(SCOPE, figure("a")).status).toBe("ready");
    expect(cache.getSnapshot(SCOPE, figure("b"))).toEqual({ status: "unavailable" });
  });

  it("runs at most six requests and starts an enlarged figure before waiting thumbnails", async () => {
    const cache = createCache();
    for (let index = 0; index < 8; index += 1) {
      cache.subscribe(SCOPE, figure(`t${index}`), noop);
    }
    cache.subscribe(SCOPE, figure("t0", "preview"), noop);
    expect(fetches).toHaveLength(6);

    fetches[0].resolve(png());
    await settle();
    expect(fetches).toHaveLength(7);
    expect(fetches[6].request).toEqual(figure("t0", "preview"));

    fetches[1].reject(new Error("offline"));
    await settle();
    expect(fetches[7].request).toEqual(figure("t6"));
  });

  it("prefetches only while slots are idle, after every figure on screen", async () => {
    const cache = createCache();
    const started = () => fetches.map(({ request }) => `${request.taskId}/${request.variant}`);
    for (let index = 0; index < 6; index += 1) cache.prefetch(SCOPE, figure(`next${index}`));
    // Two of the six slots stay free for what comes on screen.
    expect(fetches).toHaveLength(4);

    for (const taskId of ["a", "b", "c"]) cache.subscribe(SCOPE, figure(taskId), noop);
    cache.subscribe(SCOPE, figure("a", "preview"), noop);
    expect(started().slice(4)).toEqual(["a/thumbnail", "b/thumbnail"]);

    fetches[0].resolve(png());
    await settle();
    fetches[1].resolve(png());
    await settle();
    expect(started().slice(6)).toEqual(["a/preview", "c/thumbnail"]);

    // Freeing slots five and six starts no prefetch; freeing the fourth does.
    fetches[2].resolve(png());
    await settle();
    fetches[3].resolve(png());
    await settle();
    expect(fetches).toHaveLength(8);
    fetches[4].resolve(png());
    await settle();
    expect(started().slice(8)).toEqual(["next4/thumbnail"]);
  });

  it("starts a waiting prefetch at once when its figure comes on screen", async () => {
    const cache = createCache({ maxConcurrent: 3 });
    cache.prefetch(SCOPE, figure("running"));
    cache.prefetch(SCOPE, figure("waiting"));
    expect(fetches).toHaveLength(1);

    const onChange = vi.fn();
    cache.subscribe(SCOPE, figure("waiting"), onChange);
    cache.subscribe(SCOPE, figure("running"), noop);
    expect(fetches.map(({ request }) => request.taskId)).toEqual(["running", "waiting"]);
    fetches[1].resolve(png());
    await settle();
    expect(onChange).toHaveBeenCalledTimes(1);
  });

  it("warms the cache once and keeps only a missing figure's answer", async () => {
    const cache = createCache();
    for (const taskId of ["ready", "missing", "broken"]) cache.prefetch(SCOPE, figure(taskId));
    cache.prefetch(SCOPE, figure("ready"));
    expect(fetches).toHaveLength(3);
    fetches[0].resolve(png());
    fetches[1].resolve(null);
    fetches[2].reject(new Error("offline"));
    await settle();
    expect(cache.getSnapshot(SCOPE, figure("ready"))).toEqual({ status: "ready", url: "blob:1" });
    expect(cache.getSnapshot(SCOPE, figure("missing"))).toEqual({ status: "missing" });
    expect(cache.getSnapshot(SCOPE, figure("broken"))).toEqual({ status: "loading" });

    cache.prefetch(SCOPE, figure("ready"));
    cache.prefetch(SCOPE, figure("missing"));
    expect(fetches).toHaveLength(3);
    now = 6 * 60_000;
    cache.prefetch(SCOPE, figure("missing"));
    expect(fetches).toHaveLength(4);
  });

  it("does not report a prefetched figure that found no room as unavailable", async () => {
    const limits = { maxEntries: 1, maxBytes: 100 };
    const cache = createCache({ limits: { thumbnail: limits, preview: limits } });
    cache.subscribe(SCOPE, figure("on screen"), noop);
    cache.prefetch(SCOPE, figure("next"));
    fetches[0].resolve(png());
    fetches[1].resolve(png());
    await settle();
    expect(cache.getSnapshot(SCOPE, figure("on screen")).status).toBe("ready");
    expect(cache.getSnapshot(SCOPE, figure("next"))).toEqual({ status: "loading" });
  });

  it("drops the oldest waiting prefetches when too many wait", async () => {
    const cache = createCache({ maxConcurrent: 3 });
    for (let index = 0; index < 30; index += 1) cache.prefetch(SCOPE, figure(`t${index}`));
    fetches[0].resolve(png());
    await settle();
    // t0 was running, 24 may wait, and t1 to t5 gave way to those asked for later.
    expect(fetches[1].request.taskId).toBe("t6");
  });

  it("cancels prefetches when the scope changes and ignores those of another scope", async () => {
    const cache = createCache({ maxConcurrent: 3 });
    cache.prefetch(SCOPE, figure("running"));
    cache.prefetch(SCOPE, figure("waiting"));
    cache.setScope("project-b:session");
    expect(fetches[0].signal.aborted).toBe(true);
    fetches[0].resolve(png());
    await settle();
    cache.prefetch(SCOPE, figure("late"));
    expect(fetches).toHaveLength(1);
    expect(cache.stats().thumbnail).toEqual({ entries: 0, bytes: 0 });
  });

  it("shares one request between subscribers and aborts it when the last one leaves", async () => {
    const cache = createCache();
    const first = vi.fn();
    const second = vi.fn();
    const releaseFirst = cache.subscribe(SCOPE, figure("a"), first);
    const releaseSecond = cache.subscribe(SCOPE, figure("a"), second);
    expect(fetches).toHaveLength(1);

    releaseFirst();
    expect(fetches[0].signal.aborted).toBe(false);
    fetches[0].resolve(png());
    await settle();
    expect(first).not.toHaveBeenCalled();
    expect(second).toHaveBeenCalledTimes(1);
    releaseSecond();

    cache.subscribe(SCOPE, figure("b"), noop)();
    expect(fetches[1].signal.aborted).toBe(true);
  });

  it("frees the slot of an aborted request and drops one that never started", () => {
    const cache = createCache({ maxConcurrent: 1 });
    const releaseRunning = cache.subscribe(SCOPE, figure("running"), noop);
    const releaseQueued = cache.subscribe(SCOPE, figure("queued"), noop);
    cache.subscribe(SCOPE, figure("wanted"), noop);
    releaseQueued();
    releaseRunning();

    expect(fetches.map(({ request }) => request.taskId)).toEqual(["running", "wanted"]);
  });

  it("discards the late answer of an aborted request", async () => {
    const cache = createCache();
    cache.subscribe(SCOPE, figure("a"), noop)();
    const onChange = vi.fn();
    cache.subscribe(SCOPE, figure("a"), onChange);
    fetches[0].resolve(png(99));
    await settle();
    expect(cache.getSnapshot(SCOPE, figure("a"))).toEqual({ status: "loading" });
    expect(onChange).not.toHaveBeenCalled();

    fetches[1].resolve(png(10));
    await settle();
    expect(cache.getSnapshot(SCOPE, figure("a")).status).toBe("ready");
    expect(cache.stats().thumbnail.bytes).toBe(10);
  });

  it("remembers missing and failed figures instead of asking again", async () => {
    const cache = createCache();
    const releases = [
      cache.subscribe(SCOPE, figure("missing"), noop),
      cache.subscribe(SCOPE, figure("broken"), noop),
    ];
    fetches[0].resolve(null);
    fetches[1].reject(new Error("500"));
    await settle();
    expect(cache.getSnapshot(SCOPE, figure("missing"))).toEqual({ status: "missing" });
    expect(cache.getSnapshot(SCOPE, figure("broken"))).toEqual({ status: "unavailable" });
    releases.forEach((release) => release());

    cache.subscribe(SCOPE, figure("missing"), noop)();
    cache.subscribe(SCOPE, figure("broken"), noop)();
    expect(fetches).toHaveLength(2);

    // A failure is retried sooner than a figure the API does not have.
    now = 31_000;
    cache.subscribe(SCOPE, figure("missing"), noop)();
    cache.subscribe(SCOPE, figure("broken"), noop)();
    expect(fetches.map(({ request }) => request.taskId)).toEqual(["missing", "broken", "broken"]);

    cache.clearFailures();
    cache.subscribe(SCOPE, figure("missing"), noop)();
    expect(fetches).toHaveLength(4);
  });

  it("asks again for the failed figures on screen when failures are cleared", async () => {
    const cache = createCache();
    const missing = vi.fn();
    const broken = vi.fn();
    cache.subscribe(SCOPE, figure("missing"), missing);
    const release = cache.subscribe(SCOPE, figure("broken"), broken);
    cache.subscribe(SCOPE, figure("scrolled away"), noop);
    fetches[0].resolve(null);
    fetches[1].reject(new Error("offline"));
    fetches[2].reject(new Error("offline"));
    await settle();
    expect([missing.mock.calls.length, broken.mock.calls.length]).toEqual([1, 1]);

    cache.clearFailures();
    expect(cache.getSnapshot(SCOPE, figure("broken"))).toEqual({ status: "loading" });
    expect(fetches.slice(3).map(({ request }) => request)).toEqual([
      figure("missing"),
      figure("broken"),
      figure("scrolled away"),
    ]);
    fetches[3].resolve(png());
    fetches[4].resolve(png());
    await settle();
    // Once for the retry and once for its answer.
    expect([missing.mock.calls.length, broken.mock.calls.length]).toEqual([3, 3]);
    expect(cache.getSnapshot(SCOPE, figure("missing")).status).toBe("ready");
    expect(cache.getSnapshot(SCOPE, figure("broken")).status).toBe("ready");

    // Nothing failed any more, so clearing again asks for nothing.
    release();
    fetches[5].resolve(png());
    await settle();
    cache.clearFailures();
    expect(fetches).toHaveLength(6);
  });

  it("loads the figure of an updated result again instead of showing the earlier one", async () => {
    const cache = createCache();
    const running = figureVersion({ figure_count: 1, status: "running" });
    const completed = figureVersion({
      figure_count: 1,
      status: "completed",
      end_at: "2026-10-31T10:00:00Z",
    });
    await loadOffScreen(cache, figure("a", "thumbnail", running));
    expect(cache.getSnapshot(SCOPE, figure("a", "thumbnail", running)).status).toBe("ready");

    expect(cache.getSnapshot(SCOPE, figure("a", "thumbnail", completed))).toEqual({
      status: "loading",
    });
    cache.subscribe(SCOPE, figure("a", "thumbnail", completed), noop);
    expect(fetches).toHaveLength(2);
    fetches[1].resolve(png());
    await settle();
    expect(cache.getSnapshot(SCOPE, figure("a", "thumbnail", completed))).toEqual({
      status: "ready",
      url: "blob:2",
    });
  });

  it("asks for each figure in the project of its scope", () => {
    const cache = createCache({ maxConcurrent: 1 });
    cache.setScope("project-a:other session", "project-a");
    cache.subscribe("project-a:other session", figure("a"), noop);
    cache.subscribe("project-a:other session", figure("queued"), noop);
    cache.setScope("project-b:session", "project-b");
    cache.subscribe("project-b:session", figure("b"), noop);
    expect(fetches.map(({ request, projectId }) => [request.taskId, projectId])).toEqual([
      ["a", "project-a"],
      ["b", "project-b"],
    ]);
    expect(fetches[0].signal.aborted).toBe(true);
  });

  it("drops everything of the previous project or session", async () => {
    const cache = createCache();
    await loadOffScreen(cache, figure("cached"));
    const releaseMissing = cache.subscribe(SCOPE, figure("missing"), noop);
    fetches[1].resolve(null);
    await settle();
    const onChange = vi.fn();
    const releaseLoading = cache.subscribe(SCOPE, figure("loading"), onChange);

    const nextScope = "project-b:session";
    cache.setScope(nextScope);
    expect(revoked).toEqual(["blob:1"]);
    expect(fetches[2].signal.aborted).toBe(true);
    fetches[2].resolve(png());
    await settle();
    expect(onChange).not.toHaveBeenCalled();
    expect(cache.stats().thumbnail).toEqual({ entries: 0, bytes: 0 });
    for (const taskId of ["cached", "missing", "loading"]) {
      expect(cache.getSnapshot(nextScope, figure(taskId))).toEqual({ status: "loading" });
    }

    // A component that has not rendered the new scope yet neither loads nor disturbs it.
    cache.subscribe(SCOPE, figure("late"), noop);
    expect(fetches).toHaveLength(3);
    cache.subscribe(nextScope, figure("missing"), noop);
    releaseMissing();
    releaseLoading();
    expect(fetches).toHaveLength(4);
    expect(fetches[3].signal.aborted).toBe(false);
  });
});

describe("figureVersion", () => {
  it("differs when a result's figures may have changed", () => {
    const item = { figure_count: 1, status: "running", end_at: null };
    const versions = [
      item,
      { ...item, figure_count: 2 },
      { ...item, status: "completed" },
      { ...item, end_at: "2026-10-31T10:00:00Z" },
    ].map(figureVersion);
    expect(new Set(versions).size).toBe(4);
    expect(figureVersion({ ...item })).toBe(versions[0]);
  });
});

describe("resultScopeKey", () => {
  it("differs by project and session without containing the token", () => {
    const token = "secret-token-1";
    const key = resultScopeKey("project-a", token);
    expect(key).toBe(resultScopeKey("project-a", token));
    expect(key).not.toBe(resultScopeKey("project-b", token));
    expect(key).not.toBe(resultScopeKey("project-a", "secret-token-2"));
    expect(key).not.toBe(resultScopeKey("project-a", null));
    expect(key).not.toContain(token);
  });
});
