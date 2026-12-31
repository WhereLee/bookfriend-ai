import { useState } from "react";

import { toApiError } from "@/api/client";
import { cloudApi } from "@/api/cloud";
import type { CloudUsageDetail } from "@/api/types";
import { CopyButton } from "@/components/ui/CopyButton";
import { formatMicros } from "@/features/cloud/CloudPanel";

/**
 * Inline cost lookup for a single assistant reply delivered through the cloud supply.
 * The gateway stamps each metered request with an id that the reply carries, so the reader can
 * open that one record instead of guessing which row in "recent usage" belongs to this answer.
 */
export function MessageCost({ requestId }: { requestId: string }) {
  const [open, setOpen] = useState(false);
  const [detail, setDetail] = useState<CloudUsageDetail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  async function toggle() {
    if (open) {
      setOpen(false);
      return;
    }
    setOpen(true);
    if (detail || loading) return;
    setLoading(true);
    setError(null);
    try {
      setDetail(await cloudApi.usageDetail(requestId));
    } catch (caught) {
      setError(toApiError(caught).message);
    } finally {
      setLoading(false);
    }
  }

  const shownId = detail?.requestId ?? requestId;
  return (
    <span className="inline-flex flex-wrap items-center gap-1.5 text-[11px]">
      <button
        type="button"
        className="text-fg-subtle hover:text-fg underline"
        aria-label={`查看此回复的费用（请求 ${requestId}）`}
        aria-expanded={open}
        onClick={() => void toggle()}
      >
        费用
      </button>
      {open && loading ? <span className="text-fg-subtle">读取费用中…</span> : null}
      {open && !loading && error ? (
        <span role="alert" className="text-warning">
          {error}
        </span>
      ) : null}
      {open && !loading && detail ? (
        <span
          className="text-fg-subtle inline-flex flex-wrap items-center gap-1.5"
          data-testid="message-cost-detail"
        >
          <span>
            实扣 <span className="text-fg font-mono">{formatMicros(detail.costMicros)}</span>
          </span>
          <span>
            · 输入 {detail.promptTokens ?? 0} / 输出 {detail.completionTokens ?? 0} tokens
          </span>
          {detail.usageSource === "ESTIMATED" || detail.estimated ? (
            <span className="text-warning">· 估算计费</span>
          ) : null}
          <span>
            · 请求编号 <span className="text-fg font-mono">{shownId}</span>
          </span>
          <CopyButton text={shownId} label="复制编号" copiedLabel="已复制" className="min-h-6" />
        </span>
      ) : null}
    </span>
  );
}
