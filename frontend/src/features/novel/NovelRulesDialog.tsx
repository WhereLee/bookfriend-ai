import { AlertTriangle, RefreshCw } from "lucide-react";

import type { NovelRule } from "@/api/novel";
import { Button } from "@/components/ui/Button";
import { Dialog } from "@/components/ui/Dialog";
import { Spinner } from "@/components/ui/Spinner";

export interface NovelRulesDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  rules: NovelRule[];
  loading: boolean;
  error: string | null;
  onRetry: () => void;
  onRequestRemove: (rule: NovelRule) => void;
}

function RulePattern({ rule }: { rule: NovelRule }) {
  return (
    <code className="text-fg-muted bg-surface-strong/70 border-line mt-1.5 block rounded border px-2 py-1.5 font-mono text-xs leading-5 break-all">
      {rule.pattern}
    </code>
  );
}

export function NovelRulesDialog({
  open,
  onOpenChange,
  rules,
  loading,
  error,
  onRetry,
  onRequestRemove,
}: NovelRulesDialogProps) {
  const userRules = rules.filter((rule) => rule.source === "user");
  const builtinRules = rules.filter((rule) => rule.source !== "user");

  return (
    <Dialog
      open={open}
      onOpenChange={onOpenChange}
      title="规则库"
      description="用户规则来自上传时的第一章标题样例，对所有小说生效；内置规则随程序提供，不可移除。"
      size="lg"
    >
      <div className="space-y-5">
        {loading && rules.length === 0 ? (
          <div role="status" aria-label="正在读取规则" className="space-y-2">
            <div className="bg-surface/60 h-4 w-28 animate-pulse rounded" />
            <div className="bg-surface/50 h-16 animate-pulse rounded-md" />
            <div className="bg-surface/50 h-16 animate-pulse rounded-md" />
          </div>
        ) : error ? (
          <div role="alert" className="border-danger/30 bg-danger-soft rounded-md border px-3 py-3">
            <div className="flex items-start gap-2">
              <AlertTriangle aria-hidden="true" className="text-danger mt-0.5 size-3.5 shrink-0" />
              <div className="min-w-0">
                <div className="text-fg text-xs font-medium">规则库读取失败</div>
                <p className="text-fg-muted mt-1 text-xs leading-5 break-words">{error}</p>
              </div>
            </div>
            <Button variant="outline" size="sm" onClick={onRetry} className="mt-2.5">
              <RefreshCw aria-hidden="true" className="size-3.5" />
              重试
            </Button>
          </div>
        ) : (
          <>
            <section aria-labelledby="novel-rules-user-heading">
              <div className="mb-2 flex items-baseline gap-2">
                <h3 id="novel-rules-user-heading" className="text-fg text-[13px] font-semibold">
                  已学习规则
                </h3>
                <span className="text-fg-subtle text-xs">{userRules.length} 条</span>
              </div>
              {userRules.length === 0 ? (
                <p className="text-fg-subtle border-line rounded-md border border-dashed px-3 py-3 text-xs leading-5">
                  还没有学习规则。上传时如果内置规则识别不了章节，会请你给出第一章标题写法并自动学习。
                </p>
              ) : (
                <ul className="space-y-2">
                  {userRules.map((rule) => {
                    const label = rule.sample || rule.name || rule.id;
                    return (
                      <li
                        key={rule.id}
                        className="border-line bg-surface/60 rounded-md border px-3 py-2.5"
                      >
                        <div className="flex items-start justify-between gap-3">
                          <div className="min-w-0">
                            <div className="text-fg text-[13px] font-medium break-words">
                              {label}
                            </div>
                            <div className="text-fg-subtle mt-0.5 text-xs">
                              用户规则 · 全局生效 · {rule.id}
                            </div>
                          </div>
                          <Button
                            variant="ghost"
                            size="sm"
                            className="text-danger hover:bg-danger-soft shrink-0"
                            aria-label={`移除规则：${label}`}
                            onClick={() => onRequestRemove(rule)}
                          >
                            移除规则
                          </Button>
                        </div>
                        <RulePattern rule={rule} />
                      </li>
                    );
                  })}
                </ul>
              )}
            </section>

            <section aria-labelledby="novel-rules-builtin-heading">
              <div className="mb-2 flex items-baseline gap-2">
                <h3 id="novel-rules-builtin-heading" className="text-fg text-[13px] font-semibold">
                  内置规则
                </h3>
                <span className="text-fg-subtle text-xs">{builtinRules.length} 条</span>
              </div>
              {builtinRules.length === 0 ? (
                <p className="text-fg-subtle text-xs">没有内置规则。</p>
              ) : (
                <ul className="space-y-2">
                  {builtinRules.map((rule) => (
                    <li key={rule.id} className="border-line rounded-md border px-3 py-2.5">
                      <div className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5">
                        <span className="text-fg text-[13px] font-medium break-words">
                          {rule.name}
                        </span>
                        <span className="text-fg-subtle text-xs">内置 · 不可移除</span>
                      </div>
                      <RulePattern rule={rule} />
                    </li>
                  ))}
                </ul>
              )}
            </section>

            {loading ? (
              <div role="status" className="text-fg-subtle flex items-center gap-1.5 text-xs">
                <Spinner className="size-3" />
                正在刷新规则…
              </div>
            ) : null}
          </>
        )}
      </div>
    </Dialog>
  );
}
