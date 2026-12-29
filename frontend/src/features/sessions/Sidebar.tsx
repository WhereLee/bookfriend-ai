import { useMemo, useState } from "react";
import {
  BookOpen,
  Copy,
  MoreHorizontal,
  Pencil,
  Moon,
  Plus,
  RefreshCw,
  Search,
  Sun,
  Trash2,
  X,
} from "lucide-react";

import type { HealthPayload, SessionSummary } from "@/api/types";
import { Button } from "@/components/ui/Button";
import { Dialog } from "@/components/ui/Dialog";
import { Menu, MenuContent, MenuItem, MenuTrigger } from "@/components/ui/DropdownMenu";
import { IconButton } from "@/components/ui/IconButton";
import { Spinner } from "@/components/ui/Spinner";
import { cn } from "@/lib/cn";
import { formatSessionTime, groupSessionsByDay } from "@/lib/format";
import { SESSION_PHASE_LABEL, sessionSummaryStatus, sidebarHealthStatus } from "@/lib/sessionState";
import { RenameSessionDialog } from "./RenameSessionDialog";

export interface SidebarProps {
  sessions: SessionSummary[];
  sessionsLoading: boolean;
  sessionsError: string | null;
  activeSessionId: string | null;
  health: HealthPayload | null;
  healthLoading: boolean;
  healthError: string | null;
  theme: "dark" | "light";
  onToggleTheme: () => void;
  onNewChat: () => void;
  onSelectSession: (sessionId: string) => void;
  onDeleteSession: (session: SessionSummary) => void;
  onRenameSession?: (session: SessionSummary, title: string) => Promise<void> | void;
  onCopySessionId: (session: SessionSummary) => void;
  onOpenInspector: () => void;
  onRefreshSessions: () => void;
  brandTitle?: string;
  backToShelfLabel?: string;
  onBackToShelf?: () => void;
}

interface SidebarContentProps extends SidebarProps {
  onClose?: () => void;
  onNavigate?: () => void;
}

function HealthStatus({
  health,
  healthLoading,
  healthError,
  onOpenInspector,
}: Pick<SidebarProps, "health" | "healthLoading" | "healthError" | "onOpenInspector">) {
  const status = sidebarHealthStatus({ health, healthLoading, healthError });
  return (
    <button
      type="button"
      onClick={onOpenInspector}
      title="运行状态"
      className="health-card text-fg-muted hover:bg-surface-hover hover:text-fg focus-visible:ring-accent flex min-h-9 min-w-0 flex-1 items-center gap-2 rounded-md px-1.5 text-left text-xs transition-colors focus-visible:ring-2 focus-visible:outline-none"
      aria-label={`运行状态：${status.label}`}
    >
      {healthLoading ? (
        <Spinner className="text-fg-subtle size-3 shrink-0" />
      ) : status.showDot ? (
        <span aria-hidden="true" className={cn("status-dot shrink-0", status.textClass)} />
      ) : null}
      <span className={cn("min-w-0 flex-1 truncate", status.textClass)}>{status.label}</span>
    </button>
  );
}

function SessionRow({
  session,
  active,
  onSelect,
  onDelete,
  onRename,
  onCopyId,
  onNavigate,
}: {
  session: SessionSummary;
  active: boolean;
  onSelect: (sessionId: string) => void;
  onDelete: (session: SessionSummary) => void;
  onRename?: (session: SessionSummary) => void;
  onCopyId: (session: SessionSummary) => void;
  onNavigate?: () => void;
}) {
  const status = sessionSummaryStatus(session);
  return (
    <li className="session-row group relative min-w-0">
      <button
        type="button"
        onClick={() => {
          onSelect(session.id);
          onNavigate?.();
        }}
        aria-current={active ? "page" : undefined}
        className={cn(
          "session-item focus-visible:ring-accent flex min-h-[44px] w-full flex-col justify-center rounded-md py-1.5 pr-9 pl-2.5 text-left transition-colors focus-visible:ring-2 focus-visible:outline-none",
          active ? "bg-surface-strong" : "hover:bg-surface/70",
        )}
      >
        <span className="session-title text-fg block truncate text-[12.5px] font-medium">
          {session.title || "新对话"}
        </span>
        <span className="session-meta text-fg-subtle mt-1 flex min-w-0 items-center gap-1.5 text-xs">
          {status.running ? (
            <span className="text-info inline-flex shrink-0 items-center gap-1">
              <span className="status-dot" data-pulse="true" aria-hidden="true" />
              {SESSION_PHASE_LABEL.running}
            </span>
          ) : null}
          {status.needsResume ? (
            <span className="text-warning shrink-0">{SESSION_PHASE_LABEL["needs-resume"]}</span>
          ) : null}
          <span className="shrink-0">{formatSessionTime(session.updatedAt)}</span>
        </span>
      </button>
      <div className="absolute top-1/2 right-0.5 -translate-y-1/2 opacity-100 transition-opacity md:opacity-0 md:group-hover:opacity-100 md:focus-within:opacity-100">
        <Menu>
          <MenuTrigger asChild>
            <IconButton
              label={`会话操作：${session.title || "新对话"}`}
              tooltip="会话操作"
              size="icon-sm"
              variant="ghost"
              className="text-fg-muted hover:text-fg"
            >
              <MoreHorizontal aria-hidden="true" className="size-4" />
            </IconButton>
          </MenuTrigger>
          <MenuContent>
            {onRename ? (
              <MenuItem
                icon={<Pencil aria-hidden="true" className="size-3.5" />}
                onSelect={() => onRename(session)}
              >
                重命名会话
              </MenuItem>
            ) : null}
            <MenuItem
              icon={<Copy aria-hidden="true" className="size-3.5" />}
              onSelect={() => onCopyId(session)}
            >
              复制会话 ID
            </MenuItem>
            <MenuItem
              icon={<Trash2 aria-hidden="true" className="size-3.5" />}
              danger
              onSelect={() => onDelete(session)}
            >
              删除会话
            </MenuItem>
          </MenuContent>
        </Menu>
      </div>
    </li>
  );
}

