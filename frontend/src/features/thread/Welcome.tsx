import {
  ArrowRight,
  FileText,
  History,
  ListChecks,
  Route,
  ShieldCheck,
  Sparkles,
} from "lucide-react";

import type { HealthPayload } from "@/api/types";
import { BrandMark } from "@/components/BrandMark";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { Spinner } from "@/components/ui/Spinner";
import { formatNumber } from "@/lib/format";

const SUGGESTIONS = [
  {
    icon: ListChecks,
    label: "拆解复杂任务",
    prompt: "帮我把一个复杂任务拆解成清晰的步骤、风险点和下一步行动。",
  },
  {
    icon: FileText,
    label: "梳理材料要点",
    prompt: "帮我把下面这份材料梳理成关键事实、待验证假设和需要追问的问题：",
  },
  {
    icon: Route,
    label: "制定推进计划",
    prompt: "为一项需要多轮推进的长任务制定执行计划，并说明每轮要产出的结果。",
  },
] as const;

const CAPABILITIES = [
  {
    icon: ShieldCheck,
    title: "工具审批",
    body: "非只读工具执行前等待你确认；调用参数、结果与副作用可追溯。",
  },
  {
    icon: History,
    title: "可恢复会话",
    body: "运行中排队、中断保留半成品；关闭或崩溃后可显式恢复。",
  },
  {
    icon: Sparkles,
    title: "本机私有",
    body: "会话、工具输出与模型凭证只留在这台机器；无账号、无配额。",
  },
] as const;

export interface WelcomeProps {
  health: HealthPayload | null;
  healthLoading: boolean;
  healthError: string | null;
  onRetryHealth: () => void;
  onSuggestion: (prompt: string) => void;
}

