import { useState, type ReactNode } from "react";
import { RefreshCw, Square, X } from "lucide-react";

import type {
  HealthPayload,
  JobSummary,
  ModelRouteInfo,
  SessionView,
  SubagentSummary,
} from "@/api/types";
import { ConfirmDialog } from "@/components/ui/AlertDialog";
import { Button } from "@/components/ui/Button";
import { CopyButton } from "@/components/ui/CopyButton";
import { Dialog } from "@/components/ui/Dialog";
import { IconButton } from "@/components/ui/IconButton";
import { Spinner } from "@/components/ui/Spinner";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/Tabs";
import type { ConnectionState } from "@/features/thread/useThread";
import { cn } from "@/lib/cn";
import {
  formatClock,
  formatDateTime,
  formatNumber,
  formatPercent,
  formatSessionTime,
} from "@/lib/format";
import {
  jobStatusLabel,
  jobStatusTone,
  subagentStatusLabel,
  subagentStatusTone,
} from "@/lib/labels";
import {
  CONNECTION_LABEL,
  CONNECTION_TONE,
  TONE_TEXT_CLASS,
  inspectorSessionStatus,
  type Tone,
} from "@/lib/sessionState";

export type InspectorTab = "overview" | "subagents" | "jobs";

export interface InspectorPanelProps {
  view: SessionView | null;
  showSubagents?: boolean;
  subagentsEnabled?: boolean;
  health: HealthPayload | null;
  healthLoading: boolean;
  healthError: string | null;
  onRetryHealth: () => void;
  onSelectModel?: (route: ModelRouteInfo) => void;
  modelSwitchBusy?: boolean;
  connection: ConnectionState;
  sessionId: string | null;
  activeTab: InspectorTab;
  onTabChange: (tab: InspectorTab) => void;
  onClose: () => void;
  onOpenSubagent: (childId: string) => void;
  onKillJob: (jobId: string) => Promise<boolean>;
  jobBusyIds: ReadonlySet<string>;
}

const CIRCUIT_STATE: Record<string, { tone: Tone; label: string }> = {
  closed: { tone: "success", label: "正常" },
  open: { tone: "danger", label: "熔断" },
  "half-open": { tone: "warning", label: "探测中" },
};

function Section({
  title,
  action,
  children,
  className,
}: {
  title: string;
  icon?: ReactNode;
  action?: ReactNode;
  children: ReactNode;
  className?: string;
}) {
  return (
    <section className={cn("border-line border-t pt-3 first:border-t-0 first:pt-0", className)}>
      <div className="mb-1.5 flex items-center gap-2">
        <h3 className="text-fg-subtle text-xs font-medium">{title}</h3>
        {action ? <span className="ml-auto">{action}</span> : null}
      </div>
      {children}
    </section>
  );
}

function DefRow({
  label,
  children,
  mono = false,
}: {
  label: string;
  children: ReactNode;
  mono?: boolean;
}) {
  return (
    <div className="flex items-baseline justify-between gap-3 py-0.5 text-xs">
      <dt className="text-fg-subtle shrink-0">{label}</dt>
      <dd
        className={cn(
          "text-fg min-w-0 text-right break-words",
          mono && "font-mono text-xs tabular-nums",
        )}
      >
        {children}
      </dd>
    </div>
  );
}

function EmptyHint({ children }: { children: ReactNode }) {
  return <p className="text-fg-subtle text-xs leading-5">{children}</p>;
}

function isActiveModelRoute(health: HealthPayload, route: ModelRouteInfo): boolean {
  return (
    health.provider === route.provider &&
    health.model === route.model &&
    health.protocol === route.protocol
  );
}

