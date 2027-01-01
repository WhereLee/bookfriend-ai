import { useCallback, useEffect, useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { Cloud, LogOut, RefreshCw } from "lucide-react";

import { cloudApi } from "@/api/cloud";
import { toApiError } from "@/api/client";
import type {
  CloudOrder,
  CloudProduct,
  CloudSessionItem,
  CloudStatusPayload,
  CloudUsageDetail,
  HealthPayload,
} from "@/api/types";
import { Button } from "@/components/ui/Button";
import { Dialog } from "@/components/ui/Dialog";
import { Spinner } from "@/components/ui/Spinner";
import { cn } from "@/lib/cn";
import { CloudTickets } from "@/features/cloud/CloudTickets";
import { cloudReaderUrl, safeExternalUrl } from "@/lib/cloudLinks";
import { formatDateTime } from "@/lib/format";

export function formatMicros(value: number | null | undefined): string {
  if (typeof value !== "number" || !Number.isFinite(value)) return "—";
  return `¥${(value / 1_000_000).toFixed(4)}`;
}

function formatFen(value: number | null | undefined): string {
  if (typeof value !== "number" || !Number.isFinite(value)) return "—";
  return `¥${(value / 100).toFixed(2)}`;
}

function formatCloudTime(value: string | null | undefined): string {
  if (!value) return "—";
  const parsed = Date.parse(value);
  return Number.isFinite(parsed) ? formatDateTime(parsed) : value;
}

const NOTICE_KIND_LABELS: Readonly<Record<string, string>> = {
  QUOTA_WARN: "额度预警",
  RENEWAL_UPCOMING: "到期提醒",
  RENEWAL_FAILED: "续费失败",
  SUBSCRIPTION_EXPIRED: "订阅已过期",
  LOW_BALANCE: "余额不足",
  RENEWAL_AFTER_CANCEL: "取消后续费",
};

const ORDER_POLL_INTERVAL_MS = 2000;
const ORDER_POLL_MAX_ATTEMPTS = 90;

const inputClass =
  "border-line bg-surface text-fg placeholder:text-fg-subtle focus-visible:border-accent focus-visible:ring-accent/30 h-9 min-w-0 w-full rounded-md border px-2 text-xs outline-none focus-visible:ring-2 md:h-8";

export interface CloudPanelProps {
  health: HealthPayload | null;
}

export function CloudPanel({ health }: CloudPanelProps) {
  const queryClient = useQueryClient();
  const configured = health?.cloud?.configured === true;
  const connected = health?.cloud?.connected === true;
  const [open, setOpen] = useState(false);
  const [status, setStatus] = useState<CloudStatusPayload | null>(null);
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [token, setToken] = useState("");
  const [order, setOrder] = useState<CloudOrder | null>(null);
  const [orderMessage, setOrderMessage] = useState<string | null>(null);
  const [usageDetail, setUsageDetail] = useState<CloudUsageDetail | null>(null);
  const [usageDetailRequest, setUsageDetailRequest] = useState<string | null>(null);
  const [copiedRequestId, setCopiedRequestId] = useState<string | null>(null);
  const [ticketDraft, setTicketDraft] = useState<string | null>(null);
  const [copyError, setCopyError] = useState<string | null>(null);
  const consumeTicketDraft = useCallback(() => setTicketDraft(null), []);
  const [sessions, setSessions] = useState<CloudSessionItem[] | null>(null);
  const [sessionsError, setSessionsError] = useState<string | null>(null);
  const [sessionBusy, setSessionBusy] = useState<string | null>(null);
  const [pwdCurrent, setPwdCurrent] = useState("");
  const [pwdNext, setPwdNext] = useState("");
  const [pwdConfirm, setPwdConfirm] = useState("");
  const [pwdBusy, setPwdBusy] = useState(false);
  const [pwdMessage, setPwdMessage] = useState<{ kind: "ok" | "error"; text: string } | null>(null);
  const alive = useRef(true);

  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);

  const applyStatus = useCallback(
    (next: CloudStatusPayload) => {
      if (!alive.current) return;
      setStatus(next);
      void queryClient.invalidateQueries({ queryKey: ["health"] });
    },
    [queryClient],
  );

  const loadStatus = useCallback(async () => {
    if (!configured) return;
    setLoading(true);
    try {
      const next = await cloudApi.status();
      if (alive.current) setStatus(next);
    } catch (caught) {
      if (alive.current) setError(toApiError(caught).message);
    } finally {
      if (alive.current) setLoading(false);
    }
  }, [configured]);

  // Lightweight refresh: only while the window is visible, at most once a minute.
  useEffect(() => {
    if (!configured || !connected) return;
    let cancelled = false;
    const refresh = () => {
      if (document.visibilityState === "hidden") return;
      void cloudApi
        .status()
        .then((next) => {
          if (!cancelled) applyStatus(next);
        })
        .catch(() => {
          /* transient status errors are surfaced by the explicit refresh button */
        });
    };
    refresh();
    const timer = window.setInterval(refresh, 60_000);
    const onVisibility = () => {
      if (document.visibilityState === "visible") refresh();
    };
    document.addEventListener("visibilitychange", onVisibility);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, [configured, connected, applyStatus]);

  // The local service pushes device-login progress over SSE, so the panel never polls while
  // waiting for the browser approval. EventSource reconnects natively; on error we do one status
  // read and reopen the stream.
  const [eventsNonce, setEventsNonce] = useState(0);
  useEffect(() => {
    if (!open || !status?.login?.pending) return;
    if (typeof EventSource === "undefined") return;
    let cancelled = false;
    let retryTimer: number | null = null;
    const source = new EventSource("/api/cloud/connect/events");
    const onStatus = (event: MessageEvent<string>) => {
      if (cancelled) return;
      try {
        applyStatus(JSON.parse(event.data) as CloudStatusPayload);
        setError(null);
      } catch {
        /* ignore malformed frames; the next status event or manual refresh recovers */
      }
    };
    source.addEventListener("status", onStatus as EventListener);
    source.onerror = () => {
      if (cancelled) return;
      source.close();
      retryTimer = window.setTimeout(() => {
        if (cancelled) return;
        void loadStatus();
        setEventsNonce((value) => value + 1);
      }, 2000);
    };
    return () => {
      cancelled = true;
      source.removeEventListener("status", onStatus as EventListener);
      source.close();
      if (retryTimer !== null) window.clearTimeout(retryTimer);
    };
  }, [open, status?.login?.pending, eventsNonce, applyStatus, loadStatus]);

  // Poll the pending order until it is paid (or closed/timeout).
  const orderNo = order?.orderNo ?? null;
  const orderTerminal =
    order?.status === "PAID" ||
    order?.status === "CLOSED" ||
    order?.status === "CANCELLED" ||
    order?.status === "EXPIRED";
  useEffect(() => {
    if (!open || !orderNo || orderTerminal) return;
    let cancelled = false;
    let attempts = 0;
    const timer = window.setInterval(() => {
      attempts += 1;
      if (attempts > ORDER_POLL_MAX_ATTEMPTS) {
        window.clearInterval(timer);
        if (!cancelled) setOrderMessage("尚未检测到支付结果，可稍后点击「刷新」查看余额。");
        return;
      }
      void (async () => {
        try {
          const next = await cloudApi.orderStatus(orderNo);
          if (cancelled) return;
          if (next.status === "PAID") {
            setOrder(next);
            setOrderMessage("支付成功，余额已更新。");
            window.clearInterval(timer);
            try {
              applyStatus(await cloudApi.refresh());
            } catch {
              /* the next manual refresh will reconcile the balance */
            }
          } else if (
            next.status === "CLOSED" ||
            next.status === "CANCELLED" ||
            next.status === "EXPIRED"
          ) {
            setOrder(next);
            setOrderMessage(`订单已结束（${next.status}）。`);
            window.clearInterval(timer);
          }
        } catch (caught) {
          if (!cancelled) setOrderMessage(toApiError(caught).message);
        }
      })();
    }, ORDER_POLL_INTERVAL_MS);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [open, orderNo, orderTerminal, applyStatus]);

  const accountEnabled = status?.connected === true && status.capabilities.account === true;
  useEffect(() => {
    if (!open || !accountEnabled) return;
    let cancelled = false;
    void cloudApi
      .sessions()
      .then((result) => {
        if (cancelled) return;
        setSessions(result.sessions);
        setSessionsError(null);
      })
      .catch((caught) => {
        if (!cancelled) setSessionsError(toApiError(caught).message);
      });
    return () => {
      cancelled = true;
    };
  }, [open, accountEnabled]);

  async function runAction(kind: string, action: () => Promise<CloudStatusPayload>) {
    if (busy) return;
    setBusy(kind);
    setError(null);
    try {
      applyStatus(await action());
    } catch (caught) {
      setError(toApiError(caught).message);
    } finally {
      if (alive.current) setBusy(null);
    }
  }

  async function handleBuy(product: CloudProduct) {
    if (busy) return;
    setBusy(`buy-${product.code}`);
    setError(null);
    setOrderMessage(null);
    try {
      const created = await cloudApi.createOrder(product.code);
      if (!alive.current) return;
      setOrder(created);
      setOrderMessage("订单已创建，请在打开的收银台页面完成支付。");
      const payUrl = safeExternalUrl(created.payUrl);
      if (payUrl) {
        window.open(payUrl, "_blank", "noopener,noreferrer");
      } else {
        setOrderMessage("订单已创建，但云端未返回可打开的收银台地址，请到云端网页继续支付。");
      }
    } catch (caught) {
      setError(toApiError(caught).message);
    } finally {
      if (alive.current) setBusy(null);
    }
  }

  async function handleChangePlan(planCode: string) {
    if (busy) return;
    setBusy(`plan-${planCode}`);
    setError(null);
    try {
      const next = await cloudApi.changePlan(planCode);
      applyStatus(next);
    } catch (caught) {
      setError(toApiError(caught).message);
    } finally {
      if (alive.current) setBusy(null);
    }
  }

  async function handleCancelPlanChange() {
    if (busy) return;
    setBusy("plan-cancel");
    setError(null);
    try {
      const next = await cloudApi.cancelPlanChange();
      applyStatus(next);
    } catch (caught) {
      setError(toApiError(caught).message);
    } finally {
      if (alive.current) setBusy(null);
    }
  }

  async function handleRenew() {
    if (busy) return;
    setBusy("renew");
    setError(null);
    setOrderMessage(null);
    try {
      const created = await cloudApi.renewSubscription();
      if (!alive.current) return;
      setOrder(created);
      setOrderMessage("续费订单已创建，请在打开的收银台完成支付；支付成功后到期时间会顺延。");
      const payUrl = safeExternalUrl(created.payUrl);
      if (payUrl) {
        window.open(payUrl, "_blank", "noopener,noreferrer");
      } else {
        setOrderMessage("续费订单已创建，但未返回可打开的收银台地址，请到云端网页继续支付。");
      }
    } catch (caught) {
      setError(toApiError(caught).message);
    } finally {
      if (alive.current) setBusy(null);
    }
  }

  async function handleCopyRequestId(requestId: string) {
    setCopyError(null);
    try {
      if (!navigator.clipboard?.writeText) throw new Error("clipboard unavailable");
      await navigator.clipboard.writeText(requestId);
      if (alive.current) setCopiedRequestId(requestId);
    } catch {
      if (alive.current) {
        setCopiedRequestId(null);
        setCopyError("无法自动复制，请手动选中上方的请求编号。");
      }
    }
  }

  async function handleUsageDetail(requestId: string) {
    setUsageDetailRequest(requestId);
    setError(null);
    try {
      const detail = await cloudApi.usageDetail(requestId);
      if (alive.current) setUsageDetail(detail);
    } catch (caught) {
      if (alive.current) setError(toApiError(caught).message);
    } finally {
      if (alive.current) setUsageDetailRequest(null);
    }
  }

  async function handleChangePassword() {
    if (pwdBusy) return;
    setPwdMessage(null);
    if (pwdNext.length < 8 || pwdNext.length > 72) {
      setPwdMessage({ kind: "error", text: "新密码长度需为 8–72 位。" });
      return;
    }
    if (pwdNext !== pwdConfirm) {
      setPwdMessage({ kind: "error", text: "两次输入的新密码不一致。" });
      return;
    }
    setPwdBusy(true);
    try {
      const next = await cloudApi.changePassword(pwdCurrent, pwdNext);
      applyStatus(next);
      setPwdCurrent("");
      setPwdNext("");
      setPwdConfirm("");
      setPwdMessage({ kind: "ok", text: "密码已修改，其他设备的登录已失效。" });
    } catch (caught) {
      setPwdMessage({ kind: "error", text: toApiError(caught).message });
    } finally {
      if (alive.current) setPwdBusy(false);
    }
  }

  async function handleRevokeSession(familyId: string) {
    if (sessionBusy) return;
    setSessionBusy(familyId);
    setSessionsError(null);
    try {
      const result = await cloudApi.revokeSession(familyId);
      if (alive.current) setSessions(result.sessions);
    } catch (caught) {
      if (alive.current) setSessionsError(toApiError(caught).message);
    } finally {
      if (alive.current) setSessionBusy(null);
    }
  }

  if (!configured) return null;

  const accountLabel =
    status?.account?.email ?? (status?.mode === "service-token" ? "服务令牌" : "未登录");
  const login = status?.login ?? null;
  const readerUrl = cloudReaderUrl(status?.baseUrl);
  const notices = status?.notices ?? null;
  const products = status?.products ?? [];
  const canOrder = status?.capabilities.orders === true && products.length > 0;

  return (
    <>
      <Button
        variant="ghost"
        size="sm"
        aria-label="打开云端服务面板"
        title="云端服务"
        onClick={() => {
          setOpen(true);
          void loadStatus();
        }}
        className="cloud-trigger"
      >
        <Cloud aria-hidden="true" className="size-3.5" />
        <span className="hidden sm:inline">云端</span>
        {notices && notices.unreadCount > 0 ? (
          <span
            aria-label={`未读通知 ${notices.unreadCount} 条`}
            className="bg-danger inline-flex h-4 min-w-4 items-center justify-center rounded-full px-1 font-mono text-[10px] leading-none text-white"
          >
            {notices.unreadCount}
          </span>
        ) : null}
        <span
          aria-hidden="true"
          className={cn("size-1.5 rounded-full", connected ? "bg-success" : "bg-fg-subtle")}
        />
      </Button>
      <Dialog
        open={open}
        onOpenChange={setOpen}
        title="云端服务"
        description="连接 BookFriend 云端订阅后可直接使用套餐内模型；不订阅也可以只用自己的模型密钥。"
        size="md"
      >
        <div className="space-y-4 text-sm">
          {error ? (
            <p role="alert" className="text-danger text-xs">
              {error}
            </p>
          ) : null}
          {status?.lastError ? <p className="text-warning text-xs">{status.lastError}</p> : null}
          {loading && !status ? <p className="text-fg-subtle text-xs">正在读取云端状态…</p> : null}

          {status?.connected ? (
            <>
              <section className="space-y-1">
                <h3 className="text-fg-subtle text-xs font-medium">账号</h3>
                <p className="text-fg text-xs">
                  {accountLabel}
                  <span className="text-fg-subtle">
                    {" "}
                    · {status.mode === "service-token" ? "服务令牌模式" : "设备码登录"}
                  </span>
                </p>
                <p className="text-fg-subtle text-xs">
                  可用模型 {status.models.length} 个
                  {status.ignoredModels > 0
                    ? `（忽略 ${status.ignoredModels} 个缺少能力字段的模型）`
                    : ""}
                </p>
                {readerUrl ? (
                  <a
                    href={readerUrl}
                    target="_blank"
                    rel="noreferrer noopener"
                    className="text-accent inline-block text-xs break-all underline"
                  >
                    打开云端网页（套餐、充值、账单与通知）
                  </a>
                ) : null}
              </section>

              {status.capabilities.wallet && status.wallet ? (
                <section className="space-y-1.5">
                  <h3 className="text-fg-subtle text-xs font-medium">余额</h3>
                  <dl className="grid grid-cols-3 gap-2 text-xs">
                    <div>
                      <dt className="text-fg-subtle">总可用</dt>
                      <dd className="text-fg font-mono">
                        {formatMicros(status.wallet.totalAvailableMicros)}
                      </dd>
                    </div>
                    <div>
                      <dt className="text-fg-subtle">订阅余额</dt>
                      <dd className="text-fg font-mono">
                        {formatMicros(status.wallet.subAvailableMicros)}
                      </dd>
                    </div>
                    <div>
                      <dt className="text-fg-subtle">额度包</dt>
                      <dd className="text-fg font-mono">
                        {formatMicros(status.wallet.packAvailableMicros)}
                      </dd>
                    </div>
                  </dl>
                  {status.subscription ? (
                    <p className="text-fg-subtle text-xs">
                      套餐：{status.subscription.planName ?? "—"} · 本期剩余{" "}
                      {formatMicros(status.subscription.periodRemainingMicros)} · 到期{" "}
                      {formatCloudTime(status.subscription.periodEnd)}
                    </p>
                  ) : null}
                  {status.subscription?.agreementReleasePending === true ? (
                    <p className="text-warning text-xs">
                      自动续费已关闭，支付渠道解约确认中（系统会自动重试，不会再次扣款）。
                    </p>
                  ) : null}
                  {status.subscription &&
                  status.subscription.active === true &&
                  status.capabilities.orders &&
                  !(
                    status.subscription.autoRenew === true &&
                    status.subscription.agreementSigned === true
                  ) ? (
                    <div className="flex items-center gap-2">
                      <Button
                        variant="secondary"
                        size="sm"
                        disabled={busy !== null}
                        onClick={() => void handleRenew()}
                      >
                        {busy === "renew" ? <Spinner className="size-3" /> : null}
                        提前续费
                      </Button>
                      <span className="text-fg-subtle text-xs">
                        现在支付下一周期，到期时间顺延，本期剩余额度保留
                      </span>
                    </div>
                  ) : null}
                  {status.subscription &&
                  status.subscription.active === true &&
                  status.capabilities.orders &&
                  products.some(
                    (product) =>
                      product.productType === "PLAN" &&
                      product.code !== status.subscription?.planCode,
                  ) ? (
                    <div className="space-y-1" data-testid="cloud-plan-change">
                      <h4 className="text-fg-subtle text-xs font-medium">变更套餐（下期生效）</h4>
                      {status.subscription.pendingChange ? (
                        <div className="flex items-center gap-2">
                          <span className="text-fg text-xs">
                            下期将改用「
                            {status.subscription.pendingChange.planName ??
                              status.subscription.pendingChange.planCode}
                            」（{formatFen(status.subscription.pendingChange.priceCents)} /{" "}
                            {formatMicros(status.subscription.pendingChange.includedMicros)} 起）
                          </span>
                          <Button
                            variant="ghost"
                            size="sm"
                            disabled={busy !== null}
                            onClick={() => void handleCancelPlanChange()}
                          >
                            {busy === "plan-cancel" ? <Spinner className="size-3" /> : null}
                            撤销变更
                          </Button>
                        </div>
                      ) : (
                        <div className="flex flex-wrap items-center gap-1.5">
                          {products
                            .filter(
                              (product) =>
                                product.productType === "PLAN" &&
                                product.code !== status.subscription?.planCode,
                            )
                            .map((product) => (
                              <Button
                                key={product.code}
                                variant="ghost"
                                size="sm"
                                disabled={busy !== null}
                                aria-label={`下期改用 ${product.name}`}
                                onClick={() => void handleChangePlan(product.code)}
                              >
                                {busy === `plan-${product.code}` ? (
                                  <Spinner className="size-3" />
                                ) : null}
                                下期改用 {product.name}（{formatFen(product.priceCents)}）
                              </Button>
                            ))}
                        </div>
                      )}
                      <p className="text-fg-subtle text-xs leading-5">
                        本期套餐、权益与余额不变；下次续费（自动扣款或手动续费）时按新套餐扣款并发新额度，不折算、不退差额。
                      </p>
                    </div>
                  ) : null}
                </section>
              ) : (
                <section className="space-y-1">
                  <h3 className="text-fg-subtle text-xs font-medium">余额</h3>
                  <p className="text-fg-subtle text-xs">
                    服务令牌模式下不读取余额与账单；如需查看或充值，请改用设备码登录，或
                    {readerUrl ? (
                      <a
                        href={readerUrl}
                        target="_blank"
                        rel="noreferrer noopener"
                        className="text-accent underline"
                      >
                        打开云端网页
                      </a>
                    ) : (
                      "在云端网页查看"
                    )}
                    。
                  </p>
                </section>
              )}

              {canOrder ? (
                <section className="space-y-1.5">
                  <h3 className="text-fg-subtle text-xs font-medium">充值 / 套餐</h3>
                  <ul className="space-y-1 text-xs">
                    {products.map((product) => (
                      <li key={product.code} className="flex items-center justify-between gap-2">
                        <span className="text-fg min-w-0 flex-1 truncate">
                          {product.name}
                          <span className="text-fg-subtle font-mono">
                            {" "}
                            · {product.productType === "PLAN" ? "套餐" : "额度包"}
                          </span>
                        </span>
                        <span className="text-fg-subtle shrink-0 font-mono">
                          {formatFen(product.priceCents)} · {formatMicros(product.includedMicros)}
                        </span>
                        <Button
                          variant="secondary"
                          size="sm"
                          disabled={busy !== null}
                          onClick={() => void handleBuy(product)}
                        >
                          {busy === `buy-${product.code}` ? <Spinner className="size-3" /> : null}
                          购买
                        </Button>
                      </li>
                    ))}
                  </ul>
                  {order ? (
                    <p className="text-fg-subtle text-xs" data-testid="cloud-order-state">
                      订单 {order.orderNo}：{order.status}
                      {orderMessage ? ` · ${orderMessage}` : ""}
                    </p>
                  ) : orderMessage ? (
                    <p className="text-fg-subtle text-xs">{orderMessage}</p>
                  ) : null}
                </section>
              ) : status.capabilities.wallet ? (
                <section className="space-y-1">
                  <h3 className="text-fg-subtle text-xs font-medium">充值 / 套餐</h3>
                  <p className="text-fg-subtle text-xs">
                    暂未读取到在售商品，
                    {readerUrl ? (
                      <a
                        href={readerUrl}
                        target="_blank"
                        rel="noreferrer noopener"
                        className="text-accent underline"
                      >
                        打开云端网页
                      </a>
                    ) : (
                      "请在云端网页查看"
                    )}
                    购买。
                  </p>
                </section>
              ) : null}

              {status.capabilities.notices ? (
                <section className="space-y-1.5">
                  <div className="flex items-center justify-between gap-2">
                    <h3 className="text-fg-subtle text-xs font-medium">
                      通知
                      {notices && notices.unreadCount > 0 ? `（${notices.unreadCount} 未读）` : ""}
                    </h3>
                    {notices && notices.unreadCount > 0 ? (
                      <Button
                        variant="ghost"
                        size="sm"
                        disabled={busy !== null}
                        onClick={() =>
                          void runAction("read-all", () => cloudApi.markAllNoticesRead())
                        }
                      >
                        全部已读
                      </Button>
                    ) : null}
                  </div>
                  {status.noticesError ? (
                    <p className="text-warning text-xs">通知暂时无法刷新：{status.noticesError}</p>
                  ) : null}
                  {notices && notices.items.length > 0 ? (
                    <ul className="space-y-1.5 text-xs">
                      {notices.items.map((notice) => (
                        <li
                          key={notice.id}
                          className={cn(
                            "border-line rounded-md border px-2 py-1.5",
                            notice.read ? "opacity-70" : "bg-surface-strong",
                          )}
                        >
                          <div className="flex items-start justify-between gap-2">
                            <span className="text-fg min-w-0 font-medium">
                              {notice.kind
                                ? `${NOTICE_KIND_LABELS[notice.kind] ?? notice.kind} · `
                                : ""}
                              {notice.title}
                            </span>
                            {notice.read ? (
                              <span className="text-fg-subtle shrink-0 text-[11px]">已读</span>
                            ) : (
                              <Button
                                variant="ghost"
                                size="sm"
                                disabled={busy !== null}
                                onClick={() =>
                                  void runAction(`notice-${notice.id}`, () =>
                                    cloudApi.markNoticeRead(notice.id),
                                  )
                                }
                              >
                                标为已读
                              </Button>
                            )}
                          </div>
                          {notice.body ? (
                            <p className="text-fg-muted mt-0.5 leading-5">{notice.body}</p>
                          ) : null}
                          {notice.createdAt ? (
                            <p className="text-fg-subtle mt-0.5 text-[11px]">
                              {formatCloudTime(notice.createdAt)}
                            </p>
                          ) : null}
                        </li>
                      ))}
                    </ul>
                  ) : (
                    <p className="text-fg-subtle text-xs">暂无通知。</p>
                  )}
                </section>
              ) : null}

              {status.capabilities.usage ? (
                <section className="space-y-1.5">
                  <h3 className="text-fg-subtle text-xs font-medium">
                    最近消费
                    <span className="ml-1.5 font-normal">
                      （点「明细」可复制请求编号用于核对扣费）
                    </span>
                  </h3>
                  {status.recentUsage && status.recentUsage.length > 0 ? (
                    <ul className="space-y-1 text-xs">
                      {status.recentUsage.slice(0, 5).map((item, index) => (
                        <li
                          key={item.requestId ?? `usage-${index}`}
                          className="flex items-center justify-between gap-2"
                        >
                          <span className="text-fg min-w-0 truncate font-mono">
                            {item.model ?? "—"}
                          </span>
                          <span className="text-fg-subtle flex shrink-0 items-center gap-2 font-mono">
                            {item.promptTokens ?? 0}+{item.completionTokens ?? 0} tokens ·{" "}
                            {formatMicros(item.costMicros)}
                            {item.requestId ? (
                              <button
                                type="button"
                                className="text-accent underline"
                                aria-label={`查看 ${item.requestId} 的费用明细`}
                                disabled={usageDetailRequest === item.requestId}
                                onClick={() => void handleUsageDetail(item.requestId as string)}
                              >
                                明细
                              </button>
                            ) : null}
                          </span>
                        </li>
                      ))}
                    </ul>
                  ) : (
                    <p className="text-fg-subtle text-xs">暂无最近消费。</p>
                  )}
                  {usageDetail ? (
                    <div className="border-line bg-surface-strong rounded-md border p-2 text-xs">
                      <p className="text-fg font-mono break-all">{usageDetail.requestId ?? "—"}</p>
                      <p className="text-fg-subtle mt-0.5">
                        模型 {usageDetail.model ?? "—"} · 状态 {usageDetail.status ?? "—"}
                        {usageDetail.usageSource === "ESTIMATED" || usageDetail.estimated
                          ? " · 估算计费"
                          : usageDetail.usageSource
                            ? ` · 计费来源 ${usageDetail.usageSource}`
                            : ""}
                      </p>
                      <p className="text-fg-subtle">
                        输入 {usageDetail.promptTokens ?? 0} / 输出{" "}
                        {usageDetail.completionTokens ?? 0} tokens · 实扣{" "}
                        {formatMicros(usageDetail.costMicros)} · 预冻结{" "}
                        {formatMicros(usageDetail.holdMicros)}
                      </p>
                      <p className="text-fg-subtle">
                        单价（元/百万 token）输入{" "}
                        {formatMicros(usageDetail.inputUnitPriceMicrosPerMillion)} · 输出{" "}
                        {formatMicros(usageDetail.outputUnitPriceMicrosPerMillion)}
                        {typeof usageDetail.priceRuleId === "number"
                          ? ` · 价格版本 #${usageDetail.priceRuleId}`
                          : ""}
                      </p>
                      {usageDetail.requestId ? (
                        <div className="mt-1.5 space-y-1">
                          <div className="flex items-center gap-2">
                            <Button
                              variant="ghost"
                              size="sm"
                              onClick={() =>
                                void handleCopyRequestId(usageDetail.requestId as string)
                              }
                            >
                              复制请求编号
                            </Button>
                            {copiedRequestId === usageDetail.requestId ? (
                              <span role="status" className="text-success text-xs">
                                已复制，可发给运营核对
                              </span>
                            ) : null}
                            {usageDetail.requestId ? (
                              <Button
                                variant="ghost"
                                size="sm"
                                onClick={() => setTicketDraft(usageDetail.requestId as string)}
                              >
                                为此笔提交工单
                              </Button>
                            ) : null}
                            {copyError ? (
                              <span role="alert" className="text-warning text-xs">
                                {copyError}
                              </span>
                            ) : null}
                          </div>
                          <p className="text-fg-subtle leading-5">
                            对这笔扣费有疑问：复制请求编号后联系运营，运营可在后台按编号直接定位该请求与计费记录并处理退款；网关只保存
                            tokens、费用与耗时，不保存对话正文。
                          </p>
                        </div>
                      ) : null}
                    </div>
                  ) : null}
                </section>
              ) : null}

              {status.capabilities.tickets ? (
                <CloudTickets draftRequestId={ticketDraft} onDraftConsumed={consumeTicketDraft} />
              ) : null}

              {status.capabilities.account ? (
                <section className="space-y-2">
                  <h3 className="text-fg-subtle text-xs font-medium">账号安全</h3>
                  <form
                    className="space-y-1.5"
                    onSubmit={(event) => {
                      event.preventDefault();
                      void handleChangePassword();
                    }}
                  >
                    <div className="grid gap-1.5 sm:grid-cols-3">
                      <input
                        aria-label="当前密码"
                        type="password"
                        autoComplete="current-password"
                        value={pwdCurrent}
                        onChange={(event) => setPwdCurrent(event.target.value)}
                        placeholder="当前密码"
                        className={inputClass}
                      />
                      <input
                        aria-label="新密码"
                        type="password"
                        autoComplete="new-password"
                        value={pwdNext}
                        onChange={(event) => setPwdNext(event.target.value)}
                        placeholder="新密码（8–72 位）"
                        className={inputClass}
                      />
                      <input
                        aria-label="确认新密码"
                        type="password"
                        autoComplete="new-password"
                        value={pwdConfirm}
                        onChange={(event) => setPwdConfirm(event.target.value)}
                        placeholder="再次输入新密码"
                        className={inputClass}
                      />
                    </div>
                    <div className="flex items-center gap-2">
                      <Button
                        variant="secondary"
                        size="sm"
                        type="submit"
                        disabled={pwdBusy || !pwdCurrent || !pwdNext}
                      >
                        {pwdBusy ? <Spinner className="size-3" /> : null}
                        修改密码
                      </Button>
                      {pwdMessage ? (
                        <span
                          role={pwdMessage.kind === "error" ? "alert" : "status"}
                          className={cn(
                            "text-xs",
                            pwdMessage.kind === "error" ? "text-danger" : "text-success",
                          )}
                        >
                          {pwdMessage.text}
                        </span>
                      ) : null}
                    </div>
                  </form>
                  <div className="space-y-1">
                    <h4 className="text-fg-subtle text-xs font-medium">已登录设备</h4>
                    {sessionsError ? (
                      <p className="text-warning text-xs">设备列表暂时无法刷新：{sessionsError}</p>
                    ) : null}
                    {sessions && sessions.length > 0 ? (
                      <ul className="space-y-1 text-xs">
                        {sessions.map((session) => (
                          <li
                            key={session.familyId}
                            className="flex items-center justify-between gap-2"
                          >
                            <span className="text-fg min-w-0 flex-1 truncate">
                              {session.clientName ?? "未知设备"}
                              <span className="text-fg-subtle">
                                {" "}
                                · 最近活动 {formatCloudTime(session.lastSeenAt)}
                              </span>
                            </span>
                            <Button
                              variant="ghost"
                              size="sm"
                              aria-label={`退出设备 ${session.clientName ?? "未知设备"}`}
                              disabled={sessionBusy !== null}
                              onClick={() => void handleRevokeSession(session.familyId)}
                            >
                              退出此设备
                            </Button>
                          </li>
                        ))}
                      </ul>
                    ) : sessions ? (
                      <p className="text-fg-subtle text-xs">当前没有有效的登录设备。</p>
                    ) : !sessionsError ? (
                      <p className="text-fg-subtle text-xs">正在读取已登录设备…</p>
                    ) : null}
                  </div>
                  <p className="text-fg-subtle text-xs leading-5">
                    忘记密码时可在云端登录页用邮箱验证码自助重置（mock
                    邮件通道），或联系运营协助重置（运营会生成一次性临时密码，并使全部已登录设备下线）。
                  </p>
                </section>
              ) : null}

              <div className="flex justify-end gap-2 pt-1">
                <Button
                  variant="ghost"
                  size="sm"
                  disabled={busy !== null}
                  onClick={() => void runAction("refresh", () => cloudApi.refresh())}
                >
                  <RefreshCw
                    aria-hidden="true"
                    className={cn("size-3.5", busy === "refresh" && "animate-spin")}
                  />
                  刷新
                </Button>
                <Button
                  variant="ghost"
                  size="sm"
                  disabled={busy !== null}
                  onClick={() => void runAction("disconnect", () => cloudApi.disconnect())}
                >
                  <LogOut aria-hidden="true" className="size-3.5" />
                  断开连接
                </Button>
              </div>
            </>
          ) : null}

          {status && !status.connected ? (
            login?.pending ? (
              <div className="space-y-2">
                <p className="text-fg-muted text-xs leading-5">
                  在浏览器打开下方地址并输入配对码，完成后此面板会自动刷新：
                </p>
                <p className="text-fg font-mono text-2xl font-semibold tracking-wider">
                  {login.userCode}
                </p>
                {login.verificationUri ? (
                  <a
                    href={login.verificationUri}
                    target="_blank"
                    rel="noreferrer noopener"
                    className="text-accent block text-xs break-all underline"
                  >
                    {login.verificationUri}
                  </a>
                ) : null}
                <p className="text-fg-subtle inline-flex items-center gap-2 text-xs">
                  <Spinner className="size-3" />
                  等待授权（约 {Math.max(0, login.expiresInS)} 秒内有效）
                </p>
              </div>
            ) : (
              <div className="space-y-3">
                {login?.error ? (
                  <p role="alert" className="text-danger text-xs">
                    {login.error}
                  </p>
                ) : null}
                <div>
                  <Button
                    variant="primary"
                    size="sm"
                    disabled={busy !== null}
                    onClick={() => void runAction("device", () => cloudApi.connectStart())}
                  >
                    {busy === "device" ? <Spinner className="size-3" /> : null}
                    {login?.error ? "重新发起设备码连接" : "使用设备码连接"}
                  </Button>
                </div>
                <div className="text-fg-subtle text-xs">或粘贴服务令牌（sk-bf-…）</div>
                <div className="flex gap-2">
                  <input
                    aria-label="服务令牌"
                    value={token}
                    onChange={(event) => setToken(event.target.value)}
                    placeholder="sk-bf-..."
                    autoComplete="off"
                    spellCheck={false}
                    className="border-line bg-surface text-fg placeholder:text-fg-subtle focus-visible:border-accent focus-visible:ring-accent/30 h-9 min-w-0 flex-1 rounded-md border px-2 font-mono text-xs outline-none focus-visible:ring-2 md:h-8"
                  />
                  <Button
                    variant="secondary"
                    size="sm"
                    disabled={busy !== null || token.trim().length === 0}
                    onClick={() => void runAction("token", () => cloudApi.saveToken(token))}
                  >
                    {busy === "token" ? <Spinner className="size-3" /> : null}
                    保存令牌
                  </Button>
                </div>
              </div>
            )
          ) : null}

          {status?.connected ? (
            <p className="text-fg-subtle border-line border-t pt-3 text-xs leading-5">
              连接与令牌只保存在本机
              data/cloud-auth.json，不会返回给浏览器；断开后云端模型从可选列表中移除。
            </p>
          ) : null}
        </div>
      </Dialog>
    </>
  );
}
