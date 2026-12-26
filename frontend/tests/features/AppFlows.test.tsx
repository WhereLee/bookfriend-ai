import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api, ApiError } from "@/api/client";
import type {
  CancelResult,
  KillJobResult,
  ResolveApprovalResult,
  SendMessageResult,
  SessionView,
} from "@/api/types";
import { draftKey } from "@/lib/storage";
import {
  MockEventSource,
  TEST_BOOK_ID,
  awaitThreadLive,
  deferred,
  mockAppApi,
  renderApp,
  renderThreadHook,
  setMatchMediaMode,
  setupAppTestEnv,
  sidebarEl,
  summaryA,
  summaryB,
  teardownAppTestEnv,
  viewA,
  viewB,
  waitForComposerEnabled,
} from "../support/app";
import { makeApproval, makeSessionSummary, makeUserMessage, makeView } from "../support/factories";
beforeEach(setupAppTestEnv);
afterEach(teardownAppTestEnv);
describe("F3 approval failure and APPROVAL_NOT_PENDING", () => {
  it("keeps approvals on non-stale failures for retry and removes+refreshes on APPROVAL_NOT_PENDING", async () => {
    const approval = makeApproval({ id: "apr-1", callId: "call-1", toolName: "save_note" });
    const getSession = vi
      .spyOn(api, "getSession")
      .mockResolvedValue(makeView({ id: "A", pendingApprovals: [approval] }));
    const resolve = vi
      .spyOn(api, "resolveApproval")
      .mockRejectedValue(
        new ApiError("内部错误", { code: "INTERNAL_ERROR", status: 500, retryable: true }),
      );
    const hook = renderThreadHook("A");
    await awaitThreadLive(hook, "A");
    await act(async () => {
      await hook.result.current.resolveApproval("apr-1", "allow");
    });
    expect(resolve).toHaveBeenCalledWith("A", "apr-1", "allow");
    expect(hook.result.current.state.view?.pendingApprovals.map((item) => item.id)).toEqual([
      "apr-1",
    ]);
    expect(hook.result.current.approvalBusyIds.has("apr-1")).toBe(false);
    expect(await screen.findByText("提交审批失败")).toBeInTheDocument();
    resolve.mockResolvedValueOnce({
      resolved: true,
      sessionId: "A",
      approvalId: "apr-1",
      outcome: "allow_once",
    });
    await act(async () => {
      await hook.result.current.resolveApproval("apr-1", "allow");
    });
    expect(hook.result.current.state.view?.pendingApprovals).toEqual([]);
    hook.unmount();
    const approvalB = makeApproval({ id: "apr-2", callId: "call-2" });
    getSession
      .mockReset()
      .mockResolvedValueOnce(makeView({ id: "B", pendingApprovals: [approvalB] }))
      .mockResolvedValue(makeView({ id: "B", pendingApprovals: [] }));
    resolve
      .mockReset()
      .mockRejectedValue(
        new ApiError("审批不存在", { code: "APPROVAL_NOT_PENDING", status: 409, retryable: false }),
      );
    const hookB = renderThreadHook("B");
    await awaitThreadLive(hookB, "B");
    await act(async () => {
      await hookB.result.current.resolveApproval("apr-2", "allow");
    });
    expect(hookB.result.current.state.view?.pendingApprovals).toEqual([]);
    expect(await screen.findByText("审批已失效")).toBeInTheDocument();
    await waitFor(() => expect(getSession.mock.calls.length).toBeGreaterThanOrEqual(2));
  });
});
describe("first-message immediate send and draft cleanup", () => {
  async function openPendingNewChat(
    user: ReturnType<typeof userEvent.setup>,
    text: string,
    extraSessions: ReturnType<typeof makeSessionSummary>[] = [],
  ) {
    const created = makeView({ id: "C", title: "新会话" });
    vi.spyOn(api, "createSession").mockResolvedValue(created);
    mockAppApi({ A: viewA, B: viewB, C: created }, [summaryA, summaryB, ...extraSessions]);
    MockEventSource.autoOpen = true;
    renderApp();
    await screen.findByRole("heading", { name: "会话 A" });
    await waitForComposerEnabled();
    fireEvent.click(document.querySelector(".new-chat") as HTMLElement);
    await screen.findByTestId("welcome");
    await waitForComposerEnabled();
    await user.type(screen.getByLabelText("输入消息"), text);
    MockEventSource.autoOpen = false;
    await user.keyboard("{Enter}");
    await screen.findByRole("heading", { name: "新会话" });
  }
  it("sends immediately without waiting for the live handshake", async () => {
    const user = userEvent.setup();
    const sendDeferred = deferred<SendMessageResult>();
    const sendSpy = vi.spyOn(api, "sendMessage").mockImplementation(() => sendDeferred.promise);
    await openPendingNewChat(user, "立即发送消息");
    await waitFor(() =>
      expect(sendSpy).toHaveBeenCalledWith("C", "立即发送消息", {
        messageId: expect.any(String),
      }),
    );
    const messageId = sendSpy.mock.calls[0]?.[2]?.messageId;
    expect(typeof messageId).toBe("string");
    expect(screen.getByLabelText("你的消息")).toHaveTextContent("立即发送消息");
    expect(localStorage.getItem(draftKey("novel-new:book-1"))).toBe("立即发送消息");
    expect(localStorage.getItem(draftKey("C"))).toBeNull();
    await act(async () => {
      sendDeferred.resolve({ accepted: true, sessionId: "C", messageId });
    });
    await waitFor(() => expect(localStorage.getItem(draftKey("novel-new:book-1"))).toBeNull());
    expect(localStorage.getItem(draftKey("C"))).toBeNull();
    await waitFor(() => expect(screen.getByLabelText("输入消息")).toHaveValue(""));
    expect(sendSpy).toHaveBeenCalledTimes(1);
  });
  it("does not resend when clicking the already-active session row during the first send", async () => {
    const user = userEvent.setup();
    const sendDeferred = deferred<SendMessageResult>();
    const sendSpy = vi.spyOn(api, "sendMessage").mockImplementation(() => sendDeferred.promise);
    await openPendingNewChat(user, "当前会话消息", [
      makeSessionSummary({ id: "C", title: "新会话", bookId: TEST_BOOK_ID }),
    ]);
    await waitFor(() =>
      expect(sendSpy).toHaveBeenCalledWith("C", "当前会话消息", {
        messageId: expect.any(String),
      }),
    );
    await user.click(within(sidebarEl()).getByText("新会话"));
    await screen.findByRole("heading", { name: "新会话" });
    expect(sendSpy).toHaveBeenCalledTimes(1);
    expect(screen.getByLabelText("你的消息")).toHaveTextContent("当前会话消息");
    await act(async () => {
      sendDeferred.resolve({ accepted: true, sessionId: "C" });
    });
    await waitFor(() => expect(localStorage.getItem(draftKey("novel-new:book-1"))).toBeNull());
    expect(localStorage.getItem(draftKey("C"))).toBeNull();
    await waitFor(() => expect(screen.getByLabelText("输入消息")).toHaveValue(""));
  });
  it("shows the first message while the SSE handshake is still pending", async () => {
    const user = userEvent.setup();
    const sendDeferred = deferred<SendMessageResult>();
    const sendSpy = vi.spyOn(api, "sendMessage").mockImplementation(() => sendDeferred.promise);
    await openPendingNewChat(user, "等待握手也先显示");
    await waitFor(() =>
      expect(sendSpy).toHaveBeenCalledWith("C", "等待握手也先显示", {
        messageId: expect.any(String),
      }),
    );
    expect(screen.getByLabelText("你的消息")).toHaveTextContent("等待握手也先显示");
  });
  it("keeps a new-chat draft edited while the first message send is still in flight", async () => {
    const user = userEvent.setup();
    const sendDeferred = deferred<SendMessageResult>();
    const sendSpy = vi.spyOn(api, "sendMessage").mockImplementation(() => sendDeferred.promise);
    await openPendingNewChat(user, "第一条消息");
    await waitFor(() =>
      expect(sendSpy).toHaveBeenCalledWith("C", "第一条消息", {
        messageId: expect.any(String),
      }),
    );
    await waitFor(() =>
      expect(
        MockEventSource.instances.some((item) => item.url.includes("/sessions/C/events")),
      ).toBe(true),
    );
    act(() => {
      MockEventSource.lastFor("C").open();
    });
    const listSessions = vi.spyOn(api, "listSessions");
    await waitFor(() => expect(listSessions.mock.calls.length).toBeGreaterThanOrEqual(2));
    const callsBefore = listSessions.mock.calls.length;
    fireEvent.click(document.querySelector(".new-chat") as HTMLElement);
    const input = screen.getByLabelText("输入消息");
    await waitFor(() => expect(input).toHaveValue("第一条消息"));
    await user.clear(input);
    await user.type(input, "新的草稿内容");
    expect(localStorage.getItem(draftKey("novel-new:book-1"))).toBe("新的草稿内容");
    await act(async () => {
      sendDeferred.resolve({ accepted: true, sessionId: "C" });
    });
    await waitFor(() => expect(listSessions.mock.calls.length).toBe(callsBefore + 1));
    expect(screen.getByLabelText("输入消息")).toHaveValue("新的草稿内容");
    expect(localStorage.getItem(draftKey("novel-new:book-1"))).toBe("新的草稿内容");
    expect(localStorage.getItem(draftKey("C"))).toBeNull();
    // The same guard must still clear the draft after a normal active-session send.
    const aSourcesBefore = MockEventSource.instances.filter((item) =>
      item.url.includes("/sessions/A/events"),
    ).length;
    await user.click(within(sidebarEl()).getByText("会话 A"));
    await screen.findByRole("heading", { name: "会话 A" });
    await waitFor(() =>
      expect(
        MockEventSource.instances.filter((item) => item.url.includes("/sessions/A/events")).length,
      ).toBeGreaterThan(aSourcesBefore),
    );
    act(() => {
      MockEventSource.lastFor("A").open();
    });
    await waitForComposerEnabled();
    await user.type(screen.getByLabelText("输入消息"), "现有会话消息");
    await user.keyboard("{Enter}");
    await waitFor(() =>
      expect(sendSpy).toHaveBeenCalledWith("A", "现有会话消息", {
        messageId: expect.any(String),
      }),
    );
    await waitFor(() => expect(localStorage.getItem(draftKey("A"))).toBeNull());
    await waitFor(() => expect(screen.getByLabelText("输入消息")).toHaveValue(""));
  });
});
describe("F3 session-scoped refresh and busy state", () => {
  it("isolates refresh queues and busy flags per session, ignoring late responses from the old session", async () => {
    const aRefresh = deferred<SessionView>();
    const bRefresh = deferred<SessionView>();
    let aCalls = 0;
    let bCalls = 0;
    vi.spyOn(api, "getSession").mockImplementation((sessionId) => {
      if (sessionId === "A") return ++aCalls === 1 ? Promise.resolve(viewA) : aRefresh.promise;
      if (sessionId === "B") return ++bCalls === 1 ? Promise.resolve(viewB) : bRefresh.promise;
      return Promise.reject(new Error(`unexpected session ${sessionId}`));
    });
    const hook = renderThreadHook("A");
    await awaitThreadLive(hook, "A");
    act(() => {
      MockEventSource.lastFor("A").emit({
        type: "event",
        sessionId: "A",
        seq: 4,
        event: { type: "turn/start" },
      });
    });
    await waitFor(() => expect(aCalls).toBe(2), { timeout: 1500 });
    hook.rerender({ id: "B" });
    await awaitThreadLive(hook, "B");
    act(() => {
      MockEventSource.lastFor("B").emit({
        type: "event",
        sessionId: "B",
        seq: 4,
        event: { type: "turn/start" },
      });
    });
    await waitFor(() => expect(bCalls).toBe(2), { timeout: 1500 });
    await act(async () => {
      bRefresh.resolve(makeView({ id: "B", title: "会话 B 刷新后", eventCount: 2 }));
    });
    await waitFor(() => expect(hook.result.current.state.view?.title).toBe("会话 B 刷新后"));
    await act(async () => {
      aRefresh.resolve(makeView({ id: "A", title: "会话 A 过期", eventCount: 99 }));
    });
    await new Promise((resolveWait) => setTimeout(resolveWait, 40));
    expect(hook.result.current.state.view).toMatchObject({ id: "B", title: "会话 B 刷新后" });
    const cancelA = deferred<CancelResult>();
    const cancelB = deferred<CancelResult>();
    const killA = deferred<KillJobResult>();
    const approveA = deferred<ResolveApprovalResult>();
    const cancelMock = vi
      .spyOn(api, "cancel")
      .mockImplementation((sessionId) => (sessionId === "A" ? cancelA.promise : cancelB.promise));
    const killMock = vi.spyOn(api, "killJob").mockImplementation(() => killA.promise);
    const approveMock = vi.spyOn(api, "resolveApproval").mockImplementation(() => approveA.promise);
    hook.rerender({ id: "A" });
    await awaitThreadLive(hook, "A");
    let onCancelA!: Promise<boolean>;
    let onKillA!: Promise<boolean>;
    let onApproveA!: Promise<boolean>;
    let onCancelB!: Promise<boolean>;
    act(() => {
      onCancelA = hook.result.current.cancel();
      onKillA = hook.result.current.killJob("job-1");
      onApproveA = hook.result.current.resolveApproval("apr-1", "allow");
    });
    await waitFor(() => expect(cancelMock).toHaveBeenCalledWith("A"));
    await waitFor(() => expect(killMock).toHaveBeenCalledWith("A", "job-1"));
    await waitFor(() => expect(approveMock).toHaveBeenCalledWith("A", "apr-1", "allow"));
    expect(hook.result.current.cancelBusy).toBe(true);
    hook.rerender({ id: "B" });
    await awaitThreadLive(hook, "B");
    act(() => {
      onCancelB = hook.result.current.cancel();
    });
    await waitFor(() => expect(cancelMock).toHaveBeenCalledWith("B"));
    await act(async () => {
      cancelB.resolve({ cancelled: true });
      await expect(onCancelB).resolves.toBe(true);
      cancelA.resolve({ cancelled: true });
      killA.resolve({ sessionId: "A", outcome: "requested" });
      approveA.resolve({
        resolved: true,
        sessionId: "A",
        approvalId: "apr-1",
        outcome: "allow_once",
      });
      await Promise.all([onCancelA, onKillA, onApproveA]);
    });
  });
});
describe("F3 send/draft targets and first-message handshake", () => {
  it("shows a sent message immediately and removes the optimistic copy once persisted", async () => {
    const user = userEvent.setup();
    const views = {
      A: makeView({ id: "A", title: "会话 A" }),
      B: viewB,
    };
    mockAppApi(views);
    const sendDeferred = deferred<SendMessageResult>();
    const sendSpy = vi.spyOn(api, "sendMessage").mockImplementation(() => sendDeferred.promise);
    MockEventSource.autoOpen = true;
    renderApp();
    await screen.findByRole("heading", { name: "会话 A" });
    await waitForComposerEnabled();
    await user.type(screen.getByLabelText("输入消息"), "马上显示的消息");
    await user.keyboard("{Enter}");
    await waitFor(() =>
      expect(sendSpy).toHaveBeenCalledWith("A", "马上显示的消息", {
        messageId: expect.any(String),
      }),
    );
    const messageId = sendSpy.mock.calls[0]?.[2]?.messageId;
    expect(typeof messageId).toBe("string");
    expect(screen.getByLabelText("你的消息")).toHaveTextContent("马上显示的消息");

    views.A = makeView({
      id: "A",
      title: "会话 A",
      messages: [{ ...makeUserMessage("马上显示的消息"), id: messageId }],
    });
    act(() => {
      MockEventSource.lastFor("A").emit({
        type: "event",
        sessionId: "A",
        seq: 99,
        event: { type: "user/message" },
      });
    });
    await waitFor(() => expect(screen.getAllByLabelText("你的消息")).toHaveLength(1));
    expect(screen.getByLabelText("你的消息")).toHaveTextContent("马上显示的消息");
    await act(async () => {
      sendDeferred.resolve({ accepted: true, sessionId: "A", messageId });
    });
    expect(screen.getAllByLabelText("你的消息")).toHaveLength(1);
    expect(screen.getByLabelText("你的消息")).toHaveTextContent("马上显示的消息");
  });
  it("refreshes pendingInputs when a queued message is accepted during a running turn", async () => {
    const user = userEvent.setup();
    const views = {
      A: makeView({ id: "A", title: "会话 A", status: "running", busy: true }),
      B: viewB,
    };
    mockAppApi(views);
    const sendDeferred = deferred<SendMessageResult>();
    const sendSpy = vi.spyOn(api, "sendMessage").mockImplementation(() => sendDeferred.promise);
    MockEventSource.autoOpen = true;
    renderApp();
    await screen.findByRole("heading", { name: "会话 A" });
    await waitForComposerEnabled();
    await user.type(screen.getByLabelText("输入消息"), "运行中排队消息");
    await user.keyboard("{Enter}");
    await waitFor(() =>
      expect(sendSpy).toHaveBeenCalledWith("A", "运行中排队消息", {
        messageId: expect.any(String),
      }),
    );
    const messageId = sendSpy.mock.calls[0]?.[2]?.messageId;
    views.A = makeView({
      id: "A",
      title: "会话 A",
      status: "running",
      busy: true,
      pendingInputs: [{ id: messageId, role: "user", text: "运行中排队消息" }],
    });
    act(() => {
      MockEventSource.lastFor("A").emit({
        type: "event",
        sessionId: "A",
        seq: 99,
        event: { type: "agent/inbox/spliced" },
      });
    });
    expect(await screen.findByText("已排队 1 条")).toBeInTheDocument();
    expect(screen.getByLabelText("已排队的输入")).toHaveTextContent("运行中排队消息");
    await act(async () => {
      sendDeferred.resolve({ accepted: true, sessionId: "A", messageId });
    });
    expect(screen.getAllByLabelText("你的消息")).toHaveLength(1);
  });
  it("keeps an accepted queued message and its optimistic bubble through stop/resume", async () => {
    const user = userEvent.setup();
    const views = {
      A: makeView({ id: "A", title: "会话 A", status: "running", busy: true }),
      B: viewB,
    };
    mockAppApi(views);
    const sendDeferred = deferred<SendMessageResult>();
    const sendSpy = vi.spyOn(api, "sendMessage").mockImplementation(() => sendDeferred.promise);
    const cancelSpy = vi.spyOn(api, "cancel").mockResolvedValue({ cancelled: true });
    const resumeSpy = vi.spyOn(api, "resume").mockResolvedValue({ resumed: true, sessionId: "A" });
    MockEventSource.autoOpen = true;
    renderApp();
    await screen.findByRole("heading", { name: "会话 A" });
    await waitForComposerEnabled();
    await user.type(screen.getByLabelText("输入消息"), "停止后保留消息");
    await user.keyboard("{Enter}");
    await waitFor(() =>
      expect(sendSpy).toHaveBeenCalledWith("A", "停止后保留消息", {
        messageId: expect.any(String),
      }),
    );
    const messageId = sendSpy.mock.calls[0]?.[2]?.messageId;
    await act(async () => {
      sendDeferred.resolve({ accepted: true, sessionId: "A", messageId });
    });
    await user.click(screen.getByRole("button", { name: "停止生成" }));
    await waitFor(() => expect(cancelSpy).toHaveBeenCalledWith("A"));
    views.A = makeView({
      id: "A",
      title: "会话 A",
      status: "idle",
      pendingInputs: [{ id: messageId, role: "user", text: "停止后保留消息" }],
      needsResume: true,
    });
    act(() => {
      MockEventSource.lastFor("A").emit({
        type: "status",
        sessionId: "A",
        seq: 100,
        status: "idle",
      });
    });
    expect(await screen.findByText(/有 1 条输入等待恢复/)).toBeInTheDocument();
    expect(screen.getAllByLabelText("你的消息")).toHaveLength(1);
    expect(screen.getByLabelText("你的消息")).toHaveTextContent("停止后保留消息");
    views.A = makeView({
      id: "A",
      title: "会话 A",
      status: "idle",
      messages: [{ ...makeUserMessage("停止后保留消息"), id: messageId }],
    });
    await user.click(screen.getByRole("button", { name: "恢复执行" }));
    await waitFor(() => expect(resumeSpy).toHaveBeenCalledWith("A"));
    await waitFor(() => expect(screen.queryByText(/有 1 条输入等待恢复/)).not.toBeInTheDocument());
    expect(screen.getAllByLabelText("你的消息")).toHaveLength(1);
    expect(screen.getByLabelText("你的消息")).toHaveTextContent("停止后保留消息");
  });
  it("restores a failed send to the originating session draft, never into the switched-to session", async () => {
    const user = userEvent.setup();
    const sendDeferred = deferred<SendMessageResult>();
    const sendSpy = vi.spyOn(api, "sendMessage").mockImplementation(() => sendDeferred.promise);
    mockAppApi();
    MockEventSource.autoOpen = true;
    renderApp();
    await screen.findByRole("heading", { name: "会话 A" });
    await waitForComposerEnabled();
    await user.type(screen.getByLabelText("输入消息"), "A 的消息");
    await user.keyboard("{Enter}");
    await waitFor(() =>
      expect(sendSpy).toHaveBeenCalledWith("A", "A 的消息", {
        messageId: expect.any(String),
      }),
    );
    await user.click(within(sidebarEl()).getByText("会话 B"));
    await screen.findByRole("heading", { name: "会话 B" });
    await waitForComposerEnabled();
    await user.type(screen.getByLabelText("输入消息"), "B 的消息");
    await act(async () => {
      sendDeferred.reject(
        new ApiError("发送失败", { code: "INTERNAL_ERROR", status: 500, retryable: true }),
      );
    });
    expect(await screen.findByText("发送消息失败")).toBeInTheDocument();
    expect(sendSpy).toHaveBeenCalledTimes(1);
    expect(localStorage.getItem(draftKey("A"))).toBe("A 的消息");
    expect(localStorage.getItem(draftKey("B"))).toBe("B 的消息");
    await user.click(within(sidebarEl()).getByText("会话 A"));
    await screen.findByRole("heading", { name: "会话 A" });
    await waitFor(() => expect(screen.getByLabelText("输入消息")).toHaveValue("A 的消息"));
  });
  it("keeps the new-chat draft and clears it only after send acceptance", async () => {
    const user = userEvent.setup();
    const created = makeView({ id: "C", title: "新会话" });
    vi.spyOn(api, "createSession").mockResolvedValue(created);
    const sendDeferred = deferred<SendMessageResult>();
    const sendSpy = vi.spyOn(api, "sendMessage").mockImplementation(() => sendDeferred.promise);
    mockAppApi({ A: viewA, B: viewB, C: created });
    MockEventSource.autoOpen = true;
    renderApp();
    await screen.findByRole("heading", { name: "会话 A" });
    await waitForComposerEnabled();
    fireEvent.click(document.querySelector(".new-chat") as HTMLElement);
    await screen.findByTestId("welcome");
    await waitForComposerEnabled();
    await user.type(screen.getByLabelText("输入消息"), "第一条消息");
    MockEventSource.autoOpen = false;
    await user.keyboard("{Enter}");
    await screen.findByRole("heading", { name: "新会话" });
    await waitFor(() =>
      expect(sendSpy).toHaveBeenCalledWith("C", "第一条消息", {
        messageId: expect.any(String),
      }),
    );
    const messageId = sendSpy.mock.calls[0]?.[2]?.messageId;
    expect(localStorage.getItem(draftKey("novel-new:book-1"))).toBe("第一条消息");
    await act(async () => {
      sendDeferred.resolve({ accepted: true, sessionId: "C", messageId });
    });
    await waitFor(() => expect(localStorage.getItem(draftKey("novel-new:book-1"))).toBeNull());
    expect(localStorage.getItem(draftKey("C"))).toBeNull();
    await waitFor(() => expect(screen.getByLabelText("输入消息")).toHaveValue(""));
  });
});
describe("F3 mobile Ctrl+K and unique search id", () => {
  it("desktop Ctrl+K focuses the single search; mobile Ctrl+K opens the drawer with one search input", async () => {
    setMatchMediaMode("desktop");
    mockAppApi();
    MockEventSource.autoOpen = true;
    const desktop = renderApp();
    await screen.findByRole("heading", { name: "会话 A" });
    await waitForComposerEnabled();
    expect(document.querySelectorAll("#session-search")).toHaveLength(1);
    fireEvent.keyDown(window, { key: "k", ctrlKey: true });
    expect(document.activeElement).toBe(document.querySelector("#session-search"));
    desktop.unmount();
    MockEventSource.instances = [];
    setMatchMediaMode("mobile");
    renderApp();
    await screen.findByRole("heading", { name: "会话 A" });
    await waitForComposerEnabled();
    expect(document.querySelectorAll("#session-search")).toHaveLength(0);
    fireEvent.keyDown(window, { key: "k", ctrlKey: true });
    const dialog = await screen.findByRole("dialog");
    await waitFor(() => {
      const search = dialog.querySelector("#session-search");
      expect(search).not.toBeNull();
      expect(document.activeElement).toBe(search);
    });
    expect(dialog.querySelectorAll("#session-search")).toHaveLength(1);
  });
});

describe("book-first workspace welcome", () => {
  it("shows the single reading welcome on an existing book session", async () => {
    mockAppApi();
    MockEventSource.autoOpen = true;
    renderApp();
    await screen.findByRole("heading", { name: "会话 A" });
    const welcome = await screen.findByTestId("welcome");
    expect(screen.queryByTestId("mode-selector")).not.toBeInTheDocument();
    expect(welcome).toHaveTextContent("边聊边翻原文");
    expect(welcome).not.toHaveTextContent("调研");
  });
});
