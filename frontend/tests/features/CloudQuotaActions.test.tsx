import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { CloudStatusPayload } from "@/api/types";
import { CloudQuotaActions } from "@/features/cloud/CloudQuotaActions";

function jsonResponse(status: number, body: unknown): Response {
  const text = JSON.stringify(body);
  return {
    ok: status >= 200 && status < 300,
    status,
    text: async () => text,
  } as Response;
}

const STATUS: CloudStatusPayload = {
  configured: true,
  connected: true,
  mode: "device",
  baseUrl: "http://cloud.test",
  account: { id: 7, email: "reader@cloud.test", role: "READER" },
  models: [],
  ignoredModels: 0,
  wallet: null,
  subscription: {
    planCode: "reader-monthly",
    planName: "读者月卡",
    periodEnd: "2027-01-30T00:00:00Z",
  },
  recentUsage: null,
  notices: { unreadCount: 0, items: [] },
  noticesError: null,
  products: [
    {
      code: "pack-10",
      name: "额度包 10 元",
      productType: "PACK",
      priceCents: 1000,
      includedMicros: 10_000_000,
    },
    {
      code: "reader-monthly",
      name: "读者月卡",
      productType: "PLAN",
      priceCents: 1990,
      includedMicros: 30_000_000,
    },
    {
      code: "reader-yearly",
      name: "读者年卡",
      productType: "PLAN",
      priceCents: 19900,
      includedMicros: 360_000_000,
    },
  ],
  capabilities: { wallet: true, usage: true, notices: true, orders: true },
  login: null,
  lastError: null,
};

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("CloudQuotaActions", () => {
  it("offers top-up packs, other plans and reset time from the reader catalog", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => jsonResponse(200, STATUS)),
    );
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <CloudQuotaActions />
      </QueryClientProvider>,
    );

    expect(await screen.findByText(/可购买额度包：额度包 10 元/)).toBeInTheDocument();
    // The current plan is excluded from upgrade suggestions; other plans remain.
    const upgrade = screen.getByText(/可订阅\/升级套餐/);
    expect(upgrade).toHaveTextContent("读者年卡");
    expect(upgrade).not.toHaveTextContent("读者月卡");
    expect(screen.getByText(/本期额度将于/)).toBeInTheDocument();
    const link = screen.getByRole("link", { name: "去云端网页充值 / 查看套餐" });
    expect(link).toHaveAttribute("href", "http://cloud.test/reader");
    expect(link).toHaveAttribute("rel", "noreferrer noopener");
  });

  it("renders nothing while the cloud is not connected", () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => jsonResponse(200, { ...STATUS, connected: false })),
    );
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const { container } = render(
      <QueryClientProvider client={client}>
        <CloudQuotaActions />
      </QueryClientProvider>,
    );
    expect(container).toBeEmptyDOMElement();
  });
});