export function Welcome({
  health,
  healthLoading,
  healthError,
  onRetryHealth,
  onSuggestion,
}: WelcomeProps) {
  const modelConfigured = health?.modelConfigured === true;
  const routes = health?.routes ?? [];
  return (
    <div className="relative mx-auto flex min-h-full w-full max-w-[860px] flex-col justify-center px-4 py-8 sm:px-6 sm:py-12">
      <div
        aria-hidden="true"
        className="welcome-grid pointer-events-none absolute inset-x-0 top-0 -z-0 h-72 opacity-80"
      />
      <div className="relative z-10">
        <div className="flex items-center gap-3">
          <BrandMark size="md" />
          <div>
            <div className="text-accent-strong text-[11px] font-semibold tracking-[0.16em] uppercase">
              Local Harness
            </div>
            <div className="text-fg-subtle text-[11px]">本地单用户 Agent 工作台</div>
          </div>
        </div>

        <h1 className="text-fg mt-7 max-w-[680px] text-[30px] leading-[1.22] font-semibold tracking-[-0.03em] text-balance sm:text-[38px]">
          把复杂任务，放进一个可恢复的本地会话。
        </h1>
        <p className="text-fg-muted mt-4 max-w-[620px] text-[14.5px] leading-7">
          模型回复、工具调用、审批与运行状态都在这台机器上。长任务可以分多轮推进；
          重要操作先确认，中断后的半成品会留在会话里。
        </p>

        {healthError ? (
          <div
            role="alert"
            className="border-danger/30 bg-danger-soft text-danger mt-5 flex flex-wrap items-center gap-2 rounded-xl border px-3.5 py-2.5 text-xs"
          >
            <span className="min-w-0 flex-1">无法读取本地服务状态：{healthError}</span>
            <Button variant="ghost" size="sm" onClick={onRetryHealth}>
              重试
            </Button>
          </div>
        ) : null}

        {!healthLoading && health && !modelConfigured ? (
          <div
            role="alert"
            className="border-warning/35 bg-warning-soft text-warning mt-5 rounded-xl border px-4 py-3.5 text-xs leading-5"
          >
            <div className="text-fg font-semibold">模型尚未配置</div>
            <p className="text-fg-muted mt-1">
              在仓库根目录的 <code className="text-fg font-mono">.env</code> 中填写{" "}
              <code className="text-fg font-mono">HARNESS_API_KEY</code>、
              <code className="text-fg font-mono">HARNESS_BASE_URL</code>、
              <code className="text-fg font-mono">HARNESS_MODEL</code>、
              <code className="text-fg font-mono">HARNESS_CONTEXT_WINDOW</code> 与{" "}
              <code className="text-fg font-mono">HARNESS_MAX_OUTPUT_TOKENS</code>
              ，然后重启本地服务。页面与审批仍可打开，但暂时不能发送消息。
            </p>
          </div>
        ) : null}

        <div className="mt-8 grid gap-2.5 sm:grid-cols-3">
          {SUGGESTIONS.map((item) => (
            <button
              key={item.label}
              type="button"
              onClick={() => onSuggestion(item.prompt)}
              disabled={!modelConfigured}
              className="suggestion-card group border-line bg-surface/65 hover:border-line-strong hover:bg-surface-strong flex min-h-[76px] items-start gap-2.5 rounded-xl border px-3.5 py-3 text-left transition-colors disabled:cursor-not-allowed disabled:opacity-55"
            >
              <item.icon aria-hidden="true" className="text-accent-strong mt-0.5 size-4 shrink-0" />
              <span className="min-w-0 flex-1">
                <span className="text-fg block text-[12.5px] font-medium">{item.label}</span>
                <span className="text-fg-muted mt-0.5 line-clamp-2 block text-[11px] leading-5">
                  {item.prompt}
                </span>
              </span>
              <ArrowRight
                aria-hidden="true"
                className="text-fg-subtle mt-1 size-3.5 shrink-0 transition-transform group-hover:translate-x-0.5"
              />
            </button>
          ))}
        </div>

        <div className="mt-8 grid gap-3 lg:grid-cols-[1.15fr_0.85fr]">
          <div className="grid gap-2 sm:grid-cols-3">
            {CAPABILITIES.map((item) => (
              <div
                key={item.title}
                className="border-line bg-surface/45 rounded-xl border px-3.5 py-3"
              >
                <item.icon aria-hidden="true" className="text-accent-strong size-4" />
                <div className="text-fg mt-2 text-[12.5px] font-medium">{item.title}</div>
                <p className="text-fg-muted mt-1 text-[11px] leading-5">{item.body}</p>
              </div>
            ))}
          </div>
          <div className="border-line bg-surface/65 rounded-xl border p-3.5">
            <div className="flex items-center justify-between gap-2">
              <h2 className="text-fg text-[12px] font-semibold">当前运行环境</h2>
              {healthLoading ? (
                <Spinner className="text-fg-subtle" />
              ) : modelConfigured ? (
                <Badge tone="success" dot>
                  已就绪
                </Badge>
              ) : (
                <Badge tone="warning" dot>
                  未配置模型
                </Badge>
              )}
            </div>
            {health ? (
              <dl className="mt-3 space-y-2 text-[11.5px]">
                <div className="flex items-baseline justify-between gap-3">
                  <dt className="text-fg-subtle">模型</dt>
                  <dd className="text-fg truncate font-mono text-[11px]" title={health.model}>
                    {health.provider} · {health.model}
                  </dd>
                </div>
                <div className="flex items-baseline justify-between gap-3">
                  <dt className="text-fg-subtle">路由</dt>
                  <dd className="text-fg-muted">
                    {routes.length > 1 ? `主路由 + ${routes.length - 1} 个备用` : "主路由"}
                  </dd>
                </div>
                <div className="flex items-baseline justify-between gap-3">
                  <dt className="text-fg-subtle">上下文窗口</dt>
                  <dd className="text-fg font-mono text-[11px]">
                    {formatNumber(health.contextWindow ?? undefined)}
                  </dd>
                </div>
                <div className="flex items-baseline justify-between gap-3">
                  <dt className="text-fg-subtle">自动压缩</dt>
                  <dd className="text-fg-muted">
                    {health.compactEnabled && health.compactThresholdTokens
                      ? `阈值 ${formatNumber(health.compactThresholdTokens)} tokens`
                      : "未启用"}
                  </dd>
                </div>
                <div className="flex items-baseline justify-between gap-3">
                  <dt className="text-fg-subtle">指令文件</dt>
                  <dd className="text-fg-muted">
                    {health.instructions.files.length
                      ? `${health.instructions.files.length} 个`
                      : "未加载"}
                  </dd>
                </div>
              </dl>
            ) : (
              <p className="text-fg-muted mt-3 text-[11.5px] leading-5">
                {healthLoading ? "正在连接本地服务…" : "等待本地服务返回运行信息。"}
              </p>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
