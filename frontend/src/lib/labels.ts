import type { PendingApproval, SideEffects } from "@/api/types";

export interface StatusBadge {
  tone: "neutral" | "accent" | "success" | "warning" | "danger" | "info";
  label: string;
}

export function sessionStatusLabel(status: string | undefined): string {
  if (status === "running") return "生成中";
  return "空闲";
}

export function jobStatusLabel(status: string | undefined): string {
  switch (status) {
    case "running":
      return "运行中";
    case "stopping":
      return "正在终止";
    case "completed":
      return "已完成";
    case "killed":
      return "已终止";
    case "failed":
      return "失败";
    default:
      return status || "未知";
  }
}

export function jobStatusTone(status: string | undefined): StatusBadge["tone"] {
  if (status === "running" || status === "stopping") return "warning";
  if (status === "completed") return "success";
  if (status === "failed" || status === "killed") return "danger";
  return "neutral";
}

export function subagentStatusLabel(status: string | undefined): string {
  switch (status) {
    case "running":
      return "运行中";
    case "completed":
      return "已完成";
    case "error":
      return "失败";
    case "aborted":
      return "已中止";
    case "max-tokens":
      return "触及输出上限";
    case "refusal":
      return "模型拒绝";
    case "missing":
      return "记录缺失";
    default:
      return status || "未知";
  }
}

export function subagentStatusTone(status: string | undefined): StatusBadge["tone"] {
  if (status === "running") return "warning";
  if (status === "completed") return "success";
  if (status === "missing" || status === "refusal" || status === "max-tokens") return "warning";
  if (status === "error" || status === "aborted") return "danger";
  return "neutral";
}

export function toolStatusLabel(status: string | undefined, approvalPending = false): string {
  if (approvalPending) return "等待审批";
  if (status === "running") return "运行中";
  if (status === "error") return "失败";
  return "完成";
}

export function toolStatusTone(
  status: string | undefined,
  approvalPending = false,
): StatusBadge["tone"] {
  if (approvalPending) return "warning";
  if (status === "running") return "info";
  if (status === "error") return "danger";
  return "success";
}

export function draftReasonLabel(reason: string | null | undefined): string {
  switch (reason) {
    case "interrupted":
      return "会话中断";
    case "aborted":
      return "已中止";
    case "error":
      return "生成出错";
    default:
      return reason || "未完成";
  }
}

export function sideEffectBadges(sideEffects: SideEffects | null | undefined): StatusBadge[] {
  if (!sideEffects || typeof sideEffects !== "object") return [];
  const badges: StatusBadge[] = [];
  if (sideEffects.readOnly === true) {
    badges.push({ tone: "success", label: "只读" });
  } else if (sideEffects.readOnly === false) {
    badges.push({ tone: "warning", label: "非只读" });
  }
  if (sideEffects.requiresApproval) badges.push({ tone: "warning", label: "需审批" });
  if (sideEffects.destructive) badges.push({ tone: "danger", label: "破坏性" });
  if (sideEffects.openWorld) badges.push({ tone: "warning", label: "开放世界" });
  if (sideEffects.idempotent && sideEffects.readOnly !== true) {
    badges.push({ tone: "neutral", label: "幂等" });
  }
  return badges;
}

export function localPathLabel(path: string): string {
  return path.replaceAll("\\", "/");
}

export function approvalSummary(approval: PendingApproval): string {
  const args = approval.arguments;
  if (typeof args === "string") return args;
  if (args && typeof args === "object" && !Array.isArray(args)) {
    const record = args as Record<string, unknown>;
    for (const key of ["path", "text", "query", "url", "command", "label", "title"]) {
      const value = record[key];
      if (typeof value === "string" && value.trim()) return value.trim();
    }
  }
  return "";
}
