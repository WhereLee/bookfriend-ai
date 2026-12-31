import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { AlertTriangle } from "lucide-react";

import { api, toApiError } from "@/api/client";
import type {
  ChatMessage,
  HealthPayload,
  ModelRouteInfo,
  SessionListIssue,
  SessionSummary,
} from "@/api/types";
import { ConfirmDialog } from "@/components/ui/AlertDialog";
import { useToast } from "@/components/ui/Toast";
import { ApprovalTray } from "@/components/tool/ApprovalTray";
import { ContextUsage } from "@/features/runtime/ContextUsage";
import { Inspector, type InspectorTab } from "@/features/runtime/Inspector";
import { ModelSelect } from "@/features/runtime/ModelSelect";
import { SubagentDialog } from "@/features/runtime/SubagentDialog";
import { SessionIssuesBanner } from "@/features/sessions/SessionIssuesBanner";
import { MobileSidebar, Sidebar, type SidebarProps } from "@/features/sessions/Sidebar";
import { Topbar } from "@/features/sessions/Topbar";
import { Composer } from "@/features/thread/Composer";
import { PendingInputsBar } from "@/features/thread/PendingInputsBar";
import { Thread } from "@/features/thread/Thread";
import {
  exportFileName,
  exportSessionJson,
  exportSessionMarkdown,
  loadFullSessionHistory,
} from "@/features/thread/sessionExport";
import type { ThreadController } from "@/features/thread/useThread";
import { useIsDesktop, useIsWide } from "@/hooks/useMediaQuery";
import type { CitationRef } from "@/lib/citations";
import { copyText } from "@/lib/clipboard";
import { INSPECTOR_STORAGE_KEY } from "@/lib/constants";
import { downloadTextFile } from "@/lib/download";
import { errorDetail } from "@/lib/errorGuidance";
import {
  composerDisabledState,
  manualCompactDisabledReason,
  sessionFlags,
} from "@/lib/sessionState";
import { readBoolean, writeStorage } from "@/lib/storage";

export interface WorkspaceProps {
  brandTitle?: string;
  backToShelfLabel?: string;
  onBackToShelf?: () => void;
  theme: "dark" | "light";
  onToggleTheme: () => void;

  sessions: SessionSummary[];
  sessionsLoading: boolean;
  sessionsError: string | null;
  sessionErrors?: SessionListIssue[];
  activeSessionId: string | null;
  onSelectSession: (sessionId: string) => void;
  onNewChat: () => void;
  onRefreshSessions: () => void;
  onActiveSessionRemoved: (removedId: string, nextSessionId: string | null) => void;

  health: HealthPayload | null;
  healthLoading: boolean;
  healthError: string | null;
  onRetryHealth: () => void;
  onSelectModel: (route: ModelRouteInfo) => void;
  modelSwitchBusy?: boolean;
  cloudSlot?: ReactNode;

  controller: ThreadController;
  draftValue: string;
  onDraftChange: (value: string) => void;
  onSend: (text: string) => void;
  sending: boolean;
  pendingSend: boolean;
  optimisticMessages?: readonly ChatMessage[];
  scrollRequest: number;

  subagentsEnabled?: boolean;
  showSubagents?: boolean;
  subagentParentSessionId?: string | null;
  subagentTarget?: string | null;
  onSubagentTargetChange?: (childId: string | null) => void;

  threadKey?: string;
  welcomeHeading?: string;
  welcomeDescription?: string;
  welcomeSuggestions?: readonly string[];
  welcomeExtra?: ReactNode;
  beforeComposer?: ReactNode;
  toolLabels?: Readonly<Record<string, string>>;

  onSuggestion: (prompt: string) => void;
  readOnly?: boolean;
  citationLabel?: (reference: CitationRef) => string | null | undefined;
}

interface DeleteTarget {
  id: string;
  title: string;
  running: boolean;
}

