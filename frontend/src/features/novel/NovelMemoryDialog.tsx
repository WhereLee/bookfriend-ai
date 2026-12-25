import { useCallback, useEffect, useState } from "react";
import {
  AlertTriangle,
  Archive,
  Check,
  Database,
  Pin,
  Plus,
  RefreshCw,
  RotateCcw,
  Search,
  Trash2,
  X,
} from "lucide-react";

import { Button } from "@/components/ui/Button";
import { Dialog } from "@/components/ui/Dialog";
import { Spinner } from "@/components/ui/Spinner";
import { useToast } from "@/components/ui/Toast";
import {
  archiveMemoryItem,
  createMemoryItem,
  feedbackMemoryItem,
  getMemoryItem,
  getMemoryStatus,
  listMemoryItems,
  listMemoryJobs,
  memoryErrorMessage,
  patchMemoryItem,
  pinMemoryItem,
  purgeMemoryItem,
  restoreMemoryItem,
  retryMemoryJob,
  type MemoryDetail,
  type MemoryItemView,
  type MemoryJobView,
  type MemoryStatus,
} from "./memoryApi";

export interface NovelMemoryDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
}

const KINDS = [
  ["", "全部类型"],
  ["episode", "经历"],
  ["fact", "观察"],
  ["reflection", "反思"],
  ["persona", "书友人设"],
  ["relationship", "相处关系"],
  ["procedure", "相处方式"],
  ["prospective", "待续"],
  ["affect", "情绪语境"],
  ["summary", "摘要"],
] as const;

const STATUSES = [
  ["", "全部状态"],
  ["active", "有效"],
  ["confirmed", "已确认"],
  ["pending", "未确认"],
  ["disputed", "有争议"],
  ["archived", "已归档"],
  ["superseded", "已取代"],
  ["purged", "已清除"],
] as const;

const KIND_LABELS: Record<string, string> = Object.fromEntries(KINDS);
const STATUS_LABELS: Record<string, string> = Object.fromEntries(STATUSES);
const SEED_KINDS = [
  ["persona", "书友人设"],
  ["relationship", "相处关系"],
  ["procedure", "相处方式"],
  ["prospective", "待续/承诺"],
] as const;

function formatDate(value?: string | null): string {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "—";
  return date.toLocaleDateString("zh-CN", { year: "numeric", month: "2-digit", day: "2-digit" });
}

function itemPreview(item: MemoryItemView): string {
  const text = item.title ? `${item.title}：${item.content}` : item.content;
  return text.length > 92 ? `${text.slice(0, 91)}…` : text;
}

