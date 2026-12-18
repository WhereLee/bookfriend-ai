import { ListChecks, Play, RotateCcw } from "lucide-react";

import type { PendingInput } from "@/api/types";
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
        className="mx-auto w-full max-w-[760px] px-3 pb-2 sm:px-6"
        aria-label="等待恢复的输入"
      >
        <div className="pending-resume border-warning/40 bg-surface rounded-[10px] border">
          <div className="flex flex-wrap items-start gap-2.5 px-3 py-2.5 sm:items-center">
            <RotateCcw
              aria-hidden="true"
              className="text-warning mt-0.5 size-3.5 shrink-0 sm:mt-0"
            />
            <div className="min-w-0 flex-1">
              <h2 className="text-fg text-[12.5px] font-medium">
                有 {pendingInputs.length} 条输入等待恢复
              </h2>
              <p className="text-fg-subtle mt-0.5 text-xs leading-4">恢复前不能发送新消息。</p>
            </div>
            <Button
              variant="primary"
              size="sm"
              onClick={onResume}
              disabled={resumeBusy}
              className="resume-button"
            >
              {resumeBusy ? <Spinner /> : <Play aria-hidden="true" className="size-3" />}
              恢复执行
            </Button>
          </div>
          <ul className="border-line max-h-28 overflow-y-auto border-t px-3 py-1.5">
            {pendingInputs.map((input, index) => (
              <li
                key={input.id ?? `pending-${index}`}
                className="text-fg-muted truncate py-0.5 text-xs leading-5"
              >
                {excerpt(input.text, 160)}
              </li>
            ))}
          </ul>
        </div>
      </section>
    );
  }

  return (
    <section className="mx-auto w-full max-w-[760px] px-3 pb-1.5 sm:px-6" aria-label="已排队的输入">
      <div className="queued-strip text-fg-subtle flex items-center gap-2 px-1 text-xs leading-5">
        <ListChecks aria-hidden="true" className="size-3.5 shrink-0" />
        <span className="text-fg-muted shrink-0">已排队 {pendingInputs.length} 条</span>
        <span aria-hidden="true">·</span>
        <span className="min-w-0 truncate">{excerpt(pendingInputs[0]?.text ?? "", 80)}</span>
      </div>
    </section>
  );
}
