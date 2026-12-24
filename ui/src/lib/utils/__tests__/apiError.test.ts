import { describe, expect, it } from "vite-plus/test";

import {
  getApiErrorDetail,
  getApiErrorMessage,
  getApiErrorStatus,
  isApiCancellation,
  isApiError,
  parseBlobErrorBody,
} from "@/lib/utils/apiError";

const FALLBACK = "Something went wrong";

function apiError(detail: unknown, message = "Request failed with status code 400") {
  return Object.assign(new Error(message), { response: { data: { detail } } });
}

function serverError(data: unknown) {
  return Object.assign(new Error("Request failed with status code 500"), {
    response: { status: 500, data },
  });
}

function blobError(body: string, type = "application/json") {
  return Object.assign(new Error("Request failed with status code 404"), {
    response: { data: new Blob([body], { type }) },
  });
}

describe("getApiErrorMessage", () => {
  it("returns a string detail", () => {
    expect(getApiErrorMessage(apiError("Chip not found"), FALLBACK)).toBe("Chip not found");
  });

  it("appends the error ID of an unexpected server failure", () => {
    const error = serverError({
      detail: "Failed to read the flow file",
      code: "flow_source_read_failed",
      error_id: "0f1e2d3c4b5a69788796a5b4c3d2e1f0",
    });

    expect(getApiErrorMessage(error, FALLBACK)).toBe(
      "Failed to read the flow file (Error ID: 0f1e2d3c4b5a69788796a5b4c3d2e1f0)",
    );
  });

  it("keeps a legacy server failure without an error ID as its detail", () => {
    expect(getApiErrorMessage(serverError({ detail: "Failed to list flows" }), FALLBACK)).toBe(
      "Failed to list flows",
    );
    expect(
      getApiErrorMessage(serverError({ detail: "Failed to list flows", error_id: "" }), FALLBACK),
    ).toBe("Failed to list flows");
  });

  it("joins the messages of a 422 validation detail array", () => {
    const detail = [
      { loc: ["body", "chip_id"], msg: "Field required", type: "missing" },
      { loc: ["body", "size"], msg: "Input should be a valid integer", type: "int_parsing" },
    ];

    expect(getApiErrorMessage(apiError(detail), FALLBACK)).toBe(
      "Field required; Input should be a valid integer",
    );
  });

  it("returns the message of an object detail", () => {
    const detail = { message: "The metric script runner is not available", diagnostics: [] };

    expect(getApiErrorMessage(apiError(detail), FALLBACK)).toBe(
      "The metric script runner is not available",
    );
  });

  it("falls back to the error message when detail is missing or unusable", () => {
    expect(getApiErrorMessage(apiError(undefined), FALLBACK)).toBe(
      "Request failed with status code 400",
    );
    expect(getApiErrorMessage(apiError(""), FALLBACK)).toBe("Request failed with status code 400");
    expect(getApiErrorMessage(apiError([{ loc: ["body"] }]), FALLBACK)).toBe(
      "Request failed with status code 400",
    );
    expect(getApiErrorMessage(apiError({ code: 1 }), FALLBACK)).toBe(
      "Request failed with status code 400",
    );
  });

  it("returns the message of a plain Error", () => {
    expect(getApiErrorMessage(new Error("Network Error"), FALLBACK)).toBe("Network Error");
  });

  it("returns the fallback for non-Error values", () => {
    expect(getApiErrorMessage(null, FALLBACK)).toBe(FALLBACK);
    expect(getApiErrorMessage(undefined, FALLBACK)).toBe(FALLBACK);
    expect(getApiErrorMessage("oops", FALLBACK)).toBe(FALLBACK);
    expect(getApiErrorMessage({ response: { data: {} } }, FALLBACK)).toBe(FALLBACK);
    expect(getApiErrorMessage(new Error(""), FALLBACK)).toBe(FALLBACK);
  });
});

describe("parseBlobErrorBody", () => {
  it("parses a JSON Blob body so its detail can be read", async () => {
    const error = await parseBlobErrorBody(blobError('{"detail":"Chip chip-1 not found"}'));

    expect(getApiErrorMessage(error, "Download failed")).toBe("Chip chip-1 not found");
  });

  it("keeps the original error when the Blob body is not JSON", async () => {
    const error = await parseBlobErrorBody(blobError("Internal Server Error", "text/plain"));

    expect(getApiErrorMessage(error, "Download failed")).toBe(
      "Request failed with status code 404",
    );
  });

  it("returns errors without a Blob body unchanged", async () => {
    const error = new Error("Network Error");

    await expect(parseBlobErrorBody(error)).resolves.toBe(error);
    await expect(parseBlobErrorBody(null)).resolves.toBeNull();
  });
});

