import { useState, type ReactNode } from "react";
import {
  Activity,
  BookOpen,
  CircleDot,
  Cpu,
  FileCode2,
  Gauge,
  ListTodo,
  RefreshCw,
  ShieldCheck,
  Square,
  Users,
  X,
} from "lucide-react";

import type { HealthPayload, JobSummary, SessionView, SubagentSummary } from "@/api/types";
import { Badge, type BadgeTone } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { ConfirmDialog } from "@/components/ui/AlertDialog";
import { CopyButton } from "@/components/ui/CopyButton";
import { Dialog } from "@/components/ui/Dialog";
import { IconButton } from "@/components/ui/IconButton";
import { Spinner } from "@/components/ui/Spinner";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/Tabs";
import type { ConnectionState } from "@/features/thread/useThread";
import { cn } from "@/lib/cn";
import {
  formatDateTime,
  formatNumber,
  formatPercent,
  formatSessionTime,
  formatClock,
} from "@/lib/format";
import {
  jobStatusLabel,
  jobStatusTone,
  subagentStatusLabel,
  subagentStatusTone,
} from "@/lib/labels";

export type InspectorTab = "overview" | "subagents" | "jobs";

export interface InspectorPanelProps {
  view: SessionView | null;
  health: HealthPayload | null;
  healthLoading: boolean;
  healthError: string | null;
  onRetryHealth: () => void;
  connection: ConnectionState;
  sessionId: string | null;
  activeTab: InspectorTab;
  onTabChange: (tab: InspectorTab) => void;
  onClose: () => void;
  onOpenSubagent: (childId: string) => void;
  onKillJob: (jobId: string) => Promise<boolean>;
  jobBusyIds: ReadonlySet<string>;
}

const CONNECTION_LABEL: Record<ConnectionState, string> = {
  idle: "未连接",
  connecting: "连接中",
  live: "实时连接正常",
  reconnecting: "重连中",
  closed: "连接已关闭",
  error: "连接失败",
};

function Section({
  title,
  icon,
  action,
  children,
  className,
}: {
  title: string;
  icon: ReactNode;
  action?: ReactNode;
  children: ReactNode;
  className?: string;
}) {
  return (
    <section className={cn("border-line bg-surface/65 rounded-xl border p-3.5", className)}>
      <div className="mb-2.5 flex items-center gap-2">
        <span aria-hidden="true" className="text-fg-subtle">
          {icon}
        </span>
        <h3 className="text-fg text-[12px] font-semibold">{title}</h3>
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
    <div className="flex items-baseline justify-between gap-3 py-0.5 text-[11.5px]">
      <dt className="text-fg-subtle shrink-0">{label}</dt>
      <dd
        className={cn(
          "text-fg min-w-0 text-right break-words",
          mono && "font-mono text-[10.5px] tabular-nums",
        )}
      >
        {children}
      </dd>
    </div>
  );
}

function EmptyHint({ children }: { children: ReactNode }) {
  return (
    <p className="border-line text-fg-muted rounded-lg border border-dashed px-3 py-2.5 text-[11.5px] leading-5">
      {children}
    </p>
  );
}

