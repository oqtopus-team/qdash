import axios, { AxiosError, isCancel } from "axios";
import { toast } from "sonner";
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";

import { createDemoAdapter } from "./demoAdapter";
import { filterTaskResults } from "./demoTaskResults";
import { DEMO_READ_ONLY_MESSAGE } from "./demoMode";

vi.mock("sonner", () => ({ toast: { info: vi.fn() } }));

const FIGURE = "projects/p1/fig/CheckRabi_0_0.png";

const MANIFEST = {
  schema: "qdash-demo-snapshot-v1",
  ignoredParams: { "*": ["limit", "start_at"], "/task-results/timeseries": ["qid"] },
  entries: {
    "/chips": { file: "data/chips.json" },
    "/provenance/lineage/t1:0:e1?max_depth=1": { file: "data/lineage.json" },
    "/task-results/qubits/latest/summary?chip_id=demo-16q&task=CheckRabi": {
      file: "data/rabi.json",
    },
    "/task-results/t1/figures/0?variant=thumbnail": {
      file: "data/thumbnail.webp",
      contentType: "image/webp",
    },
    "/task-results": { file: "data/results.json" },
    "/executions?chip_id=c&limit=20": { file: "data/executions.json" },
    "/executions?chip_id=c&limit=20&skip=20": { file: "data/executions-2.json" },
    "/task-results/timeseries?parameter=t1": { file: "data/t1.json" },
    "/users/avatars?username=a&username=b": { file: "data/avatars.json" },
    "/forum/posts": { file: "data/posts.json", anyQuery: true },
    "/notes": { file: "data/notes.md", contentType: "text/markdown" },
    "/gone": { file: "data/gone.json" },
  },
};

const FILES: Record<string, string> = {
  "manifest.json": JSON.stringify(MANIFEST),
  "data/chips.json": '{"chips":["demo-16q"]}',
  "data/lineage.json": '{"name":"lineage"}',
  "data/thumbnail.webp": "webp",
  "data/rabi.json": '{"name":"rabi"}',
  "data/results.json": JSON.stringify({
    items: [
      {
        task_id: "1",
        task_name: "CheckRabi",
        qid: "0",
        status: "completed",
        message: "Rabi OK",
        start_at: "2026-10-31T03:00:00Z",
      },
      {
        task_id: "2",
        task_name: "CheckT1",
        qid: "0",
        status: "failed",
        message: "T1 fit",
        start_at: "2026-10-31T02:00:00Z",
      },
      {
        task_id: "3",
        task_name: "CheckT1",
        qid: "1",
        status: "completed",
        message: "T1 OK",
        start_at: "2026-10-31T01:00:00Z",
      },
    ],
    total: 3,
  }),
  "data/executions.json": '{"name":"page 1"}',
  "data/executions-2.json": '{"name":"page 2"}',
  "data/t1.json": '{"name":"t1"}',
  "data/avatars.json": '{"name":"avatars"}',
  "data/posts.json": '{"posts":[]}',
  "data/notes.md": "# Notes",
  [`files/${FIGURE}`]: "png",
};

const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
  init?.signal?.throwIfAborted();
  const body = FILES[url.replace(/^\/demo-data\//, "")];
  return body === undefined ? new Response("", { status: 404 }) : new Response(body);
});

function client() {
  return axios.create({ baseURL: "/api", adapter: createDemoAdapter() });
}

async function failure(request: Promise<unknown>): Promise<AxiosError> {
  const error = await request.then(
    () => null,
    (reason: unknown) => reason,
  );
  if (!(error instanceof AxiosError)) throw new Error("expected an AxiosError");
  return error;
}

beforeEach(() => {
  vi.stubGlobal("fetch", fetchMock);
  vi.spyOn(console, "debug").mockImplementation(() => {});
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  fetchMock.mockClear();
  vi.mocked(toast.info).mockClear();
});

