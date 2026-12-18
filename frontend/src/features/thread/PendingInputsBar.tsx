import { ListChecks, Play, RotateCcw } from "lucide-react";

import type { PendingInput } from "@/api/types";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { Spinner } from "@/components/ui/Spinner";
import { excerpt } from "@/lib/format";

export interface PendingInputsBarProps {
  pendingInputs: PendingInput[];
  needsResume: boolean;
  resumeBusy: boolean;
  onResume: () => void;
}

export function PendingInputsBar({
  pendingInputs,
  needsResume,
  resumeBusy,
  onResume,
}: PendingInputsBarProps) {
  if (!pendingInputs.length) return null;

  if (needsResume) {
    return (
      <section
        className="mx-auto w-full max-w-[820px] px-3 pb-2 sm:px-6"
        aria-label="等待恢复的输入"
      >
        <div className="pending-resume border-warning/35 bg-surface rounded-2xl border shadow-[var(--shadow-float)]">
          <div className="border-warning/20 bg-warning-soft flex flex-wrap items-start gap-2 border-b px-3.5 py-2.5 sm:items-center sm:px-4">
            <RotateCcw aria-hidden="true" className="text-warning mt-0.5 size-4 shrink-0 sm:mt-0" />
            <div className="min-w-0 flex-1">
              <h2 className="text-fg text-[13px] font-semibold">
                有 {pendingInputs.length} 条输入等待恢复
              </h2>
              <p className="text-fg-muted mt-0.5 text-[11px] leading-5">
                会话在上一轮中断或关闭；输入已保留。恢复前发送新消息会被拒绝。
              </p>
            </div>
            <Button
              variant="primary"
              size="sm"
              onClick={onResume}
              disabled={resumeBusy}
              className="resume-button"
            >
              {resumeBusy ? <Spinner /> : <Play aria-hidden="true" className="size-3.5" />}
              恢复执行
            </Button>
          </div>
          <ul className="max-h-28 space-y-1.5 overflow-y-auto px-3.5 py-2.5 sm:px-4">
            {pendingInputs.map((input, index) => (
              <li
                key={input.id ?? `pending-${index}`}
                className="text-fg-muted flex items-start gap-2 text-xs leading-5"
              >
                <span className="bg-warning mt-1 size-1 shrink-0 rounded-full" aria-hidden="true" />
                <span className="min-w-0 break-words">{excerpt(input.text, 160)}</span>
              </li>
            ))}
          </ul>
        </div>
      </section>
    );
  }

  return (
    <section className="mx-auto w-full max-w-[820px] px-3 pb-1.5 sm:px-6" aria-label="已排队的输入">
      <div className="queued-strip border-line bg-surface/70 text-fg-muted flex flex-wrap items-center gap-x-2 gap-y-1 rounded-xl border px-3 py-2 text-[11px]">
        <ListChecks aria-hidden="true" className="text-fg-subtle size-3.5 shrink-0" />
        <span className="text-fg font-medium">已排队 {pendingInputs.length} 条</span>
        <Badge tone="info">当前回合结束后处理</Badge>
        <span className="text-fg-subtle min-w-0 flex-1 truncate">
          {excerpt(pendingInputs[0]?.text ?? "", 80)}
        </span>
      </div>
    </section>
  );
}
