import { describe, expect, it, vi } from "vitest";
import { cloudApi } from "@/api/cloud";

function okResponse(body: unknown): Response {
  const text = JSON.stringify(body);
  return {
    ok: true,
    status: 200,
    text: async () => text,
  } as Response;
}

describe("cloud api", () => {
  it("uses the local /api/cloud endpoints with the expected methods and bodies", async () => {
    const fetchMock = vi.fn(async () => okResponse({ configured: true }));
    vi.stubGlobal("fetch", fetchMock);
    await cloudApi.status();
    await cloudApi.connectStart("我的书友");
    await cloudApi.connectPoll();
    await cloudApi.saveToken("sk-bf-abc");
    await cloudApi.disconnect();
    await cloudApi.refresh();
    const calls = fetchMock.mock.calls as unknown as Array<[string, RequestInit]>;
    expect(calls.map(([url]) => url)).toEqual([
      "/api/cloud/status",
      "/api/cloud/connect/start",
      "/api/cloud/connect/poll",
      "/api/cloud/token",
      "/api/cloud/disconnect",
      "/api/cloud/refresh",
    ]);
    expect(calls[1]?.[1]).toMatchObject({
      method: "POST",
      body: '{"clientName":"我的书友"}',
    });
    expect(calls[2]?.[1]).toMatchObject({ method: "POST" });
    expect(calls[3]?.[1]).toMatchObject({
      method: "POST",
      body: '{"token":"sk-bf-abc"}',
    });
    expect(calls[4]?.[1]).toMatchObject({ method: "POST" });
    expect(calls[5]?.[1]).toMatchObject({ method: "POST" });
    expect(calls[0]?.[1].method ?? "GET").toBe("GET");
  });
});