function OverviewTab({
  view,
  health,
  healthLoading,
  healthError,
  onRetryHealth,
  connection,
  sessionId,
}: Pick<
  InspectorPanelProps,
  "view" | "health" | "healthLoading" | "healthError" | "onRetryHealth" | "connection" | "sessionId"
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
  const stateTone: Record<string, { tone: BadgeTone; label: string }> = {
    closed: { tone: "success", label: "正常" },
    open: { tone: "danger", label: "熔断" },
    "half-open": { tone: "warning", label: "探测中" },
  };

  return (
    <div className="space-y-3">
      <Section title="模型与路由" icon={<Cpu aria-hidden="true" className="size-3.5" />}>
        {healthError ? (
          <div className="space-y-2">
            <div role="alert" className="text-danger text-[11.5px] leading-5">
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
          <div className="space-y-2.5">
            {health.routes.length ? (
              health.routes.map((route, index) => (
                <div
                  key={`${route.provider}:${route.model}:${index}`}
                  className="border-line bg-canvas/45 rounded-lg border px-2.5 py-2"
                >
                  <div className="flex items-center gap-2">
                    <Badge tone={index === 0 ? "accent" : "neutral"}>
                      {index === 0 ? "主路由" : `备用 ${index}`}
                    </Badge>
                    <span className="text-fg min-w-0 truncate font-mono text-[11px]">
                      {route.provider} / {route.model}
                    </span>
                  </div>
                  <div className="text-fg-subtle mt-1.5 flex flex-wrap gap-x-3 gap-y-1 text-[10.5px]">
                    <span>协议 {route.protocol}</span>
                    <span>窗口 {formatNumber(route.contextWindow ?? undefined)}</span>
                    <span>输出上限 {formatNumber(route.maxOutputTokens ?? undefined)}</span>
                  </div>
                </div>
              ))
            ) : (
              <EmptyHint>尚未配置模型路由。</EmptyHint>
            )}
            <dl>
              <DefRow label="审批模式">
                {health.approval.mode === "web" ? "网页审批面板" : "自定义审批 provider"}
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

      <Section title="会话" icon={<CircleDot aria-hidden="true" className="size-3.5" />}>
        {sessionId ? (
          <dl>
            <DefRow label="会话 ID">
              <span className="inline-flex items-center gap-1">
                <span className="truncate font-mono text-[10.5px]">{sessionId}</span>
                <CopyButton text={sessionId} label="复制会话 ID" iconOnly />
              </span>
            </DefRow>
            <DefRow label="连接状态">
              <span
                className={cn(
                  connection === "live"
                    ? "text-success"
                    : connection === "reconnecting" || connection === "connecting"
                      ? "text-warning"
                      : connection === "idle"
                        ? "text-fg-muted"
                        : "text-danger",
                )}
              >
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
                <DefRow label="状态">
                  {view.needsResume
                    ? "待恢复"
                    : view.status === "running"
                      ? "生成中"
                      : view.busy
                        ? "压缩中"
                        : "空闲"}
                </DefRow>
              </>
            ) : (
              <DefRow label="会话">
                <span className="text-fg-muted">尚未创建（新对话）</span>
              </DefRow>
            )}
          </dl>
        ) : (
          <EmptyHint>当前尚未创建会话；发送第一条消息后会创建一个本地会话。</EmptyHint>
        )}
      </Section>

      <Section
        title="上下文与压缩"
        icon={<Gauge aria-hidden="true" className="size-3.5" />}
        action={
          contextWarn ? (
            <Badge tone={contextOver ? "danger" : "warning"}>
              {contextOver ? "超过窗口" : "超过阈值"}
            </Badge>
          ) : undefined
        }
      >
        {view ? (
          <>
            <div className="mb-2 flex items-baseline justify-between gap-2">
              <span className="text-fg font-mono text-[13px] tabular-nums">
                {formatNumber(tokens ?? undefined)}
                <span className="text-fg-subtle"> / {formatNumber(windowSize ?? undefined)}</span>
              </span>
              <span className="text-fg-muted font-mono text-[11px] tabular-nums">
                {hasContext ? formatPercent(tokens!, windowSize!) : "—"}
              </span>
            </div>
            <div
              role="progressbar"
              aria-valuemin={0}
              aria-valuemax={100}
              aria-valuenow={percent ?? 0}
              aria-label="上下文占用"
              className="bg-surface-strong h-2 overflow-hidden rounded-full"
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
              <p className="text-warning mt-2 text-[11px] leading-5">
                当前上下文已达到或超过自动压缩阈值；下一次可压缩时服务端会尝试生成摘要 checkpoint。
              </p>
            ) : null}
            <dl className="mt-2.5">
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
                <DefRow label="摘要输出上限" mono>
                  {formatNumber(view.compactSummaryMaxTokens)}
                </DefRow>
              ) : null}
              <DefRow label="Headroom" mono>
                {formatNumber(view.headroomTokens)}
              </DefRow>
            </dl>
          </>
        ) : (
          <EmptyHint>开始对话后显示上下文占用与压缩生效值。</EmptyHint>
        )}
      </Section>

      <Section title="用量统计" icon={<Activity aria-hidden="true" className="size-3.5" />}>
        {usage && usage.calls > 0 ? (
          <>
            <div className="grid grid-cols-2 gap-2">
              {[
                {
                  label: "模型调用",
                  value: `${formatNumber(usage.calls)} 次${
                    usage.estimatedCalls ? `（估算 ${usage.estimatedCalls}）` : ""
                  }`,
                },
                { label: "合计 tokens", value: formatNumber(usage.totalTokens) },
                { label: "输入 tokens", value: formatNumber(usage.inputTokens) },
                { label: "输出 tokens", value: formatNumber(usage.outputTokens) },
                {
                  label: "缓存读",
                  value: formatNumber(usage.cacheReadTokens),
                },
                {
                  label: "缓存写",
                  value: formatNumber(usage.cacheWriteTokens),
                },
                {
                  label: "推理 tokens",
                  value: formatNumber(usage.reasoningTokens),
                },
              ].map((item) => (
                <div
                  key={item.label}
                  className="border-line bg-canvas/45 rounded-lg border px-2.5 py-2"
                >
                  <div className="text-fg-subtle text-[10px]">{item.label}</div>
                  <div className="text-fg mt-0.5 font-mono text-[12px] tabular-nums">
                    {item.value}
                  </div>
                </div>
              ))}
            </div>
            <p className="text-fg-subtle mt-2 text-[10.5px] leading-4">
              用于本机观察与诊断，不做计费或配额。
            </p>
          </>
        ) : (
          <EmptyHint>尚无模型调用记录。</EmptyHint>
        )}
      </Section>

      <Section title="Provider 熔断" icon={<ShieldCheck aria-hidden="true" className="size-3.5" />}>
        {circuit ? (
          circuitConfig.enabled === false ? (
            <EmptyHint>熔断未启用。</EmptyHint>
          ) : (
            <>
              <dl className="mb-2">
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
                <div className="space-y-1.5">
                  {providers.map(([name, info]) => {
                    const state = info.state || "unknown";
                    const badge = stateTone[state] ?? {
                      tone: "neutral" as BadgeTone,
                      label: state,
                    };
                    return (
                      <div
                        key={name}
                        className="border-line bg-canvas/45 rounded-lg border px-2.5 py-2"
                      >
                        <div className="flex flex-wrap items-center gap-2">
                          <span className="text-fg min-w-0 flex-1 truncate font-mono text-[11px]">
                            {name}
                          </span>
                          <Badge tone={badge.tone}>{badge.label}</Badge>
                        </div>
                        <div className="text-fg-subtle mt-1 text-[10.5px]">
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
                <div className="text-fg-subtle text-[11px]">尚无 provider 熔断记录。</div>
              )}
            </>
          )
        ) : (
          <EmptyHint>暂无熔断信息。</EmptyHint>
        )}
      </Section>

      <Section title="指令文件" icon={<FileCode2 aria-hidden="true" className="size-3.5" />}>
        {instructions ? (
          instructions.files.length ? (
            <>
              <div className="flex flex-wrap gap-1.5">
                {instructions.files.map((file) => (
                  <span
                    key={file}
                    className="border-line bg-surface-strong text-fg-muted inline-flex max-w-full items-center gap-1 rounded-md border px-2 py-1 font-mono text-[10.5px]"
                  >
                    <BookOpen aria-hidden="true" className="size-3 shrink-0" />
                    <span className="truncate">{file}</span>
                  </span>
                ))}
              </div>
              <dl className="mt-2.5">
                <DefRow label="注入字符" mono>
                  {formatNumber(instructions.chars)}
                </DefRow>
                <DefRow label="上限" mono>
                  {formatNumber(instructions.maxBytes)} bytes
                </DefRow>
              </dl>
            </>
          ) : (
            <EmptyHint>
              未加载指令文件。可在 .env 配置 HARNESS_INSTRUCTIONS_FILES，或依赖工作目录的
              AGENTS.md。
            </EmptyHint>
          )
        ) : (
          <EmptyHint>暂无指令信息。</EmptyHint>
        )}
        <p className="text-fg-subtle mt-2 text-[10.5px] leading-4">
          指令仅在启动时加载；修改文件后需重启本地服务。
        </p>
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
      <div className="border-line bg-surface/65 text-fg-muted flex flex-wrap items-center gap-2 rounded-xl border px-3.5 py-2.5 text-[11.5px]">
        <Users aria-hidden="true" className="text-fg-subtle size-3.5" />
        <span>
          并行运行 {formatNumber(active)} / {formatNumber(limit ?? undefined)} · 本会话{" "}
          {formatNumber(forSession)}
        </span>
        <Badge tone={enabled ? "success" : "neutral"} className="ml-auto">
          {enabled ? "已启用" : "未启用"}
        </Badge>
      </div>
      {!enabled ? (
        <EmptyHint>
          子代理未启用：请检查 HARNESS_SUBAGENTS_ENABLED 与模型配置。未启用时模型不会看到 subagent
          控制工具。
        </EmptyHint>
      ) : children.length === 0 ? (
        <EmptyHint>
          当前会话暂无子代理记录。模型可通过 subagent
          工具委派独立子任务；每个子代理会话单独持久化，但不会出现在主会话列表。
        </EmptyHint>
      ) : (
        <>
          <div className="space-y-2">
            {children.map((child) => (
              <SubagentCard
                key={child.childId}
                child={child}
                onOpen={() => onOpenSubagent(child.childId)}
              />
            ))}
          </div>
          <p className="text-fg-subtle text-[10.5px] leading-4">
            记录对话框为打开时拉取的只读快照；不提供子会话直接输入或继续。子代理内部里程碑会刷新此列表。
          </p>
        </>
      )}
    </div>
  );
}

