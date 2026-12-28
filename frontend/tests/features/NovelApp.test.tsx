import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api, ApiError } from "@/api/client";
import * as novelApi from "@/api/novel";
import type { SessionView } from "@/api/types";
import { ToastProvider } from "@/components/ui/Toast";
import { NovelApp } from "@/features/novel/NovelApp";
import { draftKey } from "@/lib/storage";
import {
  MockEventSource,
  TEST_BOOK_ID,
  deferred,
  mockAppApi,
  renderApp,
  setupAppTestEnv,
  sidebarEl,
  testBook,
  teardownAppTestEnv,
  waitForComposerEnabled,
} from "../support/app";
import {
  makeAssistantMessage,
  makeHealth,
  makeSessionSummary,
  makeUserMessage,
  makeView,
} from "../support/factories";

beforeEach(setupAppTestEnv);
afterEach(teardownAppTestEnv);

describe("NovelApp routing and legacy sessions", () => {
  it("opens a book from a bare session hash with bookId and no mode labels", async () => {
    mockAppApi({ A: makeView({ id: "A", title: "会话 A" }) }, [
      makeSessionSummary({ id: "A", title: "会话 A", bookId: TEST_BOOK_ID }),
    ]);
    window.history.replaceState(null, "", "/#A");
    MockEventSource.autoOpen = true;
    renderApp();
    await screen.findByRole("heading", { name: "会话 A" });
    expect(new URLSearchParams(window.location.search).get("book")).toBe(TEST_BOOK_ID);
    expect(window.location.hash).toBe("#A");
    expect(document.querySelector(".topbar")).not.toHaveTextContent("调研");
    expect(document.querySelector(".topbar")).not.toHaveTextContent("常规");
    expect(within(sidebarEl()).queryByText("调研")).not.toBeInTheDocument();
  });

  it("shows context usage in the primary composer and opens capacity details", async () => {
    const user = userEvent.setup();
    mockAppApi(
      { A: makeView({ id: "A", title: "会话 A", contextTokens: 110_000, contextWindow: 128_000 }) },
      [makeSessionSummary({ id: "A", title: "会话 A", bookId: TEST_BOOK_ID })],
    );
    window.history.replaceState(null, "", "/#A");
    MockEventSource.autoOpen = true;
    renderApp();
    await screen.findByRole("heading", { name: "会话 A" });
    await user.click(
      await screen.findByRole("button", {
        name: "上下文容量，已用 86%（110,000 / 128,000）",
      }),
    );
    const dialog = await screen.findByRole("dialog", { name: "上下文容量" });
    expect(within(dialog).getByText("上下文容量")).toBeInTheDocument();
    expect(within(dialog).getByText("110,000 / 128,000（86%）")).toBeInTheDocument();
    expect(within(dialog).getByText("102,400")).toBeInTheDocument();
  });

  it("switches the active model from the composer selector and updates health", async () => {
    const user = userEvent.setup();
    const routeP = {
      provider: "p",
      model: "m",
      protocol: "chat_completions",
      contextWindow: 128_000,
      maxOutputTokens: 4096,
    };
    const routeQ = {
      provider: "q",
      model: "m2",
      protocol: "chat_completions",
      contextWindow: 128_000,
      maxOutputTokens: 4096,
    };
    const health = makeHealth({ provider: "p", model: "m", routes: [routeP, routeQ] });
    const switched = { ...health, provider: "q", model: "m2" };
    mockAppApi();
    vi.mocked(api.health).mockResolvedValue(health);
    const selectModel = vi.spyOn(api, "selectModel").mockResolvedValue(switched);
    window.history.replaceState(null, "", "/#A");
    MockEventSource.autoOpen = true;
    renderApp();
    await screen.findByRole("heading", { name: "会话 A" });
    await user.click(screen.getByRole("button", { name: "选择模型，当前 p / m" }));
    expect(screen.getByRole("radio", { name: "当前模型 p / m" })).toHaveAttribute(
      "aria-checked",
      "true",
    );
    await user.click(screen.getByRole("radio", { name: "切换模型到 q / m2" }));
    await waitFor(() => expect(selectModel).toHaveBeenCalledWith(routeQ));
    expect(await screen.findByText("已切换到 q / m2。")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "选择模型，当前 q / m2" })).toBeInTheDocument();
  });

  it("opens a legacy session without bookId read-only and allows deleting it", async () => {
    const user = userEvent.setup();
    const legacySummary = makeSessionSummary({ id: "legacy1", title: "旧会话", bookId: null });
    const legacyView = makeView({
      id: "legacy1",
      title: "旧会话",
      messages: [makeUserMessage("旧问题"), makeAssistantMessage("旧回答")],
      needsResume: true,
      pendingInputs: [{ text: "待恢复" }],
      subagents: {
        enabled: true,
        capacity: { limit: 8, active: 1, forSession: 1 },
        subagents: [{ childId: "child-1", label: "调查", status: "running" }],
      },
    });
    mockAppApi({ legacy1: legacyView }, [legacySummary]);
    window.history.replaceState(null, "", "/#legacy1");
    MockEventSource.autoOpen = true;
    const deleteSpy = vi.spyOn(api, "deleteSession").mockResolvedValue(undefined);
    renderApp();
    await screen.findByRole("heading", { name: "旧会话" });
    expect(await screen.findByText("旧回答")).toBeInTheDocument();
    const input = screen.getByLabelText("输入消息");
    expect(input).toBeDisabled();
    expect(input).toHaveAttribute("placeholder", "旧会话为只读，仅可查看历史记录");
    expect(screen.queryByTestId("mode-selector")).not.toBeInTheDocument();
    expect(screen.queryByTestId("research-activity")).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "打开运行状态" }));
    expect(screen.getByRole("heading", { name: "运行状态" })).toBeInTheDocument();
    expect(screen.queryByRole("tab", { name: /子代理/ })).not.toBeInTheDocument();
    await user.click(within(sidebarEl()).getByRole("button", { name: "会话操作：旧会话" }));
    await user.click(await screen.findByRole("menuitem", { name: /删除会话/ }));
    const dialog = await screen.findByRole("alertdialog");
    await user.click(within(dialog).getByRole("button", { name: "删除会话" }));
    await waitFor(() => expect(deleteSpy).toHaveBeenCalledWith("legacy1"));
    expect(await screen.findByRole("heading", { name: "书架" })).toBeInTheDocument();
  });

  it("lists legacy sessions on the bookshelf and opens them read-only", async () => {
    const user = userEvent.setup();
    const legacySummary = makeSessionSummary({ id: "legacy2", title: "旧会话二", bookId: null });
    const legacyView = makeView({
      id: "legacy2",
      title: "旧会话二",
      messages: [makeAssistantMessage("旧记录")],
    });
    mockAppApi({ legacy2: legacyView }, [legacySummary]);
    window.history.replaceState(null, "", "/");
    MockEventSource.autoOpen = true;
    renderApp();
    expect(await screen.findByRole("heading", { name: "旧会话" })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "打开旧会话：旧会话二" }));
    expect(await screen.findByRole("heading", { name: "旧会话二" })).toBeInTheDocument();
    expect(await screen.findByText("旧记录")).toBeInTheDocument();
    expect(window.location.hash).toBe("#legacy2");
    expect(screen.getByLabelText("输入消息")).toBeDisabled();
  });

  it("toasts and safely falls back for unknown bare hashes", async () => {
    mockAppApi();
    window.history.replaceState(null, "", "/#missing");
    MockEventSource.autoOpen = true;
    renderApp();
    expect(await screen.findByText("未找到该会话")).toBeInTheDocument();
    expect(await screen.findByRole("heading", { name: "书架" })).toBeInTheDocument();
    expect(window.location.hash).toBe("");
  });

  it("removes an opened book from the shelf and keeps its sessions as read-only legacy sessions", async () => {
    const user = userEvent.setup();
    let bookPresent = true;
    mockAppApi({ S1: makeView({ id: "S1", title: "书内会话", bookId: TEST_BOOK_ID }) }, [
      makeSessionSummary({ id: "S1", title: "书内会话", bookId: TEST_BOOK_ID }),
    ]);
    vi.spyOn(novelApi, "listNovelBooks").mockImplementation(async () =>
      bookPresent ? { books: [testBook], errors: [] } : { books: [], errors: [] },
    );
    const deleteBook = vi.spyOn(novelApi, "deleteNovelBook").mockImplementation(async (bookId) => {
      bookPresent = false;
      return { removed: { id: bookId, title: "测试小说" } };
    });
    const deleteSession = vi.spyOn(api, "deleteSession").mockResolvedValue(undefined);
    window.history.replaceState(null, "", "/#S1");
    MockEventSource.autoOpen = true;
    renderApp();
    expect(await screen.findByRole("heading", { name: "书内会话" })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "返回书架" }));
    expect(await screen.findByRole("heading", { name: "书架" })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "小说操作：测试小说" }));
    await user.click(await screen.findByRole("menuitem", { name: "移除小说" }));
    const dialog = await screen.findByRole("alertdialog");
    await user.click(within(dialog).getByRole("button", { name: "移除小说" }));
    await waitFor(() => expect(deleteBook).toHaveBeenCalledWith(TEST_BOOK_ID));
    expect(await screen.findByText("已移除小说")).toBeInTheDocument();
    expect(await screen.findByRole("heading", { name: "还没有小说" })).toBeInTheDocument();
    expect(await screen.findByRole("heading", { name: "旧会话" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "打开《测试小说》" })).not.toBeInTheDocument();
    expect(deleteSession).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "打开旧会话：书内会话" }));
    expect(await screen.findByRole("heading", { name: "书内会话" })).toBeInTheDocument();
    expect(screen.getByLabelText("输入消息")).toBeDisabled();
    expect(screen.getByLabelText("输入消息")).toHaveAttribute(
      "placeholder",
      "旧会话为只读，仅可查看历史记录",
    );
    expect(window.location.hash).toBe("#S1");
    expect(new URLSearchParams(window.location.search).get("book")).toBeNull();
  });

  it("hides a removed book immediately and keeps it gone when the shelf refresh fails", async () => {
    const user = userEvent.setup();
    mockAppApi({}, []);
    window.history.replaceState(null, "", "/");
    const listBooks = vi
      .spyOn(novelApi, "listNovelBooks")
      .mockResolvedValueOnce({ books: [testBook], errors: [] })
      .mockRejectedValue(
        new ApiError("书库暂时不可用", {
          code: "INTERNAL_ERROR",
          status: 500,
          retryable: true,
        }),
      );
    const deleteBook = vi.spyOn(novelApi, "deleteNovelBook").mockResolvedValue({
      removed: { id: TEST_BOOK_ID, title: "测试小说" },
    });
    const client = new QueryClient({
      defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
    });
    render(
      <QueryClientProvider client={client}>
        <ToastProvider>
          <NovelApp />
        </ToastProvider>
      </QueryClientProvider>,
    );
    expect(await screen.findByRole("heading", { name: "书架" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "打开《测试小说》" })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "小说操作：测试小说" }));
    await user.click(await screen.findByRole("menuitem", { name: "移除小说" }));
    const dialog = await screen.findByRole("alertdialog");
    await user.click(within(dialog).getByRole("button", { name: "移除小说" }));
    await waitFor(() => expect(deleteBook).toHaveBeenCalledWith(TEST_BOOK_ID));
    expect(await screen.findByText("已移除小说")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "打开《测试小说》" })).not.toBeInTheDocument();
    expect(client.getQueryData(["novel-books"])).toEqual({ books: [], errors: [] });
    expect(
      await screen.findByRole("heading", { name: "还没有小说" }, { timeout: 3000 }),
    ).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "书架加载失败" })).not.toBeInTheDocument();
    expect(listBooks).toHaveBeenCalledTimes(3);
    expect(screen.queryByRole("button", { name: "打开《测试小说》" })).not.toBeInTheDocument();
    expect(screen.getByText("已移除小说")).toBeInTheDocument();
    expect(client.getQueryData(["novel-books"])).toEqual({ books: [], errors: [] });
  });

  it("opens a session whose book was removed read-only and drops the stale book param", async () => {
    mockAppApi({ S2: makeView({ id: "S2", title: "已删书会话", bookId: "missing-book" }) }, [
      makeSessionSummary({ id: "S2", title: "已删书会话", bookId: "missing-book" }),
    ]);
    vi.spyOn(novelApi, "listNovelBooks").mockResolvedValue({ books: [], errors: [] });
    window.history.replaceState(null, "", "/?book=missing-book#S2");
    MockEventSource.autoOpen = true;
    renderApp();
    expect(await screen.findByRole("heading", { name: "已删书会话" })).toBeInTheDocument();
    expect(screen.getByLabelText("输入消息")).toBeDisabled();
    expect(within(sidebarEl()).getByText("旧会话")).toBeInTheDocument();
    expect(window.location.hash).toBe("#S2");
    expect(new URLSearchParams(window.location.search).get("book")).toBeNull();
  });

  it("waits for the books retry on a book deep link instead of opening it read-only", async () => {
    const user = userEvent.setup();
    mockAppApi({ S3: makeView({ id: "S3", title: "有书会话", bookId: TEST_BOOK_ID }) }, [
      makeSessionSummary({ id: "S3", title: "有书会话", bookId: TEST_BOOK_ID }),
    ]);
    let booksFail = true;
    const listBooks = vi.spyOn(novelApi, "listNovelBooks").mockImplementation(async () => {
      if (booksFail) {
        throw new ApiError("书库暂时不可用", {
          code: "INTERNAL_ERROR",
          status: 500,
          retryable: true,
        });
      }
      return { books: [testBook], errors: [] };
    });
    window.history.replaceState(null, "", `/?book=${TEST_BOOK_ID}#S3`);
    MockEventSource.autoOpen = true;
    renderApp();
    expect(
      await screen.findByRole("heading", { name: "无法连接本地服务" }, { timeout: 3000 }),
    ).toBeInTheDocument();
    expect(screen.getByText("书库暂时不可用")).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "旧会话" })).not.toBeInTheDocument();
    expect(window.location.hash).toBe("#S3");
    expect(new URLSearchParams(window.location.search).get("book")).toBe(TEST_BOOK_ID);
    booksFail = false;
    await user.click(screen.getByRole("button", { name: "重试连接" }));
    expect(await screen.findByRole("heading", { name: "有书会话" })).toBeInTheDocument();
    await waitForComposerEnabled();
    expect(listBooks).toHaveBeenCalledTimes(3);
    expect(window.location.hash).toBe("#S3");
    expect(new URLSearchParams(window.location.search).get("book")).toBe(TEST_BOOK_ID);
    expect(within(sidebarEl()).queryByText("旧会话")).not.toBeInTheDocument();
  });

  it("does not list book sessions as legacy while the books list fails to load", async () => {
    const user = userEvent.setup();
    mockAppApi(
      {
        S3: makeView({ id: "S3", title: "有书会话", bookId: TEST_BOOK_ID }),
        L1: makeView({ id: "L1", title: "无书旧会话", bookId: null }),
      },
      [
        makeSessionSummary({ id: "S3", title: "有书会话", bookId: TEST_BOOK_ID }),
        makeSessionSummary({ id: "L1", title: "无书旧会话", bookId: null }),
      ],
    );
    let booksFail = true;
    const listBooks = vi.spyOn(novelApi, "listNovelBooks").mockImplementation(async () => {
      if (booksFail) {
        throw new ApiError("书库暂时不可用", {
          code: "INTERNAL_ERROR",
          status: 500,
          retryable: true,
        });
      }
      return { books: [testBook], errors: [] };
    });
    window.history.replaceState(null, "", "/");
    renderApp();
    expect(
      await screen.findByRole("heading", { name: "书架加载失败" }, { timeout: 3000 }),
    ).toBeInTheDocument();
    expect(screen.getByText("书库暂时不可用")).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "旧会话" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "打开旧会话：无书旧会话" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "打开旧会话：有书会话" })).not.toBeInTheDocument();
    booksFail = false;
    await user.click(screen.getByRole("button", { name: "重试" }));
    expect(await screen.findByRole("button", { name: "打开《测试小说》" })).toBeInTheDocument();
    expect(listBooks).toHaveBeenCalledTimes(3);
    expect(screen.getByRole("button", { name: "打开旧会话：无书旧会话" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "打开旧会话：有书会话" })).not.toBeInTheDocument();
  });
});

