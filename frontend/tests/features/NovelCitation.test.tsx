import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "@/api/client";
import * as novelApi from "@/api/novel";
import { Markdown } from "@/components/markdown/Markdown";
import { NovelCitationProvider } from "@/features/novel/NovelCitation";
import { MessageItem } from "@/features/thread/MessageItem";
import { makeAssistantMessage, makeNovelBook } from "../support/factories";

const book = makeNovelBook({ id: "book-1", title: "测试小说" });

function renderCitation(content: string) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return render(
    <QueryClientProvider client={client}>
      <NovelCitationProvider bookId={book.id} bookTitle={book.title}>
        <Markdown content={content} />
      </NovelCitationProvider>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  vi.restoreAllMocks();
  vi.spyOn(novelApi, "listNovelChapters").mockResolvedValue({
    book,
    chapters: [
      {
        seq: 36,
        title: "第35章 铁枪庙中",
        kind: "chapter",
        volume: null,
        lineCount: 500,
        charCount: 12_000,
      },
      {
        seq: 40,
        title: "第40章 测试章节",
        kind: "chapter",
        volume: null,
        lineCount: 500,
        charCount: 12_000,
      },
    ],
  });
  vi.spyOn(novelApi, "readNovelChapter").mockImplementation(async (bookId, seq, range) => ({
    bookId,
    chapter: seq,
    title: "测试章节",
    kind: "chapter",
    startLine: range?.startLine ?? 1,
    endLine: range?.endLine ?? 1,
    totalLines: 500,
    lines: [{ line: range?.startLine ?? 1, text: `第${seq}章第${range?.startLine ?? 1}行原文` }],
  }));
});

