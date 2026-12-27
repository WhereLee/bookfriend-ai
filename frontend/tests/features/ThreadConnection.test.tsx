import { act, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api } from "@/api/client";
import {
  MockEventSource,
  awaitThreadLive,
  mockAppApi,
  renderApp,
  renderThreadHook,
  setupAppTestEnv,
  teardownAppTestEnv,
  viewB,
  waitForComposerEnabled,
} from "../support/app";
import { makeUserMessage, makeView } from "../support/factories";

beforeEach(setupAppTestEnv);
afterEach(teardownAppTestEnv);

function sourcesFor(sessionId: string): MockEventSource[] {
  return MockEventSource.instances.filter((item) =>
    item.url.includes(`/sessions/${encodeURIComponent(sessionId)}/events`),
  );
}

describe("thread SSE resilience", () => {
  it("warns on SSE_OVERFLOW, reconnects after a short delay and restores the view from a snapshot", async () => {
    const views = {
      A: makeView({ id: "A", title: "会话 A", messages: [makeUserMessage("溢出前消息")] }),
      B: viewB,
    };
    mockAppApi(views);
    MockEventSource.autoOpen = true;
    renderApp();
    await screen.findByRole("heading", { name: "会话 A" });
    await waitForComposerEnabled();
    expect(screen.getByText("溢出前消息")).toBeInTheDocument();
    const first = MockEventSource.lastFor("A");
    // 新连接由测试显式控制 open/snapshot，避免 autoOpen 抢在断言前恢复 live。
    MockEventSource.autoOpen = false;

    const startedAt = Date.now();
    act(() => {
      first.emit({
        type: "error",
        sessionId: "A",
        code: "SSE_OVERFLOW",
        message: "subscriber queue overflowed; reconnect for a fresh snapshot",
        retryable: true,
        severity: "error",
      });
    });

    expect(first.closed).toBe(true);
    expect(await screen.findByText("实时流缓冲溢出")).toBeInTheDocument();
    expect(screen.getByText("正在重新连接并获取最新快照。")).toBeInTheDocument();
    expect(screen.getByText("连接中断，正在重连…")).toBeInTheDocument();
    const composer = screen.getByLabelText("输入消息");
    expect(composer).toBeDisabled();
    expect(composer).toHaveAttribute("placeholder", "实时连接中断，重连后可继续发送");
    expect(sourcesFor("A")).toHaveLength(1);

    // 旧连接上的迟到帧不得污染当前状态。
    act(() => {
      first.emit({
        type: "live",
        sessionId: "A",
        seq: 90,
        delta: { kind: "text", delta: "STALE_OLD_SOCKET" },
      });
    });
    expect(screen.queryByText(/STALE_OLD_SOCKET/)).not.toBeInTheDocument();

    await waitFor(() => expect(sourcesFor("A")).toHaveLength(2), { timeout: 2500 });
    const elapsed = Date.now() - startedAt;
    expect(elapsed).toBeGreaterThanOrEqual(150);
    expect(elapsed).toBeLessThan(2500);
    const second = MockEventSource.lastFor("A");
    expect(second).not.toBe(first);
    // 新连接尚未提供 snapshot：新消息不应出现，旧连接帧仍被忽略。
    expect(screen.queryByText("重连后的消息")).not.toBeInTheDocument();
    act(() => {
      first.emit({
        type: "live",
        sessionId: "A",
        seq: 91,
        delta: { kind: "text", delta: "STALE_AFTER_RECONNECT" },
      });
    });
    expect(screen.queryByText(/STALE_AFTER_RECONNECT/)).not.toBeInTheDocument();

    const recovered = makeView({
      id: "A",
      title: "会话 A",
      messages: [makeUserMessage("溢出前消息"), makeUserMessage("重连后的消息")],
    });
    act(() => {
      second.open();
      second.emit({ type: "snapshot", ...recovered });
    });
    expect(await screen.findByText("重连后的消息")).toBeInTheDocument();
    expect(screen.getByText("溢出前消息")).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByText("连接中断，正在重连…")).not.toBeInTheDocument());
    await waitForComposerEnabled();
    expect(screen.queryByText(/STALE_OLD_SOCKET|STALE_AFTER_RECONNECT/)).not.toBeInTheDocument();
    expect(first.closed).toBe(true);
  });

  it("shows the closed banner without auto-reconnect and recovers after clicking 重新连接", async () => {
    const user = userEvent.setup();
    const views = {
      A: makeView({ id: "A", title: "会话 A", messages: [makeUserMessage("关闭前消息")] }),
      B: viewB,
    };
    mockAppApi(views);
    MockEventSource.autoOpen = true;
    renderApp();
    await screen.findByRole("heading", { name: "会话 A" });
    await waitForComposerEnabled();
    expect(screen.getByText("关闭前消息")).toBeInTheDocument();
    const first = MockEventSource.lastFor("A");
    MockEventSource.autoOpen = false;

    act(() => {
      first.emit({ type: "closed", seq: 7 });
    });
    expect(first.closed).toBe(true);
    expect(await screen.findByText("连接已关闭，当前显示最后一次快照。")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "重新连接" })).toBeInTheDocument();
    expect(screen.getByText("连接已关闭")).toBeInTheDocument();
    const composer = screen.getByLabelText("输入消息");
    expect(composer).toBeDisabled();
    expect(composer).toHaveAttribute("placeholder", "实时连接已关闭，请先重新连接");
    expect(screen.getByText("关闭前消息")).toBeInTheDocument();

    // closed 不是断线：等待超过重连基准时间也不得自动创建新连接。
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 1200));
    });
    expect(sourcesFor("A")).toHaveLength(1);
    expect(screen.queryByText("连接中断，正在重连…")).not.toBeInTheDocument();
    // 旧连接上的帧与 error 事件不得触发重连或污染。
    act(() => {
      first.emit({
        type: "live",
        sessionId: "A",
        seq: 8,
        delta: { kind: "text", delta: "STALE_CLOSED" },
      });
      first.onerror?.(new Event("error"));
    });
    expect(screen.queryByText(/STALE_CLOSED/)).not.toBeInTheDocument();
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 100));
    });
    expect(sourcesFor("A")).toHaveLength(1);

    // 点击“重新连接”：重新拉取会话并创建新 EventSource；snapshot 到达后恢复 live 与消息。
    await user.click(screen.getByRole("button", { name: "重新连接" }));
    await waitFor(() => expect(sourcesFor("A")).toHaveLength(2));
    const second = MockEventSource.lastFor("A");
    expect(second).not.toBe(first);
    expect(screen.queryByText("重连后的消息")).not.toBeInTheDocument();
    const recovered = makeView({
      id: "A",
      title: "会话 A",
      messages: [makeUserMessage("关闭前消息"), makeUserMessage("重连后的消息")],
    });
    act(() => {
      second.open();
      second.emit({ type: "snapshot", ...recovered });
    });
    expect(await screen.findByText("重连后的消息")).toBeInTheDocument();
    expect(screen.getByText("关闭前消息")).toBeInTheDocument();
    await waitFor(() =>
      expect(screen.queryByText("连接已关闭，当前显示最后一次快照。")).not.toBeInTheDocument(),
    );
    expect(screen.queryByRole("button", { name: "重新连接" })).not.toBeInTheDocument();
    await waitForComposerEnabled();
  });

  it("backs off on transient onerror reconnects and does not reconnect after closed", async () => {
    const firstView = makeView({
      id: "A",
      title: "会话 A",
      messages: [makeUserMessage("初始消息")],
    });
    vi.spyOn(api, "getSession").mockResolvedValue(firstView);
    const hook = renderThreadHook("A");
    await awaitThreadLive(hook, "A");
    expect(hook.result.current.connection).toBe("live");
    const first = MockEventSource.lastFor("A");

    const startedAt = Date.now();
    act(() => {
      first.onerror?.(new Event("error"));
    });
    expect(first.closed).toBe(true);
    expect(hook.result.current.connection).toBe("reconnecting");
    expect(sourcesFor("A")).toHaveLength(1);

    await waitFor(() => expect(sourcesFor("A")).toHaveLength(2), { timeout: 2500 });
    const elapsed = Date.now() - startedAt;
    expect(elapsed).toBeGreaterThanOrEqual(800);
    expect(elapsed).toBeLessThan(2500);
    const second = MockEventSource.lastFor("A");
    expect(second).not.toBe(first);

    const recovered = makeView({
      id: "A",
      title: "会话 A",
      messages: [makeUserMessage("初始消息"), makeUserMessage("重连恢复消息")],
    });
    act(() => {
      second.open();
      second.emit({ type: "snapshot", ...recovered });
    });
    await waitFor(() => expect(hook.result.current.connection).toBe("live"));
    expect(hook.result.current.state.view?.messages.map((message) => message.id)).toContain(
      "u-重连恢复消息",
    );

    // closed：不自动重连；旧连接报错也不能调度新连接。
    act(() => {
      second.emit({ type: "closed", seq: 99 });
      second.onerror?.(new Event("error"));
    });
    expect(hook.result.current.connection).toBe("closed");
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 1200));
    });
    expect(sourcesFor("A")).toHaveLength(2);
    expect(hook.result.current.connection).toBe("closed");
    hook.unmount();
  });
});
