import { Menu as MenuIcon, MoreHorizontal, PanelRight, Square } from "lucide-react";

import type { HealthPayload, SessionView } from "@/api/types";
import { Button } from "@/components/ui/Button";
import {
  Menu,
  MenuContent,
  MenuItem,
  MenuSeparator,
  MenuTrigger,
} from "@/components/ui/DropdownMenu";
import { IconButton } from "@/components/ui/IconButton";
import { Spinner } from "@/components/ui/Spinner";
import type { ConnectionState } from "@/features/thread/useThread";
import { cn } from "@/lib/cn";

export interface TopbarProps {
  sessionId: string | null;
  view: SessionView | null;
  sessionTitle?: string;
  health: HealthPayload | null;
  healthError: string | null;
  connection: ConnectionState;
  inspectorOpen: boolean;
  onOpenSidebar: () => void;
  onToggleInspector: () => void;
  onCancel: () => void;
  cancelBusy: boolean;
  onCompact: () => void;
  compactBusy: boolean;
  compactDisabledReason: string | null;
  onCopySessionId: () => void;
  onDeleteSession: () => void;
  onNewChat: () => void;
}

type StatusTone = "info" | "warning" | "danger";

const TONE_TEXT: Record<StatusTone, string> = {
  info: "text-info",
  warning: "text-warning",
  danger: "text-danger",
};

function statusOf(
  view: SessionView | null,
  modelConfigured: boolean | null,
): { label: string; tone: StatusTone; pulse: boolean } | null {
  if (view?.needsResume) return { label: "待恢复", tone: "warning", pulse: false };
  if ((view?.pendingApprovals?.length ?? 0) > 0) {
    return { label: "等待审批", tone: "warning", pulse: false };
  }
  if (view?.busy) return { label: "压缩中", tone: "info", pulse: true };
  if (view?.status === "running") return { label: "生成中", tone: "info", pulse: true };
  if (modelConfigured === false) return { label: "模型未配置", tone: "warning", pulse: false };
  return null;
}

function threadState(view: SessionView | null, sessionId: string | null): string {
  if (!sessionId) return "draft";
  if (!view) return "loading";
  if (view.needsResume) return "needs-resume";
  if ((view.pendingApprovals?.length ?? 0) > 0) return "awaiting-approval";
  if (view.busy) return "compacting";
  if (view.status === "running") return "running";
  return "idle";
}

