import type { TaskResultListItem } from "@/schemas";

export type FigurePreviewVariant = "thumbnail" | "preview";

export interface FigureRequest {
  taskId: string;
  /** The state of the result the figure belongs to, from `figureVersion`. */
  version: string;
  figureIndex: number;
  variant: FigurePreviewVariant;
}

export type FigureSnapshot =
  | { status: "loading" }
  | { status: "ready"; url: string }
  /** The API has no such figure. */
  | { status: "missing" }
  /** The request failed, or the figure does not fit in the cache beside those on screen. */
  | { status: "unavailable" };

interface VariantLimits {
  maxEntries: number;
  maxBytes: number;
}

const MIB = 1024 * 1024;

export const FIGURE_CACHE_LIMITS: Record<FigurePreviewVariant, VariantLimits> = {
  thumbnail: { maxEntries: 250, maxBytes: 20 * MIB },
  preview: { maxEntries: 60, maxBytes: 30 * MIB },
};
const MAX_CONCURRENT_REQUESTS = 6;
/** Slots prefetching leaves free, so a figure that comes on screen need not wait for one. */
const RESERVED_SLOTS = 2;
/** Beyond this, the oldest waiting prefetches are dropped: the user has moved on from them. */
const MAX_WAITING_PREFETCHES = 24;
const MAX_FAILURES = 500;
/** A missing figure may still appear, such as while its task runs, so it is asked for again. */
const MISSING_TTL_MS = 5 * 60_000;
const UNAVAILABLE_TTL_MS = 30_000;

const LOADING: FigureSnapshot = { status: "loading" };
const MISSING: FigureSnapshot = { status: "missing" };
const UNAVAILABLE: FigureSnapshot = { status: "unavailable" };

/**
 * Lower runs first: the enlarged figure under the pointer goes ahead of the thumbnails on screen,
 * and both go ahead of what may be wanted next.
 */
const PRIORITY: Record<FigurePreviewVariant | "prefetch", number> = {
  preview: 0,
  thumbnail: 1,
  prefetch: 2,
};

interface CacheEntry {
  snapshot: { status: "ready"; url: string };
  bytes: number;
}

interface Failure {
  request: FigureRequest;
  snapshot: FigureSnapshot;
  expiresAt: number;
}

interface Flight {
  key: string;
  request: FigureRequest;
  /** Null while the request waits for a free slot. */
  controller: AbortController | null;
}

export interface FigurePreviewCacheOptions {
  /**
   * Load a figure of the active scope's project; null means the API has none. Rejecting marks
   * it unavailable.
   */
  fetchFigure: (
    request: FigureRequest,
    signal: AbortSignal,
    projectId: string | null,
  ) => Promise<Blob | null>;
  createObjectUrl?: (blob: Blob) => string;
  revokeObjectUrl?: (url: string) => void;
  limits?: Record<FigurePreviewVariant, VariantLimits>;
  maxConcurrent?: number;
  now?: () => number;
}

/** A short FNV-1a fingerprint, so cache keys never hold the token itself. */
function fingerprint(value: string): string {
  let hash = 0x811c9dc5;
  for (let index = 0; index < value.length; index += 1) {
    hash = Math.imul(hash ^ value.charCodeAt(index), 0x01000193);
  }
  return (hash >>> 0).toString(36);
}

/** The project and session cached answers belong to; `key` comes from `resultScopeKey`. */
export interface ResultScope {
  key: string;
  projectId: string | null;
}

/** Names whose data a cached answer holds: one project as seen by one session. */
export function resultScopeKey(projectId: string | null, accessToken: string | null): string {
  return `${projectId ?? "no-project"}:${accessToken ? fingerprint(accessToken) : "signed-out"}`;
}

/**
 * Changes when a task may have written its figures again, such as when it ends, so an updated
 * result never shows the images cached for its earlier state.
 */
export function figureVersion(
  item: Pick<TaskResultListItem, "figure_count" | "status" | "end_at">,
): string {
  return `${item.figure_count ?? 0}:${item.status}:${item.end_at ?? ""}`;
}

/**
 * Figure images as `blob:` URLs, loaded on demand and kept in bounded least-recently-used caches.
 *
 * Everything belongs to the active scope: `setScope` with another key aborts the requests in
 * flight, revokes every URL, and forgets failures, and a call that names an older scope is
 * ignored. A figure is loaded while it has a subscriber, at most `maxConcurrent` at a time, and
 * a request whose last subscriber leaves is dropped. A prefetched figure has no subscriber: it
 * loads only while slots are idle, and one that comes on screen meanwhile is no prefetch any more.
 * A figure with a subscriber is on screen and
 * never evicted; one that does not fit beside those is reported unavailable, so figures on screen
 * cannot evict and reload each other.
 */
