import axios, { AxiosError, AxiosHeaders, CanceledError } from "axios";
import type { AxiosAdapter, AxiosResponse, InternalAxiosRequestConfig } from "axios";
import { toast } from "sonner";

import type { TaskResultListResponse } from "@/schemas";
import { DEMO_DATA_BASE, demoFileUrl } from "@/lib/demo/demoFiles";
import { DEMO_READ_ONLY_MESSAGE } from "@/lib/demo/demoMode";
import { filterTaskResults } from "@/lib/demo/demoTaskResults";

/** One recorded response of `manifest.json`. */
interface DemoEntry {
  /** Path of the response body, relative to the snapshot directory. */
  file: string;
  /** Media type of the body; JSON when absent. */
  contentType?: string;
  /** The answer does not depend on the query, such as an empty list, so any query may use it. */
  anyQuery?: boolean;
}

/** `manifest.json`, written by `scripts/generate_demo_snapshot.py`. */
interface DemoManifest {
  /** Marks the file as a snapshot of this demo and names its format. */
  schema: string;
  /**
   * Query parameters that do not decide which record a request is about, such as page sizes and
   * time windows, by API path; `*` lists those of every path. They are ignored when no recorded
   * request matches exactly.
   */
  ignoredParams: Record<string, string[]>;
  /** Recorded responses by request key (see `demoRequestKey`). */
  entries: Record<string, DemoEntry>;
}

type QueryPair = [name: string, value: string];

interface DemoRequest {
  path: string;
  query: QueryPair[];
}

interface DemoIndex {
  manifest: DemoManifest;
  entries: Map<string, DemoEntry>;
  /** Entries by their key without the ignored parameters; the first recorded one wins. */
  relaxed: Map<string, DemoEntry>;
}

const READ_METHODS = new Set(["GET", "HEAD"]);

/** Endpoints that serve a calibration file by its stored path. */
const FILE_PATHS = new Set(["/executions/figure", "/executions/artifact"]);

/** The page polls this read-only POST while a run dialog is open; it is answered, not refused. */
const AVAILABILITY_PATH = "/executions/check-availability";

/**
 * Requests that check input without changing anything. The app sends them on its own while the
 * user types, so they are refused without a toast.
 */
const SILENT_PATHS = new Set([
  "/calibration-pipelines/validate",
  "/config/files/validate",
  "/metric-scripts/validate",
]);

/** Recorded once with every result; the adapter applies the filters and the page. */
const TASK_RESULTS_PATH = "/task-results";

const NOT_FOUND_DETAIL = "This data is not part of the read-only demo.";
const UNAVAILABLE_DETAIL = "The demo data could not be loaded.";

function decode(value: string): string {
  try {
    return decodeURIComponent(value);
  } catch {
    return value;
  }
}

/** The API path and sorted query of a request, however its parameters were encoded. */
function parseRequest(config: InternalAxiosRequestConfig): DemoRequest {
  const uri = axios.getUri({
    url: config.url,
    params: config.params,
    paramsSerializer: config.paramsSerializer,
  });
  const [rawPath, rawQuery = ""] = uri.split("#")[0].split(/\?(.*)/s);
  const path = `/${decode(rawPath).replace(/^\/+|\/+$/g, "")}`;
  const query = [...new URLSearchParams(rawQuery)]
    .map(([name, value]): QueryPair => [name.replace(/\[\d*\]$/, ""), value])
    // The first page is the same request with or without its offset.
    .filter(([name, value]) => !((name === "skip" || name === "offset") && value === "0"));
  return { path, query };
}

/**
 * The manifest key of a request: the decoded path, then the decoded `name=value` pairs in sorted
 * order. `request_key` in `scripts/generate_demo_snapshot.py` builds the same string.
 */
function demoRequestKey(path: string, query: QueryPair[]): string {
  const pairs = query.map(([name, value]) => `${name}=${value}`).sort();
  return pairs.length > 0 ? `${path}?${pairs.join("&")}` : path;
}

function withoutIgnored(manifest: DemoManifest, { path, query }: DemoRequest): QueryPair[] {
  const ignored = [...(manifest.ignoredParams["*"] ?? []), ...(manifest.ignoredParams[path] ?? [])];
  return query.filter(([name]) => !ignored.includes(name));
}

function buildIndex(manifest: DemoManifest): DemoIndex {
  const entries = new Map(Object.entries(manifest.entries));
  const relaxed = new Map<string, DemoEntry>();
  for (const [key, entry] of entries) {
    const [path, ...rest] = key.split("?");
    const query = rest
      .join("?")
      .split("&")
      .filter(Boolean)
      .map((pair): QueryPair => {
        const equals = pair.indexOf("=");
        return [pair.slice(0, equals), pair.slice(equals + 1)];
      });
    const relaxedKey = demoRequestKey(path, withoutIgnored(manifest, { path, query }));
    if (!relaxed.has(relaxedKey)) relaxed.set(relaxedKey, entry);
  }
  return { manifest, entries, relaxed };
}

/**
 * The recorded answer to a request: the exact request, then the same request apart from ignored
 * parameters, then the bare path when its answer holds for any query. Anything else has no answer:
 * the response to another task or qubit would be shown as if it were the requested one.
 */
