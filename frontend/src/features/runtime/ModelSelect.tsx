import { useId, useMemo, useState } from "react";
import { Check, ChevronDown, Search } from "lucide-react";
import { Popover as PopoverPrimitive } from "radix-ui";

import type { HealthPayload, ModelRouteInfo } from "@/api/types";
import { Spinner } from "@/components/ui/Spinner";
import { cn } from "@/lib/cn";
import { formatNumber } from "@/lib/format";

export interface ModelSelectProps {
  health: HealthPayload | null;
  busy?: boolean;
  running?: boolean;
  disabled?: boolean;
  onSelectModel: (route: ModelRouteInfo) => void;
}

function isActiveRoute(health: HealthPayload, route: ModelRouteInfo): boolean {
  return (
    health.provider === route.provider &&
    health.model === route.model &&
    health.protocol === route.protocol
  );
}

function routeMatches(route: ModelRouteInfo, query: string): boolean {
  const needle = query.trim().toLowerCase();
  if (!needle) return true;
  const haystack =
    `${route.provider} ${route.model} ${route.protocol} ${route.cloud ? "云端 订阅" : ""}`.toLowerCase();
  return haystack.includes(needle);
}

export function ModelSelect({
  health,
  busy = false,
  running = false,
  disabled = false,
  onSelectModel,
}: ModelSelectProps) {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const searchId = useId();
  const routes = useMemo(() => health?.routes ?? [], [health]);
  const showSearch = routes.length > 3;
  const filtered = useMemo(
    () => routes.filter((route) => routeMatches(route, showSearch ? query : "")),
    [routes, query, showSearch],
  );
  const grouped = useMemo(() => {
    const groups = new Map<string, ModelRouteInfo[]>();
    for (const route of filtered) {
      const list = groups.get(route.provider) ?? [];
      list.push(route);
      groups.set(route.provider, list);
    }
    return [...groups.entries()];
  }, [filtered]);

  if (!health || !health.modelConfigured || routes.length === 0) {
    return null;
  }
  const currentHealth = health;

  const locked = disabled || busy || running;
  const title = running
    ? "当前会话运行中，无法切换模型"
    : disabled
      ? "当前不可切换模型"
      : `切换模型（当前 ${currentHealth.provider} / ${currentHealth.model}）`;

  function select(route: ModelRouteInfo) {
    if (locked) return;
    if (isActiveRoute(currentHealth, route)) {
      setOpen(false);
      return;
    }
    setOpen(false);
    setQuery("");
    onSelectModel(route);
  }

  return (
    <PopoverPrimitive.Root
      open={open}
      onOpenChange={(next) => {
        if (!next) setQuery("");
        setOpen(next && !locked);
      }}
    >
      <PopoverPrimitive.Trigger asChild>
        <button
          type="button"
          disabled={locked}
          aria-label={`选择模型，当前 ${currentHealth.provider} / ${currentHealth.model}`}
          title={title}
          className={cn(
            "model-select-trigger text-fg-muted hover:bg-surface-hover hover:text-fg focus-visible:ring-accent flex h-8 max-w-[min(18rem,55vw)] shrink-0 items-center gap-1.5 rounded-md px-2 text-xs transition-colors focus-visible:ring-2 focus-visible:outline-none disabled:cursor-not-allowed disabled:opacity-55 disabled:hover:bg-transparent",
          )}
        >
          {busy ? <Spinner className="text-fg-subtle size-3 shrink-0" /> : null}
          <span className="min-w-0 truncate font-mono">{currentHealth.model}</span>
          <span className="text-fg-subtle hidden min-w-0 truncate text-xs sm:inline">
            {currentHealth.provider}
          </span>
          <ChevronDown aria-hidden="true" className="text-fg-subtle size-3.5 shrink-0" />
        </button>
      </PopoverPrimitive.Trigger>
      <PopoverPrimitive.Portal>
        <PopoverPrimitive.Content
          align="start"
          side="top"
          sideOffset={8}
          collisionPadding={10}
          aria-label="选择模型"
          className="menu-content border-line-strong bg-surface-strong text-fg z-[60] flex w-[min(340px,calc(100vw-24px))] flex-col rounded-xl border p-1.5 text-sm shadow-2xl"
        >
          <div className="text-fg-subtle flex items-center justify-between gap-2 px-2 py-1 text-xs">
            <span>模型路由</span>
            <span className="font-mono">{currentHealth.model}</span>
          </div>
          {showSearch ? (
            <div className="relative m-1">
              <label htmlFor={searchId} className="sr-only">
                搜索模型
              </label>
              <Search
                aria-hidden="true"
                className="text-fg-subtle pointer-events-none absolute top-1/2 left-2 size-3.5 -translate-y-1/2"
              />
              <input
                id={searchId}
                value={query}
                onChange={(event) => setQuery(event.target.value)}
                placeholder="搜索模型或供应商"
                className="border-line bg-canvas text-fg placeholder:text-fg-subtle focus-visible:border-accent focus-visible:ring-accent/30 h-8 w-full rounded-md border pr-2 pl-7 text-xs outline-none focus-visible:ring-2"
                autoComplete="off"
                spellCheck={false}
              />
            </div>
          ) : null}
          <div
            role="radiogroup"
            aria-label="选择模型"
            className="max-h-[min(320px,50vh)] overflow-y-auto"
          >
            {grouped.length === 0 ? (
              <p className="text-fg-subtle px-2 py-3 text-xs">没有匹配的模型。</p>
            ) : (
              grouped.map(([provider, providerRoutes]) => (
                <div key={provider} className="mb-1 last:mb-0">
                  <div className="text-fg-subtle px-2 pt-1.5 pb-1 text-xs font-medium">
                    {provider}
                  </div>
                  {providerRoutes.map((route) => {
                    const active = isActiveRoute(currentHealth, route);
                    return (
                      <button
                        key={`${route.provider}:${route.model}:${route.protocol}`}
                        type="button"
                        role="radio"
                        aria-checked={active}
                        aria-label={
                          active
                            ? `当前模型 ${route.provider} / ${route.model}`
                            : `切换模型到 ${route.provider} / ${route.model}`
                        }
                        disabled={active || locked}
                        onClick={() => select(route)}
                        className={cn(
                          "focus-visible:ring-accent flex w-full items-start gap-2 rounded-lg px-2 py-1.5 text-left transition-colors focus-visible:ring-2 focus-visible:outline-none disabled:cursor-default",
                          active
                            ? "bg-surface-strong text-fg"
                            : "text-fg-muted hover:bg-surface-hover hover:text-fg disabled:hover:bg-transparent",
                        )}
                      >
                        <span className="mt-0.5 flex size-4 shrink-0 items-center justify-center">
                          {active ? (
                            <Check aria-hidden="true" className="text-accent size-3.5" />
                          ) : busy ? (
                            <Spinner className="size-3" />
                          ) : null}
                        </span>
                        <span className="min-w-0 flex-1">
                          <span className="flex items-center gap-2">
                            <span className="text-fg min-w-0 flex-1 truncate font-mono text-xs">
                              {route.model}
                            </span>
                            {route.cloud ? (
                              <span className="text-accent border-accent/40 shrink-0 rounded border px-1 text-[10px] leading-4">
                                云端
                              </span>
                            ) : null}
                            {active ? (
                              <span className="text-fg-subtle shrink-0 text-xs">当前</span>
                            ) : null}
                          </span>
                          <span className="text-fg-subtle mt-0.5 block truncate text-xs">
                            {route.protocol} · 窗口 {formatNumber(route.contextWindow ?? undefined)}{" "}
                            · 输出 {formatNumber(route.maxOutputTokens ?? undefined)}
                          </span>
                        </span>
                      </button>
                    );
                  })}
                </div>
              ))
            )}
          </div>
          <div className="border-line text-fg-subtle mt-1 border-t px-2 pt-1.5 pb-0.5 text-xs leading-4">
            {running
              ? "当前会话运行中，结束后可切换模型。"
              : "切换后新请求优先使用所选模型，其余路由保留为失败回退。"}
          </div>
        </PopoverPrimitive.Content>
      </PopoverPrimitive.Portal>
    </PopoverPrimitive.Root>
  );
}