export class FigurePreviewCache {
  private readonly fetchFigure: FigurePreviewCacheOptions["fetchFigure"];
  private readonly createObjectUrl: (blob: Blob) => string;
  private readonly revokeObjectUrl: (url: string) => void;
  private readonly limits: Record<FigurePreviewVariant, VariantLimits>;
  private readonly maxConcurrent: number;
  private readonly now: () => number;

  private scopeKey: string | null = null;
  private projectId: string | null = null;
  // Map insertion order is the recency order: a use moves its entry to the end.
  private readonly entries: Record<FigurePreviewVariant, Map<string, CacheEntry>> = {
    thumbnail: new Map(),
    preview: new Map(),
  };
  private readonly bytes: Record<FigurePreviewVariant, number> = { thumbnail: 0, preview: 0 };
  private readonly failures = new Map<string, Failure>();
  private readonly flights = new Map<string, Flight>();
  private readonly subscribers = new Map<string, Set<() => void>>();

  constructor(options: FigurePreviewCacheOptions) {
    this.fetchFigure = options.fetchFigure;
    this.createObjectUrl = options.createObjectUrl ?? ((blob) => URL.createObjectURL(blob));
    this.revokeObjectUrl = options.revokeObjectUrl ?? ((url) => URL.revokeObjectURL(url));
    this.limits = options.limits ?? FIGURE_CACHE_LIMITS;
    this.maxConcurrent = options.maxConcurrent ?? MAX_CONCURRENT_REQUESTS;
    this.now = options.now ?? Date.now;
  }

  /** The active scope; null when the cache is unused and empty. */
  get scope(): ResultScope | null {
    return this.scopeKey === null ? null : { key: this.scopeKey, projectId: this.projectId };
  }

  /**
   * Make `scopeKey` the active scope, whose figures belong to `projectId`; leaving a scope drops
   * everything held for it.
   */
  setScope(scopeKey: string | null, projectId: string | null = null): void {
    if (scopeKey === this.scopeKey) return;
    this.scopeKey = scopeKey;
    this.projectId = projectId;
    const running = [...this.flights.values()];
    this.flights.clear();
    for (const flight of running) flight.controller?.abort();
    for (const variant of ["thumbnail", "preview"] as const) {
      for (const entry of this.entries[variant].values()) {
        this.revokeObjectUrl(entry.snapshot.url);
      }
      this.entries[variant].clear();
      this.bytes[variant] = 0;
    }
    this.failures.clear();
    this.subscribers.clear();
  }

  /** Forget failed and missing figures, and ask the API again for those on screen. */
  clearFailures(): void {
    const onScreen = [...this.failures].filter(([key]) => this.subscribers.has(key));
    this.failures.clear();
    for (const [key, { request }] of onScreen) {
      this.flights.set(key, { key, request, controller: null });
    }
    this.startQueued();
    for (const [key] of onScreen) this.notify(key);
  }

  /** What is known of a figure. The same state is the same object until it changes. */
  getSnapshot(scopeKey: string, request: FigureRequest): FigureSnapshot {
    if (scopeKey !== this.scopeKey) return LOADING;
    const key = figureKey(request);
    return (
      this.entries[request.variant].get(key)?.snapshot ??
      this.failures.get(key)?.snapshot ??
      LOADING
    );
  }

  /**
   * Keep a figure loaded while it is on screen, starting its request when needed. `onChange` runs
   * when its snapshot changes. The returned function ends the subscription.
   */
  subscribe(scopeKey: string, request: FigureRequest, onChange: () => void): () => void {
    if (scopeKey !== this.scopeKey) return () => undefined;
    const key = figureKey(request);
    const listeners = this.subscribers.get(key) ?? new Set();
    listeners.add(onChange);
    this.subscribers.set(key, listeners);

    const failure = this.failures.get(key);
    if (failure && failure.expiresAt <= this.now()) {
      this.failures.delete(key);
      onChange();
    }
    const cached = this.entries[request.variant].get(key);
    if (cached) {
      this.markUsed(request.variant, key, cached);
    } else if (!this.failures.has(key)) {
      if (!this.flights.has(key)) this.flights.set(key, { key, request, controller: null });
      // A waiting prefetch of this figure may start now that it is on screen.
      this.startQueued();
    }

    return () => {
      // A scope change has already dropped these listeners and their requests.
      if (this.subscribers.get(key) !== listeners) return;
      listeners.delete(onChange);
      if (listeners.size > 0) return;
      this.subscribers.delete(key);
      const flight = this.flights.get(key);
      if (!flight) return;
      this.flights.delete(key);
      flight.controller?.abort();
      this.startQueued();
    };
  }