describe("getApiErrorStatus and isApiError", () => {
  it("reads the status of an Axios-shaped error", () => {
    const error = serverError({ detail: "boom" });

    expect(getApiErrorStatus(error)).toBe(500);
    expect(isApiError(error)).toBe(true);
  });

  it("reads the status of a fetch-style error or a thrown Response", () => {
    const fetchError = Object.assign(new Error("Not Found"), { status: 404, data: {} });
    const response = new Response(null, { status: 409 });

    expect(getApiErrorStatus(fetchError)).toBe(404);
    expect(getApiErrorStatus({ error: { detail: "Gone" }, response })).toBe(409);
    expect(getApiErrorStatus(response)).toBe(409);
    expect(isApiError(fetchError)).toBe(true);
  });

  it("returns undefined for errors that got no HTTP response", () => {
    const networkError = Object.assign(new Error("Network Error"), {
      code: "ERR_NETWORK",
      response: undefined,
    });

    for (const error of [networkError, new Error("boom"), null, undefined, "oops", 404]) {
      expect(getApiErrorStatus(error)).toBeUndefined();
      expect(isApiError(error)).toBe(false);
    }
  });

  it("ignores a status that is not an HTTP status code", () => {
    expect(getApiErrorStatus({ response: { status: "404" } })).toBeUndefined();
    expect(getApiErrorStatus({ status: 0 })).toBeUndefined();
    expect(getApiErrorStatus({ status: 42.5 })).toBeUndefined();
  });
});

describe("getApiErrorDetail", () => {
  it("reads the detail of an Axios-shaped error", () => {
    const detail = [{ loc: ["body"], msg: "Field required" }];

    expect(getApiErrorDetail(apiError(detail))).toBe(detail);
  });

  it("reads the detail of fetch-style errors", () => {
    const response = new Response(null, { status: 404 });

    expect(getApiErrorDetail({ status: 404, data: { detail: "Chip not found" } })).toBe(
      "Chip not found",
    );
    expect(getApiErrorDetail({ status: 400, body: { detail: "Bad input" } })).toBe("Bad input");
    expect(getApiErrorDetail({ error: { detail: "Gone" }, response })).toBe("Gone");
    expect(getApiErrorDetail({ detail: "Thrown body" })).toBe("Thrown body");
  });

  it("returns undefined without a detail", () => {
    expect(getApiErrorDetail(new Error("boom"))).toBeUndefined();
    expect(getApiErrorDetail(serverError("Internal Server Error"))).toBeUndefined();
    expect(getApiErrorDetail(null)).toBeUndefined();
  });
});

describe("getApiErrorMessage with fetch-style errors", () => {
  it("reads the detail and error ID of a fetch-style error", () => {
    const error = Object.assign(new Error("Internal Server Error"), {
      status: 500,
      data: { detail: "Failed to list flows", error_id: "abc123" },
    });

    expect(getApiErrorMessage(error, FALLBACK)).toBe("Failed to list flows (Error ID: abc123)");
  });

  it("reads the detail of a parsed body thrown on its own", () => {
    expect(getApiErrorMessage({ detail: [{ msg: "Field required" }] }, FALLBACK)).toBe(
      "Field required",
    );
  });
});

describe("isApiCancellation", () => {
  it("recognizes Axios and fetch cancellations", () => {
    const axiosCanceled = Object.assign(new Error("canceled"), {
      name: "CanceledError",
      code: "ERR_CANCELED",
      __CANCEL__: true,
    });
    const legacyCancel = { message: "Query was cancelled", __CANCEL__: true };
    const fetchAbort = new DOMException("The operation was aborted.", "AbortError");

    expect(isApiCancellation(axiosCanceled)).toBe(true);
    expect(isApiCancellation(legacyCancel)).toBe(true);
    expect(isApiCancellation(fetchAbort)).toBe(true);
  });

  it("does not treat failures as cancellations", () => {
    expect(isApiCancellation(serverError({ detail: "boom" }))).toBe(false);
    expect(isApiCancellation(new Error("Network Error"))).toBe(false);
    expect(isApiCancellation(null)).toBe(false);
  });
});
