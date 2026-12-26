import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/api/client";
import {
  NovelApiError,
  deleteNovelBook,
  importNovel,
  listNovelBooks,
  listNovelChapters,
  listNovelRules,
  novelErrorMessage,
  readNovelChapter,
  removeNovelRule,
  toNovelApiError,
} from "@/api/novel";
import { makeNovelBook } from "../support/factories";

function fakeResponse(status: number, body: string): Response {
  return {
    ok: status >= 200 && status < 300,
    status,
    statusText: "",
    text: async () => body,
  } as Response;
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("novel api", () => {
  it("lists books/rules, removes rules and deletes books through the shared request core", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(fakeResponse(200, JSON.stringify({ books: [makeNovelBook()] })))
      .mockResolvedValueOnce(
        fakeResponse(200, JSON.stringify({ rules: [{ id: "r1", source: "user" }] })),
      )
      .mockResolvedValueOnce(fakeResponse(200, JSON.stringify({ removed: { id: "r/1" } })))
      .mockResolvedValueOnce(
        fakeResponse(200, JSON.stringify({ removed: { id: "book/1", title: "测试小说" } })),
      );
    vi.stubGlobal("fetch", fetchMock);
    const books = await listNovelBooks();
    expect(books).toHaveLength(1);
    const rules = await listNovelRules();
    expect(rules).toHaveLength(1);
    await removeNovelRule("r/1");
    const deleted = await deleteNovelBook("book/1");
    expect(deleted).toEqual({ removed: { id: "book/1", title: "测试小说" } });
    const calls = fetchMock.mock.calls as unknown as Array<[string, RequestInit]>;
    expect(calls[0]?.[0]).toBe("/api/novel/books");
    expect(calls[1]?.[0]).toBe("/api/novel/rules");
    expect(calls[2]?.[0]).toBe("/api/novel/rules/r%2F1");
    expect(calls[2]?.[1]).toMatchObject({ method: "DELETE", credentials: "same-origin" });
    expect(calls[3]?.[0]).toBe("/api/novel/books/book%2F1");
    expect(calls[3]?.[1]).toMatchObject({ method: "DELETE", credentials: "same-origin" });
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => fakeResponse(200, JSON.stringify({}))),
    );
    await expect(listNovelBooks()).resolves.toEqual([]);
    await expect(listNovelRules()).resolves.toEqual([]);
  });

  it("loads chapter metadata through the existing novel chapters endpoint", async () => {
    const fetchMock = vi.fn(async () =>
      fakeResponse(
        200,
        JSON.stringify({
          book: makeNovelBook({ id: "book/1" }),
          chapters: [
            {
              seq: 1,
              title: "第一章 初遇",
              kind: "chapter",
              volume: null,
              lineCount: 2,
              charCount: 3,
            },
          ],
        }),
      ),
    );
    vi.stubGlobal("fetch", fetchMock);
    const payload = await listNovelChapters("book/1");
    expect(payload.book.id).toBe("book/1");
    expect(payload.chapters[0]?.title).toBe("第一章 初遇");
    const calls = fetchMock.mock.calls as unknown as Array<[string, RequestInit]>;
    expect(calls[0]?.[0]).toBe("/api/novel/books/book%2F1/chapters");
    expect(calls[0]?.[1]).toMatchObject({ credentials: "same-origin" });
  });

  it("reads a chapter line range for citation excerpts", async () => {
    const fetchMock = vi.fn(async () =>
      fakeResponse(
        200,
        JSON.stringify({
          bookId: "book/1",
          chapter: 31,
          title: "第30章 一灯大师",
          kind: "chapter",
          startLine: 121,
          endLine: 122,
          totalLines: 365,
          lines: [
            { line: 121, text: "第一行原文" },
            { line: 122, text: "第二行原文" },
          ],
        }),
      ),
    );
    vi.stubGlobal("fetch", fetchMock);
    const payload = await readNovelChapter("book/1", 31, { startLine: 121, endLine: 122 });
    expect(payload.lines).toHaveLength(2);
    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe("/api/novel/books/book%2F1/chapters/31?startLine=121&endLine=122");
    expect(init).toMatchObject({ credentials: "same-origin" });
  });

  it("imports raw txt bodies with query options and repeated samples", async () => {
    const file = new File(["第一章 初遇\n正文"], "book.txt", { type: "text/plain" });
    const imported = { book: makeNovelBook({ id: "book-9" }), learnedRule: null };
    const fetchMock = vi.fn(async () => fakeResponse(200, JSON.stringify(imported)));
    vi.stubGlobal("fetch", fetchMock);
    const result = await importNovel(file, {
      filename: "x.txt",
      title: " 书名 ",
      author: " 作者 ",
      encoding: "utf-8",
      samples: ["第一章 初遇", "  "],
    });
    expect(result).toEqual(imported);
    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    const parsed = new URL(url, "http://localhost");
    expect(parsed.pathname).toBe("/api/novel/import");
    expect(parsed.searchParams.get("filename")).toBe("x.txt");
    expect(parsed.searchParams.get("title")).toBe("书名");
    expect(parsed.searchParams.get("author")).toBe("作者");
    expect(parsed.searchParams.get("encoding")).toBe("utf-8");
    expect(parsed.searchParams.getAll("sample")).toEqual(["第一章 初遇"]);
    expect(init.body).toBe(file);
    expect(init.credentials).toBe("same-origin");
    expect((init.headers as Headers).get("Content-Type")).toBe("application/octet-stream");
  });

  it("normalizes envelopes/prompt/413/network/invalid JSON and rethrows aborts", async () => {
    vi.stubGlobal(
      "fetch",
      vi
        .fn()
        .mockResolvedValueOnce(
          fakeResponse(
            422,
            JSON.stringify({
              detail: "缺少章节格式",
              error: {
                code: "NEEDS_CHAPTER_FORMAT",
                message: "需要第一章标题",
                retryable: false,
                prompt: "请给出第一章标题",
              },
            }),
          ),
        )
        .mockResolvedValueOnce(
          fakeResponse(
            413,
            JSON.stringify({
              error: { code: "REQUEST_TOO_LARGE", message: "too big", retryable: false },
            }),
          ),
        )
        .mockResolvedValueOnce(fakeResponse(200, "not-json"))
        .mockResolvedValueOnce(
          fakeResponse(
            404,
            JSON.stringify({
              detail: "小说不存在",
              error: { code: "BOOK_NOT_FOUND", message: "小说不存在", retryable: false },
            }),
          ),
        ),
    );
    await expect(listNovelBooks()).rejects.toMatchObject({
      name: "NovelApiError",
      code: "NEEDS_CHAPTER_FORMAT",
      status: 422,
      retryable: false,
      prompt: "请给出第一章标题",
      message: "缺少章节格式",
    });
    await expect(listNovelBooks()).rejects.toMatchObject({
      code: "REQUEST_TOO_LARGE",
      status: 413,
      message: "文件超过本地上传大小上限（32 MB）。",
    });
    await expect(listNovelBooks()).rejects.toMatchObject({
      code: "INVALID_RESPONSE",
      status: 200,
      retryable: false,
    });
    await expect(deleteNovelBook("missing-book")).rejects.toMatchObject({
      name: "NovelApiError",
      code: "BOOK_NOT_FOUND",
      status: 404,
      message: "小说不存在",
    });
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => {
        throw new TypeError("connection refused");
      }),
    );
    await expect(listNovelBooks()).rejects.toMatchObject({
      code: "NETWORK_ERROR",
      status: 0,
      retryable: true,
    });
    const abort = new DOMException("aborted", "AbortError");
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => {
        throw abort;
      }),
    );
    await expect(listNovelBooks()).rejects.toBe(abort);
    const converted = toNovelApiError(
      new ApiError("已存在", { code: "BOOK_EXISTS", status: 409, retryable: false }),
    );
    expect(converted).toBeInstanceOf(NovelApiError);
    expect(converted).toMatchObject({ code: "BOOK_EXISTS", status: 409, message: "已存在" });
    expect(toNovelApiError(new NovelApiError("x", { code: "X", status: 400 }))).toMatchObject({
      code: "X",
    });
    expect(toNovelApiError(new Error("boom"))).toMatchObject({
      code: "UNKNOWN_ERROR",
      message: "boom",
    });
    expect(novelErrorMessage("raw", "fallback")).toBe("fallback");
    expect(novelErrorMessage(converted, "fallback")).toBe("已存在");
  });
});
