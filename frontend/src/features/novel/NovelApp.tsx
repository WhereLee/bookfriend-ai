import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";

import { api, toApiError } from "@/api/client";
import {
  listNovelBooks,
  listNovelChapters,
  type NovelBook,
  type NovelBookIssue,
  type NovelBooksPayload,
  type NovelSessionSummary,
} from "@/api/novel";
import type { ChatMessage, ModelRouteInfo, SessionListIssue } from "@/api/types";
import { useToast } from "@/components/ui/Toast";
import { CloudPanel } from "@/features/cloud/CloudPanel";
import { BookshelfPage } from "@/features/novel/BookshelfPage";
import { NovelCitationProvider } from "@/features/novel/NovelCitation";
import {
  NOVEL_TOOL_LABELS,
  NOVEL_WELCOME_SUGGESTIONS,
  novelDocumentTitle,
  novelWelcomeDescription,
} from "@/features/novel/novelConfig";
import { useThread } from "@/features/thread/useThread";
import { BootError, BootScreen } from "@/features/workspace/BootScreen";
import { Workspace } from "@/features/workspace/Workspace";
import { useDraft, type DraftController } from "@/hooks/useDraft";
import { useTheme } from "@/hooks/useTheme";
import { readNovelBookFromUrl, writeNovelBookToUrl } from "@/features/novel/novelUtils";
import { errorDetail } from "@/lib/errorGuidance";
import { hasSessionActivity } from "@/lib/sessionState";
import { draftKey, readStorage, writeStorage } from "@/lib/storage";

const DRAFT_SEND_KEY = "new";
const EMPTY_SEND_TARGETS: ReadonlySet<string> = new Set();
const EMPTY_BOOKS: NovelBook[] = [];
const EMPTY_BOOK_ERRORS: NovelBookIssue[] = [];
const NOVEL_BOOKS_QUERY_KEY = ["novel-books"] as const;

interface PendingSend {
  sessionId: string;
  text: string;
  epoch: number;
  originDraftKey: string;
  optimisticId: string;
}

interface OptimisticUserMessage {
  id: string;
  sessionId: string;
  text: string;
}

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