describe("NovelApp reading experience and navigation", () => {
  it("renders a single reading welcome without mode selector or research controls", async () => {
    mockAppApi({}, []);
    window.history.replaceState(null, "", `/?book=${TEST_BOOK_ID}`);
    renderApp();
    expect(await screen.findByText(/围绕《测试小说》提问/)).toBeInTheDocument();
    expect(screen.getByText(/边聊边翻原文/)).toBeInTheDocument();
    expect(screen.queryByTestId("mode-selector")).not.toBeInTheDocument();
    expect(screen.queryByTestId("research-activity")).not.toBeInTheDocument();
  });

  it("ignores a create-session response after leaving and re-entering the same book", async () => {
    const user = userEvent.setup();
    mockAppApi({}, []);
    window.history.replaceState(null, "", `/?book=${TEST_BOOK_ID}`);
    const created = makeView({ id: "C", title: "新会话" });
    const createDeferred = deferred<SessionView>();
    const createSpy = vi
      .spyOn(api, "createSession")
      .mockImplementation(() => createDeferred.promise);
    const sendSpy = vi
      .spyOn(api, "sendMessage")
      .mockResolvedValue({ accepted: true, sessionId: "C" });
    renderApp();
    await screen.findByText(/围绕《测试小说》提问/);
    await waitForComposerEnabled();
    await user.type(screen.getByLabelText("输入消息"), "离开前消息");
    await user.keyboard("{Enter}");
    await waitFor(() =>
      expect(createSpy).toHaveBeenCalledWith("", {
        metadata: { bookId: TEST_BOOK_ID },
      }),
    );
    await user.click(screen.getByRole("button", { name: "返回书架" }));
    await user.click(await screen.findByRole("button", { name: "打开《测试小说》" }));
    expect(await screen.findByText(/围绕《测试小说》提问/)).toBeInTheDocument();
    await act(async () => {
      createDeferred.resolve(created);
      await Promise.resolve();
    });
    await waitFor(() => expect(localStorage.getItem(draftKey("C"))).toBe("离开前消息"));
    expect(screen.queryByTestId("mode-selector")).not.toBeInTheDocument();
    expect(window.location.hash).not.toBe("#C");
    expect(sendSpy).not.toHaveBeenCalled();
    expect(localStorage.getItem(draftKey(`novel-new:${TEST_BOOK_ID}`))).toBeNull();
  });
});

