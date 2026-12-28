import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, ChevronRight, History, Moon, Plus, RefreshCw, Sun } from "lucide-react";

import { api, toApiError } from "@/api/client";
import { listNovelBooks } from "@/api/novel";
import type { ModelRouteInfo, SessionSummary, SessionView } from "@/api/types";
import { Button } from "@/components/ui/Button";
import { IconButton } from "@/components/ui/IconButton";
import { Spinner } from "@/components/ui/Spinner";
import { useToast } from "@/components/ui/Toast";
import { useThread } from "@/features/thread/useThread";
import { BootError, BootScreen } from "@/features/workspace/BootScreen";
import { Workspace } from "@/features/workspace/Workspace";
import { useDraft } from "@/hooks/useDraft";
import { useTheme } from "@/hooks/useTheme";
import { errorDetail } from "@/lib/errorGuidance";
import { formatSessionTime } from "@/lib/format";
import { draftKey, readStorage } from "@/lib/storage";

import {
  MEMORY_ADMIN_AGENT_KIND,
  MEMORY_ADMIN_BACK_TO_SHELF_LABEL,
  MEMORY_ADMIN_DOCUMENT_TITLE,
  MEMORY_ADMIN_LANDING_DESCRIPTION,
  MEMORY_ADMIN_SCOPE_ARIA_LABEL,
  MEMORY_ADMIN_SCOPE_USER_LABEL,
  MEMORY_ADMIN_SCOPE_USER_VALUE,
  MEMORY_ADMIN_STATUS_ERROR_TITLE,
  MEMORY_ADMIN_TOOL_LABELS,
  MEMORY_ADMIN_UNAVAILABLE_MESSAGE,
  MEMORY_ADMIN_UNAVAILABLE_TITLE,
  MEMORY_ADMIN_WELCOME_DESCRIPTION,
  MEMORY_ADMIN_WELCOME_SUGGESTIONS,
  memoryAdminBookIdFromScopeValue,
  memoryAdminBookScopeLabel,
  memoryAdminBookScopeValue,
  memoryAdminScopeHintLabel,
} from "./memoryAdminConfig";

type AdminSessionSummary = SessionSummary & { bookId?: string | null };
type AdminSessionView = SessionView & { bookId?: string | null };

const MEMORY_ADMIN_BOOKS_QUERY_KEY = ["novel-books"] as const;
const MEMORY_ADMIN_STATUS_QUERY_KEY = ["memory-status"] as const;
const EMPTY_SESSIONS: AdminSessionSummary[] = [];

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

function isAdminSession(session: SessionSummary): boolean {
  return session.agentKind === MEMORY_ADMIN_AGENT_KIND;
}

function draftHoldsText(sessionId: string, text: string): boolean {
  const stored = readStorage(draftKey(sessionId));
  return stored !== null && stored.trim() === text;
}

function focusComposer(): void {
  window.requestAnimationFrame(() => {
    const input = document.getElementById("composer-input");
    if (input instanceof HTMLTextAreaElement && !input.disabled) input.focus();
  });
}

function goToShelf(): void {
  window.location.assign("/");
}