export function Workspace({
  brandTitle,
  backToShelfLabel,
  onBackToShelf,
  theme,
  onToggleTheme,
  sessions,
  sessionsLoading,
  sessionsError,
  sessionErrors = [],
  activeSessionId,
  onSelectSession,
  onNewChat,
  onRefreshSessions,
  onActiveSessionRemoved,
  health,
  healthLoading,
  healthError,
  onRetryHealth,
  onSelectModel,
  modelSwitchBusy = false,
  cloudSlot,
  controller,
  draftValue,
  onDraftChange,
  onSend,
  sending,
  pendingSend,
  optimisticMessages,
  scrollRequest,
  subagentsEnabled = true,
  showSubagents = true,
  subagentParentSessionId = null,
  subagentTarget = null,
  onSubagentTargetChange,
  threadKey,
  welcomeHeading,
  welcomeDescription,
  welcomeSuggestions,
  welcomeExtra,
  beforeComposer,
  toolLabels,
  onSuggestion,
  readOnly = false,
  citationLabel,
}: WorkspaceProps) {
  const { push: pushToast } = useToast();
  const queryClient = useQueryClient();
  const isDesktop = useIsDesktop();
  const isWide = useIsWide();
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const [inspectorOpen, setInspectorOpen] = useState(
    () =>
      (readBoolean(INSPECTOR_STORAGE_KEY) ?? false) &&
      typeof window !== "undefined" &&
      (window.matchMedia?.("(min-width: 1280px)").matches ?? false),
  );
  const [inspectorTab, setInspectorTab] = useState<InspectorTab>("overview");
  const [deleteTarget, setDeleteTarget] = useState<DeleteTarget | null>(null);
  const [deleting, setDeleting] = useState(false);
  const [exportBusy, setExportBusy] = useState(false);
  const pendingSearchFocus = useRef(false);

  const view = controller.state.view;
  const activeSummary = sessions.find((session) => session.id === activeSessionId) ?? null;
  const sessionTitle = activeSummary?.title || (activeSessionId && !view ? "加载中…" : undefined);
  const modelConfigured = health?.modelConfigured === true;
  const flags = sessionFlags(view, activeSessionId, { subagentsEnabled });

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- close the mobile sheet when the layout becomes desktop
    if (isDesktop) setSidebarOpen(false);
  }, [isDesktop]);

  useEffect(() => {
    writeStorage(INSPECTOR_STORAGE_KEY, String(inspectorOpen));
  }, [inspectorOpen]);

  useEffect(() => {
    function focusSessionSearch(): boolean {
      const search = document.getElementById("session-search");
      if (!(search instanceof HTMLInputElement)) return false;
      search.focus();
      search.select();
      return true;
    }

    function handleKeyDown(event: KeyboardEvent) {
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

  const toggleInspector = useCallback(() => {
    setInspectorOpen((current) => !current);
  }, []);

  const handleNewChat = useCallback(() => {
    setSidebarOpen(false);
    onNewChat();
  }, [onNewChat]);

  const handleSelectSession = useCallback(
    (sessionId: string) => {
      setSidebarOpen(false);
      onSelectSession(sessionId);
    },
    [onSelectSession],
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

  const requestDelete = useCallback((session: SessionSummary) => {
    setSidebarOpen(false);
    setDeleteTarget({
      id: session.id,
      title: session.title || "新对话",
      running: session.status === "running",
    });
  }, []);

  const requestDeleteActive = useCallback(() => {
    if (!view) return;
    setSidebarOpen(false);
    setDeleteTarget({
      id: view.id,
      title: view.title || "新对话",
      running: view.status === "running" || view.busy,
    });
  }, [view]);

  const handleConfirmDelete = useCallback(async () => {
    if (!deleteTarget || deleting) return;
    setDeleting(true);
    try {
      await api.deleteSession(deleteTarget.id);
      const removedId = deleteTarget.id;
      setDeleteTarget(null);
      await queryClient.invalidateQueries({ queryKey: ["sessions"] });
      if (removedId === activeSessionId) {
        const remaining = sessions.filter((session) => session.id !== removedId);
        onActiveSessionRemoved(removedId, remaining[0]?.id ?? null);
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
        detail: errorDetail(apiError),
      });
    } finally {
      setDeleting(false);
    }
  }, [
    activeSessionId,
    deleteTarget,
    deleting,
    onActiveSessionRemoved,
    pushToast,
    queryClient,
    sessions,
  ]);

  const handleRenameSession = useCallback(
    async (sessionId: string, title: string) => {
      await api.renameSession(sessionId, title);
      await queryClient.invalidateQueries({ queryKey: ["sessions"] });
      pushToast({
        tone: "success",
        message: "会话已重命名。",
        dedupeKey: `session-renamed:${sessionId}`,
      });
    },
    [pushToast, queryClient],
  );

  const handleExport = useCallback(
    async (format: "markdown" | "json") => {
      if (!activeSessionId || !view || exportBusy) return;
      setExportBusy(true);
      try {
        const history = await loadFullSessionHistory(activeSessionId, view);
        const extension = format === "markdown" ? "md" : "json";
        const content =
          format === "markdown"
            ? exportSessionMarkdown({
                sessionId: activeSessionId,
                view,
                history,
                citationLabel,
              })
            : exportSessionJson(activeSessionId, view, history);
        downloadTextFile(
          exportFileName(view.title || sessionTitle || "session", extension),
          content,
          format === "markdown" ? "text/markdown;charset=utf-8" : "application/json;charset=utf-8",
        );
        pushToast({
          tone: "success",
          message: "会话已导出。",
          dedupeKey: "session-exported",
        });
      } catch (error) {
        const apiError = toApiError(error);
        pushToast({
          tone: "error",
          title: "导出会话失败",
          message: apiError.message,
          detail: errorDetail(apiError),
        });
      } finally {
        setExportBusy(false);
      }
    },
    [activeSessionId, citationLabel, exportBusy, pushToast, sessionTitle, view],
  );

  const composerDefault = composerDisabledState({
    modelConfigured,
    healthError,
    sending,
    pendingSend,
    sessionId: activeSessionId,
    loading: controller.state.loading,
    loadError: Boolean(controller.state.loadError),
    connection: controller.connection,
  });
  const composerState = readOnly
    ? { inputDisabled: true, disabledReason: "旧会话为只读，仅可查看历史记录" }
    : composerDefault;
  const compactDisabledReason = readOnly
    ? "旧会话为只读，仅可查看历史记录"
    : manualCompactDisabledReason({
        sessionId: activeSessionId,
        modelConfigured,
        view,
        loading: controller.state.loading,
        sending,
        compactBusy: controller.compactBusy,
        cancelBusy: controller.cancelBusy,
      });

  const sidebarProps: SidebarProps = {
    brandTitle,
    backToShelfLabel,
    onBackToShelf,
    sessions,
    sessionsLoading,
    sessionsError,
    activeSessionId,
    health,
    healthLoading,
    healthError,
    theme,
    onToggleTheme,
    onNewChat: handleNewChat,
    onSelectSession: handleSelectSession,
    onDeleteSession: requestDelete,
    onRenameSession: (session, title) => handleRenameSession(session.id, title),
    onCopySessionId: (session) => {
      void handleCopySessionId(session.id);
    },
    onOpenInspector: () => openInspector("overview"),
    onRefreshSessions,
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
        {isDesktop ? <Sidebar {...sidebarProps} /> : null}
        {!isDesktop ? (
          <MobileSidebar open={sidebarOpen} onOpenChange={setSidebarOpen} {...sidebarProps} />
        ) : null}

        <main
          id="conversation-region"
          tabIndex={-1}
          className="chat-column chat-canvas relative flex min-h-0 min-w-0 flex-1 flex-col focus:outline-none"
        >
          <Topbar
            sessionId={activeSessionId}
            view={view}
            subagentsEnabled={subagentsEnabled}
            readOnly={readOnly}
            sessionTitle={sessionTitle}
            health={health}
            healthError={healthError}
            connection={controller.connection}
            inspectorOpen={inspectorOpen}
            cloudAction={cloudSlot}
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
              if (activeSessionId) void handleCopySessionId(activeSessionId);
            }}
            onDeleteSession={requestDeleteActive}
            onRenameSession={
              activeSessionId ? (title) => handleRenameSession(activeSessionId, title) : undefined
            }
            onNewChat={handleNewChat}
            onExportMarkdown={() => {
              void handleExport("markdown");
            }}
            onExportJson={() => {
              void handleExport("json");
            }}
            exportBusy={exportBusy}
          />
          <SessionIssuesBanner issues={sessionErrors} className="mx-4 mt-3 shrink-0 sm:mx-6" />
          {health?.modelSelectionWarning ? (
            <div
              role="status"
              data-testid="model-selection-warning"
              className="border-warning/25 bg-warning-soft mx-4 mt-3 flex shrink-0 items-start gap-2 rounded-lg border px-3 py-2.5 sm:mx-6"
            >
              <AlertTriangle aria-hidden="true" className="text-warning mt-0.5 size-4 shrink-0" />
              <p className="text-fg-muted text-xs leading-5">
                {health.modelSelectionWarning.message}
              </p>
            </div>
          ) : null}
          <Thread
            key={`${threadKey ?? "workspace"}:${activeSessionId ?? "draft"}`}
            sessionId={activeSessionId}
            controller={controller}
            health={health}
            healthLoading={healthLoading}
            healthError={healthError}
            onRetryHealth={onRetryHealth}
            onSuggestion={onSuggestion}
            onStartNewChat={handleNewChat}
            scrollRequest={scrollRequest}
            optimisticMessages={optimisticMessages}
            welcomeHeading={welcomeHeading}
            welcomeDescription={welcomeDescription}
            welcomeSuggestions={welcomeSuggestions}
            welcomeExtra={welcomeExtra}
            toolLabels={toolLabels}
          />
          {!readOnly ? (
            <>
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
            </>
          ) : null}
          {beforeComposer}
          <Composer
            value={draftValue}
            onChange={onDraftChange}
            onSend={onSend}
            sending={sending}
            running={flags.running}
            researching={flags.researching}
            needsResume={flags.needsResume}
            approvalCount={flags.approvalCount}
            modelConfigured={modelConfigured}
            inputDisabled={composerState.inputDisabled}
            disabledReason={composerState.disabledReason}
            modelControl={
              <ModelSelect
                health={health}
                busy={modelSwitchBusy}
                running={Boolean(view?.busy) || view?.status === "running"}
                disabled={readOnly}
                onSelectModel={onSelectModel}
              />
            }
            contextControl={<ContextUsage view={view} />}
          />
        </main>

        <Inspector
          open={inspectorOpen}
          isWide={isWide}
          view={view}
          showSubagents={showSubagents}
          subagentsEnabled={subagentsEnabled}
          health={health}
          healthLoading={healthLoading}
          healthError={healthError}
          onRetryHealth={onRetryHealth}
          connection={controller.connection}
          sessionId={activeSessionId}
          activeTab={inspectorTab}
          onTabChange={setInspectorTab}
          onClose={() => setInspectorOpen(false)}
          onOpenSubagent={(childId) => onSubagentTargetChange?.(childId)}
          onKillJob={controller.killJob}
          jobBusyIds={controller.jobBusyIds}
        />

        <SubagentDialog
          parentSessionId={subagentParentSessionId}
          childId={subagentTarget}
          onClose={() => onSubagentTargetChange?.(null)}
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
