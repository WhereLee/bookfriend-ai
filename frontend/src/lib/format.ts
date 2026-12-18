import type { SessionSummary } from "@/api/types";

const numberFormatter = new Intl.NumberFormat("zh-CN");

export function formatNumber(value: number | null | undefined): string {
  if (typeof value !== "number" || !Number.isFinite(value)) return "—";
  return numberFormatter.format(value);
}

export function formatPercent(value: number, total: number): string {
  if (!Number.isFinite(value) || !Number.isFinite(total) || total <= 0) return "—";
  const raw = Math.min(100, Math.max(0, (value / total) * 100));
  if (raw > 0 && raw < 1) return "<1%";
  if (raw < 10) return `${raw.toFixed(1)}%`;
  return `${Math.round(raw)}%`;
}

function startOfDay(timestamp: number): number {
  const date = new Date(timestamp);
  date.setHours(0, 0, 0, 0);
  return date.getTime();
}

export function formatClock(timestamp: number): string {
  if (!Number.isFinite(timestamp)) return "";
  return new Date(timestamp).toLocaleTimeString("zh-CN", {
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  });
}

export function formatDate(timestamp: number): string {
  if (!Number.isFinite(timestamp)) return "";
  const date = new Date(timestamp);
  const month = String(date.getMonth() + 1).padStart(2, "0");
  const day = String(date.getDate()).padStart(2, "0");
  return `${month}/${day}`;
}

export function formatDateTime(timestamp: number): string {
  if (!Number.isFinite(timestamp)) return "";
  const date = new Date(timestamp);
  const year = date.getFullYear();
  const month = String(date.getMonth() + 1).padStart(2, "0");
  const day = String(date.getDate()).padStart(2, "0");
  return `${year}/${month}/${day} ${formatClock(timestamp)}`;
}

export function formatSessionTime(timestamp: number, now = Date.now()): string {
  if (!Number.isFinite(timestamp)) return "";
  const dayDiff = Math.round((startOfDay(now) - startOfDay(timestamp)) / 86_400_000);
  if (dayDiff <= 0) return formatClock(timestamp);
  if (dayDiff === 1) return "昨天";
  if (new Date(timestamp).getFullYear() === new Date(now).getFullYear()) {
    return formatDate(timestamp);
  }
  return new Date(timestamp).toLocaleDateString("zh-CN");
}

export type SessionGroupKey = "today" | "yesterday" | "earlier";

export interface SessionGroup {
  key: SessionGroupKey;
  label: string;
  sessions: SessionSummary[];
}

const GROUP_LABELS: Record<SessionGroupKey, string> = {
  today: "今天",
  yesterday: "昨天",
  earlier: "更早",
};

export function groupSessionsByDay(sessions: SessionSummary[], now = Date.now()): SessionGroup[] {
  const todayStart = startOfDay(now);
  const groups: Record<SessionGroupKey, SessionSummary[]> = {
    today: [],
    yesterday: [],
    earlier: [],
  };
  for (const session of sessions) {
    const dayDiff = Math.round((todayStart - startOfDay(session.updatedAt)) / 86_400_000);
    if (dayDiff <= 0) groups.today.push(session);
    else if (dayDiff === 1) groups.yesterday.push(session);
    else groups.earlier.push(session);
  }
  return (["today", "yesterday", "earlier"] as const)
    .filter((key) => groups[key].length > 0)
    .map((key) => ({ key, label: GROUP_LABELS[key], sessions: groups[key] }));
}

export function excerpt(text: string, limit = 72): string {
  const normalized = text.replace(/\s+/g, " ").trim();
  if (normalized.length <= limit) return normalized;
  return `${normalized.slice(0, Math.max(0, limit - 1))}…`;
}

export function truncateMiddle(value: string, limit = 28): string {
  if (value.length <= limit) return value;
  const side = Math.max(4, Math.floor((limit - 1) / 2));
  return `${value.slice(0, side)}…${value.slice(-side)}`;
}
