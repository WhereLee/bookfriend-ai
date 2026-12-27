import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api, ApiError } from "@/api/client";
import type { SessionListIssue, SessionMessagesPage } from "@/api/types";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { ToastProvider } from "@/components/ui/Toast";
import { Thread } from "@/features/thread/Thread";
import { useThread, type ThreadController } from "@/features/thread/useThread";
import { makeHealth } from "../support/factories";
import {
  MockEventSource,
  awaitThreadLive,
  mockAppApi,
  renderApp,
  renderThreadHook,
  setupAppTestEnv,
  teardownAppTestEnv,
  waitForComposerEnabled,
} from "../support/app";
import { makeUserMessage, makeView } from "../support/factories";

// 契约锚点：frontend/README.md
// - §书友产品壳「会话列表坏数据与模型选择告警」
// - §线程控制器与 SSE 协议（异常帧处理、跨模型回退显式可见、cursorStale 处理）
// 期望值均为独立字面量，不 import 生产常量或文案。

beforeEach(setupAppTestEnv);
afterEach(teardownAppTestEnv);

function notifications(): HTMLElement {
  return screen.getByRole("region", { name: "通知" });
}

function sourcesFor(sessionId: string): MockEventSource[] {
  return MockEventSource.instances.filter((item) =>
    item.url.includes(`/sessions/${encodeURIComponent(sessionId)}/events`),
  );
}

function mountThreadPanel(sessionId: string) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  let controllerRef: ThreadController | null = null;
  function Probe() {
    const controller = useThread(sessionId);
    controllerRef = controller;
    return (
      <Thread
        sessionId={sessionId}
        controller={controller}
        health={makeHealth()}
        healthLoading={false}
        healthError={null}
        onRetryHealth={() => undefined}
        onSuggestion={() => undefined}
        onStartNewChat={() => undefined}
        scrollRequest={0}
      />
    );
  }
  render(
    <QueryClientProvider client={client}>
      <ToastProvider>
        <Probe />
      </ToastProvider>
    </QueryClientProvider>,
  );
  return {
    get current(): ThreadController {
      if (!controllerRef) throw new Error("controller missing");
      return controllerRef;
    },
  };
}

describe("session list issues and model selection warnings", () => {
  const issues: SessionListIssue[] = [
    { id: "bad-1", code: "SESSION_CORRUPT", message: "会话文件损坏或无法读取，未在列表中显示。" },
    {
      id: "bad-2",
      code: "SESSION_VERSION_UNSUPPORTED",
      message: "会话文件版本不受支持，未在列表中显示。",
    },
  ];

  it("shows non-blocking session issue banners on the bookshelf and inside the workspace", async () => {
    mockAppApi(undefined, undefined, issues);
    window.history.replaceState(null, "", "/");
    MockEventSource.autoOpen = true;
    renderApp();

    await screen.findByRole("heading", { name: "书架" });
    const shelfBanner = await screen.findByRole("status", {
      name: "部分会话无法显示（2 个）",
    });
    expect(shelfBanner).toHaveTextContent("会话文件损坏或无法读取，未在列表中显示。");
    expect(shelfBanner).toHaveTextContent("SESSION_CORRUPT");
    expect(shelfBanner).toHaveTextContent("会话文件版本不受支持，未在列表中显示。");
    expect(shelfBanner).toHaveTextContent("SESSION_VERSION_UNSUPPORTED");
    expect(screen.getByRole("button", { name: "打开《测试小说》" })).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "打开《测试小说》" }));
    await waitForComposerEnabled();
    expect(
      await screen.findByRole("status", { name: "部分会话无法显示（2 个）" }),
    ).toBeInTheDocument();
  });

  it("warns via toast and persistent banner when health carries modelSelectionWarning", async () => {
    const warning = {
      code: "MODEL_SELECTION_IGNORED",
      message: "已保存的模型选择指向未配置的线路，已回退默认模型。",
    };
    mockAppApi();
    vi.spyOn(api, "health").mockResolvedValue(makeHealth({ modelSelectionWarning: warning }));
    MockEventSource.autoOpen = true;
    renderApp();

    await screen.findByRole("heading", { name: "会话 A" });
    await waitForComposerEnabled();
    await waitFor(() => {
      expect(within(notifications()).getByText("已恢复默认模型")).toBeInTheDocument();
    });
    expect(within(notifications()).getByText(warning.message)).toBeInTheDocument();

    const banner = await screen.findByTestId("model-selection-warning");
    expect(banner).toHaveAttribute("role", "status");
    expect(banner).toHaveTextContent(warning.message);
    expect(within(notifications()).queryAllByText("已恢复默认模型")).toHaveLength(1);
  });

  it("does not render the model selection warning banner when modelSelectionWarning is null", async () => {
    mockAppApi();
    vi.spyOn(api, "health").mockResolvedValue(makeHealth({ modelSelectionWarning: null }));
    MockEventSource.autoOpen = true;
    renderApp();
    await screen.findByRole("heading", { name: "会话 A" });
    await waitForComposerEnabled();
    expect(screen.queryByTestId("model-selection-warning")).not.toBeInTheDocument();
    expect(within(notifications()).queryByText("已恢复默认模型")).not.toBeInTheDocument();
  });
});