  /**
   * Load a figure that may be wanted next while requests are idle. Nothing is told of the
   * outcome, and a scope change cancels it.
   */
  prefetch(scopeKey: string, request: FigureRequest): void {
    if (scopeKey !== this.scopeKey) return;
    const key = figureKey(request);
    // A figure on screen is loaded, or asked for again, by its subscription.
    if (this.subscribers.has(key) || this.flights.has(key)) return;
    if (this.entries[request.variant].has(key)) return;
    const failure = this.failures.get(key);
    if (failure && failure.expiresAt > this.now()) return;
    this.failures.delete(key);
    this.flights.set(key, { key, request, controller: null });
    this.startQueued();

    const waiting = [...this.flights.values()].filter(
      (flight) => !flight.controller && this.isPrefetch(flight),
    );
    if (waiting.length > MAX_WAITING_PREFETCHES) this.flights.delete(waiting[0].key);
  }

  /** Entries and bytes held now, by variant. */
  stats(): Record<FigurePreviewVariant, { entries: number; bytes: number }> {
    return {
      thumbnail: { entries: this.entries.thumbnail.size, bytes: this.bytes.thumbnail },
      preview: { entries: this.entries.preview.size, bytes: this.bytes.preview },
    };
  }

  private markUsed(variant: FigurePreviewVariant, key: string, entry: CacheEntry): void {
    this.entries[variant].delete(key);
    this.entries[variant].set(key, entry);
  }

  private isPrefetch(flight: Flight): boolean {
    return !this.subscribers.has(flight.key);
  }

  private priority(flight: Flight): number {
    return PRIORITY[this.isPrefetch(flight) ? "prefetch" : flight.request.variant];
  }

  private startQueued(): void {
    const all = [...this.flights.values()];
    let running = all.filter((flight) => flight.controller).length;
    if (running >= this.maxConcurrent) return;
    // The sort is stable, so requests of one priority keep the order they were made in.
    const queued = all
      .filter((flight) => !flight.controller)
      .sort((a, b) => this.priority(a) - this.priority(b));
    for (const flight of queued) {
      const slots = this.maxConcurrent - (this.isPrefetch(flight) ? RESERVED_SLOTS : 0);
      if (running >= slots) return;
      running += 1;
      void this.run(flight);
    }
  }

  private async run(flight: Flight): Promise<void> {
    const controller = new AbortController();
    flight.controller = controller;
    let blob: Blob | null = null;
    let failed = false;
    try {
      blob = await this.fetchFigure(flight.request, controller.signal, this.projectId);
    } catch {
      failed = true;
    }
    // An aborted or superseded request was removed; its late answer belongs to nobody.
    if (this.flights.get(flight.key) !== flight) return;
    this.flights.delete(flight.key);
    if (blob && this.makeRoom(flight.request.variant, blob.size)) {
      const { variant } = flight.request;
      this.entries[variant].set(flight.key, {
        snapshot: { status: "ready", url: this.createObjectUrl(blob) },
        bytes: blob.size,
      });
      this.bytes[variant] += blob.size;
    } else if (!blob && !failed) {
      this.addFailure(flight, MISSING, MISSING_TTL_MS);
    } else if (!this.isPrefetch(flight)) {
      // A failed prefetch is forgotten instead, so the figure is asked for once it is on screen.
      this.addFailure(flight, UNAVAILABLE, UNAVAILABLE_TTL_MS);
    }
    this.startQueued();
    this.notify(flight.key);
  }

  private notify(key: string): void {
    for (const listener of [...(this.subscribers.get(key) ?? [])]) listener();
  }

  /** Evict off-screen figures, oldest first, until one more fits; false when it cannot. */
  private makeRoom(variant: FigurePreviewVariant, bytes: number): boolean {
    const { maxEntries, maxBytes } = this.limits[variant];
    if (bytes > maxBytes) return false;
    const entries = this.entries[variant];
    const fits = () => entries.size < maxEntries && this.bytes[variant] + bytes <= maxBytes;
    if (fits()) return true;
    for (const [key, entry] of [...entries]) {
      if (this.subscribers.has(key)) continue;
      entries.delete(key);
      this.bytes[variant] -= entry.bytes;
      this.revokeObjectUrl(entry.snapshot.url);
      if (fits()) return true;
    }
    return false;
  }

  private addFailure({ key, request }: Flight, snapshot: FigureSnapshot, ttlMs: number): void {
    this.failures.delete(key);
    this.failures.set(key, { request, snapshot, expiresAt: this.now() + ttlMs });
    if (this.failures.size <= MAX_FAILURES) return;
    const [oldest] = this.failures.keys();
    this.failures.delete(oldest);
  }
}

function figureKey({ taskId, version, figureIndex, variant }: FigureRequest): string {
  return `${variant}:${figureIndex}:${taskId}:${version}`;
}
