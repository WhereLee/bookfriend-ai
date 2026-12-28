import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { api, ApiError } from "@/api/client";
import * as novelApi from "@/api/novel";
import type { NovelBook } from "@/api/novel";
import {
  MockEventSource,
  TEST_BOOK_ID,
  renderApp,
  setupAppTestEnv,
  sidebarEl,
  teardownAppTestEnv,
  testBook,
} from "../support/app";
import {
  makeAssistantMessage,
  makeHealth,
  makeSessionSummary,
  makeView,
} from "../support/factories";

beforeEach(setupAppTestEnv);
afterEach(teardownAppTestEnv);

// 契约锚点：docs/memory-admin-architecture.md §2.4 / §6（入口 /?memory=1、未启用阻断、
// 落地页范围选择、创建会话 metadata、工作区范围提示与侧栏隔离、错误 toast）。
interface MemoryStatusPayload {
  enabled: boolean;
  [key: string]: unknown;
}

type MemoryStatusFn = (signal?: AbortSignal) => Promise<MemoryStatusPayload>;

interface MemoryAdminFields {
  agentKind?: string | null;
  memoryScope?: "user" | "book" | null;
  bookId?: string | null;
}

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

function spyMemoryStatus(impl: MemoryStatusFn = async () => ({ enabled: true })) {
  const target = api as unknown as { memoryStatus?: MemoryStatusFn };
  if (typeof target.memoryStatus !== "function") {
    throw new Error(
      "契约未实现：api.memoryStatus(signal?) 尚未提供（docs/memory-admin-architecture.md §6）",
    );
  }
  return vi
    .spyOn(target as { memoryStatus: MemoryStatusFn }, "memoryStatus")
    .mockImplementation(impl);
}

function mockShellApis(
  options: {
    sessions?: MemoryAdminSummary[];
    views?: Record<string, MemoryAdminView>;
    books?: NovelBook[];
  } = {},
) {
  const sessions = options.sessions ?? [];
  const views = options.views ?? {};
  vi.spyOn(api, "health").mockResolvedValue(makeHealth());
  vi.spyOn(api, "listSessions").mockImplementation(async () => ({
    sessions: sessions.map((item) => ({ ...item })),
    errors: [],
  }));
  vi.spyOn(api, "getSession").mockImplementation(async (sessionId: string) => {
    const view = views[sessionId];
    if (!view) {
      throw new ApiError("会话不存在", {
        code: "SESSION_NOT_FOUND",
        status: 404,
        retryable: false,
      });
    }
    return view;
  });
  vi.spyOn(novelApi, "listNovelBooks").mockResolvedValue({
    books: options.books ?? [testBook],
    errors: [],
  });
  return { sessions, views };
}