function MemoryAdminUnavailableScreen({
  theme,
  onToggleTheme,
  title,
  message,
  detail,
  onRetry,
}: {
  theme: "dark" | "light";
  onToggleTheme: () => void;
  title: string;
  message: string;
  detail?: string | null;
  onRetry?: () => void;
}) {
  return (
    <div
      data-testid="memory-admin-unavailable"
      className="bg-canvas text-fg flex min-h-dvh flex-col"
    >
      <header className="border-line border-b">
        <div className="mx-auto flex min-h-[56px] w-full max-w-[920px] items-center gap-1.5 px-4 py-2 sm:gap-2 sm:px-8">
          <div className="flex min-w-0 flex-1 items-center gap-2 px-1">
            <History aria-hidden="true" className="text-fg-muted size-4 shrink-0" />
            <span className="text-fg truncate text-[14px] font-semibold tracking-[-0.01em]">
              记忆管理员
            </span>
          </div>
          <IconButton
            label={theme === "dark" ? "切换到浅色主题" : "切换到深色主题"}
            tooltip={theme === "dark" ? "切换到浅色主题" : "切换到深色主题"}
            size="icon-sm"
            variant="ghost"
            onClick={onToggleTheme}
          >
            {theme === "dark" ? (
              <Sun aria-hidden="true" className="size-4" />
            ) : (
              <Moon aria-hidden="true" className="size-4" />
            )}
          </IconButton>
        </div>
      </header>
      <main
        id="memory-admin-main"
        tabIndex={-1}
        className="mx-auto flex w-full max-w-[920px] min-w-0 flex-1 items-center px-4 py-10 focus:outline-none sm:px-8"
      >
        <div className="max-w-[520px]">
          <div className="flex items-start gap-2">
            <AlertTriangle aria-hidden="true" className="text-warning mt-1 size-4 shrink-0" />
            <div className="min-w-0">
              <h1 className="text-fg text-[17px] font-semibold tracking-[-0.01em]">{title}</h1>
              <p className="text-fg-muted mt-2 text-[13px] leading-6 break-words">{message}</p>
              {detail ? (
                <p className="text-fg-subtle mt-1.5 text-xs leading-5 break-words">{detail}</p>
              ) : null}
            </div>
          </div>
          <div className="mt-5 flex flex-wrap items-center gap-2">
            {onRetry ? (
              <Button variant="primary" size="md" onClick={onRetry} className="gap-1.5">
                <RefreshCw aria-hidden="true" className="size-3.5" />
                重试
              </Button>
            ) : null}
            <Button variant="secondary" size="md" onClick={goToShelf}>
              返回书架
            </Button>
          </div>
        </div>
      </main>
    </div>
  );
}

