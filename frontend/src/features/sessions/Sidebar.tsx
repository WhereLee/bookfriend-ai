import { useMemo, useState } from "react";
import { Copy, MoreHorizontal, Moon, Plus, RefreshCw, Search, Sun, Trash2, X } from "lucide-react";

import type { HealthPayload, SessionSummary } from "@/api/types";
import { BrandMark } from "@/components/BrandMark";
import { Button } from "@/components/ui/Button";
import { Dialog } from "@/components/ui/Dialog";
import { Menu, MenuContent, MenuItem, MenuTrigger } from "@/components/ui/DropdownMenu";
import { IconButton } from "@/components/ui/IconButton";
import { Kbd } from "@/components/ui/Kbd";
import { Spinner } from "@/components/ui/Spinner";
import { cn } from "@/lib/cn";
import { formatSessionTime, groupSessionsByDay } from "@/lib/format";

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
  onCopySessionId: (session: SessionSummary) => void;
  onOpenInspector: () => void;
  onRefreshSessions: () => void;
}

interface SidebarContentProps extends SidebarProps {
  onClose?: () => void;
  onNavigate?: () => void;
}

function HealthCard({
  health,
  healthLoading,
  healthError,
  onOpenInspector,
}: Pick<SidebarProps, "health" | "healthLoading" | "healthError" | "onOpenInspector">) {
  let dotClass = "text-fg-subtle";
  let title = "正在读取服务状态…";
  let subtitle = "点击查看运行状态";
  if (healthError) {
    dotClass = "text-danger";
    title = "服务状态未知";
    subtitle = "本地服务暂不可达";
  } else if (!healthLoading && health) {
    if (health.modelConfigured) {
      dotClass = "text-success";
      title = `${health.provider} · ${health.model}`;
      subtitle = "模型已就绪 · 点击查看运行状态";
    } else {
      dotClass = "text-warning";
      title = "模型未配置";
      subtitle = "设置 .env 后重启本地服务";
    }
  }
  return (
    <button
      type="button"
      onClick={onOpenInspector}
      className="health-card border-line bg-surface/55 hover:border-line-strong hover:bg-surface-strong focus-visible:ring-accent flex min-h-11 min-w-0 flex-1 items-center gap-2 rounded-xl border px-2.5 py-1.5 text-left transition-colors focus-visible:ring-2 focus-visible:outline-none"
      aria-label={`运行状态：${title}。${subtitle}`}
    >
      {healthLoading ? (
        <Spinner className="text-fg-subtle size-3 shrink-0" />
      ) : (
        <span aria-hidden="true" className={cn("status-dot shrink-0", dotClass)} />
      )}
      <span className="min-w-0 flex-1">
        <span className="text-fg block truncate text-[11.5px] font-medium">{title}</span>
        <span className="text-fg-subtle block truncate text-[10px]">{subtitle}</span>
      </span>
    </button>
  );
}