function SubagentCard({ child, onOpen }: { child: SubagentSummary; onOpen: () => void }) {
  const status = child.status || "unknown";
  return (
    <article className="record-card">
      <div className="flex flex-wrap items-center gap-2">
        <strong className="record-title text-fg min-w-0 flex-1 truncate text-[12.5px] font-semibold">
          {child.name || child.childId || "subagent"}
        </strong>
        {child.label ? (
          <span className="record-label text-fg-subtle max-w-[45%] truncate text-[10.5px]">
            {child.label}
          </span>
        ) : null}
        <Badge tone={subagentStatusTone(status)}>{subagentStatusLabel(status)}</Badge>
      </div>
      <div className="record-meta text-fg-subtle mt-1.5 flex flex-wrap gap-x-2.5 gap-y-1 text-[10.5px]">
        {child.mode ? <span>{child.mode}</span> : null}
        <span className="font-mono">id {child.childId}</span>
        {child.startedAt ? <span>开始 {formatSessionTime(child.startedAt)}</span> : null}
        {child.endedAt ? <span>结束 {formatSessionTime(child.endedAt)}</span> : null}
        {child.stopReason ? <span>stop {child.stopReason}</span> : null}
      </div>
      {child.interrupted ? (
        <div className="border-warning/25 bg-warning-soft text-warning mt-2 rounded-lg border px-2.5 py-1.5 text-[11px] leading-5">
          子代理曾中断；记录保留，可在主会话中重新委派或继续处理。
        </div>
      ) : null}
      {child.diagnostic ? (
        <pre className="tool-pre mt-2 max-h-28 overflow-y-auto">{child.diagnostic}</pre>
      ) : null}
      {child.resultText ? (
        <pre className="record-preview border-line bg-canvas/45 text-fg-muted mt-2 max-h-28 overflow-y-auto rounded-lg border px-2.5 py-2 text-[11.5px] leading-5 whitespace-pre-wrap">
          {child.resultText}
        </pre>
      ) : null}
      <div className="mt-2.5 flex justify-end">
        <Button variant="secondary" size="sm" onClick={onOpen} disabled={!child.childId}>
          <BookOpen aria-hidden="true" className="size-3.5" />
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
      <div className="border-line bg-surface/65 text-fg-muted flex flex-wrap items-center gap-2 rounded-xl border px-3.5 py-2.5 text-[11.5px]">
        <ListTodo aria-hidden="true" className="text-fg-subtle size-3.5" />
        <span>
          共 {formatNumber(jobs.length)} 个任务{running ? ` · ${formatNumber(running)} 运行中` : ""}
        </span>
        <Badge tone={enabled ? "success" : "neutral"} className="ml-auto">
          {enabled ? "已启用" : "未启用"}
        </Badge>
      </div>
      {!enabled ? (
        <EmptyHint>后台任务未启用：请检查 HARNESS_JOBS_ENABLED 与模型配置。</EmptyHint>
      ) : jobs.length === 0 ? (
        <EmptyHint>
          当前会话暂无后台任务。后台任务由 domain/上层通过 runtime.jobs.start 或 job
          工具启动；本页面提供运行、查看与终止入口。
        </EmptyHint>
      ) : (
        <>
          <div className="space-y-2">
            {jobs.map((job) => {
              const busy = jobBusyIds.has(job.id);
              return (
                <article key={job.id} className="record-card">
                  <div className="flex flex-wrap items-center gap-2">
                    <strong className="record-title text-fg min-w-0 flex-1 truncate text-[12.5px] font-semibold">
                      {job.label || job.id}
                    </strong>
                    {job.kind ? (
                      <span className="record-label text-fg-subtle text-[10.5px]">{job.kind}</span>
                    ) : null}
                    <Badge tone={jobStatusTone(job.status)}>{jobStatusLabel(job.status)}</Badge>
                  </div>
                  <div className="record-meta text-fg-subtle mt-1.5 flex flex-wrap gap-x-2.5 gap-y-1 text-[10.5px]">
                    <span className="font-mono">id {job.id}</span>
                    {job.startedAt ? <span>开始 {formatClock(job.startedAt)}</span> : null}
                    {job.finishedAt ? <span>结束 {formatClock(job.finishedAt)}</span> : null}
                  </div>
                  {job.detail !== undefined && job.detail !== null ? (
                    <div className="text-fg-muted mt-1.5 text-[11.5px] leading-5 break-words">
                      {typeof job.detail === "string" ? job.detail : JSON.stringify(job.detail)}
                    </div>
                  ) : null}
                  {job.status === "running" ? (
                    <div className="mt-2.5 flex justify-end">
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
          <p className="text-fg-subtle text-[10.5px] leading-4">
            任务输出由生产者管理；当前视图展示状态、进度与终止入口。
          </p>
        </>
      )}
      <ConfirmDialog
        open={Boolean(killTarget)}
        onOpenChange={(open) => {
          if (!open && !(killTarget && jobBusyIds.has(killTarget.id))) setKillTarget(null);
        }}
        title="终止后台任务？"
        description={
          killTarget
            ? `将请求终止任务 ${killTarget.label || killTarget.id}（${killTarget.id}）。已产生的输出可能不完整；需要时可重新启动任务。`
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

  return (
    <div className="bg-canvas-elevated/85 text-fg flex h-full min-h-0 flex-col">
      <header className="border-line flex shrink-0 items-start justify-between gap-2 border-b px-4 pt-4 pb-3">
        <div className="min-w-0">
          <h2 className="text-fg text-[13.5px] font-semibold tracking-[-0.005em]">运行状态</h2>
          <p className="text-fg-subtle mt-0.5 text-[10.5px]">会话诊断、用量与本地编排</p>
        </div>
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
        value={activeTab}
        onValueChange={(value) => onTabChange(value as InspectorTab)}
        className="flex min-h-0 flex-1 flex-col"
      >
        <div className="border-line shrink-0 border-b px-4 py-2.5">
          <TabsList className="grid w-full grid-cols-3">
            <TabsTrigger value="overview" className="justify-center">
              概览
            </TabsTrigger>
            <TabsTrigger value="subagents" className="justify-center">
              子代理
              {subagentCount ? (
                <span className="text-fg-subtle text-[10px]">{subagentCount}</span>
              ) : null}
            </TabsTrigger>
            <TabsTrigger value="jobs" className="justify-center">
              任务
              {jobCount ? <span className="text-fg-subtle text-[10px]">{jobCount}</span> : null}
            </TabsTrigger>
          </TabsList>
        </div>
        <TabsContent
          value="overview"
          className="mt-0 min-h-0 flex-1 overflow-y-auto px-4 pt-3 pb-5"
        >
          <OverviewTab
            view={view}
            health={health}
            healthLoading={props.healthLoading}
            healthError={props.healthError}
            onRetryHealth={props.onRetryHealth}
            connection={props.connection}
            sessionId={props.sessionId}
          />
        </TabsContent>
        <TabsContent
          value="subagents"
          className="mt-0 min-h-0 flex-1 overflow-y-auto px-4 pt-3 pb-5"
        >
          <SubagentsTab view={view} health={health} onOpenSubagent={props.onOpenSubagent} />
        </TabsContent>
        <TabsContent value="jobs" className="mt-0 min-h-0 flex-1 overflow-y-auto px-4 pt-3 pb-5">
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
      description="会话诊断、用量与本地编排"
      hideHeader
    >
      <InspectorPanel {...panelProps} />
    </Dialog>
  );
}