export function MemoryAdminApp() {
  const { theme, toggleTheme } = useTheme();
  const { push: pushToast } = useToast();
  const queryClient = useQueryClient();

  const healthQuery = useQuery({
    queryKey: ["health"],
    queryFn: ({ signal }) => api.health(signal),
    staleTime: 30_000,
    retry: 1,
  });
  const memoryStatusQuery = useQuery({
    queryKey: MEMORY_ADMIN_STATUS_QUERY_KEY,
    queryFn: ({ signal }) => api.memoryStatus(signal),
    staleTime: 10_000,
    retry: false,
  });
  const sessionsQuery = useQuery({
    queryKey: ["sessions"],
    queryFn: ({ signal }) => api.listSessions(signal),
    staleTime: 3_000,
    retry: 1,
  });
  const booksQuery = useQuery({
    queryKey: MEMORY_ADMIN_BOOKS_QUERY_KEY,
    queryFn: ({ signal }) => listNovelBooks(signal),
    staleTime: 3_000,
    retry: 1,
  });

  const [activeSessionId, setActiveSessionId] = useState<string | null>(null);
  const [routeReady, setRouteReady] = useState(false);
  const [scopeSelection, setScopeSelection] = useState<string>(MEMORY_ADMIN_SCOPE_USER_VALUE);
  const [creating, setCreating] = useState(false);
  const [localSummary, setLocalSummary] = useState<AdminSessionSummary | null>(null);
  const [sending, setSending] = useState(false);
  const [scrollRequest, setScrollRequest] = useState(0);
  const [modelSwitchBusy, setModelSwitchBusy] = useState(false);
  const activeSessionIdRef = useRef<string | null>(activeSessionId);

  const controller = useThread(activeSessionId);
  const draft = useDraft(activeSessionId ?? "memory-admin-new");

  const adminSessions = useMemo(() => {
    const fromList = (
      (sessionsQuery.data?.sessions ?? EMPTY_SESSIONS) as AdminSessionSummary[]
    ).filter(isAdminSession);
    if (!localSummary) return fromList;
    if (fromList.some((session) => session.id === localSummary.id)) return fromList;
    return [localSummary, ...fromList];
  }, [localSummary, sessionsQuery.data]);

  const books = useMemo(() => booksQuery.data?.books ?? [], [booksQuery.data]);
  const sessionErrors = sessionsQuery.data?.errors ?? [];

  const activeSummary = useMemo(
    () => adminSessions.find((session) => session.id === activeSessionId) ?? null,
    [activeSessionId, adminSessions],
  );
  const activeView =
    controller.state.view && controller.state.view.id === activeSessionId
      ? (controller.state.view as AdminSessionView)
      : null;
  const activeBookId = useMemo(() => {
    if (activeSummary) {
      if (activeSummary.memoryScope === "user") return null;
      return activeSummary.bookId ?? null;
    }
    if (activeView) {
      if (activeView.memoryScope === "user") return null;
      return activeView.bookId ?? null;
    }
    return null;
  }, [activeSummary, activeView]);
  const activeBookTitle = useMemo(() => {
    if (!activeBookId) return null;
    const book = books.find((item) => item.id === activeBookId);
    return book?.title || activeBookId;
  }, [activeBookId, books]);

  useEffect(() => {
    document.title = MEMORY_ADMIN_DOCUMENT_TITLE;
  }, []);

  useEffect(() => {
    activeSessionIdRef.current = activeSessionId;
  }, [activeSessionId]);

  const health = healthQuery.data ?? null;
  const healthError = healthQuery.isError ? toApiError(healthQuery.error).message : null;
  const healthLoading = healthQuery.isPending;
  const modelConfigured = health?.modelConfigured === true;
  const sessionsError =
    sessionsQuery.isError && !sessionsQuery.data ? toApiError(sessionsQuery.error).message : null;

  const refreshSessions = useCallback(() => {
    void sessionsQuery.refetch();
  }, [sessionsQuery]);

  const retryHealth = useCallback(() => {
    void healthQuery.refetch();
  }, [healthQuery]);

  const retryBoot = useCallback(() => {
    void Promise.all([
      healthQuery.refetch(),
      sessionsQuery.refetch(),
      booksQuery.refetch(),
      memoryStatusQuery.refetch(),
    ]);
  }, [booksQuery, healthQuery, memoryStatusQuery, sessionsQuery]);

  const retryStatus = useCallback(() => {
    void memoryStatusQuery.refetch();
  }, [memoryStatusQuery]);

  /* eslint-disable react-hooks/set-state-in-effect -- one-shot route initialization from the sessions query */
  useEffect(() => {
    if (routeReady || !sessionsQuery.data) return;
    const adminList = ((sessionsQuery.data.sessions ?? []) as AdminSessionSummary[]).filter(
      isAdminSession,
    );
    const hashId = readHash();
    if (hashId) {
      const matched =
        adminList.find((session) => session.id === hashId) ??
        (localSummary && localSummary.id === hashId ? localSummary : null);
      if (matched) {
        setActiveSessionId(matched.id);
      } else {
        writeHash(null);
      }
    }
    setRouteReady(true);
  }, [localSummary, routeReady, sessionsQuery.data]);
  /* eslint-enable react-hooks/set-state-in-effect */

  useEffect(() => {
    if (!routeReady) return;
    function handleHashChange() {
      const id = readHash();
      if (!id) {
        setActiveSessionId(null);
        return;
      }
      const matched = adminSessions.find((session) => session.id === id);
      if (!matched) {
        pushToast({
          tone: "warning",
          title: "未找到该会话",
          message: "链接指向的记忆对话不存在，已回到记忆管理员。",
          dedupeKey: "memory-admin-missing-session-hash",
        });
        writeHash(activeSessionIdRef.current);
        return;
      }
      setActiveSessionId(matched.id);
      setScrollRequest((current) => current + 1);
    }
    window.addEventListener("hashchange", handleHashChange);
    return () => window.removeEventListener("hashchange", handleHashChange);
  }, [adminSessions, pushToast, routeReady]);

  const handleStartNew = useCallback(async () => {
    if (creating) return;
    setCreating(true);
    try {
      const bookId = memoryAdminBookIdFromScopeValue(scopeSelection);
      const metadata: Record<string, unknown> = bookId
        ? { agentKind: MEMORY_ADMIN_AGENT_KIND, bookId }
        : { agentKind: MEMORY_ADMIN_AGENT_KIND };
      const created = await api.createSession("", { metadata });
      const createdView = created as AdminSessionView;
      const summary: AdminSessionSummary = {
        id: createdView.id,
        title: createdView.title || "",
        createdAt: createdView.createdAt,
        updatedAt: createdView.updatedAt,
        eventCount: createdView.eventCount ?? 0,
        status: createdView.status ?? "idle",
        needsResume: createdView.needsResume ?? false,
        agentKind: createdView.agentKind ?? MEMORY_ADMIN_AGENT_KIND,
        memoryScope: createdView.memoryScope ?? (bookId ? "book" : "user"),
        bookId: createdView.bookId ?? bookId ?? null,
      };
      setLocalSummary(summary);
      setActiveSessionId(createdView.id);
      writeHash(createdView.id);
      setScrollRequest((current) => current + 1);
      void queryClient.invalidateQueries({ queryKey: ["sessions"] });
    } catch (error) {
      const apiError = toApiError(error);
      pushToast({
        tone: "error",
        title: "创建记忆对话失败",
        message: apiError.message,
        detail: errorDetail(apiError),
      });
    } finally {
      setCreating(false);
    }
  }, [creating, pushToast, queryClient, scopeSelection]);

  const openSession = useCallback((session: AdminSessionSummary) => {
    setActiveSessionId(session.id);
    writeHash(session.id);
    setScrollRequest((current) => current + 1);
  }, []);

  const handleSelectSession = useCallback((sessionId: string) => {
    setActiveSessionId(sessionId);
    writeHash(sessionId);
    setScrollRequest((current) => current + 1);
  }, []);

  const handleNewChat = useCallback(() => {
    setActiveSessionId(null);
    writeHash(null);
    setScrollRequest((current) => current + 1);
  }, []);

  const handleActiveSessionRemoved = useCallback(
    (removedId: string, nextSessionId: string | null) => {
      setLocalSummary((current) => (current && current.id === removedId ? null : current));
      setActiveSessionId(nextSessionId);
      writeHash(nextSessionId);
      setScrollRequest((current) => current + 1);
    },
    [],
  );

  const handleSuggestion = useCallback(
    (prompt: string) => {
      draft.setValue(prompt);
      focusComposer();
    },
    [draft],
  );

  const handleSend = useCallback(
    async (text: string) => {
      const trimmed = text.trim();
      const sessionId = activeSessionId;
      if (!trimmed || !sessionId) return;
      if (!modelConfigured || sending) return;
      if (controller.connection !== "live" || controller.state.loading) return;
      if (controller.state.loadError) return;
      const sourceDraft = draft;
      setSending(true);
      try {
        await api.sendMessage(sessionId, trimmed);
        if (draftHoldsText(sessionId, trimmed)) sourceDraft.clear();
        void queryClient.invalidateQueries({ queryKey: ["sessions"] });
        if (activeSessionIdRef.current === sessionId) {
          setScrollRequest((current) => current + 1);
        }
      } catch (error) {
        const apiError = toApiError(error);
        pushToast({
          tone: "error",
          title: "发送消息失败",
          message: apiError.message,
          detail: errorDetail(apiError),
        });
        void queryClient.invalidateQueries({ queryKey: ["sessions"] });
      } finally {
        setSending(false);
      }
    },
    [
      activeSessionId,
      controller.connection,
      controller.state.loadError,
      controller.state.loading,
      draft,
      modelConfigured,
      pushToast,
      queryClient,
      sending,
    ],
  );

  const handleSelectModel = useCallback(
    async (route: ModelRouteInfo) => {
      if (modelSwitchBusy) return;
      setModelSwitchBusy(true);
      try {
        const updated = await api.selectModel(route);
        queryClient.setQueryData(["health"], updated);
        pushToast({
          tone: "success",
          message: `已切换到 ${route.provider} / ${route.model}。`,
          dedupeKey: "model-switched",
        });
      } catch (error) {
        const apiError = toApiError(error);
        pushToast({
          tone: "error",
          title: "切换模型失败",
          message: apiError.message,
          detail: errorDetail(apiError),
        });
      } finally {
        setModelSwitchBusy(false);
      }
    },
    [modelSwitchBusy, pushToast, queryClient],
  );

  if (memoryStatusQuery.isPending) {
    return <BootScreen />;
  }

  if (memoryStatusQuery.isError) {
    const statusError = toApiError(memoryStatusQuery.error);
    return (
      <MemoryAdminUnavailableScreen
        theme={theme}
        onToggleTheme={toggleTheme}
        title={MEMORY_ADMIN_STATUS_ERROR_TITLE}
        message={`无法确认记忆系统状态：${statusError.message}。请稍后重试。`}
        detail={statusError.code ? `错误码：${statusError.code}` : null}
        onRetry={retryStatus}
      />
    );
  }

  if (memoryStatusQuery.data?.enabled !== true) {
    return (
      <MemoryAdminUnavailableScreen
        theme={theme}
        onToggleTheme={toggleTheme}
        title={MEMORY_ADMIN_UNAVAILABLE_TITLE}
        message={MEMORY_ADMIN_UNAVAILABLE_MESSAGE}
      />
    );
  }

  if (sessionsQuery.isError && !sessionsQuery.data) {
    return <BootError message={toApiError(sessionsQuery.error).message} onRetry={retryBoot} />;
  }

  if (!routeReady || sessionsQuery.isPending || booksQuery.isPending || healthQuery.isPending) {
    return <BootScreen />;
  }

  if (!activeSessionId) {
    return (
      <div data-testid="memory-admin-landing" className="bg-canvas text-fg flex min-h-dvh flex-col">
        <a
          href="#memory-admin-main"
          onClick={(event) => {
            event.preventDefault();
            const main = document.getElementById("memory-admin-main");
            main?.focus();
            main?.scrollIntoView({ block: "start" });
          }}
          className="focus:bg-accent focus:text-accent-fg sr-only focus:not-sr-only focus:fixed focus:top-4 focus:left-4 focus:z-[100] focus:rounded-lg focus:px-3 focus:py-2 focus:text-[13px] focus:font-medium"
        >
          跳到记忆管理员内容
        </a>
        <header className="border-line border-b">
          <div className="mx-auto flex min-h-[56px] w-full max-w-[920px] items-center gap-1.5 px-4 py-2 sm:gap-2 sm:px-8">
            <div className="flex min-w-0 flex-1 items-center gap-2 px-1">
              <History aria-hidden="true" className="text-fg-muted size-4 shrink-0" />
              <h1 className="text-fg truncate text-[14px] font-semibold tracking-[-0.01em]">
                记忆管理员
              </h1>
              <span className="text-fg-subtle hidden text-xs sm:inline">记忆</span>
            </div>
            <Button variant="ghost" size="sm" onClick={goToShelf}>
              {MEMORY_ADMIN_BACK_TO_SHELF_LABEL}
            </Button>
            <IconButton
              label={theme === "dark" ? "切换到浅色主题" : "切换到深色主题"}
              tooltip={theme === "dark" ? "切换到浅色主题" : "切换到深色主题"}
              size="icon-sm"
              variant="ghost"
              onClick={toggleTheme}
            >
              {theme === "dark" ? (
                <Sun aria-hidden="true" className="size-4" />
              ) : (
                <Moon aria-hidden="true" className="size-4" />
              )}
            </IconButton>
          </div>
        </header>
        <main
          id="memory-admin-main"
          tabIndex={-1}
          className="bg-canvas mx-auto flex w-full max-w-[920px] min-w-0 flex-1 flex-col px-4 py-7 focus:outline-none sm:px-8 sm:py-10"
        >
          <div className="max-w-[720px]">
            <p className="text-fg-muted text-[13px] leading-6">
              {MEMORY_ADMIN_LANDING_DESCRIPTION}
            </p>
            <div className="mt-6">
              <label
                htmlFor="memory-admin-scope-select"
                className="text-fg block text-[13px] font-medium"
              >
                {MEMORY_ADMIN_SCOPE_ARIA_LABEL}
              </label>
              <p id="memory-admin-scope-help" className="text-fg-subtle mt-1 text-xs leading-5">
                跨书通用只管理 user 记忆页；选择一本书可管理该书与跨书通用记忆页。
              </p>
              <select
                id="memory-admin-scope-select"
                aria-label={MEMORY_ADMIN_SCOPE_ARIA_LABEL}
                aria-describedby="memory-admin-scope-help"
                value={scopeSelection}
                onChange={(event) => setScopeSelection(event.target.value)}
                className="border-line bg-surface text-fg focus-visible:ring-accent mt-2 block h-10 w-full max-w-[320px] rounded-md border px-2.5 text-[13px] focus-visible:ring-2 focus-visible:outline-none"
              >
                <option value={MEMORY_ADMIN_SCOPE_USER_VALUE}>
                  {MEMORY_ADMIN_SCOPE_USER_LABEL}
                </option>
                {books.map((book) => (
                  <option key={book.id} value={memoryAdminBookScopeValue(book.id)}>
                    {memoryAdminBookScopeLabel(book.title)}
                  </option>
                ))}
              </select>
            </div>
            <Button
              variant="primary"
              size="lg"
              className="mt-4"
              disabled={creating}
              onClick={() => {
                void handleStartNew();
              }}
            >
              {creating ? (
                <Spinner className="size-3.5" />
              ) : (
                <Plus aria-hidden="true" className="size-4" />
              )}
              开始新的记忆对话
            </Button>
          </div>

          <section aria-labelledby="memory-admin-sessions-heading" className="mt-9 max-w-[720px]">
            <div className="border-line flex items-baseline justify-between gap-2 border-b pb-2">
              <h2 id="memory-admin-sessions-heading" className="text-fg text-[13px] font-semibold">
                记忆对话
              </h2>
              <span className="text-fg-subtle text-xs">仅显示记忆管理员会话</span>
            </div>
            {adminSessions.length === 0 ? (
              <p className="text-fg-subtle mt-3 text-xs leading-5">还没有记忆对话。</p>
            ) : (
              <ul className="border-line divide-line divide-y border-b">
                {adminSessions.map((session) => {
                  const title = session.title || "新对话";
                  const scopedBookId =
                    session.memoryScope === "user" ? null : (session.bookId ?? null);
                  const bookTitle = scopedBookId
                    ? (books.find((book) => book.id === scopedBookId)?.title ?? scopedBookId)
                    : null;
                  const scopeLabel = bookTitle
                    ? memoryAdminBookScopeLabel(bookTitle)
                    : MEMORY_ADMIN_SCOPE_USER_LABEL;
                  return (
                    <li key={session.id}>
                      <button
                        type="button"
                        onClick={() => openSession(session)}
                        aria-label={`打开记忆对话：${title}`}
                        className="group focus-visible:ring-accent hover:bg-surface/60 flex w-full items-center gap-3 px-1.5 py-3.5 text-left transition-colors focus-visible:ring-2 focus-visible:outline-none sm:px-2.5"
                      >
                        <History
                          aria-hidden="true"
                          className="text-fg-subtle group-hover:text-fg-muted size-4 shrink-0"
                        />
                        <span className="min-w-0 flex-1">
                          <span className="text-fg block truncate text-[13.5px] font-medium">
                            {title}
                          </span>
                          <span className="text-fg-subtle mt-0.5 block truncate text-xs">
                            {scopeLabel} · {formatSessionTime(session.updatedAt)}
                          </span>
                        </span>
                        <ChevronRight
                          aria-hidden="true"
                          className="text-fg-subtle size-4 shrink-0 transition-transform group-hover:translate-x-0.5"
                        />
                      </button>
                    </li>
                  );
                })}
              </ul>
            )}
          </section>
        </main>
      </div>
    );
  }

  return (
    <Workspace
      brandTitle="记忆管理员"
      backToShelfLabel={MEMORY_ADMIN_BACK_TO_SHELF_LABEL}
      onBackToShelf={goToShelf}
      theme={theme}
      onToggleTheme={toggleTheme}
      sessions={adminSessions}
      sessionsLoading={sessionsQuery.isPending}
      sessionsError={sessionsError}
      sessionErrors={sessionErrors}
      activeSessionId={activeSessionId}
      onSelectSession={handleSelectSession}
      onNewChat={handleNewChat}
      onRefreshSessions={refreshSessions}
      onActiveSessionRemoved={handleActiveSessionRemoved}
      health={health}
      healthLoading={healthLoading}
      healthError={healthError}
      onRetryHealth={retryHealth}
      onSelectModel={(route) => {
        void handleSelectModel(route);
      }}
      modelSwitchBusy={modelSwitchBusy}
      controller={controller}
      draftValue={draft.value}
      onDraftChange={draft.setValue}
      onSend={(text) => {
        void handleSend(text);
      }}
      sending={sending}
      pendingSend={false}
      scrollRequest={scrollRequest}
      subagentsEnabled={false}
      showSubagents={false}
      subagentParentSessionId={null}
      threadKey="memory-admin"
      welcomeHeading="和记忆管理员聊聊你的记忆"
      welcomeDescription={MEMORY_ADMIN_WELCOME_DESCRIPTION}
      welcomeSuggestions={MEMORY_ADMIN_WELCOME_SUGGESTIONS}
      toolLabels={MEMORY_ADMIN_TOOL_LABELS}
      onSuggestion={handleSuggestion}
      beforeComposer={
        <div
          data-testid="memory-admin-scope"
          className="mx-auto w-full max-w-[760px] shrink-0 px-3 pb-1 sm:px-6"
        >
          <div className="text-fg-muted flex items-center gap-1.5 px-1 text-xs leading-5">
            <History aria-hidden="true" className="text-fg-subtle size-3.5 shrink-0" />
            <span className="min-w-0 truncate">{memoryAdminScopeHintLabel(activeBookTitle)}</span>
          </div>
        </div>
      }
    />
  );
}