describe("NovelApp broken-book errors", () => {
  const badMessageA = "《残卷》的章节文件缺失或损坏，已跳过。";
  const badMessageB = "《孤本》无法读取，已跳过。";

  async function warningRegionFor(messages: string[]): Promise<HTMLElement> {
    const nodes = await Promise.all(
      messages.map((message) => screen.findByText(message, { exact: false })),
    );
    for (const node of nodes) {
      const semantic = node.closest('[role="status"], [role="alert"]');
      if (semantic && nodes.every((other) => semantic.contains(other))) {
        return semantic as HTMLElement;
      }
    }
    const hasCountOutsideMessages = (element: HTMLElement | null): boolean => {
      if (!element || !nodes.every((node) => element.contains(node))) return false;
      const rest = messages.reduce(
        (text, message) => text.replaceAll(message, ""),
        element.textContent ?? "",
      );
      return /\d/.test(rest);
    };
    let region: HTMLElement | null = nodes[0]?.parentElement ?? null;
    while (region && !hasCountOutsideMessages(region)) region = region.parentElement;
    expect(region).not.toBeNull();
    return region as HTMLElement;
  }

  function remainingWarningCopy(region: HTMLElement, messages: string[]): string {
    return messages
      .reduce((text, message) => text.replaceAll(message, ""), region.textContent ?? "")
      .replace(/\s+/g, " ")
      .trim();
  }

  it("shows a non-blocking warning while healthy books stay openable and removable", async () => {
    const user = userEvent.setup();
    mockAppApi({ S1: makeView({ id: "S1", title: "书内会话", bookId: TEST_BOOK_ID }) }, [
      makeSessionSummary({ id: "S1", title: "书内会话", bookId: TEST_BOOK_ID }),
    ]);
    let bookPresent = true;
    // 额外字段模拟后端原始条目：UI 只能展示消毒后的 message，不能渲染路径/堆栈/原始 JSON。
    const rawIssues = [
      {
        id: "bad-a",
        code: "BOOK_INVALID",
        message: badMessageA,
        path: "C:\\secret\\books\\bad-a.txt",
        stack: "Traceback (most recent call last)",
      },
      { id: "bad-b", code: "BOOK_UNREADABLE", message: badMessageB },
    ];
    vi.spyOn(novelApi, "listNovelBooks").mockImplementation(async () => ({
      books: bookPresent ? [testBook] : [],
      errors: rawIssues,
    }));
    const deleteBook = vi.spyOn(novelApi, "deleteNovelBook").mockImplementation(async (bookId) => {
      bookPresent = false;
      return { removed: { id: bookId, title: "测试小说" } };
    });
    window.history.replaceState(null, "", "/");
    renderApp();

    expect(await screen.findByRole("heading", { name: "书架" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "打开《测试小说》" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "上传小说" })).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "书架加载失败" })).not.toBeInTheDocument();

    const region = await warningRegionFor([badMessageA, badMessageB]);
    const copy = remainingWarningCopy(region, [badMessageA, badMessageB]);
    expect(copy).toMatch(/2\s*(本|条|个|项)/);
    expect(copy).toMatch(/无法|损坏|异常|警告|跳过|读取|问题/);
    expect(region.textContent).not.toMatch(/[{}]/);
    expect(region.textContent).not.toContain("secret");
    expect(region.textContent).not.toContain("Traceback");

    // 正常书仍可打开。
    await user.click(screen.getByRole("button", { name: "打开《测试小说》" }));
    expect(await screen.findByRole("heading", { name: "书内会话" })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "返回书架" }));
    expect(await screen.findByRole("heading", { name: "书架" })).toBeInTheDocument();
    expect(await screen.findByText(badMessageA, { exact: false })).toBeInTheDocument();

    // 正常书仍可移除；移除后坏书警告与上传入口仍在。
    await user.click(screen.getByRole("button", { name: "小说操作：测试小说" }));
    await user.click(await screen.findByRole("menuitem", { name: "移除小说" }));
    const dialog = await screen.findByRole("alertdialog");
    await user.click(within(dialog).getByRole("button", { name: "移除小说" }));
    await waitFor(() => expect(deleteBook).toHaveBeenCalledWith(TEST_BOOK_ID));
    expect(await screen.findByText("已移除小说")).toBeInTheDocument();
    expect(await screen.findByRole("heading", { name: "还没有小说" })).toBeInTheDocument();
    expect(await screen.findByText(badMessageA, { exact: false })).toBeInTheDocument();
    expect(await screen.findByText(badMessageB, { exact: false })).toBeInTheDocument();
    const main = document.getElementById("bookshelf-main");
    expect(main).not.toBeNull();
    expect(
      within(main as HTMLElement).getByRole("button", { name: "上传小说" }),
    ).toBeInTheDocument();
  });

  it("shows the warning and upload entry even when every book is broken", async () => {
    mockAppApi({}, []);
    vi.spyOn(novelApi, "listNovelBooks").mockResolvedValue({
      books: [],
      errors: [{ id: "bad-a", code: "BOOK_INVALID", message: badMessageA }],
    });
    window.history.replaceState(null, "", "/");
    renderApp();
    expect(await screen.findByRole("heading", { name: "还没有小说" })).toBeInTheDocument();
    const region = await warningRegionFor([badMessageA]);
    expect(remainingWarningCopy(region, [badMessageA])).toMatch(/1\s*(本|条|个|项)/);
    expect(screen.queryByRole("heading", { name: "书架加载失败" })).not.toBeInTheDocument();
    const main = document.getElementById("bookshelf-main");
    expect(main).not.toBeNull();
    expect(
      within(main as HTMLElement).getByRole("button", { name: "上传小说" }),
    ).toBeInTheDocument();
  });

  it("renders no broken-book warning when errors are empty", async () => {
    mockAppApi({}, []);
    window.history.replaceState(null, "", "/");
    renderApp();
    expect(await screen.findByRole("heading", { name: "书架" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "打开《测试小说》" })).toBeInTheDocument();
    expect(
      screen.queryByText(/损坏|无法读取|无法打开|无法显示|读取失败|已跳过|部分小说|警告/),
    ).not.toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
  });
});

