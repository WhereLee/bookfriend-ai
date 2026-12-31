import { useState, type ReactNode } from "react";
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
import { RenameSessionDialog } from "./RenameSessionDialog";
import {
  TONE_TEXT_CLASS,
  connectionNotice,
  sessionFlags,
  threadState,
  topbarStatus,
} from "@/lib/sessionState";

export interface TopbarProps {
  sessionId: string | null;
  view: SessionView | null;
  sessionTitle?: string;
  subagentsEnabled?: boolean;
  readOnly?: boolean;
  health: HealthPayload | null;
  healthError: string | null;
  connection: ConnectionState;
  inspectorOpen: boolean;
  cloudAction?: ReactNode;
  onOpenSidebar: () => void;
  onToggleInspector: () => void;
  onCancel: () => void;
  cancelBusy: boolean;
  onCompact: () => void;
  compactBusy: boolean;
  compactDisabledReason: string | null;
  onCopySessionId: () => void;
  onDeleteSession: () => void;
  onRenameSession?: (title: string) => Promise<void> | void;
  onNewChat: () => void;
  onExportMarkdown?: () => void;
  onExportJson?: () => void;
  exportBusy?: boolean;
}

export function Topbar({
  sessionId,
  view,
  sessionTitle,
  subagentsEnabled = true,
  readOnly = false,
  health,
  healthError,
  connection,
  inspectorOpen,
  cloudAction,
  onOpenSidebar,
  onToggleInspector,
  onCancel,
  cancelBusy,
  onCompact,
  compactBusy,
  compactDisabledReason,
  onCopySessionId,
  onDeleteSession,
  onRenameSession,
  onNewChat,
  onExportMarkdown,
  onExportJson,
  exportBusy = false,
}: TopbarProps) {
  const modelConfigured = healthError ? null : health ? health.modelConfigured : null;
  const stateOptions = { subagentsEnabled };
  const status = topbarStatus(view, modelConfigured, stateOptions);
  const [renameOpen, setRenameOpen] = useState(false);
  const title = sessionTitle || view?.title || (sessionId ? "会话" : "新对话");
  const flags = sessionFlags(view, sessionId, stateOptions);
  const connectionDetail = connectionNotice(connection);
  const state = threadState(view, sessionId, stateOptions);

  return (
    <header
      className="topbar border-line bg-canvas relative z-20 flex min-h-[52px] shrink-0 items-center gap-2 border-b px-2.5 py-1.5 sm:gap-3 sm:px-5"
      data-thread-state={state}
      data-session-status={view?.status ?? (sessionId ? "loading" : "idle")}
      data-busy={flags.busy ? "true" : "false"}
      data-approval-pending={flags.approvalCount > 0 ? "true" : "false"}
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
          <div className="flex min-w-0 items-center gap-2">
            <h1
              className="text-fg min-w-0 truncate text-[13.5px] font-medium sm:text-[14px]"
              title={title}
            >
              {title}
            </h1>
          </div>
          {status || connectionDetail || flags.queuedInputCount > 0 ? (
            <div className="text-fg-subtle mt-0.5 flex min-w-0 flex-wrap items-center gap-x-2 gap-y-0.5 text-xs">
              {status ? (
                <span role="status" aria-live="polite" className="inline-flex items-center gap-1.5">
                  <span
                    aria-hidden="true"
                    className={cn("status-dot", TONE_TEXT_CLASS[status.tone])}
                    data-pulse={status.pulse ? "true" : undefined}
                  />
                  <span className={cn("font-medium", TONE_TEXT_CLASS[status.tone])}>
                    {status.label}
                  </span>
                </span>
              ) : null}
              {connectionDetail ? <span className="text-warning">{connectionDetail}</span> : null}
              {flags.queuedInputCount > 0 ? (
                <span className="text-fg-subtle">排队 {flags.queuedInputCount}</span>
              ) : null}
            </div>
          ) : null}
        </div>
      </div>

      <div className="flex shrink-0 items-center gap-0.5 sm:gap-1">
        {cloudAction}
        {flags.canStop && !readOnly ? (
          <Button
            variant="ghost"
            size="sm"
            onClick={onCancel}
            disabled={cancelBusy}
            className="stop-button text-danger hover:bg-danger-soft"
            aria-label={
              flags.busy && !flags.running
                ? "停止压缩"
                : flags.researching && !flags.running
                  ? "停止后台运行"
                  : "停止生成"
            }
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
          {flags.backgroundActivity ? (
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
            <MenuItem
              disabled={!sessionId || readOnly || !onRenameSession}
              onSelect={() => setRenameOpen(true)}
            >
              重命名会话
            </MenuItem>
            <MenuItem disabled={!flags.canDelete} onSelect={onCopySessionId}>
              复制会话 ID
            </MenuItem>
            <MenuItem
              disabled={!sessionId || exportBusy || !onExportMarkdown}
              onSelect={onExportMarkdown}
            >
              {exportBusy ? "导出中…" : "导出会话 Markdown"}
            </MenuItem>
            <MenuItem disabled={!sessionId || exportBusy || !onExportJson} onSelect={onExportJson}>
              导出会话 JSON
            </MenuItem>
            <MenuItem danger disabled={!flags.canDelete} onSelect={onDeleteSession}>
              删除会话
            </MenuItem>
            <MenuSeparator />
            <MenuItem onSelect={onNewChat}>新建对话</MenuItem>
          </MenuContent>
        </Menu>
      </div>
      {renameOpen ? (
        <RenameSessionDialog
          key={sessionId ?? "new"}
          open
          initialTitle={title}
          onOpenChange={setRenameOpen}
          onSubmit={async (nextTitle) => {
            if (!onRenameSession) return;
            await onRenameSession(nextTitle);
          }}
        />
      ) : null}
    </header>
  );
}