function findEntry(index: DemoIndex, request: DemoRequest): DemoEntry | null {
  const recorded =
    index.entries.get(demoRequestKey(request.path, request.query)) ??
    index.relaxed.get(demoRequestKey(request.path, withoutIgnored(index.manifest, request)));
  if (recorded) return recorded;
  const pathEntry = index.entries.get(request.path);
  return pathEntry?.anyQuery ? pathEntry : null;
}

async function fetchIndex(): Promise<DemoIndex> {
  // Revalidated, because a new deployment replaces the files an old manifest names.
  const response = await fetch(`${DEMO_DATA_BASE}manifest.json`, { cache: "no-cache" });
  if (!response.ok) throw new Error(`Demo manifest: HTTP ${response.status}`);
  return buildIndex((await response.json()) as DemoManifest);
}

function respond(
  config: InternalAxiosRequestConfig,
  status: number,
  data: unknown,
  contentType = "application/json",
): AxiosResponse {
  return {
    data,
    status,
    statusText: "",
    headers: new AxiosHeaders({ "content-type": contentType }),
    config,
  };
}

function refuse(config: InternalAxiosRequestConfig, status: number, detail: string): AxiosError {
  return new AxiosError(
    detail,
    status >= 500 ? AxiosError.ERR_BAD_RESPONSE : AxiosError.ERR_BAD_REQUEST,
    config,
    undefined,
    respond(config, status, { detail }),
  );
}

async function readBody(response: Response, config: InternalAxiosRequestConfig): Promise<unknown> {
  if (config.responseType === "blob") return response.blob();
  if (config.responseType === "arraybuffer") return response.arrayBuffer();
  // Axios parses JSON text itself, as it does for a network response.
  return response.text();
}

async function fetchFile(
  config: InternalAxiosRequestConfig,
  url: string,
  recordedType?: string,
): Promise<AxiosResponse> {
  // Every recorded file is immutable: its name is a content hash or a unique artifact path.
  const response = await fetch(url, {
    method: config.method?.toUpperCase() === "HEAD" ? "HEAD" : "GET",
    cache: "force-cache",
    signal: config.signal instanceof AbortSignal ? config.signal : undefined,
  });
  if (response.status === 404) throw refuse(config, 404, NOT_FOUND_DETAIL);
  if (!response.ok) throw refuse(config, response.status, UNAVAILABLE_DETAIL);
  const contentType =
    recordedType ?? response.headers.get("content-type") ?? "application/octet-stream";
  return respond(config, 200, await readBody(response, config), contentType);
}

async function read(
  config: InternalAxiosRequestConfig,
  request: DemoRequest,
  loadIndex: () => Promise<DemoIndex>,
): Promise<AxiosResponse> {
  if (FILE_PATHS.has(request.path)) {
    const path = request.query.find(([name]) => name === "path")?.[1];
    if (!path) throw refuse(config, 404, NOT_FOUND_DETAIL);
    return fetchFile(config, demoFileUrl(path));
  }
  const index = await loadIndex();
  const allResults =
    request.path === TASK_RESULTS_PATH ? index.entries.get(TASK_RESULTS_PATH) : undefined;
  if (allResults) {
    const response = await fetchFile(config, `${DEMO_DATA_BASE}${allResults.file}`);
    const recorded = JSON.parse(response.data as string) as TaskResultListResponse;
    return { ...response, data: filterTaskResults(recorded, new URLSearchParams(request.query)) };
  }
  const entry = findEntry(index, request);
  if (!entry) {
    console.debug("[demo] not in the snapshot:", demoRequestKey(request.path, request.query));
    throw refuse(config, 404, NOT_FOUND_DETAIL);
  }
  return fetchFile(
    config,
    `${DEMO_DATA_BASE}${entry.file}`,
    entry.contentType ?? "application/json",
  );
}

function refuseWrite(config: InternalAxiosRequestConfig, request: DemoRequest): AxiosResponse {
  if (request.path === AVAILABILITY_PATH) {
    return respond(config, 200, { available: false, reason: DEMO_READ_ONLY_MESSAGE });
  }
  // One ID, so repeated attempts refresh the same toast.
  if (!SILENT_PATHS.has(request.path)) {
    toast.info(DEMO_READ_ONLY_MESSAGE, { id: "demo-read-only" });
  }
  throw refuse(config, 403, DEMO_READ_ONLY_MESSAGE);
}

/**
 * Axios adapter of the static demo: answers reads from the snapshot and refuses writes with a 403,
 * without contacting any server. A read the snapshot lacks fails with a 404, which pages already
 * handle as missing data. The manifest is loaded with the first read and kept.
 */
export function createDemoAdapter(): AxiosAdapter {
  let index: Promise<DemoIndex> | null = null;
  // A failed load is not kept, so the next request tries again.
  const loadIndex = () => {
    index ??= fetchIndex().catch((error: unknown) => {
      index = null;
      throw error;
    });
    return index;
  };

  return async (config) => {
    const request = parseRequest(config);
    if (!READ_METHODS.has((config.method ?? "get").toUpperCase())) {
      return refuseWrite(config, request);
    }
    try {
      return await read(config, request, loadIndex);
    } catch (error) {
      if (config.signal?.aborted) throw new CanceledError(undefined, config);
      if (error instanceof AxiosError) throw error;
      throw refuse(config, 503, UNAVAILABLE_DETAIL);
    }
  };
}
