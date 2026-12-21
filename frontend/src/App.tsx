import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, RefreshCw } from "lucide-react";

import { api, toApiError } from "@/api/client";
import type { SessionMode } from "@/api/types";
import { listNovelBooks, type NovelBook } from "@/api/novel";
import { ConfirmDialog } from "@/components/ui/AlertDialog";
import { Button } from "@/components/ui/Button";
import { Spinner } from "@/components/ui/Spinner";
import { useToast } from "@/components/ui/Toast";
import { ApprovalTray } from "@/components/tool/ApprovalTray";
import { BookshelfPage } from "@/features/novel/BookshelfPage";
import { Inspector, type InspectorTab } from "@/features/runtime/Inspector";
import { SubagentDialog } from "@/features/runtime/SubagentDialog";
import { MobileSidebar, Sidebar } from "@/features/sessions/Sidebar";
import { Topbar } from "@/features/sessions/Topbar";
import { Composer } from "@/features/thread/Composer";
import { PendingInputsBar } from "@/features/thread/PendingInputsBar";
import { ResearchActivity } from "@/features/thread/ResearchActivity";
import { Thread } from "@/features/thread/Thread";
import { useThread } from "@/features/thread/useThread";
import { useDraft, type DraftController } from "@/hooks/useDraft";
import { useIsDesktop, useIsWide } from "@/hooks/useMediaQuery";
import { useTheme } from "@/hooks/useTheme";
import { copyText } from "@/lib/clipboard";
import { INSPECTOR_STORAGE_KEY } from "@/lib/constants";
import { readNovelBookFromUrl, writeNovelBookToUrl } from "@/lib/novel";
import {
  composerDisabledState,
  hasSessionActivity,
  manualCompactDisabledReason,
  sessionFlags,
  sessionModeOf,
} from "@/lib/sessionState";
import { draftKey, readBoolean, writeStorage } from "@/lib/storage";

interface DeleteTarget {
  id: string;
  title: string;
  running: boolean;
}

const DRAFT_SEND_KEY = "new";
const EMPTY_SEND_TARGETS: ReadonlySet<string> = new Set();
const EMPTY_BOOKS: NovelBook[] = [];
const NOVEL_WELCOME_SUGGESTIONS = [
  "这本书讲了什么？帮我理清主线",
  "主角的性格有哪些文本依据？",
  "结局为什么这样安排？",
] as const;

function addSendTarget(current: ReadonlySet<string>, target: string): ReadonlySet<string> {
  if (current.has(target)) return current;
  const next = new Set(current);
  next.add(target);
  return next;
}

function removeSendTarget(current: ReadonlySet<string>, target: string): ReadonlySet<string> {
  if (!current.has(target)) return current;
  const next = new Set(current);
  next.delete(target);
  return next;
}

