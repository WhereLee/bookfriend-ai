import { describe, expect, it } from "vitest";
import {
  NOVEL_TOOL_LABELS,
  NOVEL_WELCOME_SUGGESTIONS,
  novelDocumentTitle,
  novelWelcomeDescription,
} from "@/features/novel/novelConfig";
import {
  NOVEL_MAX_FILE_BYTES,
  defaultNovelTitle,
  formatBytes,
  formatCount,
  readNovelBookFromUrl,
  validateTxtFile,
  writeNovelBookToUrl,
} from "@/features/novel/novelUtils";

describe("novel helpers", () => {
  it("validates txt files, derives default titles and formats bytes/counts", () => {
    expect(validateTxtFile({ name: "book.pdf", size: 10 })).toContain(".txt");
    expect(validateTxtFile({ name: "book.txt", size: 0 })).toContain("文件为空");
    expect(validateTxtFile({ name: "book.txt", size: NOVEL_MAX_FILE_BYTES + 1 })).toContain(
      "32 MB",
    );
    expect(validateTxtFile({ name: "Book.TXT", size: 100 })).toBeNull();
    expect([
      defaultNovelTitle("C:\\novels\\射雕英雄传.txt"),
      defaultNovelTitle("/tmp/Story.Name.txt"),
      defaultNovelTitle("OnlyName"),
    ]).toEqual(["射雕英雄传", "Story.Name", "OnlyName"]);
    expect([
      formatBytes(0),
      formatBytes(512),
      formatBytes(1536),
      formatBytes(32 * 1024 * 1024),
    ]).toEqual(["0 B", "512 B", "1.5 KB", "32 MB"]);
    expect([formatCount(0), formatCount(12345), formatCount(Number.NaN)]).toEqual([
      "0 字",
      "12,345 字",
      "0 字",
    ]);
  });

  it("reads/writes the ?book= parameter without touching other URL parts", () => {
    window.history.replaceState(null, "", "/?foo=1#keep");
    writeNovelBookToUrl("book 1");
    expect(window.location.search).toBe("?foo=1&book=book+1");
    expect(window.location.hash).toBe("#keep");
    expect(readNovelBookFromUrl()).toBe("book 1");
    writeNovelBookToUrl(null);
    expect(window.location.search).toBe("?foo=1");
    expect(readNovelBookFromUrl("?book=%20%20")).toBeNull();
    expect(readNovelBookFromUrl("book=book-2")).toBe("book-2");
  });

  it("keeps novel tool/welcome config in the feature", () => {
    expect(NOVEL_TOOL_LABELS.search_text).toBe("正在准备搜索原文");
    expect(NOVEL_TOOL_LABELS.read_chapter).toBe("正在准备读取章节");
    expect(NOVEL_TOOL_LABELS.subagent).toBeUndefined();
    expect(NOVEL_WELCOME_SUGGESTIONS).toHaveLength(3);
    expect(novelWelcomeDescription("测试书")).toContain("边聊边翻原文");
    expect(novelWelcomeDescription("测试书")).not.toContain("调研");
    expect([novelDocumentTitle("测试书"), novelDocumentTitle(null)]).toEqual([
      "《测试书》 · 书友",
      "书友",
    ]);
  });
});
