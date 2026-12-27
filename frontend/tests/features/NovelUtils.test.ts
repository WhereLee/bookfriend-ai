import { describe, expect, it } from "vitest";
import { novelDocumentTitle } from "@/features/novel/novelConfig";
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

  it("builds the novel document title", () => {
    expect([novelDocumentTitle("测试书"), novelDocumentTitle(null)]).toEqual([
      "《测试书》 · 书友",
      "书友",
    ]);
  });
});