export function NovelMemoryDialog({ open, onOpenChange }: NovelMemoryDialogProps) {
  const { push: pushToast } = useToast();
  const [status, setStatus] = useState<MemoryStatus | null>(null);
  const [items, setItems] = useState<MemoryItemView[]>([]);
  const [jobs, setJobs] = useState<MemoryJobView[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [detail, setDetail] = useState<MemoryDetail | null>(null);
  const [loading, setLoading] = useState(false);
  const [detailLoading, setDetailLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [query, setQuery] = useState("");
  const [kindFilter, setKindFilter] = useState("");
  const [statusFilter, setStatusFilter] = useState("");
  const [actionBusy, setActionBusy] = useState(false);
  const [refreshToken, setRefreshToken] = useState(0);
  const [editContent, setEditContent] = useState("");
  const [seedKind, setSeedKind] = useState("persona");
  const [seedContent, setSeedContent] = useState("");
  const [seedTitle, setSeedTitle] = useState("");
  const [creating, setCreating] = useState(false);
  const [confirmPurge, setConfirmPurge] = useState(false);

  const refresh = useCallback(() => setRefreshToken((value) => value + 1), []);

  /* eslint-disable react-hooks/set-state-in-effect -- memory dialog loads status/list/detail when opened or filters change */
  useEffect(() => {
    if (!open) return;
    const controller = new AbortController();
    setLoading(true);
    setError(null);
    void (async () => {
      try {
        const nextStatus = await getMemoryStatus(controller.signal);
        setStatus(nextStatus);
        if (!nextStatus.enabled) {
          setItems([]);
          setJobs([]);
          return;
        }
        const [itemResult, jobResult] = await Promise.all([
          listMemoryItems(
            {
              kind: kindFilter || undefined,
              status: statusFilter || undefined,
              q: query.trim() || undefined,
              limit: 100,
            },
            controller.signal,
          ),
          listMemoryJobs({ limit: 30 }, controller.signal),
        ]);
        setItems(itemResult.items);
        setJobs(jobResult.jobs);
      } catch (caught) {
        if (controller.signal.aborted) return;
        setError(memoryErrorMessage(caught, "读取记忆失败，请重试。"));
      } finally {
        if (!controller.signal.aborted) setLoading(false);
      }
    })();
    return () => controller.abort();
  }, [open, kindFilter, statusFilter, query, refreshToken]);

  useEffect(() => {
    if (!open || !selectedId) return;
    const controller = new AbortController();
    setDetailLoading(true);
    void (async () => {
      try {
        const next = await getMemoryItem(selectedId, controller.signal);
        setDetail(next);
        setEditContent(next.item.content);
      } catch (caught) {
        if (controller.signal.aborted) return;
        setDetail(null);
        pushToast({
          tone: "error",
          title: "读取记忆详情失败",
          message: memoryErrorMessage(caught),
        });
      } finally {
        if (!controller.signal.aborted) setDetailLoading(false);
      }
    })();
    return () => controller.abort();
  }, [open, selectedId, refreshToken, pushToast]);
  /* eslint-enable react-hooks/set-state-in-effect */

  const runAction = useCallback(
    async (action: () => Promise<unknown>, successMessage: string) => {
      if (actionBusy) return;
      setActionBusy(true);
      try {
        await action();
        pushToast({ tone: "success", title: successMessage, message: "记忆已更新。" });
        refresh();
      } catch (caught) {
        pushToast({ tone: "error", title: "操作失败", message: memoryErrorMessage(caught) });
      } finally {
        setActionBusy(false);
      }
    },
    [actionBusy, pushToast, refresh],
  );

  const handleCreateSeed = useCallback(async () => {
    const content = seedContent.trim();
    if (!content || creating) return;
    setCreating(true);
    try {
      await createMemoryItem({
        kind: seedKind,
        scopeKind: "global",
        subject:
          seedKind === "persona"
            ? "companion"
            : seedKind === "relationship"
              ? "relationship"
              : "reader",
        title: seedTitle.trim(),
        content,
        details: { protected: true },
      });
      setSeedContent("");
      setSeedTitle("");
      pushToast({ tone: "success", title: "已新增稳定记忆", message: "已写入全局稳定记忆。" });
      refresh();
    } catch (caught) {
      pushToast({ tone: "error", title: "新增失败", message: memoryErrorMessage(caught) });
    } finally {
      setCreating(false);
    }
  }, [creating, pushToast, refresh, seedContent, seedKind, seedTitle]);

  const enabled = Boolean(status?.enabled);
  const selectedItem = detail?.item;

  const handleOpenChange = useCallback(
    (nextOpen: boolean) => {
      if (!nextOpen) {
        setSelectedId(null);
        setDetail(null);
        setEditContent("");
        setError(null);
        setConfirmPurge(false);
      }
      onOpenChange(nextOpen);
    },
    [onOpenChange],
  );

  const selectItem = useCallback((id: string) => {
    setSelectedId(id);
    setDetail(null);
    setEditContent("");
    setConfirmPurge(false);
  }, []);

  return (
    <Dialog
      open={open}
      onOpenChange={handleOpenChange}
      title="记忆管理"
      description="书友只记忆对话与相处；不保存小说原文或书内事实。所有修改都会留下记录。"
      size="xl"
      bodyClassName="px-4 py-4"
    >
      <div className="space-y-4">
        <div className="border-line bg-surface/50 flex flex-wrap items-center justify-between gap-2 rounded-md border px-3 py-2">
          <div className="flex min-w-0 items-center gap-2 text-xs">
            <Database aria-hidden="true" className="text-fg-subtle size-3.5 shrink-0" />
            {status ? (
              <span className="text-fg-muted truncate">
                {enabled
                  ? `记忆已启用 · ${status.items ?? 0} 条 · 模型 ${status.embeddingModel ?? ""} (${status.embeddingDim ?? ""}维)`
                  : "记忆未启用（设置 HARNESS_MEMORY_ENABLED / HARNESS_MEMORY_PG_DSN 后重启）"}
              </span>
            ) : (
              <span className="text-fg-subtle">正在读取记忆状态…</span>
            )}
          </div>
          <div className="flex items-center gap-1.5">
            <Button variant="ghost" size="sm" onClick={refresh} disabled={loading}>
              {loading ? (
                <Spinner className="size-3" />
              ) : (
                <RefreshCw aria-hidden="true" className="size-3.5" />
              )}
              刷新
            </Button>
          </div>
        </div>

        {status?.error ? (
          <div
            role="alert"
            className="border-warning/30 bg-warning-soft text-fg-muted rounded-md border px-3 py-2 text-xs leading-5"
          >
            {status.error}
          </div>
        ) : null}
        {error ? (
          <div
            role="alert"
            className="border-danger/30 bg-danger-soft text-fg-muted rounded-md border px-3 py-2 text-xs"
          >
            {error}
          </div>
        ) : null}

        {enabled ? (
          <>
            <form
              className="flex flex-wrap items-center gap-2"
              onSubmit={(event) => {
                event.preventDefault();
                refresh();
              }}
            >
              <label className="sr-only" htmlFor="memory-kind-filter">
                按类型筛选
              </label>
              <select
                id="memory-kind-filter"
                value={kindFilter}
                onChange={(event) => setKindFilter(event.target.value)}
                className="border-line bg-canvas text-fg rounded-md border px-2 py-1.5 text-xs"
              >
                {KINDS.map(([value, label]) => (
                  <option key={value} value={value}>
                    {label}
                  </option>
                ))}
              </select>
              <label className="sr-only" htmlFor="memory-status-filter">
                按状态筛选
              </label>
              <select
                id="memory-status-filter"
                value={statusFilter}
                onChange={(event) => setStatusFilter(event.target.value)}
                className="border-line bg-canvas text-fg rounded-md border px-2 py-1.5 text-xs"
              >
                {STATUSES.map(([value, label]) => (
                  <option key={value} value={value}>
                    {label}
                  </option>
                ))}
              </select>
              <div className="relative min-w-[160px] flex-1">
                <Search
                  aria-hidden="true"
                  className="text-fg-subtle pointer-events-none absolute top-1/2 left-2 size-3.5 -translate-y-1/2"
                />
                <input
                  aria-label="搜索记忆"
                  value={query}
                  onChange={(event) => setQuery(event.target.value)}
                  placeholder="搜索记忆内容"
                  className="border-line bg-canvas text-fg placeholder:text-fg-subtle w-full rounded-md border py-1.5 pr-2 pl-7 text-xs"
                />
              </div>
              {kindFilter || statusFilter || query ? (
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  onClick={() => {
                    setKindFilter("");
                    setStatusFilter("");
                    setQuery("");
                  }}
                >
                  <X aria-hidden="true" className="size-3.5" />
                  清除
                </Button>
              ) : null}
              <Button type="submit" variant="outline" size="sm" disabled={loading}>
                查询
              </Button>
            </form>

            <div className="grid min-h-[320px] gap-3 md:grid-cols-[minmax(0,1fr)_minmax(280px,360px)]">
              <section
                aria-label="记忆列表"
                className="border-line min-h-0 overflow-hidden rounded-md border"
              >
                {loading && items.length === 0 ? (
                  <div
                    role="status"
                    className="text-fg-subtle flex items-center gap-2 px-3 py-5 text-xs"
                  >
                    <Spinner className="size-3" /> 正在读取记忆…
                  </div>
                ) : items.length === 0 ? (
                  <div className="text-fg-subtle px-3 py-6 text-xs leading-5">
                    暂无符合条件的记忆。开始聊天后，书友会从对话中逐步形成记忆候选。
                  </div>
                ) : (
                  <ul className="divide-line max-h-[440px] divide-y overflow-y-auto">
                    {items.map((item) => (
                      <li key={item.id}>
                        <button
                          type="button"
                          onClick={() => selectItem(item.id)}
                          className={`focus-visible:ring-accent hover:bg-surface/60 block w-full px-3 py-2.5 text-left focus-visible:ring-2 focus-visible:outline-none ${
                            selectedId === item.id ? "bg-surface-strong" : ""
                          }`}
                        >
                          <span className="text-fg block text-xs leading-5">
                            {itemPreview(item)}
                          </span>
                          <span className="text-fg-subtle mt-1 flex flex-wrap items-center gap-x-2 gap-y-0.5 text-[11px]">
                            <span>{KIND_LABELS[item.kind] ?? item.kind}</span>
                            <span>{STATUS_LABELS[item.status] ?? item.status}</span>
                            <span>
                              {item.scopeKind === "book"
                                ? `书 ${item.bookId ?? ""}`
                                : item.scopeKind}
                            </span>
                            <span>{formatDate(item.eventTime ?? item.createdAt)}</span>
                          </span>
                        </button>
                      </li>
                    ))}
                  </ul>
                )}
              </section>

              <section
                aria-label="记忆详情"
                className="border-line min-h-[260px] rounded-md border p-3"
              >
                {!selectedId ? (
                  <p className="text-fg-subtle text-xs leading-5">
                    选择左侧一条记忆，查看内容、来源证据与修订记录，并进行确认、反驳、固定、归档或清除。
                  </p>
                ) : detailLoading ? (
                  <div role="status" className="text-fg-subtle flex items-center gap-2 text-xs">
                    <Spinner className="size-3" /> 正在读取详情…
                  </div>
                ) : selectedItem ? (
                  <div className="space-y-3">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <span className="text-fg text-xs font-medium">
                        {KIND_LABELS[selectedItem.kind] ?? selectedItem.kind}
                      </span>
                      <span className="text-fg-subtle text-xs">
                        · {STATUS_LABELS[selectedItem.status] ?? selectedItem.status}
                      </span>
                      <span className="text-fg-subtle text-[11px]">· {selectedItem.subject}</span>
                      {selectedItem.details.protected === true ? (
                        <span className="text-warning text-[11px]">· 受保护</span>
                      ) : null}
                      {selectedItem.details.pinned === true ? (
                        <span className="text-accent text-[11px]">· 已固定</span>
                      ) : null}
                    </div>
                    <div className="text-fg-subtle flex flex-wrap gap-x-3 gap-y-1 text-[11px]">
                      <span>重要度 {selectedItem.importance.toFixed(2)}</span>
                      <span>置信度 {selectedItem.confidence.toFixed(2)}</span>
                      <span>
                        支持 {selectedItem.supportScore.toFixed(2)} / 质疑{" "}
                        {selectedItem.challengeScore.toFixed(2)}
                      </span>
                      <span>来源 {selectedItem.sourceType}</span>
                    </div>
                    <textarea
                      aria-label="记忆正文"
                      value={editContent}
                      onChange={(event) => setEditContent(event.target.value)}
                      rows={5}
                      className="border-line bg-canvas text-fg w-full resize-y rounded-md border px-2 py-1.5 text-xs leading-5"
                    />
                    <div className="flex flex-wrap gap-1.5">
                      <Button
                        variant="outline"
                        size="sm"
                        disabled={actionBusy || editContent.trim() === selectedItem.content}
                        onClick={() =>
                          void runAction(
                            () => patchMemoryItem(selectedItem.id, { content: editContent }),
                            "已保存记忆修改",
                          )
                        }
                      >
                        <Check aria-hidden="true" className="size-3.5" /> 保存修改
                      </Button>
                      {selectedItem.status !== "confirmed" ? (
                        <Button
                          variant="outline"
                          size="sm"
                          disabled={actionBusy}
                          onClick={() =>
                            void feedbackMemoryItem(selectedItem.id, "confirm").then(
                              () => {
                                pushToast({
                                  tone: "success",
                                  title: "已确认这条记忆",
                                  message: "证据已更新。",
                                });
                                refresh();
                              },
                              (caught) =>
                                pushToast({
                                  tone: "error",
                                  title: "确认失败",
                                  message: memoryErrorMessage(caught),
                                }),
                            )
                          }
                        >
                          确认
                        </Button>
                      ) : null}
                      <Button
                        variant="ghost"
                        size="sm"
                        disabled={actionBusy}
                        onClick={() =>
                          void feedbackMemoryItem(selectedItem.id, "dispute").then(
                            () => {
                              pushToast({
                                tone: "success",
                                title: "已标记争议",
                                message: "这条记忆会等待进一步确认。",
                              });
                              refresh();
                            },
                            (caught) =>
                              pushToast({
                                tone: "error",
                                title: "标记失败",
                                message: memoryErrorMessage(caught),
                              }),
                          )
                        }
                      >
                        <X aria-hidden="true" className="size-3.5" /> 有争议
                      </Button>
                      {selectedItem.status === "archived" ? (
                        <Button
                          variant="outline"
                          size="sm"
                          disabled={actionBusy}
                          onClick={() =>
                            void runAction(() => restoreMemoryItem(selectedItem.id), "已恢复记忆")
                          }
                        >
                          <RotateCcw aria-hidden="true" className="size-3.5" /> 恢复
                        </Button>
                      ) : (
                        <Button
                          variant="ghost"
                          size="sm"
                          disabled={actionBusy}
                          onClick={() =>
                            void runAction(() => archiveMemoryItem(selectedItem.id), "已归档记忆")
                          }
                        >
                          <Archive aria-hidden="true" className="size-3.5" /> 归档
                        </Button>
                      )}
                      <Button
                        variant="ghost"
                        size="sm"
                        disabled={actionBusy}
                        onClick={() =>
                          void runAction(
                            () =>
                              pinMemoryItem(selectedItem.id, selectedItem.details.pinned !== true),
                            selectedItem.details.pinned === true ? "已取消固定" : "已固定记忆",
                          )
                        }
                      >
                        <Pin aria-hidden="true" className="size-3.5" />
                        {selectedItem.details.pinned === true ? "取消固定" : "固定"}
                      </Button>
                      {confirmPurge ? (
                        <>
                          <Button
                            variant="outline"
                            size="sm"
                            disabled={actionBusy}
                            onClick={() =>
                              void runAction(() => purgeMemoryItem(selectedItem.id), "已清除记忆")
                            }
                          >
                            <Trash2 aria-hidden="true" className="size-3.5" /> 确认清除
                          </Button>
                          <Button variant="ghost" size="sm" onClick={() => setConfirmPurge(false)}>
                            取消
                          </Button>
                        </>
                      ) : (
                        <Button
                          variant="ghost"
                          size="sm"
                          disabled={actionBusy || selectedItem.status === "purged"}
                          onClick={() => setConfirmPurge(true)}
                        >
                          <Trash2 aria-hidden="true" className="size-3.5" /> 清除
                        </Button>
                      )}
                    </div>
                    {detail && detail.evidence.length > 0 ? (
                      <div>
                        <h4 className="text-fg-subtle mb-1 text-[11px] font-medium">来源证据</h4>
                        <ul className="space-y-1">
                          {detail.evidence.slice(0, 6).map((entry) => (
                            <li
                              key={entry.id}
                              className="text-fg-muted bg-surface/60 rounded px-2 py-1 text-[11px] leading-4"
                            >
                              <span className="text-fg-subtle">
                                {entry.stance === "challenge" ? "质疑" : "支持"} ·{" "}
                                {entry.sourceType}
                              </span>
                              {entry.excerpt ? (
                                <div className="mt-0.5 break-words">{entry.excerpt}</div>
                              ) : null}
                            </li>
                          ))}
                        </ul>
                      </div>
                    ) : null}
                    {detail && detail.links.length > 0 ? (
                      <div className="text-fg-subtle text-[11px]">
                        关联：{detail.links.map((link) => link.relation).join(" / ")}
                      </div>
                    ) : null}
                    {detail && detail.revisions.length > 0 ? (
                      <div>
                        <h4 className="text-fg-subtle mb-1 text-[11px] font-medium">
                          修订记录（{detail.revisions.length}）
                        </h4>
                        <ul className="space-y-1">
                          {detail.revisions
                            .slice(-5)
                            .reverse()
                            .map((revision) => {
                              const before =
                                typeof revision.before.content === "string"
                                  ? revision.before.content
                                  : "";
                              const after =
                                typeof revision.after.content === "string"
                                  ? revision.after.content
                                  : "";
                              return (
                                <li
                                  key={revision.id || `${revision.revision}-${revision.createdAt}`}
                                  className="text-fg-subtle bg-surface/60 rounded px-2 py-1 text-[11px] leading-4"
                                >
                                  <div>
                                    第 {revision.revision} 次 · {revision.actor}
                                    {revision.reason ? ` · ${revision.reason}` : ""}
                                    {revision.createdAt
                                      ? ` · ${formatDate(revision.createdAt)}`
                                      : ""}
                                  </div>
                                  {before || after ? (
                                    <div className="text-fg-muted mt-0.5 break-words">
                                      {before !== after
                                        ? `${before || "（空）"} → ${after || "（空）"}`
                                        : after}
                                    </div>
                                  ) : null}
                                </li>
                              );
                            })}
                        </ul>
                      </div>
                    ) : null}
                  </div>
                ) : (
                  <p className="text-fg-subtle text-xs">未选择记忆。</p>
                )}
              </section>
            </div>

            <details className="border-line rounded-md border px-3 py-2">
              <summary className="text-fg-muted cursor-pointer text-xs font-medium">
                新增稳定记忆
              </summary>
              <div className="mt-2 space-y-2">
                <div className="flex flex-wrap gap-2">
                  <select
                    aria-label="稳定记忆类型"
                    value={seedKind}
                    onChange={(event) => setSeedKind(event.target.value)}
                    className="border-line bg-canvas text-fg rounded-md border px-2 py-1.5 text-xs"
                  >
                    {SEED_KINDS.map(([value, label]) => (
                      <option key={value} value={value}>
                        {label}
                      </option>
                    ))}
                  </select>
                  <input
                    aria-label="稳定记忆标题"
                    value={seedTitle}
                    onChange={(event) => setSeedTitle(event.target.value)}
                    placeholder="标题（可选）"
                    className="border-line bg-canvas text-fg placeholder:text-fg-subtle min-w-[140px] flex-1 rounded-md border px-2 py-1.5 text-xs"
                  />
                </div>
                <textarea
                  aria-label="稳定记忆内容"
                  value={seedContent}
                  onChange={(event) => setSeedContent(event.target.value)}
                  placeholder="例如：和这位读者聊书时，先接住他的感受，再按需查原文。"
                  rows={2}
                  className="border-line bg-canvas text-fg placeholder:text-fg-subtle w-full rounded-md border px-2 py-1.5 text-xs leading-5"
                />
                <Button
                  size="sm"
                  variant="outline"
                  disabled={creating || !seedContent.trim()}
                  onClick={() => void handleCreateSeed()}
                >
                  {creating ? (
                    <Spinner className="size-3" />
                  ) : (
                    <Plus aria-hidden="true" className="size-3.5" />
                  )}
                  添加稳定记忆
                </Button>
              </div>
            </details>

            <details className="border-line rounded-md border px-3 py-2">
              <summary className="text-fg-muted cursor-pointer text-xs font-medium">
                后台任务（最近 {jobs.length} 条）
              </summary>
              {jobs.length === 0 ? (
                <p className="text-fg-subtle mt-2 text-xs">暂无后台任务。</p>
              ) : (
                <ul className="mt-2 max-h-[180px] space-y-1 overflow-y-auto">
                  {jobs.map((job) => (
                    <li
                      key={job.id}
                      className="text-fg-subtle bg-surface/50 flex items-center justify-between gap-2 rounded px-2 py-1 text-[11px]"
                    >
                      <span className="min-w-0 truncate">
                        {job.jobType} · {job.status}
                        {job.lastError ? ` · ${job.lastError}` : ""}
                      </span>
                      {job.status === "failed" || job.status === "dead" ? (
                        <Button
                          variant="ghost"
                          size="sm"
                          onClick={() =>
                            void retryMemoryJob(job.id).then(
                              () => {
                                pushToast({
                                  tone: "success",
                                  title: "已重试任务",
                                  message: "任务已重新排队。",
                                });
                                refresh();
                              },
                              (caught) =>
                                pushToast({
                                  tone: "error",
                                  title: "重试失败",
                                  message: memoryErrorMessage(caught),
                                }),
                            )
                          }
                        >
                          重试
                        </Button>
                      ) : null}
                    </li>
                  ))}
                </ul>
              )}
            </details>
          </>
        ) : (
          <div className="border-line text-fg-muted rounded-md border border-dashed px-4 py-6 text-xs leading-6">
            <div className="flex items-start gap-2">
              <AlertTriangle
                aria-hidden="true"
                className="text-fg-subtle mt-0.5 size-3.5 shrink-0"
              />
              <div>
                <p>记忆功能当前未启用。</p>
                <p className="text-fg-subtle mt-1">
                  在本地 `.env` 配置 `HARNESS_MEMORY_ENABLED=on`、`HARNESS_MEMORY_PG_DSN` 并执行
                  `python -m bookfriend.novel_app.memory.migrate` 后重启服务即可查看与管理记忆。
                </p>
              </div>
            </div>
          </div>
        )}
      </div>
    </Dialog>
  );
}
