import { describe, expect, it } from "vitest";
import type { ConnectionState } from "@/features/thread/useThread";
import {
  CONNECTION_LABEL,
  CONNECTION_TONE,
  SESSION_PHASE_LABEL,
  TONE_TEXT_CLASS,
  composerDisabledState,
  connectionNotice,
  hasSessionActivity,
  inspectorSessionStatus,
  isThreadStreaming,
  manualCompactDisabledReason,
  sidebarHealthStatus,
  threadState,
  topbarStatus,
  type ComposerDisabledInput,
  type ManualCompactInput,
} from "@/lib/sessionState";
import { makeApproval, makeHealth, makePresentation, makeView } from "../support/factories";
describe("sessionState matrix", () => {
  it("prioritizes topbar/thread state with running before busy and quiet idle fallback", () => {
    const all = makeView({
      needsResume: true,
      status: "running",
      busy: true,
      pendingApprovals: [makeApproval()],
    });
    expect(topbarStatus(all, true)).toEqual({ label: "待恢复", tone: "warning", pulse: false });
    const approval = makeView({ status: "running", pendingApprovals: [makeApproval()] });
    expect(topbarStatus(approval, true)).toEqual({
      label: "等待审批",
      tone: "warning",
      pulse: false,
    });
    for (const [patch, state, label] of [
      [{ status: "running", busy: true }, "running", "生成中"],
      [{ status: "idle", busy: true }, "compacting", "压缩中"],
    ] as const) {
      expect(topbarStatus(makeView(patch), true)).toEqual({ label, tone: "info", pulse: true });
      expect(threadState(makeView(patch), "s1")).toBe(state);
    }
    const researching = makeView({
      status: "idle",
      subagents: {
        enabled: true,
        capacity: { limit: 8, active: 1, forSession: 1 },
        subagents: [{ childId: "c1", name: "agent-1", label: "调查", status: "running" }],
      },
    });
    expect(topbarStatus(researching, true)).toEqual({
      label: "后台运行",
      tone: "info",
      pulse: true,
    });
    expect(threadState(researching, "s1")).toBe("researching");
    expect(inspectorSessionStatus(researching)).toBe("后台运行");
    const subagentsDisabled = makeView({
      status: "idle",
      subagents: researching.subagents,
    });
    expect(topbarStatus(subagentsDisabled, true, { subagentsEnabled: false })).toBeNull();
    expect(threadState(subagentsDisabled, "s1", { subagentsEnabled: false })).toBe("idle");
    expect(inspectorSessionStatus(subagentsDisabled, { subagentsEnabled: false })).toBe("空闲");
    expect(topbarStatus(makeView(), false)).toEqual({
      label: "模型未配置",
      tone: "warning",
      pulse: false,
    });
    expect([topbarStatus(makeView(), true), topbarStatus(makeView(), null)]).toEqual([null, null]);
    expect([
      threadState(null, null),
      threadState(null, "s1"),
      threadState(makeView(), "s1"),
    ]).toEqual(["draft", "loading", "idle"]);
  });
  it("derives inspector status, streaming and activity flags", () => {
    expect(
      inspectorSessionStatus(makeView({ needsResume: true, status: "running", busy: true })),
    ).toBe("待恢复");
    expect(inspectorSessionStatus(makeView({ status: "running", busy: true }))).toBe("生成中");
    expect([
      inspectorSessionStatus(makeView({ busy: true })),
      inspectorSessionStatus(null),
    ]).toEqual(["压缩中", "空闲"]);
    const approval = makeApproval();
    const tool = makePresentation({ status: "running" });
    const runningSubagentView = makeView({
      subagents: {
        enabled: true,
        capacity: null,
        subagents: [{ childId: "c1", name: "agent", status: "running" }],
      },
    });
    for (const [state, expected] of [
      [{ view: makeView({ status: "running" }), liveText: "" }, true],
      [
        { view: makeView({ status: "running", pendingApprovals: [approval] }), liveText: "" },
        false,
      ],
      [{ view: makeView({ status: "running", presentations: [tool] }), liveText: "" }, false],
      [{ view: makeView(), liveText: "x" }, true],
      [{ view: null, liveText: "" }, false],
    ] as const) {
      expect(isThreadStreaming(state)).toBe(expected);
    }
    for (const [view, expected] of [
      [makeView({ status: "running" }), true],
      [makeView({ busy: true }), true],
      [makeView({ pendingApprovals: [approval] }), true],
      [runningSubagentView, true],
      [null, false],
    ] as const) {
      expect(hasSessionActivity(view)).toBe(expected);
    }
    expect(hasSessionActivity(runningSubagentView, { subagentsEnabled: false })).toBe(false);
  });
  it("locks health, connection, tone, phase and notice tables", () => {
    expect(sidebarHealthStatus({ health: null, healthLoading: true, healthError: null })).toEqual({
      label: "正在读取服务状态",
      textClass: "text-fg-subtle",
      showDot: false,
    });
    expect(
      sidebarHealthStatus({ health: makeHealth(), healthLoading: false, healthError: "x" }),
    ).toEqual({ label: "服务未连接", textClass: "text-danger", showDot: true });
    expect(
      sidebarHealthStatus({ health: makeHealth(), healthLoading: false, healthError: null }),
    ).toEqual({ label: "fixture-markdown", textClass: "text-fg-muted", showDot: false });
    expect(
      sidebarHealthStatus({
        health: makeHealth({ modelConfigured: false }),
        healthLoading: false,
        healthError: null,
      }),
    ).toEqual({ label: "模型未配置", textClass: "text-warning", showDot: true });
    expect(CONNECTION_LABEL).toEqual({
      idle: "未连接",
      connecting: "连接中",
      live: "实时连接正常",
      reconnecting: "重连中",
      closed: "连接已关闭",
      error: "连接失败",
    });
    expect(CONNECTION_TONE).toEqual({
      idle: "neutral",
      connecting: "warning",
      live: "success",
      reconnecting: "warning",
      closed: "danger",
      error: "danger",
    });
    expect(SESSION_PHASE_LABEL).toEqual({
      "needs-resume": "待恢复",
      "awaiting-approval": "等待审批",
      compacting: "压缩中",
      running: "生成中",
      researching: "后台运行",
      idle: "空闲",
    });
    expect(TONE_TEXT_CLASS).toEqual({
      neutral: "text-fg-muted",
      accent: "text-fg-muted",
      success: "text-success",
      warning: "text-warning",
      danger: "text-danger",
      info: "text-info",
    });
    const states: ConnectionState[] = [
      "idle",
      "connecting",
      "live",
      "reconnecting",
      "closed",
      "error",
    ];
    expect(states.map(connectionNotice)).toEqual([
      null,
      null,
      null,
      "连接中断",
      "连接已关闭",
      "连接已关闭",
    ]);
  });
  it("preserves composer-disabled and manual-compact precedence", () => {
    const base: ComposerDisabledInput = {
      modelConfigured: true,
      healthError: null,
      sending: false,
      pendingSend: false,
      sessionId: "s1",
      loading: false,
      loadError: false,
      connection: "live",
    };
    for (const [patch, inputDisabled, disabledReason] of [
      [{}, false, null],
      [{ healthError: "boom" }, false, "无法读取本地服务状态，请重试"],
      [{ healthError: "boom", modelConfigured: false }, true, "无法读取本地服务状态，请重试"],
      [{ modelConfigured: false }, true, "模型未配置：请在 .env 中配置后重启本地服务"],
      [{ sending: true, pendingSend: true }, true, "正在建立会话并发送…"],
      [{ loadError: true }, true, "会话加载失败，请先重试"],
      [{ connection: "reconnecting" }, true, "实时连接中断，重连后可继续发送"],
      [{ connection: "closed" }, true, "实时连接已关闭，请先重新连接"],
      [{ sessionId: null, connection: "reconnecting" }, false, null],
      [{ sessionId: "", connection: "reconnecting" }, true, null],
    ] as const) {
      expect(composerDisabledState({ ...base, ...patch })).toEqual({
        inputDisabled,
        disabledReason,
      });
    }
    const compactBase: ManualCompactInput = {
      sessionId: "s1",
      modelConfigured: true,
      view: makeView(),
      loading: false,
      sending: false,
      compactBusy: false,
      cancelBusy: false,
    };
    for (const [patch, expected] of [
      [{}, null],
      [{ sessionId: null }, "当前没有会话"],
      [{ modelConfigured: false }, "模型未配置"],
      [{ view: null }, "会话尚未加载"],
      [{ sending: true }, "正在处理中"],
      [{ view: makeView({ status: "running" }) }, "运行或压缩中不可手动压缩"],
      [{ view: makeView({ busy: true }) }, "运行或压缩中不可手动压缩"],
      [{ view: makeView({ compactEnabled: false }) }, "自动压缩未启用"],
      [{ modelConfigured: false, view: makeView({ status: "running" }) }, "模型未配置"],
    ] as Array<[Partial<ManualCompactInput>, string | null]>) {
      expect(manualCompactDisabledReason({ ...compactBase, ...patch })).toBe(expected);
    }
  });
});
