import { act, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api, ApiError } from "@/api/client";
import type { NovelSessionView } from "@/api/novel";
import type { ChatMessage, SessionMessagesPage } from "@/api/types";
import {
  MockEventSource,
  TEST_BOOK_ID,
  deferred,
  mockAppApi,
  renderApp,
  setupAppTestEnv,
  teardownAppTestEnv,
  waitForComposerEnabled,
} from "../support/app";
import {
  makeAssistantMessage,
  makeSessionSummary,
  makeUserMessage,
  makeView,
} from "../support/factories";

function anchored(message: ChatMessage, anchor: number): ChatMessage {
  return { ...message, anchorSeq: anchor };
}

interface CapturedDownloads {
  blobs: Blob[];
  filenames: string[];
}

let downloads: CapturedDownloads;
let createObjectURLMock: ReturnType<typeof vi.fn>;
let restoreOverrides: Array<() => void> = [];

function overrideProperty(target: object, key: string, value: unknown): () => void {
  const original = Object.getOwnPropertyDescriptor(target, key);
  Object.defineProperty(target, key, { configurable: true, writable: true, value });
  return () => {
    if (original) Object.defineProperty(target, key, original);
    else delete (target as Record<string, unknown>)[key];
  };
}

beforeEach(() => {
  setupAppTestEnv();
  downloads = { blobs: [], filenames: [] };
  createObjectURLMock = vi.fn((blob: Blob) => {
    downloads.blobs.push(blob);
    return `blob:mock-${downloads.blobs.length}`;
  });
  restoreOverrides = [
    overrideProperty(URL, "createObjectURL", createObjectURLMock),
    overrideProperty(URL, "revokeObjectURL", vi.fn()),
    overrideProperty(
      HTMLAnchorElement.prototype,
      "click",
      vi.fn(function (this: HTMLAnchorElement) {
        downloads.filenames.push(this.download);
      }),
    ),
  ];
});

afterEach(() => {
  teardownAppTestEnv();
  for (const restore of restoreOverrides) restore();
  restoreOverrides = [];
});

function setupExportApp(overrides: Partial<NovelSessionView> = {}): NovelSessionView {
  const initial = makeView({
    id: "A",
    title: "导出测试会话",
    streamSeq: 10,
    messages: [
      anchored(makeUserMessage("当前可见消息"), 5),
      anchored(makeAssistantMessage("当前可见回答"), 6),
    ],
    messagesTotal: 2,
    hasEarlierMessages: true,
    nextBefore: 5,
    messageWindow: 2,
    ...overrides,
  });
  mockAppApi({ A: initial }, [
    makeSessionSummary({
      id: "A",
      title: "导出测试会话",
      bookId: TEST_BOOK_ID,
      updatedAt: Date.now() - 1000,
    }),
  ]);
  MockEventSource.autoOpen = true;
  return initial;
}