describe("demo adapter reads", () => {
  it("answers from the snapshot and loads the manifest once", async () => {
    const api = client();

    const [first, second] = await Promise.all([api.get("/chips"), api.get("/chips/")]);

    expect(first.status).toBe(200);
    expect(first.data).toEqual({ chips: ["demo-16q"] });
    expect(second.data).toEqual(first.data);
    const manifests = fetchMock.mock.calls.filter(([url]) => url.endsWith("manifest.json"));
    expect(manifests).toHaveLength(1);
  });

  it("loads the manifest again after a failed load", async () => {
    const api = client();
    fetchMock.mockRejectedValueOnce(new TypeError("offline"));

    expect((await failure(api.get("/chips"))).response?.status).toBe(503);
    expect((await api.get("/chips")).status).toBe(200);
  });

  it.each([
    [
      "parameter order",
      "/task-results/qubits/latest/summary?task=CheckRabi&chip_id=demo-16q",
      "rabi",
    ],
    [
      "an encoded path",
      `/provenance/lineage/${encodeURIComponent("t1:0:e1")}?max_depth=1`,
      "lineage",
    ],
    ["the offset of the first page", "/executions?chip_id=c&limit=20&skip=0", "page 1"],
    ["an ignored parameter", "/executions?chip_id=c&limit=5&start_at=2026-01-01", "page 1"],
    ["a parameter one path ignores", "/task-results/timeseries?parameter=t1&qid=3", "t1"],
  ])("matches regardless of %s", async (_label, url, name) => {
    expect((await client().get(url)).data).toEqual({ name });
  });

  it("matches repeated keys however the array was serialized", async () => {
    const params = { username: ["b", "a"] };

    expect((await client().get("/users/avatars", { params })).data).toEqual({ name: "avatars" });
    const repeated = { params, paramsSerializer: { indexes: null } };
    expect((await client().get("/users/avatars", repeated)).data).toEqual({ name: "avatars" });
  });

  it("falls back to the path only where the answer holds for any query", async () => {
    expect((await client().get("/forum/posts?q=rabi")).data).toEqual({ posts: [] });
    expect((await failure(client().get("/chips?owner=x"))).response?.status).toBe(404);
  });

  it.each([
    "/task-results/qubits/latest/summary?chip_id=demo-16q&task=CheckT1",
    "/executions?chip_id=c&limit=20&skip=40",
    "/unknown",
    "/gone",
    "/constructor",
  ])("reports %s as missing instead of answering with other data", async (url) => {
    const error = await failure(client().get(url));

    expect(error.response?.status).toBe(404);
    expect(error.response?.data).toEqual({ detail: expect.stringContaining("not part of") });
  });

  it.each([
    ["", ["1", "2", "3"], 3],
    ["?status=completed&limit=50&skip=0", ["1", "3"], 2],
    ["?status=running", [], 0],
    ["?status=cancelled&qid=0", [], 0],
    ["?task_name=CheckT1&qid=1&chip_id=", ["3"], 1],
    ["?message_contains=t1", ["2", "3"], 2],
    ["?limit=1&skip=1", ["2"], 3],
    ["?username=nobody", [], 0],
    ["?sort_order=desc&limit=2", ["1", "2"], 3],
    ["?sort_order=asc&limit=2", ["3", "2"], 3],
    ["?sort_order=asc&limit=2&skip=2", ["1"], 3],
  ])("filters and pages Task Results for %j", async (query, ids, total) => {
    const { data } = await client().get(`/task-results${query}`);

    expect(data.items.map((item: { task_id: string }) => item.task_id)).toEqual(ids);
    expect(data.total).toBe(total);
  });

  it("orders Task Results that started together or not at all like the API in both directions", () => {
    const start_at = "2026-10-31T03:00:00Z";
    const item = { task_name: "", qid: "", chip_id: "", status: "completed", execution_id: "" };
    const items = [
      ...["a", "b"].map((task_id) => ({ ...item, task_id, start_at })),
      { ...item, task_id: "undated", start_at: null },
    ];
    const recorded = { items, total: 3, skip: 0, limit: 50, status_counts: {} };
    const ids = (query: string) =>
      filterTaskResults(recorded, new URLSearchParams(query)).items.map(({ task_id }) => task_id);

    expect(ids("sort_order=desc")).toEqual(["a", "b", "undated"]);
    expect(ids("sort_order=asc")).toEqual(["undated", "b", "a"]);
  });

  it("selects the Task Results of one execution graph node by its exact ID", () => {
    const result = (task_id: string, task_name: string, invocation?: { step_id?: string }) => ({
      task_id,
      task_name,
      qid: "0",
      chip_id: "64Q",
      status: "completed",
      execution_id: "exec-1",
      invocation: invocation && { ...invocation, call_id: task_name },
    });
    const items = [
      result("legacy", "Rabi"),
      result("no-step", "Rabi", {}),
      result("coarse", "Rabi", { step_id: "coarse" }),
      result("accented", "Rabi", { step_id: "é" }),
    ];
    const recorded = { items, total: 4, skip: 0, limit: 50, status_counts: {} };
    const ids = (graph_node_id: string) =>
      filterTaskResults(recorded, new URLSearchParams({ graph_node_id })).items.map(
        ({ task_id }) => task_id,
      );

    expect(ids('["task",null,"Rabi"]')).toEqual(["legacy"]);
    expect(ids('["call",null,"Rabi"]')).toEqual(["no-step"]);
    expect(ids('["call","coarse","Rabi"]')).toEqual(["coarse"]);
    // The API writes the ID in ASCII.
    expect(ids('["call","\\u00e9","Rabi"]')).toEqual(["accented"]);
    expect(ids("Rabi")).toEqual([]);
  });

  it("counts every status of the other Task Results filters", async () => {
    const { data } = await client().get("/task-results?status=running&task_name=CheckT1");

    expect(data.status_counts).toEqual({ completed: 1, failed: 1 });
  });

  it("keeps the status of a host failure apart from missing data", async () => {
    const api = client();
    await api.get("/chips");
    fetchMock.mockResolvedValueOnce(new Response("", { status: 502 }));

    const error = await failure(api.get("/chips"));

    expect(error.response?.status).toBe(502);
    expect(error.response?.data).toEqual({ detail: "The demo data could not be loaded." });
  });

  it("returns text and blobs in the requested form", async () => {
    const text = await client().get("/notes", { responseType: "text" });
    expect(text.data).toBe("# Notes");
    expect(text.headers["content-type"]).toBe("text/markdown");

    const blob = await client().get("/executions/figure", {
      params: { path: FIGURE },
      responseType: "blob",
    });
    expect(blob.data).toBeInstanceOf(Blob);
    expect(await (blob.data as Blob).text()).toBe("png");
  });

  it("answers a recorded thumbnail as a blob and reports others as missing", async () => {
    const options = { params: { variant: "thumbnail" }, responseType: "blob" } as const;

    const { data } = await client().get("/task-results/t1/figures/0", options);
    expect(await (data as Blob).text()).toBe("webp");

    const error = await failure(client().get("/task-results/t2/figures/0", options));
    expect(error.response?.status).toBe(404);
  });

  it("reports an aborted request as cancelled", async () => {
    const api = client();
    await api.get("/chips");
    const controller = new AbortController();
    controller.abort();
    const adapter = createDemoAdapter();

    const reason = await axios
      .create({ adapter: (config) => adapter({ ...config, signal: controller.signal }) })
      .get("/chips")
      .catch((error: unknown) => error);

    expect(isCancel(reason)).toBe(true);
  });
});

describe("demo adapter writes", () => {
  it.each(["post", "put", "patch", "delete"] as const)(
    "refuses %s without a request and says why",
    async (method) => {
      const error = await failure(client().request({ method, url: "/flows/demo/execute" }));

      expect(error.response?.status).toBe(403);
      expect(error.response?.data).toEqual({ detail: DEMO_READ_ONLY_MESSAGE });
      expect(fetchMock).not.toHaveBeenCalled();
      expect(toast.info).toHaveBeenCalledExactlyOnceWith(DEMO_READ_ONLY_MESSAGE, {
        id: "demo-read-only",
      });
    },
  );

  it("keeps background checks quiet and reports hardware as unavailable", async () => {
    const availability = await client().post("/executions/check-availability", {});
    expect(availability.data).toEqual({ available: false, reason: DEMO_READ_ONLY_MESSAGE });

    const validation = await failure(client().post("/metric-scripts/validate", {}));
    expect(validation.response?.status).toBe(403);
    expect(toast.info).not.toHaveBeenCalled();
  });
});
