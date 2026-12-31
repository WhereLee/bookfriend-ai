import { useCallback, useEffect, useState } from "react";

import { cloudApi } from "@/api/cloud";
import { toApiError } from "@/api/client";
import type {
  CloudKbHit,
  CloudTicketAttachment,
  CloudTicketDetail,
  CloudTicketSummary,
} from "@/api/types";
import { Button } from "@/components/ui/Button";

const STATUS_LABELS: Readonly<Record<string, string>> = {
  OPEN: "待处理",
  IN_PROGRESS: "处理中",
  RESOLVED: "已解决",
  CLOSED: "已结案",
};

const CATEGORY_LABELS: Readonly<Record<string, string>> = {
  BILLING: "计费 / 退款",
  USAGE: "用量 / tokens 说明",
  ACCOUNT: "账号与登录",
  OTHER: "其他问题",
};

const RESOLUTION_LABELS: Readonly<Record<string, string>> = {
  EXPLAINED: "已说明",
  REFUNDED: "已退款",
  ADJUSTED: "已调账",
  NO_ACTION: "无需处理",
};

function statusLabel(status: string): string {
  return STATUS_LABELS[status] ?? status;
}

function formatTicketTime(value: string | null | undefined): string {
  if (!value) return "—";
  const parsed = Date.parse(value);
  return Number.isFinite(parsed) ? new Date(parsed).toLocaleString("zh-CN") : value;
}

function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes < 0) return "—";
  return bytes < 1024 ? `${bytes} B` : `${(bytes / 1024).toFixed(1)} KB`;
}

const inputClass =
  "border-line bg-surface text-fg placeholder:text-fg-subtle focus-visible:border-accent focus-visible:ring-accent/30 h-9 min-w-0 w-full rounded-md border px-2 text-xs outline-none focus-visible:ring-2 md:h-8";

export interface CloudTicketsProps {
  /** When set, the create form opens with this request id (e.g. from a reply's cost detail). */
  draftRequestId?: string | null;
  onDraftConsumed?: () => void;
}

/**
 * Reader dispute tickets inside the cloud panel: submit a ticket (optionally pinned to a reply's
 * request id or an order number), read the thread with ops, append replies. Closing is ops-only;
 * a reader reply on a resolved ticket reopens it, which the gateway reflects in the status.
 */
