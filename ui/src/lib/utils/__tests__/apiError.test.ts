import { describe, expect, it } from "vite-plus/test";

import { getApiErrorMessage, parseBlobErrorBody } from "@/lib/utils/apiError";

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