function OverviewTab({
  view,
  health,
  healthLoading,
  healthError,
  onRetryHealth,
  onSelectModel,
  modelSwitchBusy = false,
  connection,
  sessionId,
  subagentsEnabled = true,
}: Pick<
  InspectorPanelProps,
  | "view"
  | "health"
  | "healthLoading"
  | "healthError"
  | "onRetryHealth"
  | "onSelectModel"
  | "modelSwitchBusy"
  | "connection"
  | "sessionId"
  | "subagentsEnabled"
>) {
  const circuit = view?.circuit ?? health?.circuit ?? null;
  const instructions = view?.instructions ?? health?.instructions ?? null;
  const usage = view?.usage ?? null;
  const tokens = view?.contextTokens ?? null;
  const windowSize = view?.contextWindow ?? null;
  const hasContext = typeof tokens === "number" && typeof windowSize === "number" && windowSize > 0;
  const rawPercent = hasContext ? Math.min(100, Math.max(0, (tokens! / windowSize!) * 100)) : null;
  const percent = rawPercent === null ? null : Math.round(rawPercent);
  const threshold = view?.compactThresholdTokens ?? null;
  const contextWarn =
    Boolean(view?.compactEnabled) &&
    typeof tokens === "number" &&
    typeof threshold === "number" &&
    threshold > 0 &&
    tokens >= threshold;
  const contextOver = hasContext && tokens! >= windowSize!;
  const circuitConfig = circuit?.config ?? {};
  const circuitCounters = circuit?.counters ?? {};
  const providers = Object.entries(circuit?.providers ?? {});
  return (
    <div className="space-y-5">
      <Section title="模型与路由">
        {healthError ? (
          <div className="space-y-2">
            <div role="alert" className="text-danger text-xs leading-5">
              无法读取运行配置：{healthError}
            </div>
            <Button variant="secondary" size="sm" onClick={onRetryHealth}>
              <RefreshCw aria-hidden="true" className="size-3" />
              重试
            </Button>
          </div>
        ) : healthLoading && !health ? (
          <Spinner label="正在读取运行配置…" />
        ) : health ? (
          <div>
            {health.routes.length ? (
              <div className="mb-2 space-y-2">
                {health.routes.map((route, index) => {
                  const active = isActiveModelRoute(health, route);
                  const running = Boolean(view?.busy) || view?.status === "running";
                  const disabled = active || modelSwitchBusy || running;
                  const actionLabel = active
                    ? "使用中"
                    : modelSwitchBusy
                      ? "切换中…"
                      : running
                        ? "运行中"
                        : "切换";
                  return (
                    <div key={`${route.provider}:${route.model}:${index}`}>
                      <button
                        type="button"
                        onClick={() => {
                          if (!disabled) onSelectModel?.(route);
                        }}
                        disabled={disabled}
                        aria-pressed={active}
                        aria-label={
                          active
                            ? `当前模型 ${route.provider} / ${route.model}`
                            : `切换模型到 ${route.provider} / ${route.model}`
                        }
                        title={!active && running ? "当前会话运行中，无法切换模型" : undefined}
                        className={cn(
                          "focus-visible:ring-accent flex w-full items-center gap-2 rounded-md px-1.5 py-1 text-left text-xs transition-colors focus-visible:ring-2 focus-visible:outline-none",
                          active
                            ? "bg-surface-strong text-fg"
                            : "text-fg-muted hover:bg-surface-hover hover:text-fg disabled:hover:text-fg-muted disabled:cursor-not-allowed disabled:hover:bg-transparent",
                        )}
                      >
                        <span className="text-fg-subtle w-8 shrink-0 text-xs">
                          {active ? "当前" : "备用"}
                        </span>
                        <span className="min-w-0 flex-1 truncate font-mono text-xs">
                          {route.provider} / {route.model}
                        </span>
                        <span className="text-fg-subtle shrink-0 text-xs">{actionLabel}</span>
                      </button>
                      <div className="text-fg-subtle mt-0.5 pl-9 text-xs">
                        {route.protocol} · 窗口 {formatNumber(route.contextWindow ?? undefined)} ·
                        输出 {formatNumber(route.maxOutputTokens ?? undefined)}
                      </div>
                    </div>
                  );
                })}
                {health.routes.length > 1 ? (
                  <p className="text-fg-subtle pt-0.5 text-xs leading-5">
                    切换后新请求优先使用所选模型，其余路由保留为失败回退。
                  </p>
                ) : null}
              </div>
            ) : (
              <EmptyHint>尚未配置模型路由。</EmptyHint>
            )}
            <dl>
              <DefRow label="审批模式">
                {health.approval.mode === "web" ? "网页审批" : "自定义审批 provider"}
              </DefRow>
              <DefRow label="并行工具上限">{formatNumber(health.maxParallelTools)}</DefRow>
              <DefRow label="请求体上限">
                {formatNumber(Math.round(health.maxBodyBytes / 1024))} KiB
              </DefRow>
            </dl>
          </div>
        ) : (
          <EmptyHint>暂无运行配置。</EmptyHint>
        )}
      </Section>

      <Section title="会话">
        {sessionId ? (
          <dl>
            <DefRow label="会话 ID">
              <span className="inline-flex items-center gap-1">
                <span className="truncate font-mono text-xs">{sessionId}</span>
                <CopyButton text={sessionId} label="复制会话 ID" iconOnly />
              </span>
            </DefRow>
            <DefRow label="连接">
              <span className={cn(TONE_TEXT_CLASS[CONNECTION_TONE[connection]])}>
                {CONNECTION_LABEL[connection]}
              </span>
            </DefRow>
            {view ? (
              <>
                <DefRow label="事件数" mono>
                  {formatNumber(view.eventCount)}
                </DefRow>
                <DefRow label="创建时间">{formatDateTime(view.createdAt)}</DefRow>
                <DefRow label="最近更新">{formatDateTime(view.updatedAt)}</DefRow>
                <DefRow label="状态">{inspectorSessionStatus(view, { subagentsEnabled })}</DefRow>
              </>
            ) : (
              <DefRow label="会话">
                <span className="text-fg-muted">尚未创建</span>
              </DefRow>
            )}
          </dl>
        ) : (
          <EmptyHint>当前尚未创建会话。</EmptyHint>
        )}
      </Section>

      <Section
        title="上下文与压缩"
        action={
          contextWarn ? (
            <span className={cn("text-xs", contextOver ? "text-danger" : "text-warning")}>
              {contextOver ? "超过窗口" : "超过阈值"}
            </span>
          ) : undefined
        }
      >
        {view ? (
          <>
            <div className="mb-2 flex items-baseline justify-between gap-2">
              <span className="text-fg font-mono text-[12.5px] tabular-nums">
                {formatNumber(tokens ?? undefined)}
                <span className="text-fg-subtle"> / {formatNumber(windowSize ?? undefined)}</span>
              </span>
              <span className="text-fg-subtle font-mono text-xs tabular-nums">
                {hasContext ? formatPercent(tokens!, windowSize!) : "—"}
              </span>
            </div>
            <div
              role="progressbar"
              aria-valuemin={0}
              aria-valuemax={100}
              aria-valuenow={percent ?? 0}
              aria-label="上下文占用"
              className="bg-surface-strong h-1.5 overflow-hidden rounded-full"
            >
              <div
                className={cn(
                  "h-full rounded-full transition-[width] duration-300",
                  contextOver ? "bg-danger" : contextWarn ? "bg-warning" : "bg-accent",
                )}
                style={{
                  width: `${rawPercent === null ? 0 : Math.min(100, Math.max(rawPercent, tokens! > 0 ? 1 : 0))}%`,
                }}
              />
            </div>
            {contextWarn ? (
              <p className="text-warning mt-1.5 text-xs leading-5">
                已达到自动压缩阈值，下次压缩时生成摘要。
              </p>
            ) : null}
            <dl className="mt-2">
              <DefRow label="自动压缩">{view.compactEnabled ? "已启用" : "未启用"}</DefRow>
              {view.compactEnabled && threshold !== null ? (
                <DefRow label="压缩阈值" mono>
                  {formatNumber(threshold)}
                </DefRow>
              ) : null}
              {view.compactRetainTokens !== null ? (
                <DefRow label="保留预算" mono>
                  {formatNumber(view.compactRetainTokens)}
                </DefRow>
              ) : null}
              {view.compactSummaryMaxTokens !== null ? (
                <DefRow label="摘要上限" mono>
                  {formatNumber(view.compactSummaryMaxTokens)}
                </DefRow>
              ) : null}
              <DefRow label="Headroom" mono>
                {formatNumber(view.headroomTokens)}
              </DefRow>
            </dl>
          </>
        ) : (
          <EmptyHint>开始对话后显示上下文占用与压缩设置。</EmptyHint>
        )}
      </Section>

      <Section title="用量统计">
        {usage && usage.calls > 0 ? (
          <dl className="grid grid-cols-2 gap-x-5">
            {[
              {
                label: "模型调用",
                value: `${formatNumber(usage.calls)} 次${
                  usage.estimatedCalls ? `（估算 ${usage.estimatedCalls}）` : ""
                }`,
              },
              { label: "合计 tokens", value: formatNumber(usage.totalTokens) },
              { label: "输入", value: formatNumber(usage.inputTokens) },
              { label: "输出", value: formatNumber(usage.outputTokens) },
              { label: "缓存读", value: formatNumber(usage.cacheReadTokens) },
              { label: "缓存写", value: formatNumber(usage.cacheWriteTokens) },
              { label: "推理", value: formatNumber(usage.reasoningTokens) },
            ].map((item) => (
              <DefRow key={item.label} label={item.label} mono>
                {item.value}
              </DefRow>
            ))}
          </dl>
        ) : (
          <EmptyHint>尚无模型调用记录。</EmptyHint>
        )}
      </Section>

      <Section title="Provider 熔断">
        {circuit ? (
          circuitConfig.enabled === false ? (
            <EmptyHint>熔断未启用。</EmptyHint>
          ) : (
            <>
              <dl>
                <DefRow label="策略">
                  连续失败 {formatNumber(circuitConfig.failureThreshold ?? 0)} 次打开 · 冷却{" "}
                  {formatNumber(circuitConfig.cooldownS ?? 0)}s
                </DefRow>
                <DefRow label="计数">
                  失败 {formatNumber(circuitCounters.circuit_failures ?? 0)} · 跳过{" "}
                  {formatNumber(circuitCounters.circuit_skips ?? 0)} · 打开{" "}
                  {formatNumber(circuitCounters.circuit_open ?? 0)} · 探测{" "}
                  {formatNumber(circuitCounters.circuit_probes ?? 0)} · 恢复{" "}
                  {formatNumber(circuitCounters.circuit_recoveries ?? 0)}
                </DefRow>
              </dl>
              {providers.length ? (
                <div className="mt-2 space-y-1.5">
                  {providers.map(([name, info]) => {
                    const state = info.state || "unknown";
                    const badge: { tone: Tone; label: string } = CIRCUIT_STATE[state] ?? {
                      tone: "neutral",
                      label: state,
                    };
                    return (
                      <div key={name}>
                        <div className="flex items-center gap-2">
                          <span className="text-fg min-w-0 flex-1 truncate font-mono text-xs">
                            {name}
                          </span>
                          <span className={cn("text-xs font-medium", TONE_TEXT_CLASS[badge.tone])}>
                            {badge.label}
                          </span>
                        </div>
                        <div className="text-fg-subtle mt-0.5 text-xs">
                          连续失败 {formatNumber(info.consecutiveFailures ?? 0)} · 打开{" "}
                          {formatNumber(info.opens ?? 0)} 次
                          {info.cooldownRemainingS
                            ? ` · 冷却剩余 ${formatNumber(info.cooldownRemainingS)}s`
                            : ""}
                        </div>
                      </div>
                    );
                  })}
                </div>
              ) : (
                <div className="text-fg-subtle mt-1.5 text-xs">尚无熔断记录。</div>
              )}
            </>
          )
        ) : (
          <EmptyHint>暂无熔断信息。</EmptyHint>
        )}
      </Section>

      <Section title="指令文件">
        {instructions ? (
          instructions.files.length ? (
            <>
              <div className="flex flex-wrap gap-x-3 gap-y-1">
                {instructions.files.map((file) => (
                  <span key={file} className="text-fg-muted max-w-full truncate font-mono text-xs">
                    {file}
                  </span>
                ))}
              </div>
              <dl className="mt-1.5">
                <DefRow label="注入字符" mono>
                  {formatNumber(instructions.chars)}
                </DefRow>
                <DefRow label="上限" mono>
                  {formatNumber(instructions.maxBytes)} bytes
                </DefRow>
              </dl>
            </>
          ) : (
            <EmptyHint>未加载指令文件。</EmptyHint>
          )
        ) : (
          <EmptyHint>暂无指令信息。</EmptyHint>
        )}
        <p className="text-fg-subtle mt-1.5 text-xs leading-4">启动时加载，修改后需重启服务。</p>
      </Section>
    </div>
  );
}

