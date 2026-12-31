import { useQuery } from "@tanstack/react-query";

import { cloudApi } from "@/api/cloud";
import { cloudReaderUrl } from "@/lib/cloudLinks";
import { formatDateTime } from "@/lib/format";

function formatCloudTime(value: string | null | undefined): string {
  if (!value) return "—";
  const parsed = Date.parse(value);
  return Number.isFinite(parsed) ? formatDateTime(parsed) : value;
}

/**
 * Next-step hint shown under a cloud QUOTA error. Derived from the same reader catalog the
 * gateway uses for its 402 `error.actions` (active packs -> top up, other plans -> upgrade,
 * active subscription -> wait for reset), so the client never invents purchase options.
 */
export function CloudQuotaActions() {
  const query = useQuery({
    queryKey: ["cloud-quota-actions"],
    queryFn: () => cloudApi.status(),
    staleTime: 5_000,
  });
  const status = query.data;
  if (!status || !status.connected) return null;
  const products = status.products ?? [];
  const packs = products.filter((product) => product.productType === "PACK");
  const currentPlan = status.subscription?.planCode ?? null;
  const upgradePlans = products.filter(
    (product) => product.productType === "PLAN" && product.code !== currentPlan,
  );
  const resetAt = status.subscription?.periodEnd ?? null;
  const readerUrl = cloudReaderUrl(status.baseUrl);
  if (packs.length === 0 && upgradePlans.length === 0 && !resetAt && !readerUrl) return null;
  return (
    <div className="text-fg-subtle mt-1 flex flex-wrap items-center gap-x-3 gap-y-1 text-xs">
      {packs.length > 0 ? (
        <span>可购买额度包：{packs.map((product) => product.name).join("、")}</span>
      ) : null}
      {upgradePlans.length > 0 ? (
        <span>可订阅/升级套餐：{upgradePlans.map((product) => product.name).join("、")}</span>
      ) : null}
      {resetAt ? <span>本期额度将于 {formatCloudTime(resetAt)} 重置</span> : null}
      {readerUrl ? (
        <a
          href={readerUrl}
          target="_blank"
          rel="noreferrer noopener"
          className="text-accent underline"
        >
          去云端网页充值 / 查看套餐
        </a>
      ) : null}
    </div>
  );
}