describe("MemoryAdminApp unavailable states", () => {
  it("blocks with an explicit unavailable screen when memory is disabled", async () => {
    mockShellApis();
    const createSession = vi
      .spyOn(api, "createSession")
      .mockRejectedValue(new Error("记忆未启用时不应创建会话"));
    spyMemoryStatus(async () => ({ enabled: false }));
    window.history.replaceState(null, "", "/?memory=1");
    renderApp();

    const unavailable = await screen.findByTestId(
      "memory-admin-unavailable",
      {},
      { timeout: 3000 },
    );
    expect(within(unavailable).getByText("记忆系统未启用")).toBeInTheDocument();
    expect(
      within(unavailable).getByText(
        "记忆管理员暂时不可用；书友对话仍可使用，但记忆页的查看与修改已关闭。",
      ),
    ).toBeInTheDocument();
    expect(within(unavailable).getByRole("button", { name: "返回书架" })).toBeInTheDocument();
    expect(within(unavailable).getByRole("button", { name: /切换.*主题/ })).toBeInTheDocument();
    expect(screen.queryByTestId("memory-admin-landing")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "开始新的记忆对话" })).not.toBeInTheDocument();
    expect(screen.queryByLabelText("输入消息")).not.toBeInTheDocument();
    expect(screen.queryByTestId("memory-admin-scope")).not.toBeInTheDocument();
    expect(createSession).not.toHaveBeenCalled();
  });

  it("shows a retryable failure screen when the memory status request fails", async () => {
    const user = userEvent.setup();
    mockShellApis();
    vi.spyOn(api, "createSession").mockRejectedValue(new Error("状态失败时不应创建会话"));
    let fail = true;
    const memoryStatus = spyMemoryStatus(async () => {
      if (fail) {
        throw new ApiError("记忆服务暂时不可用", {
          code: "MEMORY_UNAVAILABLE",
          status: 503,
          retryable: true,
        });
      }
      return { enabled: true };
    });
    window.history.replaceState(null, "", "/?memory=1");
    renderApp();

    const unavailable = await screen.findByTestId(
      "memory-admin-unavailable",
      {},
      { timeout: 5000 },
    );
    expect(within(unavailable).getByText("记忆状态读取失败")).toBeInTheDocument();
    const retry = within(unavailable).getByRole("button", { name: "重试" });
    expect(retry).toBeInTheDocument();
    expect(within(unavailable).getByRole("button", { name: "返回书架" })).toBeInTheDocument();
    expect(screen.queryByTestId("memory-admin-landing")).not.toBeInTheDocument();

    const callsBeforeRetry = memoryStatus.mock.calls.length;
    fail = false;
    await user.click(retry);
    await waitFor(() => expect(memoryStatus.mock.calls.length).toBeGreaterThan(callsBeforeRetry));
    expect(
      await screen.findByTestId("memory-admin-landing", {}, { timeout: 3000 }),
    ).toBeInTheDocument();
  });
});