export function Topbar({
  sessionId,
  view,
  sessionTitle,
  health,
  healthError,
  connection,
  inspectorOpen,
  onOpenSidebar,
  onToggleInspector,
  onCancel,
  cancelBusy,
  onCompact,
  compactBusy,
  compactDisabledReason,
  onCopySessionId,
  onDeleteSession,
  onNewChat,
}: TopbarProps) {
  const modelConfigured = healthError ? null : health ? health.modelConfigured : null;
  const status = statusOf(view, modelConfigured);
  const title = view?.title || sessionTitle || (sessionId ? "会话" : "新对话");
  const running = view?.status === "running";
  const busy = Boolean(view?.busy);
  const pendingCount = view?.pendingApprovals?.length ?? 0;
  const queuedCount =
    (view?.pendingInputs?.length ?? 0) > 0 && !view?.needsResume
      ? (view?.pendingInputs?.length ?? 0)
      : 0;
  const backgroundActivity =
    (view?.jobs.jobs ?? []).some((job) => job.status === "running") ||
    (view?.subagents.subagents ?? []).some((child) => child.status === "running");
  const connectionDetail =
    connection === "reconnecting"
      ? "连接中断"
      : connection === "closed" || connection === "error"
        ? "连接已关闭"
        : null;
  const canStop = Boolean(sessionId) && (running || busy);
  const canDelete = Boolean(sessionId);
  const state = threadState(view, sessionId);

  return (
    <header
      className="topbar border-line bg-canvas relative z-20 flex min-h-[52px] shrink-0 items-center gap-2 border-b px-2.5 py-1.5 sm:gap-3 sm:px-5"
      data-thread-state={state}
      data-session-status={view?.status ?? (sessionId ? "loading" : "idle")}
      data-busy={busy ? "true" : "false"}
      data-approval-pending={pendingCount > 0 ? "true" : "false"}
    >
      <div className="flex min-w-0 flex-1 items-center gap-1.5 sm:gap-2">
        <IconButton
          label="打开会话列表"
          tooltip="会话列表"
          variant="ghost"
          onClick={onOpenSidebar}
          className="lg:hidden"
        >
          <MenuIcon aria-hidden="true" className="size-4.5" />
        </IconButton>
        <div className="min-w-0 flex-1">
          <h1 className="text-fg truncate text-[13.5px] font-medium sm:text-[14px]" title={title}>
            {title}
          </h1>
          {status || connectionDetail || queuedCount > 0 ? (
            <div className="text-fg-subtle mt-0.5 flex min-w-0 flex-wrap items-center gap-x-2 gap-y-0.5 text-xs">
              {status ? (
                <span role="status" aria-live="polite" className="inline-flex items-center gap-1.5">
                  <span
                    aria-hidden="true"
                    className={cn("status-dot", TONE_TEXT[status.tone])}
                    data-pulse={status.pulse ? "true" : undefined}
                  />
                  <span className={cn("font-medium", TONE_TEXT[status.tone])}>{status.label}</span>
                </span>
              ) : null}
              {connectionDetail ? <span className="text-warning">{connectionDetail}</span> : null}
              {queuedCount > 0 ? <span className="text-fg-subtle">排队 {queuedCount}</span> : null}
            </div>
          ) : null}
        </div>
      </div>

      <div className="flex shrink-0 items-center gap-0.5 sm:gap-1">
        {canStop ? (
          <Button
            variant="ghost"
            size="sm"
            onClick={onCancel}
            disabled={cancelBusy}
            className="stop-button text-danger hover:bg-danger-soft"
            aria-label={busy && !running ? "停止压缩" : "停止生成"}
          >
            {cancelBusy ? (
              <Spinner />
            ) : (
              <Square aria-hidden="true" className="size-3 fill-current" />
            )}
            <span>停止</span>
          </Button>
        ) : null}

        <span className="relative inline-flex">
          <IconButton
            label={inspectorOpen ? "收起运行状态" : "打开运行状态"}
            tooltip={inspectorOpen ? "收起运行状态" : "打开运行状态"}
            variant="ghost"
            onClick={onToggleInspector}
            aria-expanded={inspectorOpen}
            className={cn(inspectorOpen && "bg-surface-strong text-fg")}
          >
            <PanelRight aria-hidden="true" className="size-4.5" />
          </IconButton>
          {backgroundActivity ? (
            <span
              aria-hidden="true"
              className="bg-info pointer-events-none absolute top-2 right-2 size-1.5 rounded-full"
            />
          ) : null}
        </span>

        <Menu>
          <MenuTrigger asChild>
            <IconButton label="更多操作" tooltip="更多操作" variant="ghost">
              <MoreHorizontal aria-hidden="true" className="size-4.5" />
            </IconButton>
          </MenuTrigger>
          <MenuContent>
            <MenuItem
              disabled={Boolean(compactDisabledReason) || compactBusy}
              description={compactDisabledReason ?? undefined}
              onSelect={onCompact}
            >
              {compactBusy ? "压缩中…" : "手动压缩上下文"}
            </MenuItem>
            <MenuItem disabled={!canDelete} onSelect={onCopySessionId}>
              复制会话 ID
            </MenuItem>
            <MenuItem danger disabled={!canDelete} onSelect={onDeleteSession}>
              删除会话
            </MenuItem>
            <MenuSeparator />
            <MenuItem onSelect={onNewChat}>新建对话</MenuItem>
          </MenuContent>
        </Menu>
      </div>
    </header>
  );
}
