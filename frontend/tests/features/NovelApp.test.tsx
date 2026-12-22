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
  captureFallbackTimers,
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
  it("opens a book from a bare session hash with bookId and shows feature mode labels", async () => {
    mockAppApi({ A: makeView({ id: "A", title: "会话 A" }) }, [
      makeSessionSummary({ id: "A", title: "会话 A", bookId: TEST_BOOK_ID, mode: "research" }),
    ]);
    window.history.replaceState(null, "", "/#A");
    MockEventSource.autoOpen = true;
    renderApp();
    await screen.findByRole("heading", { name: "会话 A" });
    expect(new URLSearchParams(window.location.search).get("book")).toBe(TEST_BOOK_ID);
    expect(window.location.hash).toBe("#A");
    expect(document.querySelector(".topbar")).toHaveTextContent("调研");
    expect(within(sidebarEl()).getByText("调研")).toBeInTheDocument();
  });

  it("switches the active model from the inspector and updates health", async () => {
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
    await user.click(screen.getByRole("button", { name: "打开运行状态" }));
    expect(screen.getByRole("button", { name: "当前模型 p / m" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    await user.click(screen.getByRole("button", { name: "切换模型到 q / m2" }));
    await waitFor(() => expect(selectModel).toHaveBeenCalledWith(routeQ));
    expect(await screen.findByText("已切换到 q / m2。")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "当前模型 q / m2" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
  });

  it("opens a legacy session without bookId read-only and allows deleting it", async () => {
    const user = userEvent.setup();
    const legacySummary = makeSessionSummary({ id: "legacy1", title: "旧会话", bookId: null });
    const legacyView = makeView({
      id: "legacy1",
      title: "旧会话",
      mode: undefined,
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
      mode: undefined,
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
    mockAppApi(
      { S1: makeView({ id: "S1", title: "书内会话", bookId: TEST_BOOK_ID, mode: "regular" }) },
      [makeSessionSummary({ id: "S1", title: "书内会话", bookId: TEST_BOOK_ID, mode: "regular" })],
    );
    vi.spyOn(novelApi, "listNovelBooks").mockImplementation(async () =>
      bookPresent ? [testBook] : [],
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
      .mockResolvedValueOnce([testBook])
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
    expect(client.getQueryData(["novel-books"])).toEqual([]);
    expect(
      await screen.findByRole("heading", { name: "还没有小说" }, { timeout: 3000 }),
    ).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "书架加载失败" })).not.toBeInTheDocument();
    expect(listBooks).toHaveBeenCalledTimes(3);
    expect(screen.queryByRole("button", { name: "打开《测试小说》" })).not.toBeInTheDocument();
    expect(screen.getByText("已移除小说")).toBeInTheDocument();
    expect(client.getQueryData(["novel-books"])).toEqual([]);
  });

  it("opens a session whose book was removed read-only and drops the stale book param", async () => {
    mockAppApi({ S2: makeView({ id: "S2", title: "已删书会话", bookId: "missing-book" }) }, [
      makeSessionSummary({ id: "S2", title: "已删书会话", bookId: "missing-book" }),
    ]);
    vi.spyOn(novelApi, "listNovelBooks").mockResolvedValue([]);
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
    mockAppApi(
      { S3: makeView({ id: "S3", title: "有书会话", bookId: TEST_BOOK_ID, mode: "regular" }) },
      [makeSessionSummary({ id: "S3", title: "有书会话", bookId: TEST_BOOK_ID, mode: "regular" })],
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
      return [testBook];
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
        S3: makeView({ id: "S3", title: "有书会话", bookId: TEST_BOOK_ID, mode: "regular" }),
        L1: makeView({ id: "L1", title: "无书旧会话", bookId: null }),
      },
      [
        makeSessionSummary({ id: "S3", title: "有书会话", bookId: TEST_BOOK_ID, mode: "regular" }),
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
      return [testBook];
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

describe("NovelApp navigation and mode selector", () => {
  it("supports radiogroup arrow keys, roving tab stop and mode copy", async () => {
    const user = userEvent.setup();
    mockAppApi({}, []);
    window.history.replaceState(null, "", `/?book=${TEST_BOOK_ID}`);
    renderApp();
    const selector = await screen.findByTestId("mode-selector");
    expect(within(selector).getByRole("radiogroup", { name: "讨论模式" })).toBeInTheDocument();
    const regular = within(selector).getByRole("radio", { name: /常规/ });
    const research = within(selector).getByRole("radio", { name: /调研/ });
    expect(regular).toHaveAttribute("aria-checked", "true");
    expect(research).toHaveAttribute("aria-checked", "false");
    expect(regular).toHaveAttribute("tabindex", "0");
    expect(research).toHaveAttribute("tabindex", "-1");
    expect(within(selector).getByText(/边说边查：/)).toBeInTheDocument();
    regular.focus();
    await user.keyboard("{ArrowRight}");
    expect(research).toHaveAttribute("aria-checked", "true");
    expect(research).toHaveFocus();
    expect(regular).toHaveAttribute("tabindex", "-1");
    expect(within(selector).getByText(/多路查证：/)).toBeInTheDocument();
    await user.keyboard("{ArrowLeft}");
    expect(regular).toHaveAttribute("aria-checked", "true");
    expect(regular).toHaveFocus();
    expect(screen.getByText(/围绕《测试小说》提问/)).toBeInTheDocument();
  });

  it("ignores a create-session response after leaving and re-entering the same book", async () => {
    const user = userEvent.setup();
    captureFallbackTimers();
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
    await screen.findByTestId("mode-selector");
    await waitForComposerEnabled();
    await user.type(screen.getByLabelText("输入消息"), "离开前消息");
    await user.keyboard("{Enter}");
    await waitFor(() =>
      expect(createSpy).toHaveBeenCalledWith("", {
        metadata: { bookId: TEST_BOOK_ID, mode: "regular" },
      }),
    );
    await user.click(screen.getByRole("button", { name: "返回书架" }));
    await user.click(await screen.findByRole("button", { name: "打开《测试小说》" }));
    expect(await screen.findByTestId("mode-selector")).toBeInTheDocument();
    await act(async () => {
      createDeferred.resolve(created);
      await Promise.resolve();
    });
    await waitFor(() => expect(localStorage.getItem(draftKey("C"))).toBe("离开前消息"));
    expect(screen.getByTestId("mode-selector")).toBeInTheDocument();
    expect(window.location.hash).not.toBe("#C");
    expect(sendSpy).not.toHaveBeenCalled();
    expect(localStorage.getItem(draftKey(`novel-new:${TEST_BOOK_ID}`))).toBeNull();
  });
});
