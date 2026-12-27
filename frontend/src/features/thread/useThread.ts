import { useCallback, useEffect, useMemo, useReducer, useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";

import { api, isAbortError, toApiError } from "@/api/client";
import type { ApprovalDecision, ServerStreamMessage, SessionView } from "@/api/types";
import { useToast } from "@/components/ui/Toast";
import { EVENT_REFRESH_MS, SSE_RECONNECT_BASE_MS, SSE_RECONNECT_MAX_MS } from "@/lib/constants";
import { errorDetail } from "@/lib/errorGuidance";

import { eventEffects, parseStreamMessage, subagentSummaryChanged } from "./stream";
import {
  initialThreadState,
  threadReducer,
  type ThreadAction,
  type ThreadState,
} from "./threadReducer";

export type ConnectionState = "idle" | "connecting" | "live" | "reconnecting" | "closed" | "error";

export interface ThreadController {
  state: ThreadState;
  connection: ConnectionState;
  retry: () => void;
  cancel: () => Promise<boolean>;
  resume: () => Promise<boolean>;
  retryTurn: () => Promise<boolean>;
  compact: () => Promise<boolean>;
  killJob: (jobId: string) => Promise<boolean>;
  resolveApproval: (approvalId: string, decision: ApprovalDecision) => Promise<boolean>;
  loadEarlier: () => Promise<boolean>;
  approvalBusyIds: ReadonlySet<string>;
  cancelBusy: boolean;
  resumeBusy: boolean;
  retryBusy: boolean;
  compactBusy: boolean;
  jobBusyIds: ReadonlySet<string>;
  loadingEarlier: boolean;
}

function withAdded(set: ReadonlySet<string>, value: string): Set<string> {
  const next = new Set(set);
  next.add(value);
  return next;
}

function withRemoved(set: ReadonlySet<string>, value: string): Set<string> {
  const next = new Set(set);
  next.delete(value);
  return next;
}

const EMPTY_BUSY_IDS: ReadonlySet<string> = new Set();
const EMPTY_BUSY_MAP: ReadonlyMap<string, ReadonlySet<string>> = new Map();

type BusyMap = ReadonlyMap<string, ReadonlySet<string>>;

function withSessionBusy(map: BusyMap, sessionId: string, value: string): BusyMap {
  const next = new Map(map);
  next.set(sessionId, withAdded(next.get(sessionId) ?? EMPTY_BUSY_IDS, value));
  return next;
}

function withoutSessionBusy(map: BusyMap, sessionId: string, value: string): BusyMap {
  const current = map.get(sessionId);
  if (!current || !current.has(value)) return map;
  const next = new Map(map);
  const updated = withRemoved(current, value);
  if (updated.size === 0) next.delete(sessionId);
  else next.set(sessionId, updated);
  return next;
}

interface ThreadOwnedState {
  sessionId: string | null;
  thread: ThreadState;
}

type ThreadOwnedAction = ThreadAction | { type: "switch_session"; sessionId: string | null };

const initialOwnedState: ThreadOwnedState = {
  sessionId: null,
  thread: initialThreadState,
};

function threadOwnerReducer(state: ThreadOwnedState, action: ThreadOwnedAction): ThreadOwnedState {
  if (action.type === "switch_session") {
    return {
      sessionId: action.sessionId,
      thread:
        action.sessionId === null ? initialThreadState : { ...initialThreadState, loading: true },
    };
  }
  return { ...state, thread: threadReducer(state.thread, action) };
}

interface RefreshScope {
  epoch: number;
  running: boolean;
  queued: boolean;
}

export function useThread(sessionId: string | null): ThreadController {
  const [owned, dispatch] = useReducer(threadOwnerReducer, initialOwnedState);
  const state = useMemo<ThreadState>(
    () =>
      owned.sessionId === sessionId
        ? owned.thread
        : sessionId === null
          ? initialThreadState
          : { ...initialThreadState, loading: true },
    [owned, sessionId],
  );
  const [rawConnection, setRawConnection] = useState<ConnectionState>("idle");
  const connection: ConnectionState =
    owned.sessionId === sessionId ? rawConnection : sessionId === null ? "idle" : "connecting";
  const [reloadToken, setReloadToken] = useState(0);
  const [approvalBusyBySession, setApprovalBusyBySession] = useState<BusyMap>(EMPTY_BUSY_MAP);
  const [cancelSessions, setCancelSessions] = useState<ReadonlySet<string>>(EMPTY_BUSY_IDS);
  const [resumeSessions, setResumeSessions] = useState<ReadonlySet<string>>(EMPTY_BUSY_IDS);
  const [retrySessions, setRetrySessions] = useState<ReadonlySet<string>>(EMPTY_BUSY_IDS);
  const [compactSessions, setCompactSessions] = useState<ReadonlySet<string>>(EMPTY_BUSY_IDS);
  const [jobBusyBySession, setJobBusyBySession] = useState<BusyMap>(EMPTY_BUSY_MAP);
  const { push: pushToast } = useToast();
  const queryClient = useQueryClient();

  const sessionIdRef = useRef<string | null>(sessionId);
  const viewRef = useRef<SessionView | null>(state.view);
  const stateRef = useRef<ThreadState>(state);
  const refreshTimer = useRef<number | null>(null);
  const refreshScopeRef = useRef<RefreshScope>({ epoch: 0, running: false, queued: false });
  const sessionsTimer = useRef<number | null>(null);
  const epochRef = useRef(0);

  useEffect(() => {
    sessionIdRef.current = sessionId;
    viewRef.current = state.view;
    stateRef.current = state;
  }, [sessionId, state]);

  const invalidateSessions = useCallback(() => {
    if (sessionsTimer.current !== null) return;
    sessionsTimer.current = window.setTimeout(() => {
      sessionsTimer.current = null;
      void queryClient.invalidateQueries({ queryKey: ["sessions"] });
    }, 450);
  }, [queryClient]);

  const performRefresh = useCallback(async () => {
    const id = sessionIdRef.current;
    if (!id) return;
    const scope = refreshScopeRef.current;
    if (scope.running) {
      scope.queued = true;
      return;
    }
    scope.running = true;
    const epoch = scope.epoch;
    try {
      do {
        scope.queued = false;
        try {
          const view = await api.getSession(id);
          if (sessionIdRef.current !== id || epochRef.current !== epoch) return;
          dispatch({ type: "refresh", view });
        } catch (error) {
          if (isAbortError(error)) return;
          const apiError = toApiError(error);
          if (sessionIdRef.current !== id || epochRef.current !== epoch) return;
          if (!viewRef.current) {
            dispatch({ type: "load_error", error: apiError });
          } else {
            pushToast({
              tone: "error",
              title: "会话状态刷新失败",
              message: apiError.message,
              detail: errorDetail(apiError),
              dedupeKey: "session-refresh-error",
            });
          }
          return;
        }
      } while (scope.queued && sessionIdRef.current === id && epochRef.current === epoch);
    } finally {
      scope.running = false;
      scope.queued = false;
    }
  }, [pushToast]);

  const scheduleRefresh = useCallback(
    (delay = EVENT_REFRESH_MS) => {
      if (refreshTimer.current !== null) window.clearTimeout(refreshTimer.current);
      refreshTimer.current = window.setTimeout(() => {
        refreshTimer.current = null;
        void performRefresh();
      }, delay);
    },
    [performRefresh],
  );

  const scheduleSessionRefresh = useCallback(
    (id: string, delay: number) => {
      if (sessionIdRef.current === id) scheduleRefresh(delay);
    },
    [scheduleRefresh],
  );

  useEffect(() => {
    epochRef.current += 1;
    const epoch = epochRef.current;
    refreshScopeRef.current = { epoch, running: false, queued: false };
    const session = sessionId;
    if (refreshTimer.current !== null) {
      window.clearTimeout(refreshTimer.current);
      refreshTimer.current = null;
    }
    if (!session) {
      dispatch({ type: "switch_session", sessionId: null });
      // eslint-disable-next-line react-hooks/set-state-in-effect -- connection mirrors the externally owned EventSource
      setRawConnection("idle");
      return;
    }
    const activeSession = session;
    dispatch({ type: "switch_session", sessionId });
    setRawConnection("connecting");

    const controller = new AbortController();
    let stopped = false;
    let source: EventSource | null = null;
    let reconnectTimer: number | null = null;
    let attempt = 0;

    function clearReconnectTimer() {
      if (reconnectTimer !== null) {
        window.clearTimeout(reconnectTimer);
        reconnectTimer = null;
      }
    }

    function handleFrame(message: ServerStreamMessage) {
      if (stopped) return;
      if (message.type === "snapshot") {
        dispatch({ type: "snapshot", view: message });
        setRawConnection("live");
        attempt = 0;
        invalidateSessions();
        return;
      }
      switch (message.type) {
        case "live": {
          if (message.sessionId !== activeSession) return;
          dispatch({ type: "live", seq: message.seq, delta: message.delta ?? {} });
          return;
        }
        case "event": {
          if (message.sessionId !== activeSession) return;
          const effects = eventEffects(message.event?.type ?? "");
          dispatch({ type: "event", seq: message.seq, clearLive: effects.clearLive });
          if (message.event?.type === "llm/fallback") {
            const rawData: unknown = message.event.data;
            const data =
              rawData && typeof rawData === "object" && !Array.isArray(rawData)
                ? (rawData as Record<string, unknown>)
                : {};
            const textOf = (value: unknown): string => (typeof value === "string" ? value : "");
            const rawFailure = data.failure;
            const failure =
              rawFailure && typeof rawFailure === "object" && !Array.isArray(rawFailure)
                ? (rawFailure as Record<string, unknown>)
                : {};
            const fromLabel = [textOf(data.fromProvider), textOf(data.fromModel)]
              .filter(Boolean)
              .join(" / ");
            const toLabel = [textOf(data.toProvider), textOf(data.toModel)]
              .filter(Boolean)
              .join(" / ");
            const kind = textOf(data.kind);
            pushToast({
              tone: "warning",
              title: kind === "circuit-skip" ? "模型线路熔断跳过" : "已切换备用模型",
              message:
                kind === "circuit-skip"
                  ? `${fromLabel || "当前模型"} 熔断冷却中，${toLabel ? `改为尝试 ${toLabel}` : "已跳过该线路"}。`
                  : `${fromLabel || "原模型"} 暂不可用，已切换到 ${toLabel || "备用模型"} 继续回复。`,
              detail: textOf(failure.code) || undefined,
              dedupeKey: `llm-fallback:${String(message.event.seq ?? message.seq ?? "frame")}`,
            });
          }
          if (effects.refresh) scheduleRefresh();
          return;
        }
        case "status": {
          if (message.sessionId !== activeSession) return;
          dispatch({ type: "status", seq: message.seq, status: message.status });
          invalidateSessions();
          scheduleRefresh(30);
          return;
        }
        case "approval": {
          if (message.sessionId !== activeSession) return;
          dispatch({ type: "approval", seq: message.seq, approval: message.approval });
          scheduleRefresh();
          return;
        }
        case "approval_resolved": {
          if (message.sessionId !== activeSession) return;
          dispatch({
            type: "approval_resolved",
            seq: message.seq,
            approvalId: message.approvalId,
          });
          scheduleRefresh(30);
          return;
        }
        case "job_event": {
          if (message.sessionId !== activeSession) return;
          if (typeof message.seq === "number") dispatch({ type: "frame", seq: message.seq });
          scheduleRefresh(40);
          return;
        }
        case "subagent_event": {
          if (message.sessionId !== activeSession) return;
          if (typeof message.seq === "number") dispatch({ type: "frame", seq: message.seq });
          if (typeof message.childId === "string" && message.childId) {
            void queryClient.invalidateQueries({
              queryKey: ["subagent", activeSession, message.childId],
            });
          }
          if (subagentSummaryChanged(message.eventTypes)) scheduleRefresh(40);
          return;
        }
        case "error": {
          if (typeof message.seq === "number") dispatch({ type: "frame", seq: message.seq });
          if (message.code === "SSE_OVERFLOW") {
            pushToast({
              tone: "warning",
              title: "实时流缓冲溢出",
              message: "正在重新连接并获取最新快照。",
              dedupeKey: "sse-overflow",
            });
            if (source) {
              source.close();
              source = null;
            }
            clearReconnectTimer();
            setRawConnection("reconnecting");
            reconnectTimer = window.setTimeout(connect, 250);
            return;
          }
          if (message.code === "CONTENT_REFUSED") {
            scheduleRefresh();
            return;
          }
          pushToast({
            tone: "error",
            title: "运行出错",
            message: message.message || "执行过程中发生错误。",
            detail: [message.code, message.retryable ? "可重试" : "不可自动重试"]
              .filter(Boolean)
              .join(" · "),
            dedupeKey: `stream-error:${message.code ?? "unknown"}`,
          });
          scheduleRefresh();
          return;
        }
        case "warning": {
          if (typeof message.seq === "number") dispatch({ type: "frame", seq: message.seq });
          pushToast({
            tone: "warning",
            title: "运行提示",
            message: message.message || "操作未完全成功，但会话继续。",
            detail: message.code,
            dedupeKey: `stream-warning:${message.code ?? "unknown"}`,
          });
          scheduleRefresh();
          return;
        }
        case "closed": {
          if (typeof message.seq === "number") dispatch({ type: "frame", seq: message.seq });
          if (source) {
            source.close();
            source = null;
          }
          clearReconnectTimer();
          setRawConnection("closed");
          return;
        }
        default:
          return;
      }
    }

    function connect() {
      if (stopped) return;
      setRawConnection(attempt === 0 ? "connecting" : "reconnecting");
      let current: EventSource;
      try {
        current = new EventSource(`/api/sessions/${encodeURIComponent(activeSession)}/events`);
      } catch {
        setRawConnection("error");
        return;
      }
      source = current;
      current.onopen = () => {
        if (stopped || source !== current) return;
        attempt = 0;
        setRawConnection("live");
      };
      current.onmessage = (event) => {
        if (stopped || source !== current) return;
        const message = parseStreamMessage(event.data);
        if (message) {
          handleFrame(message);
        } else {
          pushToast({
            tone: "warning",
            title: "实时流数据异常",
            message: "收到无法识别的实时帧，正在同步最新会话状态。",
            dedupeKey: "sse-invalid-frame",
          });
          scheduleRefresh();
        }
      };
      current.onerror = () => {
        if (stopped || source !== current) return;
        current.close();
        if (source === current) source = null;
        setRawConnection("reconnecting");
        clearReconnectTimer();
        const delay = Math.min(SSE_RECONNECT_BASE_MS * 2 ** attempt, SSE_RECONNECT_MAX_MS);
        attempt += 1;
        reconnectTimer = window.setTimeout(connect, delay);
      };
    }

    async function start() {
      try {
        const view = await api.getSession(activeSession, controller.signal);
        if (stopped || sessionIdRef.current !== activeSession || epochRef.current !== epoch) {
          return;
        }
        dispatch({ type: "initial", view });
        connect();
      } catch (error) {
        if (stopped || isAbortError(error)) return;
        const apiError = toApiError(error);
        dispatch({ type: "load_error", error: apiError });
        setRawConnection(apiError.code === "NETWORK_ERROR" ? "error" : "closed");
      }
    }

    void start();

    return () => {
      stopped = true;
      controller.abort();
      clearReconnectTimer();
      if (source) {
        source.close();
        source = null;
      }
      if (refreshTimer.current !== null) {
        window.clearTimeout(refreshTimer.current);
        refreshTimer.current = null;
      }
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sessionId, reloadToken]);

  useEffect(() => {
    return () => {
      if (sessionsTimer.current !== null) {
        window.clearTimeout(sessionsTimer.current);
        sessionsTimer.current = null;
      }
    };
  }, []);

  useEffect(() => {
    if (!sessionId) return;
    return () => {
      if (refreshTimer.current !== null) {
        window.clearTimeout(refreshTimer.current);
        refreshTimer.current = null;
      }
    };
  }, [sessionId]);

  const retry = useCallback(() => {
    setReloadToken((current) => current + 1);
  }, []);

  const cancel = useCallback(async (): Promise<boolean> => {
    const id = sessionIdRef.current;
    if (!id || cancelSessions.has(id)) return false;
    setCancelSessions((current) => withAdded(current, id));
    try {
      await api.cancel(id);
      scheduleSessionRefresh(id, 25);
      return true;
    } catch (error) {
      const apiError = toApiError(error);
      pushToast({
        tone: "error",
        title: "停止生成失败",
        message: apiError.message,
        detail: errorDetail(apiError),
      });
      scheduleSessionRefresh(id, 25);
      return false;
    } finally {
      setCancelSessions((current) => withRemoved(current, id));
    }
  }, [cancelSessions, pushToast, scheduleSessionRefresh]);

  const resume = useCallback(async (): Promise<boolean> => {
    const id = sessionIdRef.current;
    if (!id || resumeSessions.has(id)) return false;
    setResumeSessions((current) => withAdded(current, id));
    try {
      const result = await api.resume(id);
      if (!result.resumed) {
        pushToast({
          tone: "info",
          message: "当前没有等待恢复的输入。",
          dedupeKey: "resume-noop",
        });
      }
      scheduleSessionRefresh(id, 25);
      return result.resumed;
    } catch (error) {
      const apiError = toApiError(error);
      pushToast({
        tone: "error",
        title: "恢复执行失败",
        message: apiError.message,
        detail: errorDetail(apiError),
      });
      scheduleSessionRefresh(id, 25);
      return false;
    } finally {
      setResumeSessions((current) => withRemoved(current, id));
    }
  }, [pushToast, resumeSessions, scheduleSessionRefresh]);

  const retryTurn = useCallback(async (): Promise<boolean> => {
    const id = sessionIdRef.current;
    if (!id || retrySessions.has(id)) return false;
    setRetrySessions((current) => withAdded(current, id));
    try {
      const result = await api.retryLastTurn(id);
      scheduleSessionRefresh(id, 25);
      return result.accepted;
    } catch (error) {
      const apiError = toApiError(error);
      pushToast({
        tone: "error",
        title: "重试失败",
        message: apiError.message,
        detail: errorDetail(apiError),
      });
      scheduleSessionRefresh(id, 25);
      return false;
    } finally {
      setRetrySessions((current) => withRemoved(current, id));
    }
  }, [pushToast, retrySessions, scheduleSessionRefresh]);

  const compact = useCallback(async (): Promise<boolean> => {
    const id = sessionIdRef.current;
    if (!id || compactSessions.has(id)) return false;
    setCompactSessions((current) => withAdded(current, id));
    try {
      await api.compact(id);
      pushToast({
        tone: "success",
        message: "上下文压缩请求已完成。",
        dedupeKey: "compact-done",
      });
      scheduleSessionRefresh(id, 25);
      return true;
    } catch (error) {
      const apiError = toApiError(error);
      pushToast({
        tone: "error",
        title: "压缩失败",
        message: apiError.message,
        detail: errorDetail(apiError),
      });
      scheduleSessionRefresh(id, 25);
      return false;
    } finally {
      setCompactSessions((current) => withRemoved(current, id));
    }
  }, [compactSessions, pushToast, scheduleSessionRefresh]);

  const killJob = useCallback(
    async (jobId: string): Promise<boolean> => {
      const id = sessionIdRef.current;
      if (!id || (jobBusyBySession.get(id)?.has(jobId) ?? false)) return false;
      setJobBusyBySession((current) => withSessionBusy(current, id, jobId));
      try {
        await api.killJob(id, jobId);
        pushToast({
          tone: "success",
          message: "已请求终止后台任务。",
          dedupeKey: `job-kill:${jobId}`,
        });
        scheduleSessionRefresh(id, 25);
        return true;
      } catch (error) {
        const apiError = toApiError(error);
        pushToast({
          tone: "error",
          title: "终止任务失败",
          message: apiError.message,
          detail: errorDetail(apiError),
        });
        scheduleSessionRefresh(id, 25);
        return false;
      } finally {
        setJobBusyBySession((current) => withoutSessionBusy(current, id, jobId));
      }
    },
    [jobBusyBySession, pushToast, scheduleSessionRefresh],
  );

  const resolveApproval = useCallback(
    async (approvalId: string, decision: ApprovalDecision): Promise<boolean> => {
      const id = sessionIdRef.current;
      if (!id || (approvalBusyBySession.get(id)?.has(approvalId) ?? false)) return false;
      const approval = viewRef.current?.pendingApprovals.find((item) => item.id === approvalId);
      setApprovalBusyBySession((current) => withSessionBusy(current, id, approvalId));
      try {
        const result = await api.resolveApproval(id, approvalId, decision);
        const label = approval?.toolName || "工具调用";
        if (result.outcome === "rejected") {
          pushToast({
            tone: "info",
            message: `已拒绝 ${label}；模型会收到拒绝结果并继续。`,
            dedupeKey: `approval:${approvalId}`,
          });
        } else {
          pushToast({
            tone: "success",
            message: `已允许 ${label} 执行一次。`,
            dedupeKey: `approval:${approvalId}`,
          });
        }
        if (sessionIdRef.current === id) dispatch({ type: "approval_resolved", approvalId });
        scheduleSessionRefresh(id, 25);
        return true;
      } catch (error) {
        const apiError = toApiError(error);
        if (apiError.code === "APPROVAL_NOT_PENDING") {
          if (sessionIdRef.current === id) dispatch({ type: "approval_resolved", approvalId });
          pushToast({
            tone: "warning",
            title: "审批已失效",
            message: "该审批已被处理或取消，已刷新当前会话状态。",
            dedupeKey: `approval-stale:${approvalId}`,
          });
          scheduleSessionRefresh(id, 20);
          return false;
        }
        pushToast({
          tone: "error",
          title: "提交审批失败",
          message: apiError.message,
          detail: errorDetail(apiError),
        });
        return false;
      } finally {
        setApprovalBusyBySession((current) => withoutSessionBusy(current, id, approvalId));
      }
    },
    [approvalBusyBySession, pushToast, scheduleSessionRefresh],
  );

  const loadEarlier = useCallback(async (): Promise<boolean> => {
    const id = sessionIdRef.current;
    const current = stateRef.current;
    const before = current.earlierBefore;
    if (!id || current.loadingEarlier || !current.earlierHasMore || before === null) return false;
    const epoch = epochRef.current;
    dispatch({ type: "earlier_start" });
    try {
      const page = await api.getSessionMessages(id, before);
      if (sessionIdRef.current !== id || epochRef.current !== epoch) return false;
      if (page.cursorStale) {
        try {
          const freshView = await api.getSession(id);
          if (sessionIdRef.current !== id || epochRef.current !== epoch) return false;
          dispatch({ type: "snapshot", view: freshView });
          pushToast({
            tone: "info",
            message: "会话历史已压缩更新，已同步最新窗口。",
            dedupeKey: "history-cursor-stale",
          });
          return true;
        } catch (error) {
          if (isAbortError(error)) {
            if (sessionIdRef.current === id && epochRef.current === epoch) {
              dispatch({ type: "earlier_error" });
            }
            return false;
          }
          const apiError = toApiError(error);
          if (sessionIdRef.current !== id || epochRef.current !== epoch) return false;
          dispatch({ type: "earlier_error" });
          pushToast({
            tone: "error",
            title: "同步最新会话失败",
            message: apiError.message,
            detail: errorDetail(apiError),
            dedupeKey: "history-cursor-stale-error",
          });
          return false;
        }
      }
      dispatch({ type: "earlier", page });
      return true;
    } catch (error) {
      if (isAbortError(error)) {
        if (sessionIdRef.current === id && epochRef.current === epoch) {
          dispatch({ type: "earlier_error" });
        }
        return false;
      }
      const apiError = toApiError(error);
      if (sessionIdRef.current !== id || epochRef.current !== epoch) return false;
      dispatch({ type: "earlier_error" });
      pushToast({
        tone: "error",
        title: "加载更早消息失败",
        message: apiError.message,
        detail: errorDetail(apiError),
        dedupeKey: "earlier-messages-error",
      });
      return false;
    }
  }, [pushToast]);

  const cancelBusy = sessionId !== null && cancelSessions.has(sessionId);
  const resumeBusy = sessionId !== null && resumeSessions.has(sessionId);
  const retryBusy = sessionId !== null && retrySessions.has(sessionId);
  const compactBusy = sessionId !== null && compactSessions.has(sessionId);
  const jobBusyIds =
    sessionId !== null ? (jobBusyBySession.get(sessionId) ?? EMPTY_BUSY_IDS) : EMPTY_BUSY_IDS;
  const approvalBusyIds =
    sessionId !== null ? (approvalBusyBySession.get(sessionId) ?? EMPTY_BUSY_IDS) : EMPTY_BUSY_IDS;

  const controller = useMemo<ThreadController>(
    () => ({
      state,
      connection,
      retry,
      cancel,
      resume,
      retryTurn,
      compact,
      killJob,
      resolveApproval,
      loadEarlier,
      approvalBusyIds,
      cancelBusy,
      resumeBusy,
      retryBusy,
      compactBusy,
      jobBusyIds,
      loadingEarlier: state.loadingEarlier,
    }),
    [
      state,
      connection,
      retry,
      cancel,
      resume,
      retryTurn,
      compact,
      killJob,
      resolveApproval,
      loadEarlier,
      approvalBusyIds,
      cancelBusy,
      resumeBusy,
      retryBusy,
      compactBusy,
      jobBusyIds,
    ],
  );
  return controller;
}
