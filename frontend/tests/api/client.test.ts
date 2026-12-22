import { describe, expect, it, vi } from "vitest";
import { ApiError, api, apiRequest, isAbortError, toApiError } from "@/api/client";
function fakeResponse(status: number, body: string): Response {
  return {
    ok: status >= 200 && status < 300,
    status,
    text: async () => body,
  } as Response;
}
describe("api client", () => {
  it("parses JSON, sends JSON bodies and returns undefined for 204", async () => {
    const fetchMock = vi.fn(async () => fakeResponse(200, '{"ok":true}'));
    vi.stubGlobal("fetch", fetchMock);
    await expect(
      apiRequest<{ ok: boolean }>("/api/test", { method: "POST", body: { text: "hi" } }),
    ).resolves.toEqual({
      ok: true,
    });
    const [, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(init.method).toBe("POST");
    expect(init.body).toBe('{"text":"hi"}');
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => fakeResponse(204, "")),
    );
    await expect(apiRequest("/api/sessions/1", { method: "DELETE" })).resolves.toBe(undefined);
  });
  it("builds approval, compact, subagent and delete requests with encoded paths", async () => {
    const fetchMock = vi.fn(async () => fakeResponse(200, "{}"));
    vi.stubGlobal("fetch", fetchMock);
    await api.resolveApproval("s 1", "apr/x", "allow");
    await api.compact("s 1");
    await api.getSubagent("s 1", "c/1");
    await api.deleteSession("s 1");
    await api.createSession("", { metadata: { bookId: "book 1", mode: "research" } });
    await api.selectModel({ provider: "q", model: "m2", protocol: "chat_completions" });
    const calls = fetchMock.mock.calls as unknown as Array<[string, RequestInit]>;
    expect(calls[0]?.[0]).toBe("/api/sessions/s%201/approvals/apr%2Fx");
    expect(calls[0]?.[1]).toMatchObject({ method: "POST", body: '{"decision":"allow"}' });
    expect(calls[1]?.[0]).toBe("/api/sessions/s%201/compact");
    expect(calls[2]?.[0]).toBe("/api/sessions/s%201/subagents/c%2F1");
    expect(calls[2]?.[1].method ?? "GET").toBe("GET");
    expect(calls[3]?.[0]).toBe("/api/sessions/s%201");
    expect(calls[4]?.[0]).toBe("/api/sessions");
    expect(JSON.parse(String(calls[4]?.[1].body))).toEqual({
      title: "",
      metadata: { bookId: "book 1", mode: "research" },
    });
    expect(calls[5]?.[0]).toBe("/api/model");
    expect(calls[5]?.[1]).toMatchObject({
      method: "PUT",
      body: '{"provider":"q","model":"m2","protocol":"chat_completions"}',
    });
  });
  it("normalizes structured envelopes, text fallback, network failures and invalid JSON", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        fakeResponse(
          409,
          JSON.stringify({
            detail: "会话忙碌",
            error: { code: "AGENT_BUSY", message: "busy", retryable: true },
          }),
        ),
      ),
    );
    await expect(apiRequest("/api/sessions/1/compact", { method: "POST" })).rejects.toMatchObject({
      message: "会话忙碌",
      code: "AGENT_BUSY",
      status: 409,
      retryable: true,
    });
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
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => {
        throw new TypeError("connection refused");
      }),
    );
    await expect(apiRequest("/api/health")).rejects.toMatchObject({
      code: "NETWORK_ERROR",
      status: 0,
      retryable: true,
    });
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => fakeResponse(200, "not-json")),
    );
    await expect(apiRequest("/api/test")).rejects.toMatchObject({
      code: "INVALID_RESPONSE",
      retryable: false,
    });
  });
  it("rethrows aborts untouched and preserves ApiError instances", async () => {
    const abort = new DOMException("aborted", "AbortError");
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => {
        throw abort;
      }),
    );
    const caught = await apiRequest("/api/test").catch((error: unknown) => error);
    expect(caught).toBe(abort);
    expect(isAbortError(caught)).toBe(true);
    const original = new ApiError("boom", { code: "SERVER", status: 500, retryable: true });
    expect(toApiError(original)).toBe(original);
    expect(toApiError(new Error("x"))).toMatchObject({ message: "x", code: "UNKNOWN_ERROR" });
  });
});
