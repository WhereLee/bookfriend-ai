import { describe, expect, it, vi } from "vitest";

import { ApiError, apiRequest, isAbortError, toApiError } from "./client";

function fakeResponse(status: number, body: string) {
  return {
    ok: status >= 200 && status < 300,
    status,
    text: async () => body,
  } as Response;
}

describe("apiRequest", () => {
  it("parses JSON responses and sends JSON bodies", async () => {
    const fetchMock = vi.fn(async () => fakeResponse(200, '{"ok":true}'));
    vi.stubGlobal("fetch", fetchMock);
    const result = await apiRequest<{ ok: boolean }>("/api/test", {
      method: "POST",
      body: { text: "hi" },
    });
    expect(result).toEqual({ ok: true });
    const [, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(init.method).toBe("POST");
    expect(init.body).toBe('{"text":"hi"}');
    expect(new Headers(init.headers).get("Content-Type")).toBe("application/json");
  });

  it("returns undefined for 204 responses", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => fakeResponse(204, "")),
    );
    await expect(apiRequest("/api/sessions/1", { method: "DELETE" })).resolves.toBe(undefined);
  });

  it("normalizes structured error envelopes", async () => {
    const body = JSON.stringify({
      detail: "会话忙碌",
      error: { code: "AGENT_BUSY", message: "busy", retryable: true },
    });
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => fakeResponse(409, body)),
    );
    await expect(apiRequest("/api/sessions/1/compact", { method: "POST" })).rejects.toMatchObject({
      message: "会话忙碌",
      code: "AGENT_BUSY",
      status: 409,
      retryable: true,
    });
  });

  it("falls back to response text when error body is not JSON", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => fakeResponse(502, "bad gateway")),
    );
    await expect(apiRequest("/api/test")).rejects.toMatchObject({
      message: "bad gateway",
      code: "HTTP_502",
      status: 502,
      retryable: false,
    });
  });

  it("maps network failures to a retryable NETWORK_ERROR", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => {
        throw new TypeError("connection refused");
      }),
    );
    const error = await apiRequest("/api/health").catch((caught: unknown) => caught);
    expect(error).toBeInstanceOf(ApiError);
    expect(error).toMatchObject({
      code: "NETWORK_ERROR",
      status: 0,
      retryable: true,
    });
  });

  it("reports invalid JSON on successful responses", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => fakeResponse(200, "not-json")),
    );
    await expect(apiRequest("/api/test")).rejects.toMatchObject({
      code: "INVALID_RESPONSE",
      retryable: false,
    });
  });

  it("rethrows aborts without wrapping", async () => {
    const abort = new DOMException("aborted", "AbortError");
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => {
        throw abort;
      }),
    );
    const error = await apiRequest("/api/test").catch((caught: unknown) => caught);
    expect(error).toBe(abort);
    expect(isAbortError(error)).toBe(true);
  });

  it("preserves ApiError instances in toApiError", () => {
    const original = new ApiError("boom", {
      code: "SERVER",
      status: 500,
      retryable: true,
    });
    expect(toApiError(original)).toBe(original);
    expect(toApiError(new Error("x"))).toMatchObject({
      message: "x",
      code: "UNKNOWN_ERROR",
    });
  });
});