function SubagentsTab({
  view,
  health,
  onOpenSubagent,
}: Pick<InspectorPanelProps, "view" | "health" | "onOpenSubagent">) {
  const config = view?.subagents ?? null;
  const enabled = config ? config.enabled : (health?.orchestration.subagents.enabled ?? false);
  const capacity = config?.capacity ?? null;
  const children = config?.subagents ?? [];
  const active = capacity?.active ?? 0;
  const limit = capacity?.limit ?? health?.orchestration.subagents.maxActive;
  const forSession = capacity?.forSession ?? 0;

  return (
    <div className="space-y-3">
      <div className="text-fg-muted flex flex-wrap items-center gap-x-2 gap-y-1 text-xs">
        <span>
          并行运行 {formatNumber(active)} / {formatNumber(limit ?? undefined)} · 本会话{" "}
          {formatNumber(forSession)}
        </span>
        <span className={cn("ml-auto", enabled ? "text-success" : "text-fg-subtle")}>
          {enabled ? "已启用" : "未启用"}
        </span>
      </div>
      {!enabled ? (
        <EmptyHint>子代理未启用。检查 HARNESS_SUBAGENTS_ENABLED 后重启服务。</EmptyHint>
      ) : children.length === 0 ? (
        <EmptyHint>暂无子代理记录。</EmptyHint>
      ) : (
        <div>
          {children.map((child) => (
            <SubagentCard
              key={child.childId}
              child={child}
              onOpen={() => onOpenSubagent(child.childId)}
            />
          ))}
        </div>
      )}
    </div>
  );
}

