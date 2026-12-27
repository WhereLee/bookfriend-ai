import type { ApiError } from "@/api/client";

const HINTS: Readonly<Record<string, string>> = {
  AUTH: "请检查 .env 中的 API Key 是否有效、是否有该模型权限。",
  QUOTA: "当前模型额度或套餐不足，请更换模型或检查供应商账户。",
  MODEL_NOT_CONFIGURED:
    "请在项目根目录 .env 配置 HARNESS_MODEL、HARNESS_BASE_URL、HARNESS_API_KEY、HARNESS_CONTEXT_WINDOW、HARNESS_MAX_OUTPUT_TOKENS 后重启服务。",
  MODEL_UNAVAILABLE: "模型服务暂时不可用，可稍后重试或切换模型路由。",
  CONTEXT_WINDOW_EXCEEDED: "上下文超过模型窗口，请压缩上下文或切换到更大窗口的模型。",
  CONTENT_REFUSED: "当前模型拒绝了这次回复，可切换到备用模型后点击重试。",
  NETWORK_ERROR: "请确认本地服务仍在运行，且端口可访问。",
  REQUEST_TOO_LARGE: "请求超过本地上传上限：普通请求 8 MB，小说导入 32 MB。",
  PENDING_INPUTS: "当前有等待恢复的输入，请先恢复或清理后再发送。",
  APPROVAL_NOT_PENDING: "该审批已失效，已刷新会话状态。",
  SESSION_NOT_FOUND: "会话可能已删除，请刷新会话列表。",
  SESSION_BUSY: "当前回合仍在运行，请等待完成或先停止生成。",
  AGENT_BUSY: "当前回合仍在处理中，请等待完成或先停止生成后再试。",
  COMPACTION_DISABLED: "上下文压缩未启用，可在 .env 中开启 HARNESS_COMPACT_ENABLED 后重启。",
};

export function errorGuidance(
  error: Pick<ApiError, "code" | "status"> | { code?: string | null; status?: number | null },
): string | undefined {
  const code = typeof error.code === "string" ? error.code : "";
  const direct = HINTS[code];
  if (direct) return direct;
  if (typeof error.status === "number") {
    if (error.status === 503) return "模型服务暂不可用，请检查配置或稍后重试。";
    if (error.status >= 500) return "本地服务内部错误，请查看服务日志后重试。";
    if (error.status === 413) return HINTS.REQUEST_TOO_LARGE;
  }
  return undefined;
}

export function errorDetail(error: Pick<ApiError, "code" | "status" | "retryable">): string {
  const parts = [
    error.code,
    error.retryable ? "可重试" : "",
    error.status ? `HTTP ${error.status}` : "",
    errorGuidance(error) ?? "",
  ];
  return parts.filter(Boolean).join(" · ");
}
