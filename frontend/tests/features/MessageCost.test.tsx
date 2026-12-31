import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { MessageCost } from "@/features/cloud/MessageCost";
import { MessageItem } from "@/features/thread/MessageItem";
import { makeMessage } from "../support/factories";

function jsonResponse(status: number, body: unknown): Response {
  const text = JSON.stringify(body);
  return {
    ok: status >= 200 && status < 300,
    status,
    text: async () => text,
  } as Response;
}

const DETAIL = {
  requestId: "r1",
  model: "cloud-flash",
  promptTokens: 120,
  completionTokens: 30,
  costMicros: 45_000,
  usageSource: "ESTIMATED",
  status: "COMPLETED",
  ttftMs: 320,
  totalMs: 2100,
  createdAt: "2026-12-31T01:00:00Z",
  priceRuleId: 3,
  inputUnitPriceMicrosPerMillion: 2_000_000,
  outputUnitPriceMicrosPerMillion: 8_000_000,
  holdMicros: 500_000,
  estimated: true,
};

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("MessageCost", () => {
  it("loads one reply's metered record on demand and caches it", async () => {
    const user = userEvent.setup();
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      if (String(input) === "/api/cloud/usage/r1") return jsonResponse(200, DETAIL);
      return jsonResponse(404, { error: { code: "NOT_FOUND", message: "未知路径" } });
    });
    vi.stubGlobal("fetch", fetchMock);
    render(<MessageCost requestId="r1" />);

    const trigger = screen.getByRole("button", { name: "查看此回复的费用（请求 r1）" });
    expect(trigger).toHaveAttribute("aria-expanded", "false");
    await user.click(trigger);

    const detail = await screen.findByTestId("message-cost-detail");
    expect(detail).toHaveTextContent("实扣 ¥0.0450");
    expect(detail).toHaveTextContent("输入 120 / 输出 30 tokens");
    expect(detail).toHaveTextContent("估算计费");
    expect(detail).toHaveTextContent("请求编号 r1");
    expect(fetchMock).toHaveBeenCalledTimes(1);

    // Collapsing and reopening reads the already fetched record, no extra request.
    await user.click(trigger);
    expect(screen.queryByTestId("message-cost-detail")).toBeNull();
    await user.click(trigger);
    expect(await screen.findByTestId("message-cost-detail")).toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("surfaces the gateway message when the record is unavailable", async () => {
    const user = userEvent.setup();
    const fetchMock = vi.fn(async () =>
      jsonResponse(404, { error: { code: "NOT_FOUND", message: "用量记录不存在" } }),
    );
    vi.stubGlobal("fetch", fetchMock);
    render(<MessageCost requestId="r-missing" />);

    await user.click(screen.getByRole("button", { name: "查看此回复的费用（请求 r-missing）" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("用量记录不存在");
    expect(screen.queryByTestId("message-cost-detail")).toBeNull();
  });

  it("appears on assistant replies stamped with a request id only", () => {
    render(<MessageItem message={makeMessage({ providerRequestId: "bfreq_1" })} />);
    expect(
      screen.getByRole("button", { name: "查看此回复的费用（请求 bfreq_1）" }),
    ).toBeInTheDocument();

    render(<MessageItem message={makeMessage({ id: "plain-reply" })} />);
    expect(screen.getAllByRole("button", { name: /查看此回复的费用/ })).toHaveLength(1);
    // Local BYOK replies carry no gateway request id and therefore no cost control.
    expect(screen.queryByRole("button", { name: "查看此回复的费用（请求 undefined）" })).toBeNull();
  });
});