function SubagentCard({ child, onOpen }: { child: SubagentSummary; onOpen: () => void }) {
  const status = child.status || "unknown";
  return (
    <article className="record-card">
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
        <strong className="record-title text-fg min-w-0 flex-1 truncate text-[12.5px] font-medium">
          {child.name || child.childId || "subagent"}
        </strong>
        {child.label ? (
          <span className="record-label text-fg-subtle max-w-[45%] truncate text-xs">
            {child.label}
          </span>
        ) : null}
        <span className={cn("text-xs font-medium", TONE_TEXT_CLASS[subagentStatusTone(status)])}>
          {subagentStatusLabel(status)}
        </span>
      </div>
      <div className="record-meta text-fg-subtle mt-1 flex flex-wrap gap-x-2.5 gap-y-1 text-xs">
        {child.mode ? <span>{child.mode}</span> : null}
        <span className="font-mono">id {child.childId}</span>
        {child.startedAt ? <span>开始 {formatSessionTime(child.startedAt)}</span> : null}
        {child.endedAt ? <span>结束 {formatSessionTime(child.endedAt)}</span> : null}
        {child.stopReason ? <span>stop {child.stopReason}</span> : null}
      </div>
      {child.interrupted && status !== "running" ? (
        <div className="text-warning mt-1.5 text-xs leading-5">
          子代理曾中断；记录保留，可重新委派。
        </div>
      ) : null}
      {child.diagnostic ? (
        <pre className="tool-pre mt-1.5 max-h-28 overflow-y-auto">{child.diagnostic}</pre>
      ) : null}
      {child.resultText ? (
        <pre className="tool-pre text-fg-muted mt-1.5 max-h-28 overflow-y-auto whitespace-pre-wrap">
          {child.resultText}
        </pre>
      ) : null}
      <div className="mt-2 flex justify-end">
        <Button variant="secondary" size="sm" onClick={onOpen} disabled={!child.childId}>
          查看只读记录
        </Button>
      </div>
    </article>
  );
}

