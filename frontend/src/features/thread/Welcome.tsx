import { ArrowRight } from "lucide-react";

import type { HealthPayload, SessionMode } from "@/api/types";
import { Button } from "@/components/ui/Button";
import { cn } from "@/lib/cn";
import { SESSION_MODE_OPTIONS } from "@/lib/sessionState";

const MODE_HINTS: Record<SessionMode, string> = {
  regular: "边说边查：像书友陪你一起翻原文，查到一处说一处。",
  research: "多路查证：把跨章节、多线索的问题交给子代理并行调查后再梳理。",
};

const SUGGESTIONS = [
  "把这份长文档整理成要点和待办",
  "把这个需求拆成可执行的步骤",
  "检查一段配置或脚本里的问题",
] as const;

export interface WelcomeProps {
  health: HealthPayload | null;
  healthLoading: boolean;
  healthError: string | null;
  onRetryHealth: () => void;
  onSuggestion: (prompt: string) => void;
  heading?: string;
  description?: string;
  suggestions?: readonly string[];
  mode?: SessionMode;
  onModeChange?: (mode: SessionMode) => void;
}

export function Welcome({
  health,
  healthLoading,
  healthError,
  onRetryHealth,
  onSuggestion,
  heading = "开始对话",
  description = "输入消息开始，或从下面选一个任务。",
  suggestions = SUGGESTIONS,
  mode,
  onModeChange,
}: WelcomeProps) {
  const modelConfigured = health?.modelConfigured === true;
  return (
    <div
      data-testid="welcome"
      className="mx-auto flex min-h-full w-full max-w-[760px] flex-col px-4 py-10 sm:px-6 sm:py-16"
    >
      <div className="max-w-[560px]">
        <h1 className="text-fg text-[18px] font-semibold tracking-[-0.01em]">{heading}</h1>
        <p className="text-fg-muted mt-1.5 text-[13px] leading-6">{description}</p>

        {mode && onModeChange ? (
          <div className="mt-5" data-testid="mode-selector">
            <div
              role="radiogroup"
              aria-label="讨论模式"
              className="border-line inline-flex rounded-md border p-0.5"
            >
              {SESSION_MODE_OPTIONS.map((option) => {
                const active = option.value === mode;
                return (
                  <button
                    key={option.value}
                    type="button"
                    role="radio"
                    aria-checked={active}
                    data-mode={option.value}
                    onClick={() => onModeChange(option.value)}
                    className={cn(
                      "focus-visible:ring-accent rounded px-2.5 py-1 text-xs transition-colors focus-visible:ring-2 focus-visible:outline-none",
                      active
                        ? "bg-surface-strong text-fg font-medium"
                        : "text-fg-muted hover:bg-surface hover:text-fg",
                    )}
                  >
                    {option.label}
                    <span className="text-fg-subtle ml-1.5 font-normal">{option.summary}</span>
                  </button>
                );
              })}
            </div>
            <p className="text-fg-subtle mt-2 text-xs leading-5">{MODE_HINTS[mode]}</p>
          </div>
        ) : null}

        {healthError ? (
          <div
            role="alert"
            className="border-danger/30 bg-danger-soft text-danger mt-5 flex flex-wrap items-center gap-2 rounded-md border px-3 py-2 text-xs"
          >
            <span className="min-w-0 flex-1">无法读取服务状态：{healthError}</span>
            <Button variant="ghost" size="sm" onClick={onRetryHealth}>
              重试
            </Button>
          </div>
        ) : null}

        {!healthLoading && health && !modelConfigured ? (
          <div
            role="alert"
            className="border-warning/30 bg-warning-soft mt-5 rounded-md border px-3 py-2.5 text-xs leading-5"
          >
            <div className="text-fg font-medium">模型未配置</div>
            <p className="text-fg-muted mt-1">
              在仓库根目录 <code className="text-fg font-mono">.env</code> 中设置{" "}
              <code className="text-fg font-mono">HARNESS_API_KEY</code>、
              <code className="text-fg font-mono">HARNESS_BASE_URL</code>、
              <code className="text-fg font-mono">HARNESS_MODEL</code>、
              <code className="text-fg font-mono">HARNESS_CONTEXT_WINDOW</code> 与{" "}
              <code className="text-fg font-mono">HARNESS_MAX_OUTPUT_TOKENS</code>，重启服务。
            </p>
          </div>
        ) : null}

        <div className="border-line mt-7 border-t">
          {suggestions.map((prompt) => (
            <button
              key={prompt}
              type="button"
              onClick={() => onSuggestion(prompt)}
              disabled={!modelConfigured}
              className="group border-line text-fg-muted hover:bg-surface hover:text-fg focus-visible:ring-accent flex min-h-11 w-full items-center justify-between gap-4 border-b px-1.5 py-2.5 text-left text-[13px] transition-colors focus-visible:ring-2 focus-visible:outline-none disabled:cursor-not-allowed disabled:opacity-50"
            >
              <span>{prompt}</span>
              <ArrowRight
                aria-hidden="true"
                className="text-fg-subtle size-3.5 shrink-0 transition-transform group-hover:translate-x-0.5"
              />
            </button>
          ))}
        </div>
      </div>
    </div>
  );
}