export function CloudTickets({ draftRequestId, onDraftConsumed }: CloudTicketsProps) {
  const [tickets, setTickets] = useState<CloudTicketSummary[] | null>(null);
  const [listError, setListError] = useState<string | null>(null);
  const [mode, setMode] = useState<"list" | "create" | "detail">("list");
  const [detail, setDetail] = useState<CloudTicketDetail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [category, setCategory] = useState("BILLING");
  const [subject, setSubject] = useState("");
  const [description, setDescription] = useState("");
  const [requestId, setRequestId] = useState("");
  const [orderNo, setOrderNo] = useState("");
  const [replyBody, setReplyBody] = useState("");
  const [pendingFile, setPendingFile] = useState<File | null>(null);
  const [kbHits, setKbHits] = useState<CloudKbHit[] | null>(null);
  const [kbNote, setKbNote] = useState<string | null>(null);
  const [ratingNote, setRatingNote] = useState("");

  const applyList = useCallback((items: CloudTicketSummary[]) => {
    setTickets(items);
    setListError(null);
  }, []);

  const reloadList = useCallback(() => {
    void cloudApi
      .tickets()
      .then((page) => applyList(page.items))
      .catch((caught) => setListError(toApiError(caught).message));
  }, [applyList]);

  useEffect(() => {
    reloadList();
  }, [reloadList]);

  async function handleCreate() {
    if (busy) return;
    setError(null);
    if (!subject.trim() || !description.trim()) {
      setError("请填写标题与问题描述（各至少 4 个字符）。");
      return;
    }
    setBusy(true);
    try {
      const created = await cloudApi.createTicket({
        category,
        subject: subject.trim(),
        description: description.trim(),
        requestId: (requestId.trim() || draftRequestId || "").trim() || undefined,
        orderNo: orderNo.trim() || undefined,
      });
      let view = created;
      if (pendingFile) {
        try {
          await cloudApi.uploadTicketAttachment(created.ticketNo, pendingFile);
          view = await cloudApi.ticketDetail(created.ticketNo);
        } catch (uploadError) {
          setError(`工单已创建，但证据附件未上传成功：${toApiError(uploadError).message}`);
        }
        setPendingFile(null);
      }
      setDetail(view);
      setMode("detail");
      setSubject("");
      setDescription("");
      setRequestId("");
      setOrderNo("");
      setKbHits(null);
      setKbNote(null);
      onDraftConsumed?.();
      reloadList();
    } catch (caught) {
      setError(toApiError(caught).message);
    } finally {
      setBusy(false);
    }
  }

  async function openDetail(ticketNo: string) {
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      setDetail(await cloudApi.ticketDetail(ticketNo));
      setMode("detail");
    } catch (caught) {
      setError(toApiError(caught).message);
    } finally {
      setBusy(false);
    }
  }

  async function handleReply() {
    if (busy || !detail) return;
    setError(null);
    if (!replyBody.trim()) {
      setError("请输入回复内容。");
      return;
    }
    setBusy(true);
    try {
      setDetail(await cloudApi.replyTicket(detail.ticketNo, replyBody.trim()));
      setReplyBody("");
      reloadList();
    } catch (caught) {
      setError(toApiError(caught).message);
    } finally {
      setBusy(false);
    }
  }

  async function handleKbSearch() {
    setError(null);
    setKbNote(null);
    const query = `${subject} ${description}`.trim();
    if (query.length < 2) {
      setError("请先填写标题或问题描述，再检索知识库。");
      return;
    }
    try {
      setKbHits(await cloudApi.kbSearch(query.slice(0, 100)));
    } catch (caught) {
      setError(toApiError(caught).message);
    }
  }

  async function handleKbFeedback(hit: CloudKbHit, helpful: boolean) {
    setError(null);
    try {
      const updated = await cloudApi.kbFeedback(hit.id, helpful);
      setKbNote(
        helpful
          ? `已记录：《${hit.title}》有帮助（有帮助 ${updated.helpfulCount} / 没帮助 ${updated.unhelpfulCount}）。问题已解决的话无需再提交工单。`
          : `已记录：《${hit.title}》没有解决你的问题（有帮助 ${updated.helpfulCount} / 没帮助 ${updated.unhelpfulCount}），请继续填写并提交工单。`,
      );
    } catch (caught) {
      setError(toApiError(caught).message);
    }
  }

  async function handleRate(satisfied: boolean) {
    if (busy || !detail) return;
    setError(null);
    setBusy(true);
    try {
      setDetail(await cloudApi.rateTicket(detail.ticketNo, satisfied, ratingNote));
      setRatingNote("");
    } catch (caught) {
      setError(toApiError(caught).message);
    } finally {
      setBusy(false);
    }
  }

  async function handleUpload(file: File) {
    if (busy || !detail) return;
    setError(null);
    setBusy(true);
    try {
      await cloudApi.uploadTicketAttachment(detail.ticketNo, file);
      setDetail(await cloudApi.ticketDetail(detail.ticketNo));
    } catch (caught) {
      setError(toApiError(caught).message);
    } finally {
      setBusy(false);
    }
  }

  async function handlePreview(attachment: CloudTicketAttachment) {
    if (!detail) return;
    setError(null);
    try {
      const blob = await cloudApi.downloadTicketAttachment(detail.ticketNo, attachment.id);
      const url = URL.createObjectURL(blob);
      window.open(url, "_blank", "noopener");
      window.setTimeout(() => URL.revokeObjectURL(url), 60_000);
    } catch (caught) {
      setError(toApiError(caught).message);
    }
  }

  async function handleDownload(attachment: CloudTicketAttachment) {
    if (!detail) return;
    setError(null);
    try {
      const blob = await cloudApi.downloadTicketAttachment(detail.ticketNo, attachment.id);
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = attachment.fileName;
      document.body.appendChild(link);
      link.click();
      link.remove();
      URL.revokeObjectURL(url);
    } catch (caught) {
      setError(toApiError(caught).message);
    }
  }

  const closed = detail?.status === "CLOSED";
  // A draft request id from the usage detail opens the create form directly (no effect needed).
  const showingCreate = mode === "create" || Boolean(draftRequestId);
  const effectiveRequestId = requestId || draftRequestId || "";

  return (
    <section className="space-y-2" data-testid="cloud-tickets">
      <div className="flex items-center justify-between gap-2">
        <h3 className="text-fg-subtle text-xs font-medium">争议与反馈</h3>
        {!showingCreate ? (
          <Button
            variant="ghost"
            size="sm"
            disabled={busy}
            onClick={() => {
              setMode("create");
              setError(null);
            }}
          >
            新建工单
          </Button>
        ) : null}
      </div>

      {error ? (
        <p role="alert" className="text-warning text-xs">
          {error}
        </p>
      ) : null}

      {showingCreate ? (
        <form
          className="space-y-1.5"
          onSubmit={(event) => {
            event.preventDefault();
            void handleCreate();
          }}
        >
          <div className="grid gap-1.5 sm:grid-cols-2">
            <select
              aria-label="工单类别"
              className={inputClass}
              value={category}
              onChange={(event) => setCategory(event.target.value)}
            >
              {Object.entries(CATEGORY_LABELS).map(([value, label]) => (
                <option key={value} value={value}>
                  {label}
                </option>
              ))}
            </select>
            <input
              aria-label="工单标题"
              className={inputClass}
              value={subject}
              onChange={(event) => setSubject(event.target.value)}
              placeholder="标题（4–120 字）"
            />
          </div>
          <textarea
            aria-label="问题描述"
            className="border-line bg-surface text-fg min-h-16 w-full rounded-md border px-2 py-1.5 text-xs"
            value={description}
            onChange={(event) => setDescription(event.target.value)}
            placeholder="发生了什么、你期望怎么处理（4–2000 字）"
          />
          <div className="grid gap-1.5 sm:grid-cols-2">
            <input
              aria-label="关联请求编号"
              className={inputClass}
              value={effectiveRequestId}
              onChange={(event) => setRequestId(event.target.value)}
              placeholder="请求编号（可选，如 bfreq_…）"
            />
            <input
              aria-label="关联订单号"
              className={inputClass}
              value={orderNo}
              onChange={(event) => setOrderNo(event.target.value)}
              placeholder="订单号（可选，如 bfpay_…）"
            />
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <Button
              variant="ghost"
              size="sm"
              type="button"
              disabled={busy}
              onClick={() => void handleKbSearch()}
            >
              先搜知识库
            </Button>
            <label className="text-fg-subtle text-[11px]">
              随工单附证据（可选）
              <input
                aria-label="随工单附上证据文件（可选）"
                type="file"
                className="ml-1 text-xs"
                disabled={busy}
                onChange={(event) => {
                  setPendingFile(event.target.files?.[0] ?? null);
                }}
              />
            </label>
          </div>
          {kbHits ? (
            <div
              className="border-line bg-surface space-y-1 rounded-md border p-2"
              data-testid="kb-hits"
            >
              {kbHits.length === 0 ? (
                <p className="text-fg-subtle text-[11px]">知识库没有匹配文章，可以直接提交工单。</p>
              ) : (
                kbHits.map((hit) => (
                  <div key={hit.id} className="space-y-0.5">
                    <p className="text-fg text-xs font-medium">{hit.title}</p>
                    <p className="text-fg-muted text-[11px]">{hit.bodyMd}</p>
                    <div className="flex items-center gap-2">
                      <Button
                        variant="ghost"
                        size="sm"
                        type="button"
                        disabled={busy}
                        onClick={() => void handleKbFeedback(hit, true)}
                      >
                        有帮助（已解决）
                      </Button>
                      <Button
                        variant="ghost"
                        size="sm"
                        type="button"
                        disabled={busy}
                        onClick={() => void handleKbFeedback(hit, false)}
                      >
                        没解决
                      </Button>
                    </div>
                  </div>
                ))
              )}
              {kbNote ? <p className="text-fg-subtle text-[11px]">{kbNote}</p> : null}
            </div>
          ) : null}
          <div className="flex items-center gap-2">
            <Button variant="secondary" size="sm" type="submit" disabled={busy}>
              提交工单
            </Button>
            <Button
              variant="ghost"
              size="sm"
              type="button"
              disabled={busy}
              onClick={() => {
                setMode("list");
                setError(null);
                onDraftConsumed?.();
              }}
            >
              取消
            </Button>
            <span className="text-fg-subtle text-xs">
              工单只附带编号与描述，不包含对话正文；退款/调账仍由运营走独立审计流程。
            </span>
          </div>
        </form>
      ) : null}

      {mode === "detail" && detail ? (
        <div className="border-line bg-surface-strong space-y-1.5 rounded-md border p-2 text-xs">
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-fg font-mono">{detail.ticketNo}</span>
            <span className="text-accent">{statusLabel(detail.status)}</span>
            <span className="text-fg truncate">{detail.subject}</span>
            <Button
              variant="ghost"
              size="sm"
              className="ml-auto"
              disabled={busy}
              onClick={() => {
                setMode("list");
                setError(null);
                reloadList();
              }}
            >
              返回列表
            </Button>
          </div>
          <p className="text-fg-subtle">
            类别：{CATEGORY_LABELS[detail.category] ?? detail.category}
            {detail.requestId ? ` · 请求编号 ${detail.requestId}` : ""}
            {detail.orderNo ? ` · 订单号 ${detail.orderNo}` : ""}
          </p>
          <p className="text-fg-subtle">
            处理人：{detail.staffName ? `工作人员（${detail.staffName}）` : "待工作人员认领"}
            {detail.priority ? ` · 优先级 ${detail.priority}` : ""}
          </p>
          {detail.resolution ? (
            <p className="text-fg-subtle">
              处理结论：{RESOLUTION_LABELS[detail.resolution] ?? detail.resolution}
              {detail.resolutionNote ? ` · ${detail.resolutionNote}` : ""}
            </p>
          ) : null}
          {detail.status === "RESOLVED" || detail.status === "CLOSED" ? (
            detail.satisfaction === 1 || detail.satisfaction === 0 ? (
              <p className="text-fg-subtle">
                我的评价：{detail.satisfaction === 1 ? "满意" : "不满意"}
                {detail.satisfactionNote ? ` · ${detail.satisfactionNote}` : ""}
              </p>
            ) : (
              <div className="flex flex-wrap items-center gap-2">
                <span className="text-fg-subtle text-[11px]">这次处理你满意吗？</span>
                <input
                  aria-label="评价说明"
                  className={`${inputClass} max-w-44`}
                  value={ratingNote}
                  onChange={(event) => setRatingNote(event.target.value)}
                  placeholder="评价说明（可选）"
                />
                <Button
                  variant="secondary"
                  size="sm"
                  disabled={busy}
                  onClick={() => void handleRate(true)}
                >
                  满意
                </Button>
                <Button
                  variant="ghost"
                  size="sm"
                  disabled={busy}
                  onClick={() => void handleRate(false)}
                >
                  不满意
                </Button>
              </div>
            )
          ) : null}
          <div className="space-y-1" data-testid="ticket-attachments">
            <p className="text-fg-subtle text-[11px]">
              证据附件（PNG / JPEG / WebP / PDF / 纯文本，单个 ≤2 MB，最多 5
              个；下载走本地代理，不暴露云端令牌）
            </p>
            {(detail.attachments ?? []).length > 0 ? (
              <ul className="space-y-1">
                {(detail.attachments ?? []).map((attachment) => (
                  <li key={attachment.id} className="flex items-center justify-between gap-2">
                    <span className="text-fg-muted min-w-0 flex-1 truncate">
                      {attachment.fileName} · {formatBytes(attachment.sizeBytes)}
                    </span>
                    <Button
                      variant="ghost"
                      size="sm"
                      disabled={busy}
                      onClick={() => void handleDownload(attachment)}
                    >
                      下载 {attachment.fileName}
                    </Button>
                    {attachment.contentType.startsWith("image/") ? (
                      <Button
                        variant="ghost"
                        size="sm"
                        disabled={busy}
                        onClick={() => void handlePreview(attachment)}
                      >
                        预览 {attachment.fileName}
                      </Button>
                    ) : null}
                  </li>
                ))}
              </ul>
            ) : (
              <p className="text-fg-subtle text-[11px]">暂无附件</p>
            )}
            {closed ? null : (
              <input
                aria-label="上传附件"
                type="file"
                className="text-fg-subtle text-xs"
                disabled={busy}
                onChange={(event) => {
                  const file = event.target.files?.[0];
                  if (file) void handleUpload(file);
                  event.target.value = "";
                }}
              />
            )}
          </div>
          <ul className="space-y-1">
            {detail.messages.map((message) => (
              <li
                key={message.id}
                className={message.authorRole === "OPS" ? "text-fg" : "text-fg-muted"}
              >
                <span className="text-fg-subtle text-[11px]">
                  {message.authorRole === "OPS" ? "运营" : "我"} ·{" "}
                  {formatTicketTime(message.createdAt)}
                </span>
                <p className="break-words whitespace-pre-wrap">{message.body}</p>
              </li>
            ))}
          </ul>
          {closed ? (
            <p className="text-fg-subtle">工单已结案，如需继续请新开工单。</p>
          ) : (
            <div className="space-y-1">
              <textarea
                aria-label="回复工单"
                className="border-line bg-surface text-fg min-h-14 w-full rounded-md border px-2 py-1.5 text-xs"
                value={replyBody}
                onChange={(event) => setReplyBody(event.target.value)}
                placeholder="补充说明或继续追问（1–2000 字）"
              />
              <Button
                variant="secondary"
                size="sm"
                disabled={busy}
                onClick={() => void handleReply()}
              >
                发送回复
              </Button>
            </div>
          )}
        </div>
      ) : null}

      {mode === "list" ? (
        <div className="space-y-1">
          {listError ? (
            <p className="text-warning text-xs">工单列表暂时无法刷新：{listError}</p>
          ) : null}
          {tickets && tickets.length > 0 ? (
            <ul className="space-y-1 text-xs">
              {tickets.map((ticket) => (
                <li key={ticket.ticketNo} className="flex items-center justify-between gap-2">
                  <button
                    type="button"
                    className="text-fg min-w-0 flex-1 truncate text-left underline-offset-2 hover:underline"
                    aria-label={`打开工单 ${ticket.ticketNo}`}
                    disabled={busy}
                    onClick={() => void openDetail(ticket.ticketNo)}
                  >
                    <span className="font-mono">{ticket.ticketNo}</span> · {ticket.subject}
                  </button>
                  <span className="text-fg-subtle shrink-0">
                    {statusLabel(ticket.status)} · {formatTicketTime(ticket.updatedAt)}
                  </span>
                </li>
              ))}
            </ul>
          ) : tickets ? (
            <p className="text-fg-subtle text-xs">还没有工单。</p>
          ) : !listError ? (
            <p className="text-fg-subtle text-xs">正在读取工单…</p>
          ) : null}
          <p className="text-fg-subtle text-[11px] leading-5">
            对某条回答的扣费有疑问？在「最近消费 →
            明细」里点「为此笔提交工单」会自动带入请求编号，运营可凭编号核对这笔计费。
          </p>
        </div>
      ) : null}
    </section>
  );
}