describe("MemoryAdminApp landing and workspace", () => {
  it("lists admin sessions on the landing page and creates a user-scoped admin session", async () => {
    const user = userEvent.setup();
    const normalSummary = makeSessionSummary({
      id: "S-book",
      title: "普通书友会话",
      bookId: TEST_BOOK_ID,
    });
    const oldAdminSummary = memoryAdminSummary({
      id: "M-old",
      title: "旧记忆对话",
      bookId: null,
      agentKind: "memory_admin",
      memoryScope: "user",
    });
    const createdSummary = memoryAdminSummary({
      id: "M1",
      title: "新记忆对话",
      bookId: null,
      agentKind: "memory_admin",
      memoryScope: "user",
    });
    const oldAdminView = memoryAdminView({
      id: "M-old",
      title: "旧记忆对话",
      bookId: null,
      agentKind: "memory_admin",
      memoryScope: "user",
    });
    const createdView = memoryAdminView({
      id: "M1",
      title: "新记忆对话",
      bookId: null,
      agentKind: "memory_admin",
      memoryScope: "user",
      messages: [],
    });
    const mock = mockShellApis({
      sessions: [normalSummary, oldAdminSummary],
      views: { "M-old": oldAdminView, M1: createdView },
    });
    const createSession = vi.spyOn(api, "createSession").mockImplementation(async () => {
      mock.sessions.push(createdSummary);
      return createdView;
    });
    spyMemoryStatus(async () => ({ enabled: true }));
    window.history.replaceState(null, "", "/?memory=1");
    MockEventSource.autoOpen = true;
    renderApp();

    const landing = await screen.findByTestId("memory-admin-landing");
    expect(within(landing).getByRole("heading", { name: "记忆管理员" })).toBeInTheDocument();
    const scopeSelect = within(landing).getByRole("combobox", { name: "管理范围" });
    const userOption = within(scopeSelect).getByRole("option", { name: "跨书通用" });
    const bookOption = within(scopeSelect).getByRole("option", { name: "《测试小说》" });
    expect(userOption).toBeInTheDocument();
    expect(bookOption).toBeInTheDocument();
    expect(scopeSelect).toHaveValue((userOption as HTMLOptionElement).value);
    expect(
      within(landing).getByRole("button", { name: "打开记忆对话：旧记忆对话" }),
    ).toBeInTheDocument();
    expect(within(landing).getByRole("button", { name: "开始新的记忆对话" })).toBeInTheDocument();
    expect(screen.queryByText("普通书友会话")).not.toBeInTheDocument();

    await user.click(within(landing).getByRole("button", { name: "开始新的记忆对话" }));
    await waitFor(() => expect(createSession).toHaveBeenCalledTimes(1));
    const call = createSession.mock.calls[0];
    expect(call?.[0]).toBe("");
    const metadata = (call?.[1]?.metadata ?? {}) as Record<string, unknown>;
    expect(metadata.agentKind).toBe("memory_admin");
    expect(metadata.bookId ?? null).toBeNull();
    expect(Object.keys(metadata).filter((key) => metadata[key] !== undefined)).toEqual([
      "agentKind",
    ]);

    const scopeHint = await screen.findByTestId("memory-admin-scope");
    await waitFor(() => expect(scopeHint).toHaveTextContent("当前管理范围：跨书通用"));
    expect(window.location.hash).toBe("#M1");
    expect(new URLSearchParams(window.location.search).get("memory")).toBe("1");
    expect(screen.queryByTestId("memory-admin-landing")).not.toBeInTheDocument();
    expect(screen.queryByText("普通书友会话")).not.toBeInTheDocument();
    const sidebar = sidebarEl();
    expect(sidebar).not.toBeNull();
    expect(within(sidebar).getByText("记忆管理员")).toBeInTheDocument();
    expect(within(sidebar).getByText("旧记忆对话")).toBeInTheDocument();
    expect(within(sidebar).queryByText("普通书友会话")).not.toBeInTheDocument();
    const welcome = await screen.findByTestId("welcome");
    expect(
      within(welcome).getByRole("heading", { name: "和记忆管理员聊聊你的记忆" }),
    ).toBeInTheDocument();
    await waitFor(() =>
      expect(
        MockEventSource.instances.some((item) => item.url.includes("/sessions/M1/events")),
      ).toBe(true),
    );
  });

  it("creates a book-scoped admin session with bookId metadata and shows the book scope", async () => {
    const user = userEvent.setup();
    const normalSummary = makeSessionSummary({
      id: "S-book",
      title: "普通书友会话",
      bookId: TEST_BOOK_ID,
    });
    const oldAdminSummary = memoryAdminSummary({
      id: "M-old",
      title: "旧记忆对话",
      bookId: null,
      agentKind: "memory_admin",
      memoryScope: "user",
    });
    const createdSummary = memoryAdminSummary({
      id: "M-book",
      title: "书内记忆对话",
      bookId: TEST_BOOK_ID,
      agentKind: "memory_admin",
      memoryScope: "book",
    });
    const oldAdminView = memoryAdminView({
      id: "M-old",
      title: "旧记忆对话",
      bookId: null,
      agentKind: "memory_admin",
      memoryScope: "user",
    });
    const createdView = memoryAdminView({
      id: "M-book",
      title: "书内记忆对话",
      bookId: TEST_BOOK_ID,
      agentKind: "memory_admin",
      memoryScope: "book",
      messages: [],
    });
    const mock = mockShellApis({
      sessions: [normalSummary, oldAdminSummary],
      views: { "M-old": oldAdminView, "M-book": createdView },
    });
    const createSession = vi.spyOn(api, "createSession").mockImplementation(async () => {
      mock.sessions.push(createdSummary);
      return createdView;
    });
    spyMemoryStatus(async () => ({ enabled: true }));
    window.history.replaceState(null, "", "/?memory=1");
    MockEventSource.autoOpen = true;
    renderApp();

    const landing = await screen.findByTestId("memory-admin-landing");
    const scopeSelect = within(landing).getByRole("combobox", { name: "管理范围" });
    await user.selectOptions(
      scopeSelect,
      within(scopeSelect).getByRole("option", { name: "《测试小说》" }),
    );
    await user.click(within(landing).getByRole("button", { name: "开始新的记忆对话" }));
    await waitFor(() => expect(createSession).toHaveBeenCalledTimes(1));
    const call = createSession.mock.calls[0];
    expect(call?.[0]).toBe("");
    expect(call?.[1]?.metadata).toEqual({
      agentKind: "memory_admin",
      bookId: TEST_BOOK_ID,
    });

    const scopeHint = await screen.findByTestId("memory-admin-scope");
    await waitFor(() => expect(scopeHint).toHaveTextContent("当前管理范围：《测试小说》"));
    expect(window.location.hash).toBe("#M-book");
    expect(screen.queryByText("普通书友会话")).not.toBeInTheDocument();
    const sidebar = sidebarEl();
    expect(sidebar).not.toBeNull();
    expect(within(sidebar).getByText("旧记忆对话")).toBeInTheDocument();
    expect(within(sidebar).queryByText("普通书友会话")).not.toBeInTheDocument();
    await waitFor(() =>
      expect(
        MockEventSource.instances.some((item) => item.url.includes("/sessions/M-book/events")),
      ).toBe(true),
    );
  });

  it("opens an existing admin session from the landing list and writes its hash", async () => {
    const user = userEvent.setup();
    const normalSummary = makeSessionSummary({
      id: "S-book",
      title: "普通书友会话",
      bookId: TEST_BOOK_ID,
    });
    const oldAdminSummary = memoryAdminSummary({
      id: "M-old",
      title: "旧记忆对话",
      bookId: null,
      agentKind: "memory_admin",
      memoryScope: "user",
    });
    const oldAdminView = memoryAdminView({
      id: "M-old",
      title: "旧记忆对话",
      bookId: null,
      agentKind: "memory_admin",
      memoryScope: "user",
      messages: [makeAssistantMessage("之前聊过的记忆")],
    });
    mockShellApis({
      sessions: [normalSummary, oldAdminSummary],
      views: { "M-old": oldAdminView },
    });
    vi.spyOn(api, "createSession").mockRejectedValue(new Error("打开已有会话不应创建会话"));
    spyMemoryStatus(async () => ({ enabled: true }));
    window.history.replaceState(null, "", "/?memory=1");
    MockEventSource.autoOpen = true;
    renderApp();

    const openButton = await screen.findByRole("button", { name: "打开记忆对话：旧记忆对话" });
    await user.click(openButton);
    const scopeHint = await screen.findByTestId("memory-admin-scope");
    await waitFor(() => expect(scopeHint).toHaveTextContent("当前管理范围：跨书通用"));
    expect(window.location.hash).toBe("#M-old");
    expect(await screen.findByText("之前聊过的记忆")).toBeInTheDocument();
    expect(screen.queryByText("普通书友会话")).not.toBeInTheDocument();
  });

  it("shows an error toast and stays on the landing page when session creation fails", async () => {
    const user = userEvent.setup();
    mockShellApis();
    const createSession = vi.spyOn(api, "createSession").mockRejectedValue(
      new ApiError("无法创建记忆对话：存储已满", {
        code: "INTERNAL_ERROR",
        status: 500,
        retryable: true,
      }),
    );
    spyMemoryStatus(async () => ({ enabled: true }));
    window.history.replaceState(null, "", "/?memory=1");
    renderApp();

    const landing = await screen.findByTestId("memory-admin-landing");
    await user.click(within(landing).getByRole("button", { name: "开始新的记忆对话" }));
    await waitFor(() => expect(createSession).toHaveBeenCalledTimes(1));
    const message = await screen.findByText("无法创建记忆对话：存储已满");
    const toast = message.closest('[role="alert"], [role="status"]');
    expect(toast).not.toBeNull();
    expect(screen.getByTestId("memory-admin-landing")).toBeInTheDocument();
    expect(document.querySelector(".topbar")).toBeNull();
    expect(screen.queryByTestId("memory-admin-scope")).not.toBeInTheDocument();
    expect(screen.queryByLabelText("输入消息")).not.toBeInTheDocument();
  });
});