describe("SSE invalid frames, cursorStale resync and llm/fallback visibility", () => {
  it("toasts on invalid SSE frames with dedupe, refreshes authoritative state and keeps the socket open", async () => {
    const initial = makeView({
      id: "A",
      title: "会话 A",
      messages: [makeUserMessage("异常前消息")],
      streamSeq: 5,
    });
    const resynced = makeView({
      id: "A",
      title: "会话 A",
      messages: [makeUserMessage("异常前消息"), makeUserMessage("权威重同步消息")],
      streamSeq: 8,
    });
    vi.spyOn(api, "getSession").mockResolvedValueOnce(initial).mockResolvedValue(resynced);
    const hook = renderThreadHook("A");
    await awaitThreadLive(hook, "A");
    expect(hook.result.current.state.view?.messages.map((m) => m.id)).toEqual(["u-异常前消息"]);
    const source = MockEventSource.lastFor("A");
    const getSessionMock = vi.mocked(api.getSession);
    getSessionMock.mockClear();

    act(() => {
      source.onmessage?.({ data: "{not-valid-json" } as MessageEvent);
      source.onmessage?.({
        data: JSON.stringify({ type: "unknown-frame-kind", seq: 6 }),
      } as MessageEvent);
    });

    await waitFor(() => {
      expect(within(notifications()).getByText("实时流数据异常")).toBeInTheDocument();
    });
    expect(within(notifications()).queryAllByText("实时流数据异常")).toHaveLength(1);

    await waitFor(() => expect(getSessionMock).toHaveBeenCalledWith("A"));
    await waitFor(() => expect(hook.result.current.state.view?.streamSeq).toBe(8));
    expect(hook.result.current.state.view?.messages.map((m) => m.id)).toContain("u-权威重同步消息");
    expect(hook.result.current.connection).toBe("live");
    expect(source.closed).toBe(false);
    expect(sourcesFor("A")).toHaveLength(1);
    hook.unmount();
  });

  it("emits warning toast immediately on llm/fallback switch, dedupes by event seq, and renders lastFallback banner after refresh", async () => {
    const initial = makeView({
      id: "A",
      title: "会话 A",
      messages: [makeUserMessage("提问")],
      streamSeq: 5,
    });
    const afterSwitch = makeView({
      id: "A",
      title: "会话 A",
      messages: [makeUserMessage("提问")],
      streamSeq: 12,
      lastFallback: {
        kind: "switch",
        fromProvider: "prov-a",
        fromModel: "model-a",
        toProvider: "prov-b",
        toModel: "model-b",
        code: "RATE_LIMIT",
        turn: 1,
        step: 1,
      },
    });
    const getSession = vi
      .spyOn(api, "getSession")
      .mockResolvedValueOnce(initial)
      .mockResolvedValue(afterSwitch);
    mountThreadPanel("A");
    await waitFor(() => expect(MockEventSource.instances.length).toBe(1));
    await act(async () => {
      MockEventSource.lastFor("A").open();
    });
    await screen.findByText("提问");
    const source = MockEventSource.lastFor("A");

    const frame = {
      type: "event",
      seq: 11,
      sessionId: "A",
      event: {
        seq: 20,
        type: "llm/fallback",
        data: {
          turn: 1,
          step: 1,
          kind: "switch",
          fromProvider: "prov-a",
          fromModel: "model-a",
          toProvider: "prov-b",
          toModel: "model-b",
          failure: { code: "RATE_LIMIT", message: "rate limit reached" },
        },
      },
    };
    act(() => {
      source.emit(frame);
      source.emit(frame);
    });

    // toast 在合流刷新完成前立即出现，且按事件 seq 去重只有 1 条。
    expect(within(notifications()).getAllByText("已切换备用模型")).toHaveLength(1);
    const toastNode = within(notifications()).getByText("已切换备用模型")
      .parentElement as HTMLElement;
    expect(toastNode).toHaveTextContent("prov-a / model-a");
    expect(toastNode).toHaveTextContent("prov-b / model-b");
    expect(toastNode).toHaveTextContent("RATE_LIMIT");

    await waitFor(() => expect(getSession.mock.calls.length).toBeGreaterThanOrEqual(2));
    const banner = await screen.findByTestId("fallback-notice");
    expect(banner).toHaveAttribute("role", "status");
    expect(banner).toHaveTextContent("本次回复已切换备用模型");
    expect(banner).toHaveTextContent("prov-a/model-a");
    expect(banner).toHaveTextContent("prov-b/model-b");
    expect(banner).toHaveTextContent("RATE_LIMIT");
    expect(screen.getAllByText("提问")).toHaveLength(1);
  });

  it("renders circuit-skip banner for next candidate and for exhausted candidates", async () => {
    const skipNext = makeView({
      id: "A",
      title: "会话 A",
      messages: [makeUserMessage("提问")],
      lastFallback: {
        kind: "circuit-skip",
        fromProvider: "prov-a",
        fromModel: "model-a",
        toProvider: "prov-c",
        toModel: "model-c",
        code: "PROVIDER_CIRCUIT_OPEN",
        turn: 2,
        step: 1,
      },
    });
    vi.spyOn(api, "getSession").mockResolvedValueOnce(skipNext);
    const panel = mountThreadPanel("A");
    await waitFor(() => expect(panel.current.state.view?.id).toBe("A"));
    const banner = await screen.findByTestId("fallback-notice");
    expect(banner).toHaveTextContent("模型线路熔断跳过");
    expect(banner).toHaveTextContent("PROVIDER_CIRCUIT_OPEN");
    expect(banner).toHaveTextContent("继续尝试 prov-c/model-c");

    // 单独渲染无后续候选的视图。
    const exhausted = makeView({
      id: "A",
      title: "会话 A",
      messages: [makeUserMessage("提问")],
      lastFallback: {
        kind: "circuit-skip",
        fromProvider: "prov-z",
        fromModel: "model-z",
        toProvider: null,
        toModel: null,
        code: "PROVIDER_CIRCUIT_OPEN",
        turn: 3,
        step: 1,
      },
    });
    const controller: ThreadController = {
      ...panel.current,
      state: { ...panel.current.state, view: exhausted },
    };
    render(
      <Thread
        sessionId="A"
        controller={controller}
        health={makeHealth()}
        healthLoading={false}
        healthError={null}
        onRetryHealth={() => undefined}
        onSuggestion={() => undefined}
        onStartNewChat={() => undefined}
        scrollRequest={0}
      />,
    );
    const banners = screen.getAllByTestId("fallback-notice");
    const lastBanner = banners[banners.length - 1] as HTMLElement;
    expect(lastBanner).toHaveTextContent("prov-z/model-z");
    expect(lastBanner).toHaveTextContent("已无后续候选线路");
  });

  it("resets local merged pages to the authoritative window when loadEarlier returns cursorStale", async () => {
    const initial = makeView({
      id: "A",
      title: "会话 A",
      streamSeq: 10,
      messages: [makeUserMessage("mid-4"), makeUserMessage("tail-5")].map((m, i) => ({
        ...m,
        anchorSeq: i + 4,
      })),
      messagesTotal: 5,
      hasEarlierMessages: true,
      nextBefore: 4,
      messageWindow: 2,
    });
    const page1: SessionMessagesPage = {
      sessionId: "A",
      messages: [{ ...makeUserMessage("older-3"), anchorSeq: 3 }],
      presentations: [],
      messagesTotal: 5,
      hasEarlierMessages: true,
      nextBefore: 3,
      messageWindow: 2,
      eventCount: 8,
      streamSeq: 9,
    };
    const stalePage: SessionMessagesPage = {
      sessionId: "A",
      messages: [],
      presentations: [],
      messagesTotal: 4,
      hasEarlierMessages: false,
      nextBefore: null,
      messageWindow: 2,
      eventCount: 30,
      streamSeq: 30,
      cursorStale: true,
    };
    const compacted = makeView({
      id: "A",
      title: "会话 A",
      streamSeq: 32,
      messages: [
        { ...makeUserMessage("压缩后窗口一"), anchorSeq: 2 },
        { ...makeUserMessage("压缩后窗口二"), anchorSeq: 3 },
      ],
      messagesTotal: 4,
      hasEarlierMessages: true,
      nextBefore: 2,
      messageWindow: 2,
    });
    const getSession = vi
      .spyOn(api, "getSession")
      .mockResolvedValueOnce(initial)
      .mockResolvedValue(compacted);
    const getMessages = vi
      .spyOn(api, "getSessionMessages")
      .mockResolvedValueOnce(page1)
      .mockResolvedValueOnce(stalePage);

    const hook = renderThreadHook("A");
    await awaitThreadLive(hook, "A");

    await act(async () => {
      expect(await hook.result.current.loadEarlier()).toBe(true);
    });
    expect(hook.result.current.state.view?.messages.map((m) => m.anchorSeq)).toEqual([3, 4, 5]);
    expect(hook.result.current.state.earlierBefore).toBe(3);

    await act(async () => {
      expect(await hook.result.current.loadEarlier()).toBe(true);
    });

    expect(getMessages).toHaveBeenNthCalledWith(2, "A", 3);
    expect(getSession).toHaveBeenCalledTimes(2);
    expect(hook.result.current.state.view?.messages.map((m) => m.anchorSeq)).toEqual([2, 3]);
    expect(hook.result.current.state.view?.messages.map((m) => m.id)).toEqual([
      "u-压缩后窗口一",
      "u-压缩后窗口二",
    ]);
    expect(hook.result.current.state.earlierBefore).toBe(2);
    expect(hook.result.current.state.earlierHasMore).toBe(true);
    expect(hook.result.current.loadingEarlier).toBe(false);
    await waitFor(() => {
      expect(
        within(notifications()).getByText("会话历史已压缩更新，已同步最新窗口。"),
      ).toBeInTheDocument();
    });
    hook.unmount();
  });

  it("returns false, keeps cursor and shows error toast when resync after cursorStale fails", async () => {
    const initial = makeView({
      id: "A",
      title: "会话 A",
      streamSeq: 10,
      messages: [{ ...makeUserMessage("保留消息"), anchorSeq: 4 }],
      messagesTotal: 4,
      hasEarlierMessages: true,
      nextBefore: 4,
      messageWindow: 2,
    });
    const stalePage: SessionMessagesPage = {
      sessionId: "A",
      messages: [],
      presentations: [],
      messagesTotal: 4,
      hasEarlierMessages: false,
      nextBefore: null,
      messageWindow: 2,
      eventCount: 30,
      streamSeq: 30,
      cursorStale: true,
    };
    vi.spyOn(api, "getSession")
      .mockResolvedValueOnce(initial)
      .mockRejectedValueOnce(
        new ApiError("读取超时", { code: "TIMEOUT", status: 500, retryable: true }),
      );
    vi.spyOn(api, "getSessionMessages").mockResolvedValue(stalePage);

    const hook = renderThreadHook("A");
    await awaitThreadLive(hook, "A");

    await act(async () => {
      expect(await hook.result.current.loadEarlier()).toBe(false);
    });
    expect(hook.result.current.loadingEarlier).toBe(false);
    expect(hook.result.current.state.earlierBefore).toBe(4);
    expect(hook.result.current.state.earlierHasMore).toBe(true);
    expect(hook.result.current.state.view?.messages.map((m) => m.anchorSeq)).toEqual([4]);
    await waitFor(() => {
      expect(screen.getByText("同步最新会话失败")).toBeInTheDocument();
      expect(screen.getByText("读取超时")).toBeInTheDocument();
    });
    hook.unmount();
  });
});