function JobsTab({
  view,
  health,
  onKillJob,
  jobBusyIds,
}: Pick<InspectorPanelProps, "view" | "health" | "onKillJob" | "jobBusyIds">) {
  const [killTarget, setKillTarget] = useState<JobSummary | null>(null);
  const config = view?.jobs ?? null;
  const enabled = config ? config.enabled : (health?.orchestration.jobs.enabled ?? false);
  const jobs = config?.jobs ?? [];
  const running = jobs.filter((job) => job.status === "running").length;

  return (
    <div className="space-y-3">
      <div className="text-fg-muted flex flex-wrap items-center gap-x-2 gap-y-1 text-xs">
        <span>
          共 {formatNumber(jobs.length)} 个任务
          {running ? ` · ${formatNumber(running)} 运行中` : ""}
        </span>
        <span className={cn("ml-auto", enabled ? "text-success" : "text-fg-subtle")}>
          {enabled ? "已启用" : "未启用"}
        </span>
      </div>
      {!enabled ? (
        <EmptyHint>后台任务未启用。检查 HARNESS_JOBS_ENABLED 后重启服务。</EmptyHint>
      ) : jobs.length === 0 ? (
        <EmptyHint>暂无后台任务。</EmptyHint>
      ) : (
        <div>
          {jobs.map((job) => {
            const busy = jobBusyIds.has(job.id);
            return (
              <article key={job.id} className="record-card">
                <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
                  <strong className="record-title text-fg min-w-0 flex-1 truncate text-[12.5px] font-medium">
                    {job.label || job.id}
                  </strong>
                  {job.kind ? (
                    <span className="record-label text-fg-subtle text-xs">{job.kind}</span>
                  ) : null}
                  <span
                    className={cn(
                      "text-xs font-medium",
                      TONE_TEXT_CLASS[jobStatusTone(job.status)],
                    )}
                  >
                    {jobStatusLabel(job.status)}
                  </span>
                </div>
                <div className="record-meta text-fg-subtle mt-1 flex flex-wrap gap-x-2.5 gap-y-1 text-xs">
                  <span className="font-mono">id {job.id}</span>
                  {job.startedAt ? <span>开始 {formatClock(job.startedAt)}</span> : null}
                  {job.finishedAt ? <span>结束 {formatClock(job.finishedAt)}</span> : null}
                </div>
                {job.detail !== undefined && job.detail !== null ? (
                  <div className="text-fg-muted mt-1.5 text-xs leading-5 break-words">
                    {typeof job.detail === "string" ? job.detail : JSON.stringify(job.detail)}
                  </div>
                ) : null}
                {job.status === "running" ? (
                  <div className="mt-2 flex justify-end">
                    <Button
                      variant="ghost"
                      size="sm"
                      onClick={() => setKillTarget(job)}
                      disabled={busy}
                      className="text-danger hover:bg-danger-soft"
                    >
                      {busy ? (
                        <Spinner />
                      ) : (
                        <Square aria-hidden="true" className="size-3 fill-current" />
                      )}
                      终止任务
                    </Button>
                  </div>
                ) : null}
              </article>
            );
          })}
        </div>
      )}
      <ConfirmDialog
        open={Boolean(killTarget)}
        onOpenChange={(open) => {
          if (!open && !(killTarget && jobBusyIds.has(killTarget.id))) setKillTarget(null);
        }}
        title="终止后台任务？"
        description={
          killTarget
            ? `将请求终止任务 ${killTarget.label || killTarget.id}（${killTarget.id}）。已产生的输出可能不完整。`
            : ""
        }
        confirmLabel="终止任务"
        tone="danger"
        busy={Boolean(killTarget && jobBusyIds.has(killTarget.id))}
        onConfirm={() => {
          if (!killTarget) return;
          void onKillJob(killTarget.id).then((ok) => {
            if (ok) setKillTarget(null);
          });
        }}
      />
    </div>
  );
}

