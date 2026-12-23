import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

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
    ],
  });
});

describe("NovelCitation", () => {
  it("shows quoted text and reveals chapter and line on click or hover", async () => {
    const user = userEvent.setup();
    renderCitation("他说[“我收了你做徒儿罢”](cite:36:237)。");
    const trigger = await screen.findByRole("button", { name: /我收了你做徒儿罢/ });
    expect(screen.getByText(/我收了你做徒儿罢/)).not.toHaveTextContent("cite:");
    await user.click(trigger);
    expect(await screen.findByText("第35章 铁枪庙中")).toBeInTheDocument();
    expect(screen.getByText("第 237 行")).toBeInTheDocument();
    expect(screen.getByText("《测试小说》")).toBeInTheDocument();

    fireEvent.keyDown(document.body, { key: "Escape" });
    await waitFor(() =>
      expect(screen.queryByRole("dialog", { name: "引用出处" })).not.toBeInTheDocument(),
    );
    fireEvent.pointerEnter(trigger);
    expect(await screen.findByText("第35章 铁枪庙中")).toBeInTheDocument();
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

  it("marks missing chapters as unresolved instead of inventing a source", async () => {
    const user = userEvent.setup();
    renderCitation("[“未知段落”](cite:99:10)");
    await user.click(await screen.findByRole("button", { name: /未知段落/ }));
    expect(await screen.findByText("引用出处无法定位")).toBeInTheDocument();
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
});
