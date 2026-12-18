import { describe, expect, it } from "vitest";

import {
  excerpt,
  formatNumber,
  formatPercent,
  formatSessionTime,
  groupSessionsByDay,
  truncateMiddle,
} from "./format";
import { makeSessionSummary } from "@/test/factories";

describe("format", () => {
  it("formats context percentages with useful small-value precision", () => {
    expect(formatPercent(402, 128_000)).toBe("<1%");
    expect(formatPercent(512, 10_240)).toBe("5.0%");
    expect(formatPercent(5120, 10_240)).toBe("50%");
    expect(formatPercent(20_000, 10_000)).toBe("100%");
    expect(formatPercent(10, 0)).toBe("—");
  });

  it("formats numbers and excerpts", () => {
    expect(formatNumber(128_000)).toBe("128,000");
    expect(formatNumber(undefined)).toBe("—");
    expect(formatNumber(Number.NaN)).toBe("—");
    expect(excerpt("  第一行\n第二行  内容  ", 6)).toBe("第一行 第…");
    expect(truncateMiddle("abcdefghijklmnopqrstuvwxyz", 10)).toBe("abcd…wxyz");
  });

  it("uses day labels for session times", () => {
    const now = new Date(2026, 11, 19, 12, 0, 0).getTime();
    const today = new Date(2026, 11, 19, 9, 30, 0).getTime();
    const yesterday = new Date(2026, 11, 18, 23, 0, 0).getTime();
    expect(formatSessionTime(today, now)).not.toBe("");
    expect(formatSessionTime(yesterday, now)).toBe("昨天");
    expect(groupSessionsByDay([makeSessionSummary({ updatedAt: today })], now)[0]?.label).toBe(
      "今天",
    );
    expect(groupSessionsByDay([makeSessionSummary({ updatedAt: yesterday })], now)[0]?.label).toBe(
      "昨天",
    );
  });

  it("groups sessions into ordered day buckets", () => {
    const now = new Date(2026, 11, 19, 12, 0, 0).getTime();
    const sessions = [
      makeSessionSummary({ id: "today", updatedAt: now - 1000 }),
      makeSessionSummary({ id: "yesterday", updatedAt: now - 24 * 3600 * 1000 }),
      makeSessionSummary({ id: "older", updatedAt: now - 7 * 24 * 3600 * 1000 }),
    ];
    const groups = groupSessionsByDay(sessions, now);
    expect(groups.map((group) => group.label)).toEqual(["今天", "昨天", "更早"]);
    expect(groups.map((group) => group.sessions.map((item) => item.id))).toEqual([
      ["today"],
      ["yesterday"],
      ["older"],
    ]);
    expect(groups[0]?.key).toBe("today");
  });
});