export function InspectorPanel(props: InspectorPanelProps) {
  const { view, health, activeTab, onTabChange, onClose } = props;
  const subagentCount = view?.subagents.subagents.length ?? 0;
  const jobCount = view?.jobs.jobs.length ?? 0;
  const subagentsEnabled = props.subagentsEnabled ?? true;
  const showSubagents = (props.showSubagents ?? true) && subagentsEnabled;
  const effectiveTab = !showSubagents && activeTab === "subagents" ? "overview" : activeTab;

  return (
    <div
      data-testid="inspector-panel"
      className="bg-canvas-elevated/80 text-fg flex h-full min-h-0 w-full min-w-0 flex-col"
    >
      <header className="border-line flex shrink-0 items-center justify-between gap-2 border-b px-4 py-2.5">
        <h2 className="text-fg text-[12.5px] font-medium">运行状态</h2>
        <IconButton
          label="关闭运行状态"
          tooltip="关闭"
          size="icon-sm"
          variant="ghost"
          showTooltip={false}
          onClick={onClose}
        >
          <X aria-hidden="true" className="size-4" />
        </IconButton>
      </header>
      <Tabs
        value={effectiveTab}
        onValueChange={(value) => onTabChange(value as InspectorTab)}
        className="flex min-h-0 w-full min-w-0 flex-1 flex-col"
      >
        <div className="shrink-0 px-4">
          <TabsList className="flex w-full gap-5">
            <TabsTrigger value="overview" className="flex-1 justify-center">
              概览
            </TabsTrigger>
            {showSubagents ? (
              <TabsTrigger value="subagents" className="flex-1 justify-center">
                子代理
                {subagentCount ? (
                  <span className="text-fg-subtle text-xs">{subagentCount}</span>
                ) : null}
              </TabsTrigger>
            ) : null}
            <TabsTrigger value="jobs" className="flex-1 justify-center">
              任务
              {jobCount ? <span className="text-fg-subtle text-xs">{jobCount}</span> : null}
            </TabsTrigger>
          </TabsList>
        </div>
        <TabsContent
          value="overview"
          className="mt-0 min-h-0 w-full min-w-0 flex-1 overflow-y-auto px-4 pt-3 pb-5"
        >
          <OverviewTab
            view={view}
            health={health}
            healthLoading={props.healthLoading}
            healthError={props.healthError}
            onRetryHealth={props.onRetryHealth}
            onSelectModel={props.onSelectModel}
            modelSwitchBusy={props.modelSwitchBusy}
            connection={props.connection}
            sessionId={props.sessionId}
            subagentsEnabled={subagentsEnabled}
          />
        </TabsContent>
        {showSubagents ? (
          <TabsContent
            value="subagents"
            className="mt-0 min-h-0 w-full min-w-0 flex-1 overflow-y-auto px-4 pt-3 pb-5"
          >
            <SubagentsTab view={view} health={health} onOpenSubagent={props.onOpenSubagent} />
          </TabsContent>
        ) : null}
        <TabsContent
          value="jobs"
          className="mt-0 min-h-0 w-full min-w-0 flex-1 overflow-y-auto px-4 pt-3 pb-5"
        >
          <JobsTab
            view={view}
            health={health}
            onKillJob={props.onKillJob}
            jobBusyIds={props.jobBusyIds}
          />
        </TabsContent>
      </Tabs>
    </div>
  );
}

export function Inspector({
  open,
  isWide,
  ...panelProps
}: InspectorPanelProps & { open: boolean; isWide: boolean }) {
  if (!open) return null;
  if (isWide) {
    return (
      <aside className="border-line hidden h-full w-[360px] shrink-0 border-l xl:flex">
        <InspectorPanel {...panelProps} />
      </aside>
    );
  }
  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        if (!next) panelProps.onClose();
      }}
      side="right"
      title="运行状态"
      description="运行状态"
      hideHeader
    >
      <InspectorPanel {...panelProps} />
    </Dialog>
  );
}