describe("workspace session export failures", () => {
  it("shows a retryable toast when history loading fails, resets busy and exports after retry", async () => {
    const user = userEvent.setup();
    setupExportApp();
    const pending = deferred<SessionMessagesPage>();
    const getMessages = vi.spyOn(api, "getSessionMessages").mockReturnValueOnce(pending.promise);
    renderApp();
    await screen.findByRole("heading", { name: "导出测试会话" });
    await waitForComposerEnabled();
    expect(screen.getByText("当前可见消息")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "更多操作" }));
    await user.click(await screen.findByRole("menuitem", { name: /导出会话 Markdown/ }));
    await waitFor(() => expect(getMessages).toHaveBeenCalledTimes(1));
    expect(getMessages).toHaveBeenCalledWith("A", 5, undefined);

    // 导出中：菜单项显示“导出中…”并禁用。
    await user.click(screen.getByRole("button", { name: "更多操作" }));
    const busyItem = await screen.findByRole("menuitem", { name: /导出中…/ });
    expect(busyItem).toHaveAttribute("aria-disabled", "true");

    // 历史加载失败：错误 toast 含消息/错误码/可重试/建议；不下载、内容不变。
    await act(async () => {
      pending.reject(
        new ApiError("历史消息暂时不可用", {
          code: "INTERNAL_ERROR",
          status: 500,
          retryable: true,
        }),
      );
      await Promise.resolve();
    });
    const toast = (await screen.findByText("导出会话失败")).closest(
      '[role="alert"]',
    ) as HTMLElement;
    expect(toast).not.toBeNull();
    expect(toast).toHaveTextContent("历史消息暂时不可用");
    expect(toast).toHaveTextContent("INTERNAL_ERROR");
    expect(toast).toHaveTextContent("可重试");
    expect(toast).toHaveTextContent("HTTP 500");
    expect(toast).toHaveTextContent("本地服务内部错误，请查看服务日志后重试。");
    expect(downloads.blobs).toHaveLength(0);
    expect(downloads.filenames).toEqual([]);
    expect(screen.queryByText("会话已导出。")).not.toBeInTheDocument();
    expect(screen.getByText("当前可见消息")).toBeInTheDocument();
    expect(screen.getByText("当前可见回答")).toBeInTheDocument();
    expect(screen.queryByText("更早的历史消息")).not.toBeInTheDocument();

    // busy 复位：同一菜单项恢复可点，重试成功后下载 Markdown（含更早历史）。
    const page: SessionMessagesPage = {
      sessionId: "A",
      messages: [anchored(makeUserMessage("更早的历史消息"), 4)],
      presentations: [],
      messagesTotal: 3,
      hasEarlierMessages: false,
      nextBefore: null,
      messageWindow: 2,
      eventCount: 8,
      streamSeq: 9,
    };
    getMessages.mockResolvedValueOnce(page);
    const retryItem = await screen.findByRole("menuitem", { name: /导出会话 Markdown/ });
    expect(retryItem).not.toHaveAttribute("aria-disabled", "true");
    await user.click(retryItem);
    expect(await screen.findByText("会话已导出。")).toBeInTheDocument();
    await waitFor(() => expect(downloads.blobs).toHaveLength(1));
    expect(downloads.filenames).toEqual(["导出测试会话.md"]);
    const markdown = await downloads.blobs[0]!.text();
    expect(markdown).toContain("# 导出测试会话");
    expect(markdown).toContain("当前可见消息");
    expect(markdown).toContain("当前可见回答");
    expect(markdown).toContain("更早的历史消息");
    expect(getMessages).toHaveBeenCalledTimes(2);
    expect(getMessages).toHaveBeenNthCalledWith(2, "A", 5, undefined);
  });

  it("shows an export failure toast and resets busy when the download step throws, then retries", async () => {
    const user = userEvent.setup();
    setupExportApp({
      messages: [anchored(makeUserMessage("只有一条消息"), 1)],
      messagesTotal: 1,
      hasEarlierMessages: false,
      nextBefore: null,
    });
    createObjectURLMock.mockImplementationOnce(() => {
      throw new Error("download blocked");
    });
    renderApp();
    await screen.findByRole("heading", { name: "导出测试会话" });
    await waitForComposerEnabled();

    await user.click(screen.getByRole("button", { name: "更多操作" }));
    await user.click(await screen.findByRole("menuitem", { name: /导出会话 Markdown/ }));
    const toast = (await screen.findByText("导出会话失败")).closest(
      '[role="alert"]',
    ) as HTMLElement;
    expect(toast).not.toBeNull();
    expect(toast).toHaveTextContent("download blocked");
    expect(toast).toHaveTextContent("UNKNOWN_ERROR");
    expect(downloads.blobs).toHaveLength(0);
    expect(downloads.filenames).toEqual([]);
    expect(screen.getByText("只有一条消息")).toBeInTheDocument();
    expect(screen.queryByText("会话已导出。")).not.toBeInTheDocument();

    // busy 已复位：重新打开菜单可直接重试并成功下载。
    await user.click(screen.getByRole("button", { name: "更多操作" }));
    await user.click(await screen.findByRole("menuitem", { name: /导出会话 Markdown/ }));
    expect(await screen.findByText("会话已导出。")).toBeInTheDocument();
    await waitFor(() => expect(downloads.blobs).toHaveLength(1));
    expect(downloads.filenames).toEqual(["导出测试会话.md"]);
    const markdown = await downloads.blobs[0]!.text();
    expect(markdown).toContain("只有一条消息");

    // JSON 导出同样可成功（原始记录对照）。
    await user.click(screen.getByRole("button", { name: "更多操作" }));
    await user.click(await screen.findByRole("menuitem", { name: /导出会话 JSON/ }));
    await waitFor(() => expect(downloads.blobs).toHaveLength(2));
    expect(downloads.filenames[1]).toBe("导出测试会话.json");
    const exported = JSON.parse(await downloads.blobs[1]!.text()) as {
      schemaVersion: number;
      messages: unknown[];
    };
    expect(exported.schemaVersion).toBe(1);
    expect(JSON.stringify(exported)).toContain("只有一条消息");
  });
});