export function SidebarContent({
  sessions,
  sessionsLoading,
  sessionsError,
  activeSessionId,
  health,
  healthLoading,
  healthError,
  theme,
  onToggleTheme,
  onNewChat,
  onSelectSession,
  onDeleteSession,
  onRenameSession,
  onCopySessionId,
  onOpenInspector,
  onRefreshSessions,
  brandTitle,
  backToShelfLabel,
  onBackToShelf,
  onClose,
  onNavigate,
}: SidebarContentProps) {
  const [query, setQuery] = useState("");
  const [renameTarget, setRenameTarget] = useState<SessionSummary | null>(null);
  const normalized = query.trim().toLowerCase();
  const filtered = useMemo(() => {
    if (!normalized) return sessions;
    return sessions.filter(
      (session) =>
        session.title.toLowerCase().includes(normalized) ||
        session.id.toLowerCase().includes(normalized),
    );
  }, [sessions, normalized]);
  const groups = useMemo(() => groupSessionsByDay(filtered), [filtered]);

  return (
    <div className="sidebar-canvas bg-sidebar text-fg flex h-full min-h-0 w-full min-w-0 flex-col overflow-hidden">
      <div className="flex shrink-0 items-center justify-between gap-2 px-3 pt-3 pb-2">
        <div
          className="text-fg min-w-0 truncate px-1.5 text-[13px] font-semibold"
          title={brandTitle ?? "Local Harness"}
        >
          {brandTitle ?? "Local Harness"}
        </div>
        {onClose ? (
          <IconButton
            label="关闭会话列表"
            tooltip="关闭"
            size="icon-sm"
            variant="ghost"
            showTooltip={false}
            onClick={onClose}
          >
            <X aria-hidden="true" className="size-4" />
          </IconButton>
        ) : null}
      </div>

      <div className="shrink-0 space-y-2 px-3 pb-2">
        <Button
          variant="outline"
          size="md"
          onClick={() => {
            onNewChat();
            onNavigate?.();
          }}
          className="new-chat w-full justify-start"
        >
          <Plus aria-hidden="true" className="size-4" />
          新对话
        </Button>
        {onBackToShelf ? (
          <div data-shelf-entry className="w-full">
            <Button
              variant="secondary"
              size="md"
              aria-label={backToShelfLabel ?? "返回"}
              onClick={() => {
                onNavigate?.();
                onBackToShelf();
              }}
              className="w-full justify-start"
            >
              <BookOpen aria-hidden="true" className="size-4" />
              <span>{backToShelfLabel ?? "返回"}</span>
            </Button>
          </div>
        ) : null}
        <div className="relative">
          <label htmlFor="session-search" className="sr-only">
            搜索会话
          </label>
          <Search
            aria-hidden="true"
            className="text-fg-subtle pointer-events-none absolute top-1/2 left-2.5 size-3.5 -translate-y-1/2"
          />
          <input
            id="session-search"
            type="search"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === "Escape") {
                event.stopPropagation();
                setQuery("");
                event.currentTarget.blur();
              }
            }}
            placeholder="搜索会话标题或 ID…"
            autoComplete="off"
            spellCheck={false}
            className="border-line bg-surface/60 text-fg placeholder:text-fg-subtle focus:border-line-strong focus:border-line-strong h-9 w-full rounded-md border pr-14 pl-8 text-[12px] transition-colors outline-none"
          />
          {query ? (
            <button
              type="button"
              aria-label="清除搜索"
              onClick={() => setQuery("")}
              className="text-fg-subtle hover:bg-surface-hover hover:text-fg absolute top-1/2 right-1.5 flex size-8 -translate-y-1/2 items-center justify-center rounded-lg"
            >
              <X aria-hidden="true" className="size-3.5" />
            </button>
          ) : (
            <span className="text-fg-subtle pointer-events-none absolute top-1/2 right-2.5 hidden -translate-y-1/2 text-xs md:block">
              Ctrl K
            </span>
          )}
        </div>
      </div>

      <nav
        aria-label="会话列表"
        className="min-h-0 min-w-0 flex-1 overflow-x-hidden overflow-y-auto px-2 pb-2"
      >
        {sessionsLoading ? (
          <div className="space-y-1 px-1 py-1" role="status" aria-label="正在加载会话">
            {[0, 1, 2, 3].map((item) => (
              <div key={item} className="bg-surface/60 h-9 animate-pulse rounded-md" />
            ))}
          </div>
        ) : sessionsError ? (
          <div role="alert" className="text-fg-subtle mx-1.5 mt-2 text-xs leading-5">
            <div className="text-danger font-medium">会话列表加载失败</div>
            <div className="mt-0.5 break-words">{sessionsError}</div>
            <Button variant="ghost" size="sm" onClick={onRefreshSessions} className="mt-1 -ml-2">
              <RefreshCw aria-hidden="true" className="size-3" />
              重试
            </Button>
          </div>
        ) : sessions.length === 0 ? (
          <div className="text-fg-subtle px-2.5 py-6 text-xs">还没有会话</div>
        ) : filtered.length === 0 ? (
          <div className="px-2.5 py-6">
            <div className="text-fg-muted text-[12px]">没有匹配的会话</div>
            <Button variant="ghost" size="sm" onClick={() => setQuery("")} className="mt-1 -ml-2">
              清除搜索
            </Button>
          </div>
        ) : (
          groups.map((group) => (
            <div key={group.key} className="mb-1">
              <div className="text-fg-subtle px-2.5 pt-3 pb-1 text-xs font-medium">
                {group.label}
              </div>
              <ul className="space-y-0.5">
                {group.sessions.map((session) => (
                  <SessionRow
                    key={session.id}
                    session={session}
                    active={session.id === activeSessionId}
                    onSelect={onSelectSession}
                    onDelete={onDeleteSession}
                    onRename={onRenameSession ? setRenameTarget : undefined}
                    onCopyId={onCopySessionId}
                    onNavigate={onNavigate}
                  />
                ))}
              </ul>
            </div>
          ))
        )}
      </nav>

      <div className="border-line shrink-0 border-t px-2.5 py-2 pb-[max(0.5rem,env(safe-area-inset-bottom))]">
        <div className="flex items-center gap-0.5">
          <HealthStatus
            health={health}
            healthLoading={healthLoading}
            healthError={healthError}
            onOpenInspector={onOpenInspector}
          />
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
          <IconButton
            label="刷新会话列表"
            tooltip="刷新会话列表"
            size="icon-sm"
            variant="ghost"
            onClick={onRefreshSessions}
          >
            <RefreshCw aria-hidden="true" className="size-4" />
          </IconButton>
        </div>
      </div>
      {renameTarget ? (
        <RenameSessionDialog
          key={renameTarget.id}
          open
          initialTitle={renameTarget.title || ""}
          onOpenChange={(open) => {
            if (!open) setRenameTarget(null);
          }}
          onSubmit={async (title) => {
            const target = renameTarget;
            if (!target || !onRenameSession) return;
            await onRenameSession(target, title);
            setRenameTarget(null);
          }}
        />
      ) : null}
    </div>
  );
}

export function Sidebar(props: SidebarProps) {
  return (
    <aside className="sidebar-canvas border-line hidden h-full w-[280px] shrink-0 overflow-hidden border-r lg:flex">
      <SidebarContent {...props} />
    </aside>
  );
}

export function MobileSidebar({
  open,
  onOpenChange,
  ...props
}: SidebarProps & {
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  return (
    <Dialog
      open={open}
      onOpenChange={onOpenChange}
      side="left"
      title="会话"
      description="会话列表"
      hideHeader
    >
      <SidebarContent
        {...props}
        onClose={() => onOpenChange(false)}
        onNavigate={() => onOpenChange(false)}
      />
    </Dialog>
  );
}