function readHash(): string | null {
  if (typeof window === "undefined") return null;
  const raw = window.location.hash.replace(/^#\/?/, "");
  if (!raw) return null;
  try {
    return decodeURIComponent(raw);
  } catch {
    return raw;
  }
}

function writeHash(sessionId: string | null): void {
  if (typeof window === "undefined") return;
  if (!sessionId) {
    window.history.replaceState(null, "", `${window.location.pathname}${window.location.search}`);
    return;
  }
  window.history.replaceState(
    null,
    "",
    `${window.location.pathname}${window.location.search}#${encodeURIComponent(sessionId)}`,
  );
}

function focusComposer(delayMs = 0): void {
  const focus = () => {
    const input = document.getElementById("composer-input");
    if (input instanceof HTMLTextAreaElement) input.focus();
  };
  window.requestAnimationFrame(focus);
  if (delayMs > 0) window.setTimeout(focus, delayMs);
}

function BootScreen() {
  return (
    <div
      className="chat-canvas text-fg flex min-h-dvh flex-col items-center justify-center gap-4 px-6"
      role="status"
      aria-live="polite"
    >
      <div className="text-center">
        <div className="text-[15px] font-semibold tracking-[-0.01em]">Local Harness</div>
        <div className="text-fg-muted mt-1 text-xs">正在连接本地服务…</div>
      </div>
      <Spinner />
    </div>
  );
}

function BootError({ message, onRetry }: { message: string; onRetry: () => void }) {
  return (
    <div className="bg-canvas text-fg flex min-h-dvh items-center justify-center px-4 py-10">
      <div
        role="alert"
        className="border-danger/30 bg-surface w-full max-w-md rounded-xl border p-5 shadow-[var(--shadow-modal)]"
      >
        <AlertTriangle aria-hidden="true" className="text-danger size-5" />
        <h1 className="text-fg mt-3 text-[15px] font-semibold">无法连接本地服务</h1>
        <p className="text-fg-muted mt-1.5 text-sm leading-6 break-words">{message}</p>
        <p className="text-fg-subtle mt-2 text-xs leading-5">
          请确认本地服务仍在运行，且浏览器访问的是它正在监听的 loopback 地址与端口。
        </p>
        <Button variant="primary" size="sm" className="mt-4" onClick={onRetry}>
          <RefreshCw aria-hidden="true" className="size-3.5" />
          重试连接
        </Button>
      </div>
    </div>
  );
}

export function App() {
  const { theme, toggleTheme } = useTheme();
  const toast = useToast();
  const { push: pushToast } = toast;
  const queryClient = useQueryClient();
  const isDesktop = useIsDesktop();
  const isWide = useIsWide();

  const healthQuery = useQuery({
    queryKey: ["health"],
    queryFn: ({ signal }) => api.health(signal),
    staleTime: 30_000,
    retry: 1,
  });
  const sessionsQuery = useQuery({
    queryKey: ["sessions"],
    queryFn: ({ signal }) => api.listSessions(signal),
    staleTime: 3_000,
    retry: 1,
  });
  const booksQuery = useQuery({
    queryKey: ["novel-books"],
    queryFn: ({ signal }) => listNovelBooks(signal),
    staleTime: 3_000,
    retry: 1,
  });

  const [bookId, setBookId] = useState<string | null>(null);
  const [activeSessionId, setActiveSessionId] = useState<string | null>(null);
  const [draftMode, setDraftMode] = useState<SessionMode>("regular");
  const [routeReady, setRouteReady] = useState(false);
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const [inspectorOpen, setInspectorOpen] = useState(
    () =>
      (readBoolean(INSPECTOR_STORAGE_KEY) ?? false) &&
      typeof window !== "undefined" &&
      (window.matchMedia?.("(min-width: 1280px)").matches ?? false),
  );
  const [inspectorTab, setInspectorTab] = useState<InspectorTab>("overview");
  const [subagentTarget, setSubagentTarget] = useState<string | null>(null);
  const [deleteTarget, setDeleteTarget] = useState<DeleteTarget | null>(null);
  const [deleting, setDeleting] = useState(false);
  const [sendingTargets, setSendingTargets] = useState<ReadonlySet<string>>(EMPTY_SEND_TARGETS);
  const [pendingSend, setPendingSend] = useState<{
    sessionId: string;
    text: string;
  } | null>(null);
  const [scrollRequest, setScrollRequest] = useState(0);
  const activeSessionIdRef = useRef<string | null>(activeSessionId);
  const bookIdRef = useRef<string | null>(bookId);
  const pendingSourceDraftRef = useRef<DraftController | null>(null);
  const pendingSearchFocus = useRef(false);

  const books = booksQuery.data ?? EMPTY_BOOKS;
  const activeBook = bookId ? (books.find((book) => book.id === bookId) ?? null) : null;
  const sessions = useMemo(() => sessionsQuery.data ?? [], [sessionsQuery.data]);
  const bookSessions = useMemo(
    () => (bookId ? sessions.filter((session) => session.bookId === bookId) : []),
    [sessions, bookId],
  );
  const controller = useThread(activeSessionId);
  const view = controller.state.view;
  const draft = useDraft(activeSessionId ?? (bookId ? `novel-new:${bookId}` : "shelf"));
  const sending = sendingTargets.has(activeSessionId ?? DRAFT_SEND_KEY);
  const health = healthQuery.data ?? null;
  const healthError = healthQuery.isError ? toApiError(healthQuery.error).message : null;
  const healthLoading = healthQuery.isPending;
  const modelConfigured = health?.modelConfigured === true;
  const sessionsError =
    sessionsQuery.isError && !sessionsQuery.data ? toApiError(sessionsQuery.error).message : null;
  const activeSummary = sessions.find((session) => session.id === activeSessionId) ?? null;
  const activeMode: SessionMode = activeSessionId
    ? sessionModeOf(view ?? activeSummary)
    : draftMode;

  useEffect(() => {
    activeSessionIdRef.current = activeSessionId;
  }, [activeSessionId]);

  useEffect(() => {
    bookIdRef.current = bookId;
  }, [bookId]);

  const sessionActivity = hasSessionActivity(view);
  const previousSessionActivity = useRef(sessionActivity);
  useEffect(() => {
    if (previousSessionActivity.current && !sessionActivity) {
      void queryClient.invalidateQueries({ queryKey: ["sessions"] });
    }
    previousSessionActivity.current = sessionActivity;
  }, [queryClient, sessionActivity]);

  /* eslint-disable react-hooks/set-state-in-effect -- one-shot route initialization from the books/sessions queries */
  useEffect(() => {
    if (routeReady || !sessionsQuery.data || booksQuery.isPending) return;
    const urlBookId = readNovelBookFromUrl();
    if (urlBookId && !booksQuery.isError) {
      const book = (booksQuery.data ?? []).find((item) => item.id === urlBookId);
      if (book) {
        const fromHash = readHash();
        const matching = sessionsQuery.data.filter((session) => session.bookId === book.id);
        const target =
          fromHash && matching.some((session) => session.id === fromHash)
            ? fromHash
            : (matching[0]?.id ?? null);
        setBookId(book.id);
        setActiveSessionId(target);
        writeNovelBookToUrl(book.id);
        writeHash(target);
      } else {
        pushToast({
          tone: "warning",
          title: "未找到该小说",
          message: "链接指向的小说不存在，已返回书架。",
          dedupeKey: "missing-book-param",
        });
        writeNovelBookToUrl(null);
        writeHash(null);
        setBookId(null);
        setActiveSessionId(null);
      }
    } else {
      writeNovelBookToUrl(null);
      writeHash(null);
      setBookId(null);
      setActiveSessionId(null);
    }
    setRouteReady(true);
  }, [
    routeReady,
    sessionsQuery.data,
    booksQuery.data,
    booksQuery.isPending,
    booksQuery.isError,
    pushToast,
  ]);
  /* eslint-enable react-hooks/set-state-in-effect */

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- close the mobile sheet when the layout becomes desktop
    if (isDesktop) setSidebarOpen(false);
  }, [isDesktop]);

  useEffect(() => {
    writeStorage(INSPECTOR_STORAGE_KEY, String(inspectorOpen));
  }, [inspectorOpen]);

  useEffect(() => {
    document.title = activeBook ? `《${activeBook.title}》 · 书友` : "书友";
  }, [activeBook]);

  useEffect(() => {
    if (!pendingSend) return;
    const target = pendingSend;
    if (activeSessionId !== target.sessionId) return;
    let timeoutId: number | undefined;
    const send = () => {
      setPendingSend((current) => (current === target ? null : current));
      const sourceDraft = pendingSourceDraftRef.current;
      pendingSourceDraftRef.current = null;
      void (async () => {
        try {
          await api.sendMessage(target.sessionId, target.text);
          sourceDraft?.clear();
          void queryClient.invalidateQueries({ queryKey: ["sessions"] });
          if (activeSessionIdRef.current === target.sessionId) {
            setScrollRequest((current) => current + 1);
          }
        } catch (error) {
          const apiError = toApiError(error);
          // Restore only to the originating session's draft, never the currently viewed one.
          sourceDraft?.clear();
          writeStorage(draftKey(target.sessionId), target.text);
          pushToast({
            tone: "error",
            title: "发送消息失败",
            message: apiError.message,
            detail: [
              apiError.code,
              apiError.retryable ? "可重试" : "",
              apiError.status ? `HTTP ${apiError.status}` : "",
            ]
              .filter(Boolean)
              .join(" · "),
          });
          void queryClient.invalidateQueries({ queryKey: ["sessions"] });
        } finally {
          setSendingTargets((current) =>
            removeSendTarget(removeSendTarget(current, target.sessionId), DRAFT_SEND_KEY),
          );
        }
      })();
    };
    if (controller.connection === "live" && controller.state.view?.id === target.sessionId) {
      send();
    } else {
      timeoutId = window.setTimeout(send, 3000);
    }
    return () => {
      if (timeoutId !== undefined) window.clearTimeout(timeoutId);
    };
  }, [
    activeSessionId,
    controller.connection,
    controller.state.view?.id,
    pendingSend,
    pushToast,
    queryClient,
  ]);

  useEffect(() => {
    if (!pendingSend || activeSessionId === pendingSend.sessionId) return;
    // The user navigated away while the first message waited for its live handshake:
    // drop the pending send, keep the text on the created session's draft, and never
    // leave a timer that would send to the abandoned target later.
    /* eslint-disable react-hooks/set-state-in-effect -- navigation cleanup drops the abandoned first-message handshake */
    const target = pendingSend;
    const sourceDraft = pendingSourceDraftRef.current;
    pendingSourceDraftRef.current = null;
    setPendingSend((current) => (current === target ? null : current));
    sourceDraft?.clear();
    writeStorage(draftKey(target.sessionId), target.text);
    setSendingTargets((current) =>
      removeSendTarget(removeSendTarget(current, target.sessionId), DRAFT_SEND_KEY),
    );
    /* eslint-enable react-hooks/set-state-in-effect */
  }, [activeSessionId, pendingSend]);

  useEffect(() => {
    if (!routeReady) return;
    function handleHashChange() {
      if (!bookId) return;
      const id = readHash();
      if (!id) {
        setActiveSessionId(null);
        return;
      }
      const exists = (sessionsQuery.data ?? []).some(
        (session) => session.id === id && session.bookId === bookId,
      );
      if (!exists) {
        pushToast({
          tone: "warning",
          title: "未找到该会话",
          message: "链接指向的会话不存在或不属于当前小说。",
          dedupeKey: "missing-session-hash",
        });
        writeHash(activeSessionId);
        return;
      }
      setActiveSessionId(id);
      setSubagentTarget(null);
    }
    window.addEventListener("hashchange", handleHashChange);
    return () => window.removeEventListener("hashchange", handleHashChange);
  }, [routeReady, bookId, sessionsQuery.data, activeSessionId, pushToast]);

  useEffect(() => {
    function focusSessionSearch(): boolean {
      const search = document.getElementById("session-search");
      if (!(search instanceof HTMLInputElement)) return false;
      search.focus();
      search.select();
      return true;
    }

    function handleKeyDown(event: KeyboardEvent) {
      if (!bookIdRef.current) return;
      if (!(event.metaKey || event.ctrlKey) || event.key.toLowerCase() !== "k") return;
      event.preventDefault();
      // Do not pierce a modal dialog: only the mobile session drawer owns a search input.
      const dialog = document.querySelector<HTMLElement>('[role="dialog"], [role="alertdialog"]');
      if (dialog) {
        const search = document.getElementById("session-search");
        if (search instanceof HTMLInputElement && dialog.contains(search)) {
          search.focus();
          search.select();
        }
        return;
      }
      if (focusSessionSearch()) return;
      pendingSearchFocus.current = true;
      setSidebarOpen(true);
    }
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, []);

  useEffect(() => {
    if (!pendingSearchFocus.current) return;
    if (!sidebarOpen || isDesktop) {
      pendingSearchFocus.current = false;
      return;
    }
    const focus = () => {
      const search = document.getElementById("session-search");
      if (!(search instanceof HTMLInputElement)) return false;
      search.focus();
      search.select();
      pendingSearchFocus.current = false;
      return true;
    };
    if (focus()) return;
    const timeoutId = window.setTimeout(focus, 0);
    return () => window.clearTimeout(timeoutId);
  }, [isDesktop, sidebarOpen]);

  const openInspector = useCallback((tab?: InspectorTab) => {
    if (tab) setInspectorTab(tab);
    setInspectorOpen(true);
    setSidebarOpen(false);
  }, []);

  const openBook = useCallback(
    (book: NovelBook) => {
      const matching = (sessionsQuery.data ?? []).filter((session) => session.bookId === book.id);
      const target = matching[0]?.id ?? null;
      setBookId(book.id);
      setActiveSessionId(target);
      setDraftMode("regular");
      writeNovelBookToUrl(book.id);
      writeHash(target);
      setSubagentTarget(null);
      setSidebarOpen(false);
      setScrollRequest((current) => current + 1);
    },
    [sessionsQuery.data],
  );

  const returnToShelf = useCallback(() => {
    setBookId(null);
    setActiveSessionId(null);
    setDraftMode("regular");
    setSubagentTarget(null);
    setSidebarOpen(false);
    writeNovelBookToUrl(null);
    writeHash(null);
    void queryClient.invalidateQueries({ queryKey: ["sessions"] });
    void queryClient.invalidateQueries({ queryKey: ["novel-books"] });
  }, [queryClient]);

  const toggleInspector = useCallback(() => {
    setInspectorOpen((current) => !current);
  }, []);

  const handleSelectSession = useCallback((sessionId: string) => {
    setActiveSessionId(sessionId);
    writeHash(sessionId);
    setSubagentTarget(null);
    setSidebarOpen(false);
  }, []);

  const handleNewChat = useCallback(() => {
    setSidebarOpen(false);
    if (!bookIdRef.current) return;
    if (activeSessionId === null) {
      focusComposer(120);
      return;
    }
    setActiveSessionId(null);
    setDraftMode("regular");
    writeHash(null);
    setSubagentTarget(null);
    setScrollRequest((current) => current + 1);
    focusComposer(120);
  }, [activeSessionId]);

  const handleSuggestion = useCallback(
    (prompt: string) => {
      draft.setValue(prompt);
      focusComposer();
    },
    [draft],
  );

  const handleCopySessionId = useCallback(
    async (sessionId: string, label = "会话 ID") => {
      const ok = await copyText(sessionId);
      if (ok) {
        pushToast({
          tone: "success",
          message: `已复制${label}。`,
          dedupeKey: "copy-session-id",
        });
      } else {
        pushToast({
          tone: "error",
          message: "复制失败，请检查浏览器剪贴板权限。",
          dedupeKey: "copy-session-id-failed",
        });
      }
    },
    [pushToast],
  );

  const requestDelete = useCallback((target: DeleteTarget) => {
    setSidebarOpen(false);
    setDeleteTarget(target);
  }, []);

  const handleConfirmDelete = useCallback(async () => {
    if (!deleteTarget || deleting) return;
    setDeleting(true);
    try {
      await api.deleteSession(deleteTarget.id);
      const removedId = deleteTarget.id;
      setDeleteTarget(null);
      await queryClient.invalidateQueries({ queryKey: ["sessions"] });
      if (removedId === activeSessionId) {
        const remaining = (sessionsQuery.data ?? []).filter(
          (session) => session.id !== removedId && session.bookId === bookId,
        );
        const next = remaining[0] ?? null;
        setActiveSessionId(next?.id ?? null);
        writeHash(next?.id ?? null);
        setSubagentTarget(null);
        setScrollRequest((current) => current + 1);
      }
      pushToast({
        tone: "success",
        message: "会话已删除。",
        dedupeKey: `session-deleted:${removedId}`,
      });
    } catch (error) {
      const apiError = toApiError(error);
      pushToast({
        tone: "error",
        title: "删除会话失败",
        message: apiError.message,
        detail: [apiError.code, apiError.status ? `HTTP ${apiError.status}` : ""]
          .filter(Boolean)
          .join(" · "),
      });
    } finally {
      setDeleting(false);
    }
  }, [activeSessionId, bookId, deleteTarget, deleting, pushToast, queryClient, sessionsQuery.data]);

  const handleSend = useCallback(
    async (text: string) => {
      const trimmed = text.trim();
      if (!trimmed) return;
      if (!modelConfigured) return;
      const sourceDraft = draft;
      if (!activeSessionId) {
        const targetBookId = bookIdRef.current;
        if (!targetBookId) return;
        if (sendingTargets.has(DRAFT_SEND_KEY)) return;
        setSendingTargets((current) => addSendTarget(current, DRAFT_SEND_KEY));
        try {
          const created = await api.createSession("", {
            bookId: targetBookId,
            mode: draftMode,
          });
          if (activeSessionIdRef.current !== null || bookIdRef.current !== targetBookId) {
            // The user navigated away while the session was being created: keep the
            // text on the new session's draft instead of hijacking navigation or
            // leaving a pending send for the abandoned target.
            sourceDraft.clear();
            writeStorage(draftKey(created.id), trimmed);
            setSendingTargets((current) => removeSendTarget(current, DRAFT_SEND_KEY));
            void queryClient.invalidateQueries({ queryKey: ["sessions"] });
            return;
          }
          pendingSourceDraftRef.current = sourceDraft;
          setActiveSessionId(created.id);
          writeHash(created.id);
          setSubagentTarget(null);
          setPendingSend({ sessionId: created.id, text: trimmed });
          setSendingTargets((current) => {
            const next = removeSendTarget(current, DRAFT_SEND_KEY);
            return addSendTarget(next, created.id);
          });
          void queryClient.invalidateQueries({ queryKey: ["sessions"] });
        } catch (error) {
          const apiError = toApiError(error);
          setSendingTargets((current) => removeSendTarget(current, DRAFT_SEND_KEY));
          pushToast({
            tone: "error",
            title: "创建会话失败",
            message: apiError.message,
            detail: [
              apiError.code,
              apiError.retryable ? "可重试" : "",
              apiError.status ? `HTTP ${apiError.status}` : "",
            ]
              .filter(Boolean)
              .join(" · "),
          });
        }
        return;
      }
      if (
        controller.connection !== "live" ||
        controller.state.loading ||
        controller.state.loadError ||
        sendingTargets.has(activeSessionId)
      ) {
        return;
      }
      const targetSessionId = activeSessionId;
      setSendingTargets((current) => addSendTarget(current, targetSessionId));
      const wasRunning =
        controller.state.view?.status === "running" ||
        Boolean(controller.state.liveText) ||
        Boolean(controller.state.liveReasoning) ||
        controller.state.liveTools.length > 0;
      try {
        await api.sendMessage(targetSessionId, trimmed);
        sourceDraft.clear();
        if (wasRunning) {
          pushToast({
            tone: "info",
            message: "消息已加入队列，将在当前回合结束后处理。",
            dedupeKey: "queued-send",
          });
        }
        void queryClient.invalidateQueries({ queryKey: ["sessions"] });
        if (activeSessionIdRef.current === targetSessionId) {
          setScrollRequest((current) => current + 1);
        }
      } catch (error) {
        const apiError = toApiError(error);
        // Restore the failed text to the originating session's draft (storage key and
        // current UI only when that session is still the active one), never into B.
        sourceDraft.setValue(trimmed);
        pushToast({
          tone: "error",
          title: "发送消息失败",
          message: apiError.message,
          detail: [
            apiError.code,
            apiError.retryable ? "可重试" : "",
            apiError.status ? `HTTP ${apiError.status}` : "",
          ]
            .filter(Boolean)
            .join(" · "),
        });
        void queryClient.invalidateQueries({ queryKey: ["sessions"] });
      } finally {
        setSendingTargets((current) => removeSendTarget(current, targetSessionId));
      }
    },
    [
      activeSessionId,
      controller.connection,
      controller.state.liveText,
      controller.state.liveReasoning,
      controller.state.liveTools,
      controller.state.loadError,
      controller.state.loading,
      controller.state.view,
      draftMode,
      draft,
      modelConfigured,
      pushToast,
      queryClient,
      sendingTargets,
    ],
  );

  const retryBoot = useCallback(() => {
    void Promise.all([healthQuery.refetch(), sessionsQuery.refetch(), booksQuery.refetch()]);
  }, [booksQuery, healthQuery, sessionsQuery]);

  const retryHealth = useCallback(() => {
    void healthQuery.refetch();
  }, [healthQuery]);

  const refreshSessions = useCallback(() => {
    void sessionsQuery.refetch();
  }, [sessionsQuery]);

  if (sessionsQuery.isError && !sessionsQuery.data) {
    return <BootError message={toApiError(sessionsQuery.error).message} onRetry={retryBoot} />;
  }
  if (!routeReady || sessionsQuery.isPending || healthQuery.isPending || booksQuery.isPending) {
    return <BootScreen />;
  }

  if (!activeBook) {
    return (
      <BookshelfPage
        books={books}
        loading={booksQuery.isFetching}
        error={booksQuery.isError ? toApiError(booksQuery.error).message : null}
        onRetry={() => void booksQuery.refetch()}
        onRefreshBooks={() => booksQuery.refetch()}
        onOpenBook={openBook}
        theme={theme}
        onToggleTheme={toggleTheme}
      />
    );
  }

  const flags = sessionFlags(view, activeSessionId);
  const composerDisabled = composerDisabledState({
    modelConfigured,
    healthError,
    sending,
    pendingSend: pendingSend !== null && pendingSend.sessionId === activeSessionId,
    sessionId: activeSessionId,
    loading: controller.state.loading,
    loadError: Boolean(controller.state.loadError),
    connection: controller.connection,
  });
  const compactDisabledReason = manualCompactDisabledReason({
    sessionId: activeSessionId,
    modelConfigured,
    view,
    loading: controller.state.loading,
    sending,
    compactBusy: controller.compactBusy,
    cancelBusy: controller.cancelBusy,
  });

  const copySessionId = (sessionId: string) => {
    void handleCopySessionId(sessionId);
  };

  return (
    <>
      <div className="app-shell bg-canvas text-fg flex overflow-hidden">
        <a
          href="#conversation-region"
          onClick={(event) => {
            event.preventDefault();
            const main = document.getElementById("conversation-region");
            main?.focus();
            main?.scrollIntoView({ block: "start" });
          }}
          className="focus:bg-accent focus:text-accent-fg sr-only focus:not-sr-only focus:fixed focus:top-4 focus:left-4 focus:z-[100] focus:rounded-lg focus:px-3 focus:py-2 focus:text-[13px] focus:font-medium"
        >
          跳到对话内容
        </a>
        {isDesktop ? (
          <Sidebar
            brandTitle={activeBook.title}
            onBackToShelf={returnToShelf}
            sessions={bookSessions}
            sessionsLoading={sessionsQuery.isPending}
            sessionsError={sessionsError}
            activeSessionId={activeSessionId}
            health={health}
            healthLoading={healthLoading}
            healthError={healthError}
            theme={theme}
            onToggleTheme={toggleTheme}
            onNewChat={handleNewChat}
            onSelectSession={handleSelectSession}
            onDeleteSession={(session) =>
              requestDelete({
                id: session.id,
                title: session.title || "新对话",
                running: session.status === "running",
              })
            }
            onCopySessionId={(session) => copySessionId(session.id)}
            onOpenInspector={() => openInspector("overview")}
            onRefreshSessions={refreshSessions}
          />
        ) : null}
        {!isDesktop ? (
          <MobileSidebar
            open={sidebarOpen}
            onOpenChange={setSidebarOpen}
            brandTitle={activeBook.title}
            onBackToShelf={returnToShelf}
            sessions={bookSessions}
            sessionsLoading={sessionsQuery.isPending}
            sessionsError={sessionsError}
            activeSessionId={activeSessionId}
            health={health}
            healthLoading={healthLoading}
            healthError={healthError}
            theme={theme}
            onToggleTheme={toggleTheme}
            onNewChat={handleNewChat}
            onSelectSession={handleSelectSession}
            onDeleteSession={(session) =>
              requestDelete({
                id: session.id,
                title: session.title || "新对话",
                running: session.status === "running",
              })
            }
            onCopySessionId={(session) => copySessionId(session.id)}
            onOpenInspector={() => openInspector("overview")}
            onRefreshSessions={refreshSessions}
          />
        ) : null}

        <main
          id="conversation-region"
          tabIndex={-1}
          className="chat-column chat-canvas relative flex min-h-0 min-w-0 flex-1 flex-col focus:outline-none"
        >
          <Topbar
            sessionId={activeSessionId}
            view={view}
            mode={activeSessionId ? activeMode : undefined}
            sessionTitle={
              activeSummary?.title || (activeSessionId && !view ? "加载中…" : undefined)
            }
            health={health}
            healthError={healthError}
            connection={controller.connection}
            inspectorOpen={inspectorOpen}
            onOpenSidebar={() => setSidebarOpen(true)}
            onToggleInspector={toggleInspector}
            onCancel={() => {
              void controller.cancel();
            }}
            cancelBusy={controller.cancelBusy}
            onCompact={() => {
              void controller.compact();
            }}
            compactBusy={controller.compactBusy}
            compactDisabledReason={compactDisabledReason}
            onCopySessionId={() => {
              if (activeSessionId) copySessionId(activeSessionId);
            }}
            onDeleteSession={() => {
              if (!view) return;
              requestDelete({
                id: view.id,
                title: view.title || "新对话",
                running: view.status === "running" || view.busy,
              });
            }}
            onNewChat={handleNewChat}
          />
          <Thread
            key={`${activeBook.id}:${activeSessionId ?? "draft"}`}
            sessionId={activeSessionId}
            controller={controller}
            health={health}
            healthLoading={healthLoading}
            healthError={healthError}
            onRetryHealth={retryHealth}
            onSuggestion={handleSuggestion}
            onStartNewChat={handleNewChat}
            scrollRequest={scrollRequest}
            welcomeDescription={
              draftMode === "regular"
                ? `围绕《${activeBook.title}》提问，书友会边聊边翻原文，查到一处说一处。`
                : `把《${activeBook.title}》里需要跨章节对照的问题交给调研模式：多路查证后再梳理回答。`
            }
            welcomeSuggestions={NOVEL_WELCOME_SUGGESTIONS}
            draftMode={draftMode}
            onDraftModeChange={setDraftMode}
          />
          <ApprovalTray
            approvals={view?.pendingApprovals ?? []}
            presentations={view?.presentations ?? []}
            busyIds={controller.approvalBusyIds}
            onResolve={(approvalId, decision) => {
              void controller.resolveApproval(approvalId, decision);
            }}
          />
          <PendingInputsBar
            pendingInputs={flags.pendingInputs}
            needsResume={flags.needsResume}
            resumeBusy={controller.resumeBusy}
            onResume={() => {
              void controller.resume();
            }}
          />
          {activeMode === "research" ? (
            <ResearchActivity
              key={activeSessionId ?? "draft"}
              subagents={view?.subagents.subagents ?? []}
              onOpenSubagent={setSubagentTarget}
            />
          ) : null}
          <Composer
            value={draft.value}
            onChange={draft.setValue}
            onSend={(text) => {
              void handleSend(text);
            }}
            sending={sending}
            running={flags.running}
            researching={flags.researching}
            needsResume={flags.needsResume}
            approvalCount={flags.approvalCount}
            modelConfigured={modelConfigured}
            inputDisabled={composerDisabled.inputDisabled}
            disabledReason={composerDisabled.disabledReason}
          />
        </main>

        <Inspector
          open={inspectorOpen}
          isWide={isWide}
          view={view}
          mode={activeMode}
          health={health}
          healthLoading={healthLoading}
          healthError={healthError}
          onRetryHealth={retryHealth}
          connection={controller.connection}
          sessionId={activeSessionId}
          activeTab={inspectorTab}
          onTabChange={setInspectorTab}
          onClose={() => setInspectorOpen(false)}
          onOpenSubagent={(childId) => setSubagentTarget(childId)}
          onKillJob={controller.killJob}
          jobBusyIds={controller.jobBusyIds}
        />

        <SubagentDialog
          parentSessionId={activeMode === "research" ? activeSessionId : null}
          childId={subagentTarget}
          onClose={() => setSubagentTarget(null)}
        />

        <ConfirmDialog
          open={Boolean(deleteTarget)}
          onOpenChange={(open) => {
            if (!open && !deleting) setDeleteTarget(null);
          }}
          title="删除这个会话？"
          description={
            deleteTarget
              ? `${deleteTarget.running ? "该会话正在生成或压缩，删除前会先取消运行中的回合。" : ""}此操作会移除本机会话记录、相关子代理与任务，且不可恢复。`
              : ""
          }
          confirmLabel="删除会话"
          tone="danger"
          busy={deleting}
          onConfirm={() => {
            void handleConfirmDelete();
          }}
        />
      </div>
    </>
  );
}