describe("NovelCitation", () => {
  it("shows quoted text and reveals chapter and line on click or hover", async () => {
    const user = userEvent.setup();
    renderCitation("他说[“我收了你做徒儿罢”](cite:36:237)。");
    const trigger = await screen.findByRole("button", { name: /我收了你做徒儿罢/ });
    expect(trigger.tagName).toBe("SPAN");
    expect(screen.getByText(/我收了你做徒儿罢/)).not.toHaveTextContent("cite:");
    await user.click(trigger);
    expect(await screen.findByText("第35章 铁枪庙中")).toBeInTheDocument();
    expect(screen.getByText("第 237 行")).toBeInTheDocument();
    expect(screen.getByText("《测试小说》")).toBeInTheDocument();
    expect(await screen.findByLabelText("引用原文")).toHaveTextContent("第36章第237行原文");

    fireEvent.keyDown(document.body, { key: "Escape" });
    await waitFor(() =>
      expect(screen.queryByRole("dialog", { name: "引用出处" })).not.toBeInTheDocument(),
    );
    fireEvent.pointerEnter(trigger);
    expect(await screen.findByText("第35章 铁枪庙中")).toBeInTheDocument();
  });

  it("opens a quoted citation on keyboard focus and toggles it with Enter", async () => {
    renderCitation("他说[“我收了你做徒儿罢”](cite:36:237)。");
    const trigger = await screen.findByRole("button", { name: /我收了你做徒儿罢/ });
    trigger.focus();
    expect(await screen.findByText("第35章 铁枪庙中")).toBeInTheDocument();
    fireEvent.keyDown(trigger, { key: "Enter" });
    await waitFor(() =>
      expect(screen.queryByRole("dialog", { name: "引用出处" })).not.toBeInTheDocument(),
    );
  });

  it("renders citation text without raw markers when no provider exists", () => {
    const rendered = render(<Markdown content="他说[“原文”](cite:36:237)。" />);
    expect(screen.getByText(/原文/)).toBeInTheDocument();
    expect(rendered.container.textContent).not.toContain("cite:");
  });

  it("turns raw bracket cite markers into compact hoverable citations", async () => {
    const user = userEvent.setup();
    const rendered = renderCitation("弹指神通“当世独步”[cite:36:237]。");
    expect(rendered.container.textContent).not.toContain("cite:");
    const marker = await screen.findByRole("button", { name: "引用出处" });
    await user.click(marker);
    expect(await screen.findByText("第35章 铁枪庙中")).toBeInTheDocument();
    expect(screen.getByText("第 237 行")).toBeInTheDocument();
  });

  it("renders numeric placeholder citations as compact markers without leaking line numbers", async () => {
    const user = userEvent.setup();
    const rendered = renderCitation("可他压根不去争（[40:239](cite:40:239)）。");
    expect(rendered.container.textContent).toBe("可他压根不去争。");
    expect(rendered.container.textContent).not.toContain("40:239");
    const marker = await screen.findByRole("button", { name: "引用出处" });
    await user.click(marker);
    expect(await screen.findByText("第40章 测试章节")).toBeInTheDocument();
    expect(screen.getByText("第 239 行")).toBeInTheDocument();
  });

  it("shows original lines beneath the source for a ranged citation", async () => {
    const user = userEvent.setup();
    vi.mocked(novelApi.readNovelChapter).mockResolvedValueOnce({
      bookId: book.id,
      chapter: 36,
      title: "第35章 铁枪庙中",
      kind: "chapter",
      startLine: 237,
      endLine: 238,
      totalLines: 500,
      lines: [
        { line: 237, text: "    第一行原文" },
        { line: 238, text: "第二行原文" },
      ],
    });
    renderCitation("他说[“原文范围”](cite:36:237-238)。");
    await user.click(await screen.findByRole("button", { name: /原文范围/ }));
    const excerpt = await screen.findByLabelText("引用原文");
    expect(excerpt).toHaveTextContent("第一行原文");
    expect(excerpt).toHaveTextContent("第二行原文");
    expect(excerpt.textContent).toBe("第一行原文\n第二行原文");
    expect(vi.mocked(novelApi.readNovelChapter)).toHaveBeenCalledWith(
      book.id,
      36,
      { startLine: 237, endLine: 238 },
      expect.anything(),
    );
  });

  it("does not fetch an excerpt when the chapter cannot be resolved", async () => {
    const user = userEvent.setup();
    renderCitation("[“未知段落”](cite:99:10)");
    await user.click(await screen.findByRole("button", { name: /未知段落/ }));
    expect(await screen.findByText("引用出处无法定位")).toBeInTheDocument();
    expect(novelApi.readNovelChapter).not.toHaveBeenCalled();
  });

  it("copies assistant replies without citation markup", async () => {
    const writeText = vi.spyOn(navigator.clipboard, "writeText");
    const user = userEvent.setup();
    const message = makeAssistantMessage("他说[“我收了你做徒儿罢”](cite:36:237)。");
    render(
      <QueryClientProvider
        client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
      >
        <NovelCitationProvider bookId={book.id} bookTitle={book.title}>
          <MessageItem message={message} />
        </NovelCitationProvider>
      </QueryClientProvider>,
    );
    await user.click(screen.getByRole("button", { name: /复制回复/ }));
    expect(writeText).toHaveBeenCalledWith("他说“我收了你做徒儿罢”。");
  });

  it("copies replies with numeric placeholder citations without empty parentheses", async () => {
    const writeText = vi.spyOn(navigator.clipboard, "writeText");
    const user = userEvent.setup();
    const message = makeAssistantMessage("可他压根不去争（[40:239](cite:40:239)）。");
    render(
      <QueryClientProvider
        client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
      >
        <NovelCitationProvider bookId={book.id} bookTitle={book.title}>
          <MessageItem message={message} />
        </NovelCitationProvider>
      </QueryClientProvider>,
    );
    await user.click(screen.getByRole("button", { name: /复制回复/ }));
    expect(writeText).toHaveBeenCalledWith("可他压根不去争。");
  });

  it("shows 引用出处无法定位 and skips excerpt loading when chapter metadata fails", async () => {
    const user = userEvent.setup();
    const consoleError = vi.spyOn(console, "error").mockImplementation(() => {});
    vi.mocked(novelApi.listNovelChapters).mockRejectedValue(
      new ApiError("章节列表暂时不可用", { code: "INTERNAL_ERROR", status: 500, retryable: true }),
    );
    const rendered = renderCitation("他说[“元数据失败引文”](cite:36:237)。");
    await user.click(await screen.findByRole("button", { name: /元数据失败引文/ }));
    expect(await screen.findByText("引用出处无法定位")).toBeInTheDocument();
    expect(screen.getByText("《测试小说》")).toBeInTheDocument();
    expect(screen.getByText("第 237 行")).toBeInTheDocument();
    expect(screen.queryByText("原文读取失败")).not.toBeInTheDocument();
    expect(screen.queryByText("未读取到原文")).not.toBeInTheDocument();
    expect(novelApi.readNovelChapter).not.toHaveBeenCalled();
    expect(rendered.queryByLabelText("引用原文")).not.toBeInTheDocument();
    expect(consoleError).not.toHaveBeenCalled();
    consoleError.mockRestore();
  });

  it("shows 原文读取失败 when the excerpt request fails and recovers on a later open", async () => {
    const user = userEvent.setup();
    const consoleError = vi.spyOn(console, "error").mockImplementation(() => {});
    const readSpy = vi.mocked(novelApi.readNovelChapter);
    readSpy.mockRejectedValue(
      new ApiError("原文暂时不可用", { code: "INTERNAL_ERROR", status: 500, retryable: true }),
    );
    renderCitation("他说[“读取失败引文”](cite:36:237)。");
    await user.click(await screen.findByRole("button", { name: /读取失败引文/ }));
    expect(await screen.findByText("原文读取失败")).toBeInTheDocument();
    expect(screen.queryByText("未读取到原文")).not.toBeInTheDocument();
    expect(screen.queryByLabelText("引用原文")).not.toBeInTheDocument();
    expect(readSpy).toHaveBeenCalled();

    // 关闭后换为成功响应再打开：查询重新挂载并重试成功，显示原文。
    const callsAfterFailure = readSpy.mock.calls.length;
    fireEvent.keyDown(document.body, { key: "Escape" });
    await waitFor(() =>
      expect(screen.queryByRole("dialog", { name: "引用出处" })).not.toBeInTheDocument(),
    );
    readSpy.mockResolvedValue({
      bookId: book.id,
      chapter: 36,
      title: "第35章 铁枪庙中",
      kind: "chapter",
      startLine: 237,
      endLine: 237,
      totalLines: 500,
      lines: [{ line: 237, text: "第36章第237行原文" }],
    });
    await user.click(await screen.findByRole("button", { name: /读取失败引文/ }));
    expect(await screen.findByLabelText("引用原文")).toHaveTextContent("第36章第237行原文");
    expect(screen.queryByText("原文读取失败")).not.toBeInTheDocument();
    expect(readSpy.mock.calls.length).toBeGreaterThan(callsAfterFailure);
    expect(consoleError).not.toHaveBeenCalled();
    consoleError.mockRestore();
  });

  it("shows 未读取到原文 when the excerpt returns no usable lines", async () => {
    const user = userEvent.setup();
    const consoleError = vi.spyOn(console, "error").mockImplementation(() => {});
    vi.mocked(novelApi.readNovelChapter).mockResolvedValueOnce({
      bookId: book.id,
      chapter: 36,
      title: "第35章 铁枪庙中",
      kind: "chapter",
      startLine: 237,
      endLine: 237,
      totalLines: 500,
      lines: [],
    });
    const first = renderCitation("他说[“空数组引文”](cite:36:237)。");
    await user.click(await screen.findByRole("button", { name: /空数组引文/ }));
    expect(await screen.findByText("未读取到原文")).toBeInTheDocument();
    expect(screen.queryByLabelText("引用原文")).not.toBeInTheDocument();
    expect(screen.queryByText("原文读取失败")).not.toBeInTheDocument();
    first.unmount();

    // 仅空白行也算空结果。
    vi.mocked(novelApi.readNovelChapter).mockResolvedValueOnce({
      bookId: book.id,
      chapter: 36,
      title: "第35章 铁枪庙中",
      kind: "chapter",
      startLine: 237,
      endLine: 237,
      totalLines: 500,
      lines: [{ line: 237, text: "   \n  " }],
    });
    renderCitation("他说[“空白行引文”](cite:36:237)。");
    await user.click(await screen.findByRole("button", { name: /空白行引文/ }));
    expect(await screen.findByText("未读取到原文")).toBeInTheDocument();
    expect(screen.queryByLabelText("引用原文")).not.toBeInTheDocument();
    expect(consoleError).not.toHaveBeenCalled();
    consoleError.mockRestore();
  });
});