function draftHoldsSentText(key: string, text: string): boolean {
  const stored = readStorage(key);
  return stored !== null && stored.trim() === text;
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

function routeNeedsBooks(
  sessions: NovelSessionSummary[],
  hashId: string | null,
  urlBookId: string | null,
): boolean {
  if (hashId) {
    const summary = sessions.find((session) => session.id === hashId);
    if (summary) return Boolean(summary.bookId);
  }
  return Boolean(urlBookId);
}

function focusConversationMain(): void {
  window.requestAnimationFrame(() => {
    const main =
      document.getElementById("conversation-region") ?? document.getElementById("bookshelf-main");
    if (main instanceof HTMLElement) main.focus();
  });
}

function focusComposer(delayMs = 0): void {
  const focus = () => {
    const input = document.getElementById("composer-input");
    if (input instanceof HTMLTextAreaElement && !input.disabled) input.focus();
  };
  window.requestAnimationFrame(focus);
  if (delayMs > 0) window.setTimeout(focus, delayMs);
}

export function NovelApp() {
  const { theme, toggleTheme } = useTheme();
  const { push: pushToast } = useToast();
  const queryClient = useQueryClient();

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
    queryKey: NOVEL_BOOKS_QUERY_KEY,
    queryFn: ({ signal }) => listNovelBooks(signal),
    staleTime: 3_000,
    retry: 1,
  });

  const [bookId, setBookId] = useState<string | null>(null);
  const [activeSessionId, setActiveSessionId] = useState<string | null>(null);
  const [routeReady, setRouteReady] = useState(false);
  const [sendingTargets, setSendingTargets] = useState<ReadonlySet<string>>(EMPTY_SEND_TARGETS);
  const [pendingSend, setPendingSend] = useState<PendingSend | null>(null);
  const [optimisticMessages, setOptimisticMessages] = useState<OptimisticUserMessage[]>([]);
  const [scrollRequest, setScrollRequest] = useState(0);
  const [modelSwitchBusy, setModelSwitchBusy] = useState(false);
  const activeSessionIdRef = useRef<string | null>(activeSessionId);
  const bookIdRef = useRef<string | null>(bookId);
  const navigationEpochRef = useRef(0);
  const pendingSourceDraftRef = useRef<DraftController | null>(null);
  const optimisticCounterRef = useRef(0);

  const books = booksQuery.data?.books ?? EMPTY_BOOKS;
  const bookErrors = booksQuery.data?.errors ?? EMPTY_BOOK_ERRORS;
  const booksLoaded = booksQuery.data !== undefined;
  const activeBook = bookId ? (books.find((book) => book.id === bookId) ?? null) : null;
  const chaptersQuery = useQuery({
    queryKey: ["novel-chapters", activeBook?.id ?? null],
    queryFn: ({ signal }) => listNovelChapters(activeBook?.id as string, signal),
    enabled: Boolean(activeBook?.id),
    staleTime: 300_000,
    retry: false,
  });
  const citationLabel = useMemo(() => {
    const chapters = chaptersQuery.data?.chapters;
    if (!chapters) return undefined;
    const chapterBySeq = new Map(chapters.map((chapter) => [chapter.seq, chapter]));
    return (reference: { seq: number; startLine: number; endLine: number }) => {
      const chapter = chapterBySeq.get(reference.seq);
      if (!chapter) return null;
      const lines =
        reference.endLine > reference.startLine
          ? `第 ${reference.startLine}–${reference.endLine} 行`
          : `第 ${reference.startLine} 行`;
      return `${chapter.title} · ${lines}`;
    };
  }, [chaptersQuery.data]);
  const sessions = useMemo(
    () =>
      ((sessionsQuery.data?.sessions ?? []) as NovelSessionSummary[]).filter(
        (session) => session.agentKind !== "memory_admin",
      ),
    [sessionsQuery.data],
  );
  const sessionErrors = useMemo<SessionListIssue[]>(
    () => sessionsQuery.data?.errors ?? [],
    [sessionsQuery.data],
  );
  const bookSessions = useMemo(
    () => (bookId ? sessions.filter((session) => session.bookId === bookId) : []),
    [sessions, bookId],
  );
  const legacySessions = useMemo(
    () =>
      sessions.filter(
        (session) =>
          !session.bookId || (booksLoaded && !books.some((book) => book.id === session.bookId)),
      ),
    [books, booksLoaded, sessions],
  );
  const controller = useThread(activeSessionId);
  const view = controller.state.view;
  const isLegacy = bookId === null && activeSessionId !== null;
  const draft = useDraft(activeSessionId ?? (bookId ? `novel-new:${bookId}` : "shelf"));
  const sending = sendingTargets.has(activeSessionId ?? DRAFT_SEND_KEY);
  const health = healthQuery.data ?? null;
  const healthError = healthQuery.isError ? toApiError(healthQuery.error).message : null;
  const healthLoading = healthQuery.isPending;
  const modelConfigured = health?.modelConfigured === true;
  const sessionsError =
    sessionsQuery.isError && !sessionsQuery.data ? toApiError(sessionsQuery.error).message : null;
  const modelSelectionWarningMessage = health?.modelSelectionWarning?.message ?? null;

  useEffect(() => {
    if (!modelSelectionWarningMessage) return;
    pushToast({
      tone: "warning",
      title: "已恢复默认模型",
      message: modelSelectionWarningMessage,
      dedupeKey: "model-selection-warning",
    });
  }, [modelSelectionWarningMessage, pushToast]);

  const removeOptimisticMessage = useCallback((id: string) => {
    setOptimisticMessages((current) => current.filter((message) => message.id !== id));
  }, []);

  const remapOptimisticMessage = useCallback((previousId: string, nextId: string) => {
    if (previousId === nextId) return;
    setOptimisticMessages((current) =>
      current.map((message) => (message.id === previousId ? { ...message, id: nextId } : message)),
    );
  }, []);

  const addOptimisticMessage = useCallback((sessionId: string, text: string): string => {
    const counter = ++optimisticCounterRef.current;
    const id =
      typeof crypto !== "undefined" && typeof crypto.randomUUID === "function"
        ? `web-${crypto.randomUUID()}`
        : `web-${Date.now().toString(36)}-${counter}`;
    setOptimisticMessages((current) => [...current, { id, sessionId, text }]);
    return id;
  }, []);

  const visibleOptimisticMessages = useMemo<ChatMessage[]>(() => {
    if (!activeSessionId || !view || view.id !== activeSessionId) return [];
    const realIds = new Set(
      view.messages
        .map((message) => message.id)
        .filter((id): id is string => typeof id === "string" && id.length > 0),
    );
    return optimisticMessages
      .filter((message) => message.sessionId === activeSessionId && !realIds.has(message.id))
      .map((message) => ({
        id: message.id,
        role: "user" as const,
        content: [{ type: "text" as const, text: message.text }],
      }));
  }, [activeSessionId, optimisticMessages, view]);

  useEffect(() => {
    activeSessionIdRef.current = activeSessionId;
  }, [activeSessionId]);

  useEffect(() => {
    bookIdRef.current = bookId;
  }, [bookId]);

  const bumpNavigation = useCallback(() => {
    navigationEpochRef.current += 1;
    setSendingTargets((current) =>
      current.has(DRAFT_SEND_KEY) ? removeSendTarget(current, DRAFT_SEND_KEY) : current,
    );
  }, []);

  const sessionActivity = hasSessionActivity(view, { subagentsEnabled: false });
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
    const sessionList = ((sessionsQuery.data?.sessions ?? []) as NovelSessionSummary[]).filter(
      (session) => session.agentKind !== "memory_admin",
    );
    const bookList = booksQuery.data?.books ?? [];
    const hashId = readHash();
    const urlBookId = readNovelBookFromUrl();
    if (!booksLoaded && routeNeedsBooks(sessionList, hashId, urlBookId)) return;
    if (hashId) {
      const summary = sessionList.find((session) => session.id === hashId);
      if (summary) {
        if (summary.bookId) {
          const book = bookList.find((item) => item.id === summary.bookId);
          if (book) {
            setBookId(book.id);
            setActiveSessionId(summary.id);
            writeNovelBookToUrl(book.id);
            writeHash(summary.id);
          } else {
            // The book was removed: keep its sessions reachable as read-only legacy sessions.
            setBookId(null);
            setActiveSessionId(summary.id);
            writeNovelBookToUrl(null);
            writeHash(summary.id);
          }
        } else {
          setBookId(null);
          setActiveSessionId(summary.id);
          writeNovelBookToUrl(null);
          writeHash(summary.id);
        }
        setRouteReady(true);
        return;
      }
      pushToast({
        tone: "warning",
        title: "未找到该会话",
        message: "链接指向的会话不存在，已返回书架或最近会话。",
        dedupeKey: "missing-session-hash",
      });
    }
    if (urlBookId) {
      const book = bookList.find((item) => item.id === urlBookId);
      if (book) {
        const matching = sessionList.filter((session) => session.bookId === book.id);
        const target = matching[0]?.id ?? null;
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
    booksLoaded,
    pushToast,
  ]);
  /* eslint-enable react-hooks/set-state-in-effect */

  useEffect(() => {
    document.title = novelDocumentTitle(activeBook?.title);
  }, [activeBook]);

  const abandonPendingSend = useCallback(
    (target: PendingSend) => {
      const sourceDraft = pendingSourceDraftRef.current;
      pendingSourceDraftRef.current = null;
      removeOptimisticMessage(target.optimisticId);
      setPendingSend((current) => (current === target ? null : current));
      if (draftHoldsSentText(target.originDraftKey, target.text)) sourceDraft?.clear();
      writeStorage(draftKey(target.sessionId), target.text);
      setSendingTargets((current) =>
        removeSendTarget(removeSendTarget(current, target.sessionId), DRAFT_SEND_KEY),
      );
    },
    [removeOptimisticMessage],
  );

  useEffect(() => {
    if (!pendingSend) return;
    const target = pendingSend;
    if (activeSessionId !== target.sessionId) return;
    if (navigationEpochRef.current !== target.epoch) {
      abandonPendingSend(target);
      return;
    }
    setPendingSend((current) => (current === target ? null : current));
    const sourceDraft = pendingSourceDraftRef.current;
    pendingSourceDraftRef.current = null;
    void (async () => {
      try {
        const result = await api.sendMessage(target.sessionId, target.text, {
          messageId: target.optimisticId,
        });
        remapOptimisticMessage(target.optimisticId, result.messageId ?? target.optimisticId);
        // The user may have returned to the origin draft and typed new text while this
        // send was in flight: only clear it while it still holds the text that was sent.
        if (draftHoldsSentText(target.originDraftKey, target.text)) sourceDraft?.clear();
        void queryClient.invalidateQueries({ queryKey: ["sessions"] });
        if (activeSessionIdRef.current === target.sessionId) {
          setScrollRequest((current) => current + 1);
        }
      } catch (error) {
        const apiError = toApiError(error);
        removeOptimisticMessage(target.optimisticId);
        // Restore only to the originating session's draft, never the currently viewed one.
        if (draftHoldsSentText(target.originDraftKey, target.text)) sourceDraft?.clear();
        writeStorage(draftKey(target.sessionId), target.text);
        pushToast({
          tone: "error",
          title: "发送消息失败",
          message: apiError.message,
          detail: errorDetail(apiError),
        });
        void queryClient.invalidateQueries({ queryKey: ["sessions"] });
      } finally {
        setSendingTargets((current) =>
          removeSendTarget(removeSendTarget(current, target.sessionId), DRAFT_SEND_KEY),
        );
      }
    })();
  }, [
    abandonPendingSend,
    activeSessionId,
    pendingSend,
    pushToast,
    queryClient,
    remapOptimisticMessage,
    removeOptimisticMessage,
  ]);

  /* eslint-disable react-hooks/set-state-in-effect -- navigation cleanup drops an unsent first message */
  useEffect(() => {
    if (!pendingSend || activeSessionId === pendingSend.sessionId) return;
    // The user navigated away before the created session's send effect attached:
    // drop the pending send and keep the text on the created session's draft.
    abandonPendingSend(pendingSend);
  }, [abandonPendingSend, activeSessionId, pendingSend]);
  /* eslint-enable react-hooks/set-state-in-effect */

  useEffect(() => {
    if (!routeReady) return;
    function handleHashChange() {
      const id = readHash();
      if (!id) {
        if (bookId === null && activeSessionId === null) return;
        bumpNavigation();
        if (bookId === null) {
          setActiveSessionId(null);
          writeNovelBookToUrl(null);
          focusConversationMain();
          return;
        }
        setActiveSessionId(null);
        focusConversationMain();
        return;
      }
      const summary = sessions.find((session) => session.id === id);
      if (!summary) {
        pushToast({
          tone: "warning",
          title: "未找到该会话",
          message: "链接指向的会话不存在或不属于当前小说。",
          dedupeKey: "missing-session-hash",
        });
        writeHash(activeSessionId);
        return;
      }
      if (summary.bookId && !booksLoaded) {
        // The books list has not loaded: wait for its retry instead of opening the session read-only.
        setRouteReady(false);
        return;
      }
      const targetBookId = books.some((book) => book.id === summary.bookId)
        ? (summary.bookId ?? null)
        : null;
      if (summary.id === activeSessionId && targetBookId === bookId) return;
      bumpNavigation();
      setBookId(targetBookId);
      setActiveSessionId(summary.id);
      writeNovelBookToUrl(targetBookId);
      setScrollRequest((current) => current + 1);
      focusConversationMain();
    }
    window.addEventListener("hashchange", handleHashChange);
    return () => window.removeEventListener("hashchange", handleHashChange);
  }, [
    routeReady,
    bookId,
    activeSessionId,
    sessions,
    books,
    booksLoaded,
    bumpNavigation,
    pushToast,
  ]);

  const openBook = useCallback(
    (book: NovelBook) => {
      bumpNavigation();
      const matching = sessions.filter((session) => session.bookId === book.id);
      const target = matching[0]?.id ?? null;
      setBookId(book.id);
      setActiveSessionId(target);
      writeNovelBookToUrl(book.id);
      writeHash(target);
      setScrollRequest((current) => current + 1);
      focusConversationMain();
    },
    [bumpNavigation, sessions],
  );

  const returnToShelf = useCallback(() => {
    bumpNavigation();
    setBookId(null);
    setActiveSessionId(null);
    writeNovelBookToUrl(null);
    writeHash(null);
    void queryClient.invalidateQueries({ queryKey: ["sessions"] });
    void queryClient.invalidateQueries({ queryKey: NOVEL_BOOKS_QUERY_KEY });
    focusConversationMain();
  }, [bumpNavigation, queryClient]);

  const handleBookRemoved = useCallback(
    (removedBookId: string) => {
      queryClient.setQueryData<NovelBooksPayload>(NOVEL_BOOKS_QUERY_KEY, (current) =>
        current
          ? { ...current, books: current.books.filter((book) => book.id !== removedBookId) }
          : current,
      );
    },
    [queryClient],
  );

  const openLegacySession = useCallback(
    (session: NovelSessionSummary) => {
      bumpNavigation();
      setBookId(null);
      setActiveSessionId(session.id);
      writeNovelBookToUrl(null);
      writeHash(session.id);
      setScrollRequest((current) => current + 1);
      focusConversationMain();
    },
    [bumpNavigation],
  );

  const handleSelectSession = useCallback(
    (sessionId: string) => {
      if (sessionId === activeSessionId) return;
      bumpNavigation();
      setActiveSessionId(sessionId);
      writeHash(sessionId);
      focusConversationMain();
    },
    [activeSessionId, bumpNavigation],
  );

  const handleNewChat = useCallback(() => {
    if (!bookIdRef.current) {
      returnToShelf();
      return;
    }
    if (activeSessionId === null) {
      focusComposer(120);
      return;
    }
    bumpNavigation();
    setActiveSessionId(null);
    writeHash(null);
    setScrollRequest((current) => current + 1);
    focusComposer(120);
  }, [activeSessionId, bumpNavigation, returnToShelf]);

  const handleSuggestion = useCallback(
    (prompt: string) => {
      draft.setValue(prompt);
      focusComposer();
    },
    [draft],
  );

  const handleActiveSessionRemoved = useCallback(
    (_removedId: string, nextSessionId: string | null) => {
      bumpNavigation();
      setActiveSessionId(nextSessionId);
      writeHash(nextSessionId);
      setScrollRequest((current) => current + 1);
      focusConversationMain();
    },
    [bumpNavigation],
  );

  const handleSend = useCallback(
    async (text: string) => {
      const trimmed = text.trim();
      if (!trimmed) return;
      if (!modelConfigured) return;
      if (isLegacy) return;
      const sourceDraft = draft;
      if (!activeSessionId) {
        const targetBookId = bookIdRef.current;
        if (!targetBookId) return;
        if (sendingTargets.has(DRAFT_SEND_KEY)) return;
        const originDraftKey = draftKey(`novel-new:${targetBookId}`);
        const epoch = navigationEpochRef.current;
        setSendingTargets((current) => addSendTarget(current, DRAFT_SEND_KEY));
        try {
          const created = await api.createSession("", {
            metadata: { bookId: targetBookId },
          });
          if (
            navigationEpochRef.current !== epoch ||
            activeSessionIdRef.current !== null ||
            bookIdRef.current !== targetBookId
          ) {
            // The user navigated away while the session was being created: keep the
            // text on the new session's draft instead of hijacking navigation or
            // leaving a pending send for the abandoned target. Do not wipe text the
            // user typed after returning to this book.
            if (draftHoldsSentText(originDraftKey, trimmed)) sourceDraft.clear();
            writeStorage(draftKey(created.id), trimmed);
            setSendingTargets((current) => removeSendTarget(current, DRAFT_SEND_KEY));
            void queryClient.invalidateQueries({ queryKey: ["sessions"] });
            return;
          }
          pendingSourceDraftRef.current = sourceDraft;
          const optimisticId = addOptimisticMessage(created.id, trimmed);
          setActiveSessionId(created.id);
          writeHash(created.id);
          setPendingSend({
            sessionId: created.id,
            text: trimmed,
            epoch,
            originDraftKey,
            optimisticId,
          });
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
            detail: errorDetail(apiError),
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
      const optimisticId = addOptimisticMessage(targetSessionId, trimmed);
      setSendingTargets((current) => addSendTarget(current, targetSessionId));
      const wasRunning =
        controller.state.view?.status === "running" ||
        Boolean(controller.state.liveText) ||
        Boolean(controller.state.liveReasoning) ||
        controller.state.liveTools.length > 0;
      try {
        const result = await api.sendMessage(targetSessionId, trimmed, {
          messageId: optimisticId,
        });
        remapOptimisticMessage(optimisticId, result.messageId ?? optimisticId);
        // Only clear the session draft while it still holds the text that was sent; the
        // user may have navigated away and edited it while this send was in flight.
        if (draftHoldsSentText(draftKey(targetSessionId), trimmed)) sourceDraft.clear();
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
        removeOptimisticMessage(optimisticId);
        // Restore the failed text to the originating session's draft (storage key and
        // current UI only when that session is still the active one), never into B.
        sourceDraft.setValue(trimmed);
        pushToast({
          tone: "error",
          title: "发送消息失败",
          message: apiError.message,
          detail: errorDetail(apiError),
        });
        void queryClient.invalidateQueries({ queryKey: ["sessions"] });
      } finally {
        setSendingTargets((current) => removeSendTarget(current, targetSessionId));
      }
    },
    [
      activeSessionId,
      addOptimisticMessage,
      controller.connection,
      controller.state.liveReasoning,
      controller.state.liveText,
      controller.state.liveTools,
      controller.state.loadError,
      controller.state.loading,
      controller.state.view,
      draft,
      isLegacy,
      modelConfigured,
      pushToast,
      queryClient,
      removeOptimisticMessage,
      remapOptimisticMessage,
      sendingTargets,
    ],
  );

  const retryBoot = useCallback(() => {
    void Promise.all([healthQuery.refetch(), sessionsQuery.refetch(), booksQuery.refetch()]);
  }, [booksQuery, healthQuery, sessionsQuery]);

  const retryHealth = useCallback(() => {
    void healthQuery.refetch();
  }, [healthQuery]);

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

  const refreshSessions = useCallback(() => {
    void sessionsQuery.refetch();
  }, [sessionsQuery]);

  if (sessionsQuery.isError && !sessionsQuery.data) {
    return <BootError message={toApiError(sessionsQuery.error).message} onRetry={retryBoot} />;
  }
  if (!routeReady || sessionsQuery.isPending || healthQuery.isPending || booksQuery.isPending) {
    if (
      !routeReady &&
      sessionsQuery.data &&
      booksQuery.isError &&
      !booksLoaded &&
      routeNeedsBooks(sessions, readHash(), readNovelBookFromUrl())
    ) {
      return <BootError message={toApiError(booksQuery.error).message} onRetry={retryBoot} />;
    }
    return <BootScreen />;
  }

  if (!activeBook && !isLegacy) {
    return (
      <BookshelfPage
        books={books}
        bookErrors={bookErrors}
        sessionErrors={sessionErrors}
        loading={booksQuery.isFetching}
        error={!booksLoaded && booksQuery.isError ? toApiError(booksQuery.error).message : null}
        onRetry={() => void booksQuery.refetch()}
        onRefreshBooks={() => booksQuery.refetch()}
        onBookRemoved={handleBookRemoved}
        onOpenBook={openBook}
        onOpenMemory={() => window.location.assign("/?memory=1")}
        legacySessions={legacySessions}
        onOpenLegacySession={openLegacySession}
        theme={theme}
        onToggleTheme={toggleTheme}
      />
    );
  }

  const welcomeDescription = isLegacy
    ? "该会话没有可用的关联小说，仅可查看历史记录或删除。"
    : novelWelcomeDescription(activeBook?.title ?? "");

  return (
    <NovelCitationProvider
      bookId={isLegacy ? null : (activeBook?.id ?? null)}
      bookTitle={activeBook?.title ?? null}
    >
      <Workspace
        brandTitle={isLegacy ? "旧会话" : activeBook?.title}
        backToShelfLabel="返回书架"
        onBackToShelf={returnToShelf}
        theme={theme}
        onToggleTheme={toggleTheme}
        sessions={isLegacy ? legacySessions : bookSessions}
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
        cloudSlot={<CloudPanel health={health} />}
        controller={controller}
        draftValue={draft.value}
        onDraftChange={draft.setValue}
        onSend={(text) => {
          void handleSend(text);
        }}
        sending={sending}
        pendingSend={pendingSend !== null && pendingSend.sessionId === activeSessionId}
        optimisticMessages={visibleOptimisticMessages}
        scrollRequest={scrollRequest}
        subagentsEnabled={false}
        showSubagents={false}
        subagentParentSessionId={null}
        threadKey={isLegacy ? "legacy" : (activeBook?.id ?? "book")}
        welcomeDescription={welcomeDescription}
        citationLabel={isLegacy ? undefined : citationLabel}
        welcomeSuggestions={isLegacy ? [] : NOVEL_WELCOME_SUGGESTIONS}
        toolLabels={NOVEL_TOOL_LABELS}
        onSuggestion={handleSuggestion}
        readOnly={isLegacy}
      />
    </NovelCitationProvider>
  );
}