function SessionRow({
  session,
  active,
  onSelect,
  onDelete,
  onCopyId,
  onNavigate,
}: {
  session: SessionSummary;
  active: boolean;
  onSelect: (sessionId: string) => void;
  onDelete: (session: SessionSummary) => void;
  onCopyId: (session: SessionSummary) => void;
  onNavigate?: () => void;
}) {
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
          "session-item focus-visible:ring-accent flex min-h-[56px] w-full flex-col justify-center rounded-xl border py-2 pr-10 pl-2.5 text-left transition-colors focus-visible:ring-2 focus-visible:outline-none",
          active
            ? "border-line-strong bg-surface-strong shadow-[inset_2px_0_0_var(--accent)]"
            : "hover:border-line hover:bg-surface/65 border-transparent",
        )}
      >
        <span className="session-title text-fg block truncate text-[13px] font-medium">
          {session.title || "新对话"}
        </span>
        <span className="session-meta text-fg-subtle mt-1 flex min-w-0 items-center gap-1.5 text-[10.5px]">
          {session.status === "running" ? (
            <span className="text-info inline-flex shrink-0 items-center gap-1">
              <span className="status-dot" data-pulse="true" aria-hidden="true" />
              生成中
            </span>
          ) : null}
          {session.needsResume ? <span className="text-warning shrink-0">待恢复</span> : null}
          <span className="shrink-0">{formatSessionTime(session.updatedAt)}</span>
          <span aria-hidden="true">·</span>
          <span className="truncate">{session.eventCount} 事件</span>
        </span>
      </button>
      <div className="absolute top-1/2 right-1 -translate-y-1/2 opacity-100 transition-opacity md:opacity-0 md:group-hover:opacity-100 md:focus-within:opacity-100">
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
  onCopySessionId,
  onOpenInspector,
  onRefreshSessions,
  onClose,
  onNavigate,
}: SidebarContentProps) {
  const [query, setQuery] = useState("");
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
      <div className="flex shrink-0 items-center justify-between gap-2 px-4 pt-4 pb-3">
        <div className="flex min-w-0 items-center gap-2.5">
          <BrandMark size="md" />
          <div className="min-w-0">
            <div className="text-fg truncate text-[13.5px] font-semibold tracking-[-0.01em]">
              Local Harness
            </div>
            <div className="text-fg-subtle truncate text-[10.5px]">本地单用户工作台</div>
          </div>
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

      <div className="shrink-0 space-y-2 px-3 pb-3">
        <Button
          variant="primary"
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
            className="border-line bg-surface/65 text-fg placeholder:text-fg-subtle focus:border-accent/55 focus:ring-accent/25 h-10 w-full rounded-[10px] border pr-16 pl-8 text-[12.5px] transition-colors outline-none focus:ring-2"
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
            <span className="pointer-events-none absolute top-1/2 right-2 hidden -translate-y-1/2 items-center gap-1 md:flex">
              <Kbd>Ctrl</Kbd>
              <Kbd>K</Kbd>
            </span>
          )}
        </div>
      </div>

      <nav
        aria-label="会话列表"
        className="min-h-0 min-w-0 flex-1 overflow-x-hidden overflow-y-auto px-2 pb-2"
      >
        {sessionsLoading ? (
          <div className="space-y-2 px-1 py-1" role="status" aria-label="正在加载会话">
            {[0, 1, 2, 3].map((item) => (
              <div
                key={item}
                className="border-line bg-surface/40 h-[56px] animate-pulse rounded-xl border"
              />
            ))}
          </div>
        ) : sessionsError ? (
          <div
            role="alert"
            className="border-danger/30 bg-danger-soft text-danger mx-1 mt-2 rounded-xl border px-3 py-2.5 text-[11.5px] leading-5"
          >
            <div className="text-fg font-medium">会话列表加载失败</div>
            <div className="text-fg-muted mt-0.5 break-words">{sessionsError}</div>
            <Button variant="ghost" size="sm" onClick={onRefreshSessions} className="mt-1.5">
              <RefreshCw aria-hidden="true" className="size-3" />
              重试
            </Button>
          </div>
        ) : sessions.length === 0 ? (
          <div className="border-line mx-2 mt-3 rounded-xl border border-dashed px-3 py-4 text-center">
            <div className="text-fg text-[12px] font-medium">还没有会话</div>
            <p className="text-fg-subtle mt-1 text-[11px] leading-5">
              输入第一条消息，即可开始一个本地会话。
            </p>
          </div>
        ) : filtered.length === 0 ? (
          <div className="border-line mx-2 mt-3 rounded-xl border border-dashed px-3 py-4 text-center">
            <div className="text-fg text-[12px] font-medium">没有匹配的会话</div>
            <p className="text-fg-subtle mt-1 text-[11px] leading-5">
              没有标题或 ID 包含 “{query.trim()}” 的会话。
            </p>
            <Button variant="ghost" size="sm" onClick={() => setQuery("")} className="mt-1.5">
              清除搜索
            </Button>
          </div>
        ) : (
          groups.map((group) => (
            <div key={group.key} className="mb-1">
              <div className="text-fg-subtle px-2 pt-2 pb-1 text-[10px] font-semibold tracking-[0.1em] uppercase">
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
                    onCopyId={onCopySessionId}
                    onNavigate={onNavigate}
                  />
                ))}
              </ul>
            </div>
          ))
        )}
      </nav>

      <div className="border-line shrink-0 border-t px-3 pt-3 pb-3">
        <div className="flex items-center gap-1.5">
          <HealthCard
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
        <p className="text-fg-subtle mt-2.5 px-1 text-[10px] leading-4">
          仅本机运行 · 无账号 · 无配额 · 数据不离开这台机器
        </p>
      </div>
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
      title="会话与导航"
      description="会话列表、新建对话与本地运行状态"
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
