import { afterEach, describe, expect, it, vi } from "vitest";
import { api } from "@/api/client";

// 契约锚点：frontend/README.md §书友产品壳「会话列表坏数据与模型选择告警」
// 期望值独立字面量，不 import 生产归一化逻辑或常量。

function jsonResponse(body: unknown): Response {
  return {
    ok: true,
    status: 200,
    text: async () => JSON.stringify(body),
  } as Response;
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("api.listSessions contract normalization", () => {
  it("returns sessions and sanitized errors from the {sessions, errors} envelope", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        jsonResponse({
          sessions: [
            {
              id: "s-ok",
              title: "正常会话",
              createdAt: 100,
              updatedAt: 200,
              eventCount: 3,
              status: "idle",
            },
          ],
          errors: [
            {
              id: "s-bad",
              code: "SESSION_CORRUPT",
              message: "会话文件损坏或无法读取，未在列表中显示。",
            },
          ],
        }),
      ),
    );

    const result = await api.listSessions();
    expect(result.sessions).toHaveLength(1);
    expect(result.sessions[0]?.id).toBe("s-ok");
    expect(result.errors).toEqual([
      { id: "s-bad", code: "SESSION_CORRUPT", message: "会话文件损坏或无法读取，未在列表中显示。" },
    ]);
  });

  it("normalizes missing or non-array sessions/errors to empty arrays", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => jsonResponse({})),
    );
    await expect(api.listSessions()).resolves.toEqual({ sessions: [], errors: [] });

    vi.stubGlobal(
      "fetch",
      vi.fn(async () => jsonResponse({ sessions: "broken", errors: { id: "x" } })),
    );
    await expect(api.listSessions()).resolves.toEqual({ sessions: [], errors: [] });

    vi.stubGlobal(
      "fetch",
      vi.fn(async () => jsonResponse(null)),
    );
    await expect(api.listSessions()).resolves.toEqual({ sessions: [], errors: [] });
  });

  it("drops malformed items, blanks messages and coerces non-string id/code to empty strings", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        jsonResponse({
          sessions: [
            { id: "keep-1", title: "保留" },
            { id: 42, title: "非字符串 id" },
            { title: "缺 id" },
            null,
            "plain-string",
          ],
          errors: [
            { id: 123, code: null, message: "保留原文 " },
            { id: "e2", code: "SESSION_VERSION_UNSUPPORTED", message: "   " },
            { id: "e3", code: "SESSION_CORRUPT", message: "" },
            { id: "e4", code: "SESSION_CORRUPT" },
            { message: 99 },
            null,
            "not-an-object",
            { id: "e5", code: 500, message: "版本不受支持" },
          ],
        }),
      ),
    );

    const result = await api.listSessions();
    expect(result.sessions).toEqual([{ id: "keep-1", title: "保留" }]);
    expect(result.errors).toEqual([
      { id: "", code: "", message: "保留原文 " },
      { id: "e5", code: "", message: "版本不受支持" },
    ]);
  });
});