// 契约锚点：docs/memory-admin-architecture.md §2.4 / §6（记忆管理员会话不出现在书架旧会话、
// 书内会话与侧栏；书架头部提供“记忆”入口；hash 恢复忽略管理员会话）。
describe("NovelApp memory admin session isolation", () => {
  type MemoryAdminFields = {
    agentKind?: string | null;
    memoryScope?: "user" | "book" | null;
    bookId?: string | null;
  };
  type MemoryAdminSummary = ReturnType<typeof makeSessionSummary> & MemoryAdminFields;
  type MemoryAdminView = ReturnType<typeof makeView> & MemoryAdminFields;

  function memoryAdminSummary(
    overrides: Parameters<typeof makeSessionSummary>[0] & MemoryAdminFields,
  ): MemoryAdminSummary {
    return makeSessionSummary(
      overrides as Parameters<typeof makeSessionSummary>[0],
    ) as MemoryAdminSummary;
  }

  function memoryAdminView(
    overrides: Parameters<typeof makeView>[0] & MemoryAdminFields,
  ): MemoryAdminView {
    return makeView(overrides as Parameters<typeof makeView>[0]) as MemoryAdminView;
  }

  it("keeps memory admin sessions out of the bookshelf legacy list, book sessions and sidebar", async () => {
    const user = userEvent.setup();
    const bookSession = makeSessionSummary({
      id: "S1",
      title: "书内会话",
      bookId: TEST_BOOK_ID,
    });
    const legacySession = makeSessionSummary({
      id: "L1",
      title: "无书旧会话",
      bookId: null,
    });
    const adminUserSession = memoryAdminSummary({
      id: "MA1",
      title: "秘密记忆会话",
      bookId: null,
      agentKind: "memory_admin",
      memoryScope: "user",
    });
    const adminBookSession = memoryAdminSummary({
      id: "MA2",
      title: "书内记忆会话",
      bookId: TEST_BOOK_ID,
      agentKind: "memory_admin",
      memoryScope: "book",
    });
    mockAppApi(
      {
        S1: memoryAdminView({ id: "S1", title: "书内会话", bookId: TEST_BOOK_ID }),
        L1: memoryAdminView({ id: "L1", title: "无书旧会话", bookId: null }),
        MA1: memoryAdminView({
          id: "MA1",
          title: "秘密记忆会话",
          bookId: null,
          agentKind: "memory_admin",
          memoryScope: "user",
        }),
        MA2: memoryAdminView({
          id: "MA2",
          title: "书内记忆会话",
          bookId: TEST_BOOK_ID,
          agentKind: "memory_admin",
          memoryScope: "book",
        }),
      },
      [adminBookSession, adminUserSession, bookSession, legacySession],
    );
    window.history.replaceState(null, "", "/");
    MockEventSource.autoOpen = true;
    renderApp();

    expect(await screen.findByRole("heading", { name: "书架" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "记忆" })).toBeInTheDocument();
    expect(await screen.findByRole("heading", { name: "旧会话" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "打开旧会话：无书旧会话" })).toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "打开旧会话：秘密记忆会话" }),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "打开旧会话：书内记忆会话" }),
    ).not.toBeInTheDocument();
    expect(screen.queryByText("秘密记忆会话")).not.toBeInTheDocument();
    expect(screen.queryByText("书内记忆会话")).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "打开《测试小说》" }));
    expect(await screen.findByRole("heading", { name: "书内会话" })).toBeInTheDocument();
    const sidebar = sidebarEl();
    expect(sidebar).not.toBeNull();
    expect(within(sidebar).getByText("书内会话")).toBeInTheDocument();
    expect(within(sidebar).queryByText("秘密记忆会话")).not.toBeInTheDocument();
    expect(within(sidebar).queryByText("书内记忆会话")).not.toBeInTheDocument();
    expect(screen.queryByText("秘密记忆会话")).not.toBeInTheDocument();
    expect(screen.queryByText("书内记忆会话")).not.toBeInTheDocument();
    expect(window.location.hash).toBe("#S1");
  });

  it("does not restore a memory admin session hash outside the memory workspace", async () => {
    const adminUserSession = memoryAdminSummary({
      id: "MA1",
      title: "秘密记忆会话",
      bookId: null,
      agentKind: "memory_admin",
      memoryScope: "user",
    });
    mockAppApi(
      {
        MA1: memoryAdminView({
          id: "MA1",
          title: "秘密记忆会话",
          bookId: null,
          agentKind: "memory_admin",
          memoryScope: "user",
        }),
      },
      [adminUserSession],
    );
    window.history.replaceState(null, "", "/#MA1");
    MockEventSource.autoOpen = true;
    renderApp();

    expect(await screen.findByRole("heading", { name: "书架" })).toBeInTheDocument();
    expect(await screen.findByText("未找到该会话")).toBeInTheDocument();
    expect(screen.queryByText("秘密记忆会话")).not.toBeInTheDocument();
    expect(window.location.hash).toBe("");
  });
});
