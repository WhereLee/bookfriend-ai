import { useCallback, useEffect, useMemo, useReducer, useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";

import { api, ApiError, isAbortError, toApiError } from "@/api/client";
import type { ApprovalDecision, ServerStreamMessage, SessionView } from "@/api/types";
import { useToast } from "@/components/ui/Toast";
import { EVENT_REFRESH_MS, SSE_RECONNECT_BASE_MS, SSE_RECONNECT_MAX_MS } from "@/lib/constants";

import { eventEffects, parseStreamMessage } from "./stream";
import { initialThreadState, threadReducer, type ThreadState } from "./threadReducer";

export type ConnectionState = "idle" | "connecting" | "live" | "reconnecting" | "closed" | "error";

export interface ThreadController {
  state: ThreadState;
  connection: ConnectionState;
  retry: () => void;
  cancel: () => Promise<boolean>;
  resume: () => Promise<boolean>;
  compact: () => Promise<boolean>;
  killJob: (jobId: string) => Promise<boolean>;
  resolveApproval: (approvalId: string, decision: ApprovalDecision) => Promise<boolean>;
  approvalBusyIds: ReadonlySet<string>;
  cancelBusy: boolean;
  resumeBusy: boolean;
  compactBusy: boolean;
  jobBusyIds: ReadonlySet<string>;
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

function errorDetail(error: ApiError): string | undefined {
  const parts = [error.code, error.status === 0 ? "本地服务不可达" : `HTTP ${error.status}`];
  return parts.filter(Boolean).join(" · ");
}

export function useThread(sessionId: string | null): ThreadController {
  const [state, dispatch] = useReducer(threadReducer, initialThreadState);
  const [connection, setConnection] = useState<ConnectionState>("idle");
  const [reloadToken, setReloadToken] = useState(0);
  const [approvalBusyIds, setApprovalBusyIds] = useState<ReadonlySet<string>>(new Set());
  const [cancelBusy, setCancelBusy] = useState(false);
  const [resumeBusy, setResumeBusy] = useState(false);
  const [compactBusy, setCompactBusy] = useState(false);
  const [jobBusyIds, setJobBusyIds] = useState<ReadonlySet<string>>(new Set());
  const { push: pushToast } = useToast();
  const queryClient = useQueryClient();

  const sessionIdRef = useRef<string | null>(sessionId);
  const viewRef = useRef<SessionView | null>(state.view);
  const refreshTimer = useRef<number | null>(null);
  const refreshing = useRef(false);
  const refreshQueued = useRef(false);
  const sessionsTimer = useRef<number | null>(null);
  const epochRef = useRef(0);

  useEffect(() => {
    sessionIdRef.current = sessionId;
    viewRef.current = state.view;
  }, [sessionId, state.view]);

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
    if (refreshing.current) {
      refreshQueued.current = true;
      return;
    }
    refreshing.current = true;
    const epoch = epochRef.current;
    try {
      do {
        refreshQueued.current = false;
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
      } while (refreshQueued.current && sessionIdRef.current === id && epochRef.current === epoch);
    } finally {
      refreshing.current = false;
      refreshQueued.current = false;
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

  useEffect(() => {
    epochRef.current += 1;
    const epoch = epochRef.current;
    const session = sessionId;
    if (refreshTimer.current !== null) {
      window.clearTimeout(refreshTimer.current);
      refreshTimer.current = null;
    }
    refreshQueued.current = false;
    if (!session) {
      dispatch({ type: "reset" });
      // eslint-disable-next-line react-hooks/set-state-in-effect -- connection mirrors the externally owned EventSource
      setConnection("idle");
      return;
    }
    const activeSession = session;
    dispatch({ type: "loading" });
    setConnection("connecting");

    const controller = new AbortController();
    let stopped = false;
    let source: EventSource | null = null;
    let reconnectTimer: number | null = null;
    let attempt = 0;
    let lastFrameSeq = -1;

    function clearReconnectTimer() {
      if (reconnectTimer !== null) {
        window.clearTimeout(reconnectTimer);
        reconnectTimer = null;
      }
    }

    function handleFrame(message: ServerStreamMessage) {
      if (stopped) return;
      if (message.type === "snapshot") {
        lastFrameSeq = message.streamSeq ?? -1;
        dispatch({ type: "snapshot", view: message });
        setConnection("live");
        attempt = 0;
        invalidateSessions();
        return;
      }
      if (typeof message.seq === "number") {
        if (message.seq <= lastFrameSeq) return;
        lastFrameSeq = message.seq;
      }
      switch (message.type) {
        case "live": {
          if (message.sessionId !== activeSession) return;
          dispatch({ type: "live", delta: message.delta ?? {} });
          return;
        }
        case "event": {
          if (message.sessionId !== activeSession) return;
          const effects = eventEffects(message.event?.type ?? "");
          if (effects.clearLive) dispatch({ type: "clear_live" });
          if (effects.refresh) scheduleRefresh();
          return;
        }
        case "status": {
          if (message.sessionId !== activeSession) return;
          dispatch({ type: "status", status: message.status });
          invalidateSessions();
          scheduleRefresh(30);
          return;
        }
        case "approval": {
          if (message.sessionId !== activeSession) return;
          dispatch({ type: "approval", approval: message.approval });
          scheduleRefresh();
          return;
        }
        case "approval_resolved": {
          if (message.sessionId !== activeSession) return;
          dispatch({ type: "approval_resolved", approvalId: message.approvalId });
          scheduleRefresh(30);
          return;
        }
        case "job_event":
        case "subagent_event": {
          if (message.sessionId !== activeSession) return;
          scheduleRefresh(40);
          return;
        }
        case "error": {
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
            setConnection("reconnecting");
            reconnectTimer = window.setTimeout(connect, 250);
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
          if (source) {
            source.close();
            source = null;
          }
          clearReconnectTimer();
          setConnection("closed");
          return;
        }
        default:
          return;
      }
    }

    function connect() {
      if (stopped) return;
      setConnection(attempt === 0 ? "connecting" : "reconnecting");
      let current: EventSource;
      try {
        current = new EventSource(`/api/sessions/${encodeURIComponent(activeSession)}/events`);
      } catch {
        setConnection("error");
        return;
      }
      source = current;
      current.onopen = () => {
        if (stopped || source !== current) return;
        attempt = 0;
        setConnection("live");
      };
      current.onmessage = (event) => {
        if (stopped || source !== current) return;
        const message = parseStreamMessage(event.data);
        if (message) handleFrame(message);
      };
      current.onerror = () => {
        if (stopped || source !== current) return;
        current.close();
        if (source === current) source = null;
        setConnection("reconnecting");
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
        setConnection(apiError.code === "NETWORK_ERROR" ? "error" : "closed");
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
    if (!id || cancelBusy) return false;
    setCancelBusy(true);
    try {
      await api.cancel(id);
      scheduleRefresh(25);
      return true;
    } catch (error) {
      const apiError = toApiError(error);
      pushToast({
        tone: "error",
        title: "停止生成失败",
        message: apiError.message,
        detail: errorDetail(apiError),
      });
      scheduleRefresh(25);
      return false;
    } finally {
      setCancelBusy(false);
    }
  }, [cancelBusy, pushToast, scheduleRefresh]);

  const resume = useCallback(async (): Promise<boolean> => {
    const id = sessionIdRef.current;
    if (!id || resumeBusy) return false;
    setResumeBusy(true);
    try {
      const result = await api.resume(id);
      if (!result.resumed) {
        pushToast({
          tone: "info",
          message: "当前没有等待恢复的输入。",
          dedupeKey: "resume-noop",
        });
      }
      scheduleRefresh(25);
      return result.resumed;
    } catch (error) {
      const apiError = toApiError(error);
      pushToast({
        tone: "error",
        title: "恢复执行失败",
        message: apiError.message,
        detail: errorDetail(apiError),
      });
      scheduleRefresh(25);
      return false;
    } finally {
      setResumeBusy(false);
    }
  }, [pushToast, resumeBusy, scheduleRefresh]);

  const compact = useCallback(async (): Promise<boolean> => {
    const id = sessionIdRef.current;
    if (!id || compactBusy) return false;
    setCompactBusy(true);
    try {
      await api.compact(id);
      pushToast({
        tone: "success",
        message: "上下文压缩请求已完成。",
        dedupeKey: "compact-done",
      });
      scheduleRefresh(25);
      return true;
    } catch (error) {
      const apiError = toApiError(error);
      pushToast({
        tone: "error",
        title: "压缩失败",
        message: apiError.message,
        detail: errorDetail(apiError),
      });
      scheduleRefresh(25);
      return false;
    } finally {
      setCompactBusy(false);
    }
  }, [compactBusy, pushToast, scheduleRefresh]);

  const killJob = useCallback(
    async (jobId: string): Promise<boolean> => {
      const id = sessionIdRef.current;
      if (!id || jobBusyIds.has(jobId)) return false;
      setJobBusyIds((current) => withAdded(current, jobId));
      try {
        await api.killJob(id, jobId);
        pushToast({
          tone: "success",
          message: "已请求终止后台任务。",
          dedupeKey: `job-kill:${jobId}`,
        });
        scheduleRefresh(25);
        return true;
      } catch (error) {
        const apiError = toApiError(error);
        pushToast({
          tone: "error",
          title: "终止任务失败",
          message: apiError.message,
          detail: errorDetail(apiError),
        });
        scheduleRefresh(25);
        return false;
      } finally {
        setJobBusyIds((current) => withRemoved(current, jobId));
      }
    },
    [jobBusyIds, pushToast, scheduleRefresh],
  );

  const resolveApproval = useCallback(
    async (approvalId: string, decision: ApprovalDecision): Promise<boolean> => {
      const id = sessionIdRef.current;
      if (!id || approvalBusyIds.has(approvalId)) return false;
      const approval = viewRef.current?.pendingApprovals.find((item) => item.id === approvalId);
      setApprovalBusyIds((current) => withAdded(current, approvalId));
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
        dispatch({ type: "approval_resolved", approvalId });
        scheduleRefresh(25);
        return true;
      } catch (error) {
        const apiError = toApiError(error);
        dispatch({ type: "approval_resolved", approvalId });
        if (apiError.code === "APPROVAL_NOT_PENDING") {
          pushToast({
            tone: "warning",
            title: "审批已失效",
            message: "该审批已被处理或取消，已刷新当前会话状态。",
            dedupeKey: `approval-stale:${approvalId}`,
          });
          scheduleRefresh(20);
          return false;
        }
        pushToast({
          tone: "error",
          title: "提交审批失败",
          message: apiError.message,
          detail: errorDetail(apiError),
        });
        scheduleRefresh(20);
        return false;
      } finally {
        setApprovalBusyIds((current) => withRemoved(current, approvalId));
      }
    },
    [approvalBusyIds, pushToast, scheduleRefresh],
  );

  const controller = useMemo<ThreadController>(
    () => ({
      state,
      connection,
      retry,
      cancel,
      resume,
      compact,
      killJob,
      resolveApproval,
      approvalBusyIds,
      cancelBusy,
      resumeBusy,
      compactBusy,
      jobBusyIds,
    }),
    [
      state,
      connection,
      retry,
      cancel,
      resume,
      compact,
      killJob,
      resolveApproval,
      approvalBusyIds,
      cancelBusy,
      resumeBusy,
      compactBusy,
      jobBusyIds,
    ],
  );
  return controller;
}
