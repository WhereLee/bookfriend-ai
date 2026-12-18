import {
  Copy,
  Menu as MenuIcon,
  Minimize2,
  MoreHorizontal,
  PanelRight,
  Square,
  Trash2,
} from "lucide-react";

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
import { Tooltip } from "@/components/ui/Tooltip";
import type { ConnectionState } from "@/features/thread/useThread";
import { cn } from "@/lib/cn";
import { formatNumber, formatPercent } from "@/lib/format";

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
  onOpenInspectorOverview: () => void;
  onCancel: () => void;
  cancelBusy: boolean;
  onCompact: () => void;
  compactBusy: boolean;
  compactDisabledReason: string | null;
  onCopySessionId: () => void;
  onDeleteSession: () => void;
  onNewChat: () => void;
}

function statusOf(
  view: SessionView | null,
  modelConfigured: boolean | null,
): {
  label: string;
  dotClass: string;
  pulse: boolean;
  detail?: string;
} {
  if (view?.needsResume) {
    return { label: "待恢复", dotClass: "text-warning", pulse: false };
  }
  if ((view?.pendingApprovals?.length ?? 0) > 0) {
    return {
      label: "等待审批",
      dotClass: "text-warning",
      pulse: false,
    };
  }
  if (view?.busy) {
    return { label: "压缩中", dotClass: "text-info", pulse: true };
  }
  if (view?.status === "running") {
    return { label: "生成中", dotClass: "text-info", pulse: true };
  }
  if (modelConfigured === false) {
    return { label: "模型未配置", dotClass: "text-warning", pulse: false };
  }
  return { label: "空闲", dotClass: "text-success", pulse: false };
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
  onOpenInspectorOverview,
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
  const eventCount = view?.eventCount ?? 0;
  const pendingCount = view?.pendingApprovals?.length ?? 0;
  const tokens = view?.contextTokens;
  const windowSize = view?.contextWindow;
  const hasContext =
    Number.isFinite(tokens) && Number.isFinite(windowSize) && (windowSize ?? 0) > 0;
  const rawPercent = hasContext
    ? Math.min(100, Math.max(0, ((tokens ?? 0) / (windowSize ?? 1)) * 100))
    : null;
  const percent = rawPercent === null ? null : Math.round(rawPercent);
  const threshold = view?.compactThresholdTokens;
  const contextWarn =
    Boolean(view?.compactEnabled) &&
    typeof tokens === "number" &&
    typeof threshold === "number" &&
    threshold > 0 &&
    tokens >= threshold;
  const contextOver =
    typeof tokens === "number" &&
    typeof windowSize === "number" &&
    windowSize > 0 &&
    tokens >= windowSize;
  const inspectorAttention =
    pendingCount > 0 ||
    (view?.jobs.jobs ?? []).some((job) => job.status === "running") ||
    (view?.subagents.subagents ?? []).some((child) => child.status === "running") ||
    modelConfigured === false;
  const connectionDetail =
    connection === "reconnecting"
      ? "连接重连中"
      : connection === "closed" || connection === "error"
        ? "连接已关闭"
        : null;
  const canStop = Boolean(sessionId) && (running || busy);
  const canDelete = Boolean(sessionId);

  return (
    <header className="topbar border-line bg-canvas/88 relative z-20 flex min-h-[60px] shrink-0 items-center gap-2 border-b px-2.5 py-2 backdrop-blur sm:gap-3 sm:px-5">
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
              className="text-fg truncate text-[14px] font-semibold tracking-[-0.01em] sm:text-[15px]"
              title={title}
            >
              {title}
            </h1>
          </div>
          <div className="text-fg-subtle mt-0.5 flex min-w-0 flex-wrap items-center gap-x-1.5 gap-y-0.5 text-[11px]">
            <span role="status" aria-live="polite" className="inline-flex items-center gap-1.5">
              <span
                aria-hidden="true"
                className={cn("status-dot", status.dotClass)}
                data-pulse={status.pulse ? "true" : undefined}
              />
              <span className="text-fg-muted font-medium">{status.label}</span>
            </span>
            {status.detail ? <span>· {status.detail}</span> : null}
            {sessionId ? (
              <>
                <span aria-hidden="true">·</span>
                <span>{eventCount} 事件</span>
              </>
            ) : null}
            {connectionDetail ? <span className="text-warning">· {connectionDetail}</span> : null}
            {(view?.pendingInputs?.length ?? 0) > 0 && !view?.needsResume ? (
              <span className="text-info">· 排队 {view?.pendingInputs.length}</span>
            ) : null}
          </div>
        </div>
      </div>

      <div className="flex shrink-0 items-center gap-1 sm:gap-1.5">
        {sessionId ? (
          <Tooltip
            content={
              hasContext
                ? `上下文 ${formatNumber(tokens ?? undefined)} / ${formatNumber(windowSize ?? undefined)} tokens（${percent}%）${
                    view?.compactEnabled && threshold
                      ? ` · 自动压缩阈值 ${formatNumber(threshold)}`
                      : ""
                  }`
                : "点击查看上下文与运行状态"
            }
          >
            <button
              type="button"
              onClick={onOpenInspectorOverview}
              className={cn(
                "context-meter border-line bg-surface/55 text-fg-muted hover:border-line-strong hover:bg-surface-strong focus-visible:ring-accent hidden min-h-9 items-center gap-2 rounded-[10px] border px-2.5 text-[11px] transition-colors focus-visible:ring-2 focus-visible:outline-none md:inline-flex",
                contextWarn && "border-warning/35 text-warning",
                contextOver && "border-danger/40 text-danger",
              )}
              aria-label={
                hasContext
                  ? `上下文占用 ${percent}%${contextWarn ? "，已超过压缩阈值" : ""}`
                  : "查看上下文与运行状态"
              }
            >
              <span className="hidden lg:inline">上下文</span>
              <span
                role="progressbar"
                aria-valuemin={0}
                aria-valuemax={100}
                aria-valuenow={percent ?? 0}
                aria-label="上下文占用"
                className="bg-surface-strong h-1.5 w-14 overflow-hidden rounded-full"
              >
                <span
                  aria-hidden="true"
                  className={cn(
                    "block h-full rounded-full transition-[width] duration-300",
                    contextOver ? "bg-danger" : contextWarn ? "bg-warning" : "bg-accent",
                  )}
                  style={{
                    width: `${rawPercent === null ? 0 : Math.min(100, Math.max(rawPercent, (tokens ?? 0) > 0 ? 1 : 0))}%`,
                  }}
                />
              </span>
              <span className="text-fg font-mono text-[10.5px] tabular-nums">
                {percent === null ? "—" : formatPercent(tokens ?? 0, windowSize ?? 1)}
              </span>
            </button>
          </Tooltip>
        ) : null}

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
              <Square aria-hidden="true" className="size-3.5 fill-current" />
            )}
            <span>停止</span>
          </Button>
        ) : null}

        <Tooltip content={inspectorOpen ? "收起运行状态" : "打开运行状态"}>
          <span className="relative inline-flex">
            <IconButton
              label={inspectorOpen ? "收起运行状态" : "打开运行状态"}
              tooltip={inspectorOpen ? "收起运行状态" : "打开运行状态"}
              variant="ghost"
              onClick={onToggleInspector}
              aria-expanded={inspectorOpen}
              className={cn(inspectorOpen && "bg-surface-strong text-fg")}
              showTooltip={false}
            >
              <PanelRight aria-hidden="true" className="size-4.5" />
            </IconButton>
            {inspectorAttention ? (
              <span
                aria-hidden="true"
                className="bg-accent pointer-events-none absolute top-2 right-2 size-1.5 rounded-full"
              />
            ) : null}
          </span>
        </Tooltip>

        <Menu>
          <MenuTrigger asChild>
            <IconButton label="更多操作" tooltip="更多操作" variant="ghost">
              <MoreHorizontal aria-hidden="true" className="size-4.5" />
            </IconButton>
          </MenuTrigger>
          <MenuContent>
            <MenuItem
              icon={<Minimize2 aria-hidden="true" className="size-3.5" />}
              disabled={Boolean(compactDisabledReason) || compactBusy}
              description={compactDisabledReason ?? undefined}
              onSelect={onCompact}
            >
              {compactBusy ? "压缩中…" : "手动压缩上下文"}
            </MenuItem>
            <MenuItem
              icon={<Copy aria-hidden="true" className="size-3.5" />}
              disabled={!canDelete}
              onSelect={onCopySessionId}
            >
              复制会话 ID
            </MenuItem>
            <MenuItem
              icon={<Trash2 aria-hidden="true" className="size-3.5" />}
              danger
              disabled={!canDelete}
              onSelect={onDeleteSession}
            >
              删除会话
            </MenuItem>
            <MenuSeparator />
            <MenuItem
              icon={<MenuIcon aria-hidden="true" className="size-3.5" />}
              onSelect={onNewChat}
            >
              新建对话
            </MenuItem>
          </MenuContent>
        </Menu>
      </div>
    </header>
  );
}
