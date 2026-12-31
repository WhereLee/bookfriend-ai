import type { ApiError } from "@/api/client";

export interface GuidanceContext {
  cloudConnected?: boolean;
}

const CLOUD_HINTS: Readonly<Record<string, string>> = {
  AUTH: "云端登录已失效，请在「云端服务」面板重新连接，或切换到本地模型。",
  QUOTA:
    "云端额度不足：可在「云端服务」面板购买额度包或套餐，或到云端网页处理；也可以切换到本地模型。",
  RATE_LIMIT: "云端请求过于频繁或并发受限，请稍候重试，或在「云端服务」面板查看当前套餐与余额。",
  MODEL_NOT_CONFIGURED:
    "尚未配置模型：可在「云端服务」面板连接订阅，或在 .env 配置自己的 API Key 后重启服务。",
  STREAM_CLOSED: "云端连接中断，上一次回复可能不完整；可直接重试，费用按已产出估算。",
  EMPTY_RESPONSE: "云端模型未返回有效内容，可重试或切换模型。",
  CLOUD_AUTH_FAILED: "云端登录已失效，请在「云端服务」面板重新连接。",
  CLOUD_UNREACHABLE: "无法连接云端服务，请检查网络或稍后重试。",
  CLOUD_NOT_CONFIGURED: "云端服务未配置：请设置 BOOKFRIEND_CLOUD_BASE_URL 后重启本地服务。",
};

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
  context?: GuidanceContext,
): string | undefined {
  const code = typeof error.code === "string" ? error.code : "";
  if (context?.cloudConnected) {
    const cloudHint = CLOUD_HINTS[code];
    if (cloudHint) return cloudHint;
  }
  const direct = HINTS[code];
  if (direct) return direct;
  if (code.startsWith("CLOUD_")) {
    const cloudDirect = CLOUD_HINTS[code];
    if (cloudDirect) return cloudDirect;
  }
  if (typeof error.status === "number") {
    if (error.status === 503) return "模型服务暂不可用，请检查配置或稍后重试。";
    if (error.status >= 500) return "本地服务内部错误，请查看服务日志后重试。";
    if (error.status === 413) return HINTS.REQUEST_TOO_LARGE;
  }
  return undefined;
}

export function errorDetail(
  error: Pick<ApiError, "code" | "status" | "retryable">,
  context?: GuidanceContext,
): string {
  const parts = [
    error.code,
    error.retryable ? "可重试" : "",
    error.status ? `HTTP ${error.status}` : "",
    errorGuidance(error, context) ?? "",
  ];
  return parts.filter(Boolean).join(" · ");
}
