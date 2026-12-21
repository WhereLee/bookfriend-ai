import { act, render, renderHook, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import * as novelApi from "@/api/novel";
import { NovelApiError } from "@/api/novel";
import { ToastProvider } from "@/components/ui/Toast";
import { BookshelfPage, type BookshelfPageProps } from "@/features/novel/BookshelfPage";
import { useNovelImport } from "@/features/novel/useNovelImport";
import { deferred } from "../support/app";
import { makeNovelBook, makeSessionSummary } from "../support/factories";

const txtFile = () => new File(["第一章 初遇\n正文"], "射雕.txt", { type: "text/plain" });

describe("useNovelImport", () => {
  it("validates files, keeps untouched titles, and supports typed fields", () => {
    const { result } = renderHook(() => useNovelImport({ onImported: vi.fn() }));
    act(() => result.current.chooseFile({ name: "notes.pdf", size: 10 } as File));
    expect(result.current.error).toContain(".txt");
    expect(result.current.file).toBeNull();
    act(() => result.current.chooseFile({ name: "empty.txt", size: 0 } as File));
    expect(result.current.error).toContain("文件为空");
    const file = txtFile();
    act(() => result.current.chooseFile(file));
    expect(result.current.file).toBe(file);
    expect(result.current.title).toBe("射雕");
    expect(result.current.error).toBeNull();
    act(() => result.current.setTitle("自定义书名"));
    act(() => result.current.chooseFile(new File(["x"], "other.txt")));
    expect(result.current.title).toBe("自定义书名");
    act(() => {
      result.current.setAuthor("金庸");
      result.current.setEncoding("gb18030");
      result.current.setSample("第一章 初遇");
    });
    expect(result.current.author).toBe("金庸");
    expect(result.current.encoding).toBe("gb18030");
    expect(result.current.sample).toBe("第一章 初遇");
  });

  it("submits, transitions to format learning, and imports with a sample", async () => {
    const importSpy = vi.spyOn(novelApi, "importNovel");
    const onImported = vi.fn();
    const { result } = renderHook(() => useNovelImport({ onImported }));
    const file = txtFile();
    const imported = { book: makeNovelBook({ id: "book-9" }), learnedRule: null };
    importSpy.mockResolvedValueOnce(imported);
    act(() => {
      result.current.chooseFile(file);
      result.current.setAuthor("金庸");
      result.current.setEncoding("gb18030");
    });
    await act(async () => {
      await result.current.submit();
    });
    expect(importSpy).toHaveBeenLastCalledWith(
      file,
      { title: "射雕", author: "金庸", encoding: "gb18030" },
      expect.any(AbortSignal),
    );
    expect(onImported).toHaveBeenCalledWith(imported);
    expect(result.current.file).toBeNull();
    expect(result.current.title).toBe("");

    importSpy.mockRejectedValueOnce(
      new NovelApiError("需要第一章标题写法", { code: "NEEDS_CHAPTER_FORMAT", status: 422 }),
    );
    act(() => result.current.chooseFile(file));
    await act(async () => {
      await result.current.submit();
    });
    expect(result.current.phase).toBe("needsFormat");
    expect(result.current.step).toBe(2);
    expect(result.current.error).toBeNull();
    act(() => result.current.setSample("第一章 初遇"));
    const learned = {
      book: makeNovelBook({ id: "book-10" }),
      learnedRule: {
        id: "rule-1",
        pattern: "^第.+章",
        source: "user" as const,
        sample: "第一章 初遇",
      },
    };
    importSpy.mockResolvedValueOnce(learned);
    await act(async () => {
      await result.current.submitSample();
    });
    expect(importSpy).toHaveBeenLastCalledWith(
      file,
      expect.objectContaining({ samples: ["第一章 初遇"] }),
      expect.any(AbortSignal),
    );
    expect(onImported).toHaveBeenLastCalledWith(learned);
  });

  it("surfaces failures, adds the encoding hint, and supports goBack/cancel", async () => {
    const importSpy = vi.spyOn(novelApi, "importNovel");
    const onImported = vi.fn();
    const { result } = renderHook(() => useNovelImport({ onImported }));
    const file = txtFile();
    importSpy.mockRejectedValueOnce(new Error("网络断开"));
    act(() => result.current.chooseFile(file));
    await act(async () => {
      await result.current.submit();
    });
    expect(result.current.error).toBe("网络断开");
    expect(result.current.errorCode).toBe("UNKNOWN_ERROR");
    expect(result.current.step).toBe(1);
    importSpy.mockRejectedValueOnce(
      new NovelApiError("未识别文本编码", { code: "ENCODING_ERROR", status: 422 }),
    );
    await act(async () => {
      await result.current.submit();
    });
    expect(result.current.error).toContain("可在上方手动选择文本编码后重试");
    importSpy.mockRejectedValueOnce(
      new NovelApiError("需要第一章标题写法", { code: "NEEDS_CHAPTER_FORMAT", status: 422 }),
    );
    await act(async () => {
      await result.current.submit();
    });
    expect(result.current.step).toBe(2);
    act(() => result.current.goBack());
    expect(result.current.step).toBe(1);
    expect(result.current.error).toBeNull();
    act(() => result.current.cancel());
    expect(result.current.file).toBeNull();
    expect(result.current.title).toBe("");
    expect(onImported).not.toHaveBeenCalled();
  });
});

const DEFAULT_BOOK = makeNovelBook();

function shelfProps(overrides: Partial<BookshelfPageProps> = {}): BookshelfPageProps {
  return {
    books: [DEFAULT_BOOK],
    loading: false,
    error: null,
    onRetry: vi.fn(),
    onRefreshBooks: vi.fn(),
    onOpenBook: vi.fn(),
    legacySessions: [],
    onOpenLegacySession: vi.fn(),
    theme: "dark",
    onToggleTheme: vi.fn(),
    ...overrides,
  };
}

function renderShelf(overrides: Partial<BookshelfPageProps> = {}) {
  const props = shelfProps(overrides);
  const view = render(
    <ToastProvider>
      <BookshelfPage {...props} />
    </ToastProvider>,
  );
  return { props, ...view };
}

describe("BookshelfPage", () => {
  it("renders books/legacy sessions, skip link, empty/loading/error and upload dialog", async () => {
    const user = userEvent.setup();
    const legacy = makeSessionSummary({ id: "legacy-1", title: "旧会话一", bookId: null });
    const onOpenBook = vi.fn();
    const onOpenLegacySession = vi.fn();
    const onRetry = vi.fn();
    const view = renderShelf({ legacySessions: [legacy], onOpenBook, onOpenLegacySession });
    await user.click(screen.getByRole("link", { name: "跳到书架内容" }));
    expect(document.getElementById("bookshelf-main")).toHaveFocus();
    await user.click(screen.getByRole("button", { name: "打开《测试小说》" }));
    expect(onOpenBook).toHaveBeenCalledWith(DEFAULT_BOOK);
    expect(screen.getByRole("heading", { name: "旧会话" })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "打开旧会话：旧会话一" }));
    expect(onOpenLegacySession).toHaveBeenCalledWith(legacy);

    view.rerender(
      <ToastProvider>
        <BookshelfPage {...shelfProps({ books: [], error: "服务不可用", onRetry })} />
      </ToastProvider>,
    );
    expect(screen.getByRole("heading", { name: "书架加载失败" })).toBeInTheDocument();
    expect(screen.getByText("服务不可用")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "重试" }));
    expect(onRetry).toHaveBeenCalled();

    view.rerender(
      <ToastProvider>
        <BookshelfPage {...shelfProps({ books: [], loading: true })} />
      </ToastProvider>,
    );
    expect(screen.getByRole("status", { name: "正在加载书架" })).toBeInTheDocument();

    view.rerender(
      <ToastProvider>
        <BookshelfPage {...shelfProps({ books: [] })} />
      </ToastProvider>,
    );
    expect(screen.getByRole("heading", { name: "还没有小说" })).toBeInTheDocument();
    await user.click(screen.getAllByRole("button", { name: "上传小说" })[0]!);
    expect(await screen.findByRole("dialog", { name: "上传小说" })).toBeInTheDocument();
    expect(screen.getByTestId("novel-file-input")).toBeInTheDocument();
  });

  it("opens the rule library and confirms removing a user rule", async () => {
    const user = userEvent.setup();
    const userRule = {
      id: "rule-1",
      name: "用户规则",
      kind: "chapter",
      pattern: "^第.+章",
      flags: "",
      source: "user" as const,
      sample: "第一章 初遇",
    };
    const builtinRule = {
      id: "builtin-1",
      name: "内置章节",
      kind: "chapter",
      pattern: "^第[0-9]+章",
      flags: "",
      source: "builtin" as const,
    };
    const listRules = vi
      .spyOn(novelApi, "listNovelRules")
      .mockResolvedValue([userRule, builtinRule]);
    const removeRule = vi
      .spyOn(novelApi, "removeNovelRule")
      .mockResolvedValue({ removed: userRule });
    renderShelf();
    await user.click(screen.getByRole("button", { name: "规则库" }));
    expect(await screen.findByText("已学习规则")).toBeInTheDocument();
    expect(screen.getByText("用户规则 · 全局生效 · rule-1")).toBeInTheDocument();
    expect(screen.getByText(builtinRule.pattern)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "移除规则：第一章 初遇" }));
    const dialog = await screen.findByRole("alertdialog");
    expect(within(dialog).getByText("移除这条规则？")).toBeInTheDocument();
    await user.click(within(dialog).getByRole("button", { name: "移除规则" }));
    await waitFor(() => expect(removeRule).toHaveBeenCalledWith("rule-1"));
    await waitFor(() => expect(listRules).toHaveBeenCalledTimes(2));
    expect(await screen.findByText("已移除规则")).toBeInTheDocument();
  });

  it("removes a book only after confirmation, guards busy and keeps success when refresh fails", async () => {
    const user = userEvent.setup();
    const deletion = deferred<{ removed: { id: string; title: string } }>();
    const deleteBook = vi
      .spyOn(novelApi, "deleteNovelBook")
      .mockImplementation(() => deletion.promise);
    const onRefreshBooks = vi.fn().mockRejectedValue(new Error("书库暂时不可用"));
    const onBookRemoved = vi.fn();
    renderShelf({ onRefreshBooks, onBookRemoved });
    const openMenu = async () => {
      await user.click(screen.getByRole("button", { name: "小说操作：测试小说" }));
      await user.click(await screen.findByRole("menuitem", { name: "移除小说" }));
      return screen.findByRole("alertdialog");
    };
    let dialog = await openMenu();
    expect(within(dialog).getByText("移除这本小说？")).toBeInTheDocument();
    expect(
      within(dialog).getByText(
        "《测试小说》及其章节会从本机删除，且不可恢复；已学习的规则不受影响。",
      ),
    ).toBeInTheDocument();
    await user.click(within(dialog).getByRole("button", { name: "取消" }));
    await waitFor(() => expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument());
    expect(deleteBook).not.toHaveBeenCalled();
    expect(onRefreshBooks).not.toHaveBeenCalled();

    dialog = await openMenu();
    await user.click(within(dialog).getByRole("button", { name: "移除小说" }));
    await waitFor(() => expect(deleteBook).toHaveBeenCalledWith("book-1"));
    const busyButton = within(dialog).getByRole("button", { name: "处理中…" });
    expect(busyButton).toBeDisabled();
    await user.click(busyButton);
    expect(deleteBook).toHaveBeenCalledTimes(1);
    await act(async () => {
      deletion.resolve({ removed: { id: "book-1", title: "测试小说" } });
      await Promise.resolve();
    });
    expect(await screen.findByText("已移除小说")).toBeInTheDocument();
    expect(screen.getByText("《测试小说》已从本机删除。")).toBeInTheDocument();
    expect(onBookRemoved).toHaveBeenCalledWith("book-1");
    expect(onBookRemoved.mock.invocationCallOrder[0]!).toBeLessThan(
      onRefreshBooks.mock.invocationCallOrder[0]!,
    );
    await waitFor(() => expect(onRefreshBooks).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument());
    expect(screen.getByText("已移除小说")).toBeInTheDocument();
    expect(screen.queryByText("移除小说失败")).not.toBeInTheDocument();
  });

  it("keeps the book and shows the error when removal fails", async () => {
    const user = userEvent.setup();
    const deleteBook = vi
      .spyOn(novelApi, "deleteNovelBook")
      .mockRejectedValue(
        new NovelApiError("小说不存在或已被移除。", { code: "BOOK_NOT_FOUND", status: 404 }),
      );
    const onRefreshBooks = vi.fn();
    const onBookRemoved = vi.fn();
    renderShelf({ onRefreshBooks, onBookRemoved });
    await user.click(screen.getByRole("button", { name: "小说操作：测试小说" }));
    await user.click(await screen.findByRole("menuitem", { name: "移除小说" }));
    const dialog = await screen.findByRole("alertdialog");
    await user.click(within(dialog).getByRole("button", { name: "移除小说" }));
    await waitFor(() => expect(deleteBook).toHaveBeenCalledWith("book-1"));
    expect(await screen.findByText("移除小说失败")).toBeInTheDocument();
    expect(screen.getByText("小说不存在或已被移除。")).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument());
    expect(screen.getByRole("button", { name: "打开《测试小说》" })).toBeInTheDocument();
    expect(onRefreshBooks).not.toHaveBeenCalled();
    expect(onBookRemoved).not.toHaveBeenCalled();
  });
});
