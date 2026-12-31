import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { CloudStatusPayload, HealthPayload } from "@/api/types";
import { CloudPanel, formatMicros } from "@/features/cloud/CloudPanel";
import { makeHealth } from "../support/factories";

function jsonResponse(status: number, body: unknown): Response {
  const text = JSON.stringify(body);
  return {
    ok: status >= 200 && status < 300,
    status,
    text: async () => text,
  } as Response;
}

function healthWithCloud(configured: boolean, connected: boolean): HealthPayload {
  return {
    ...makeHealth(),
    cloud: { configured, connected, modelCount: connected ? 2 : 0 },
  };
}

const DISCONNECTED: CloudStatusPayload = {
  configured: true,
  connected: false,
  mode: null,
  baseUrl: "http://cloud.test",
  account: null,
  models: [],
  ignoredModels: 0,
  wallet: null,
  subscription: null,
  recentUsage: null,
  capabilities: { wallet: false, usage: false },
  login: null,
  lastError: null,
};

const PENDING: CloudStatusPayload = {
  ...DISCONNECTED,
  login: {
    pending: true,
    userCode: "WXYZ-2345",
    verificationUri: "http://cloud.test/device",
    expiresInS: 58,
    intervalS: 0.25,
    error: null,
  },
};

const CONNECTED: CloudStatusPayload = {
  configured: true,
  connected: true,
  mode: "device",
  baseUrl: "http://cloud.test",
  account: { id: 7, email: "reader@cloud.test", role: "READER" },
  models: [
    {
      id: "cloud-flash",
      displayName: "云端轻量模型",
      contextWindow: 128_000,
      maxOutputTokens: 8_192,
      allowed: true,
      multiplier: 1.0,
    },
  ],
  ignoredModels: 0,
  wallet: {
    subBalanceMicros: 5_000_000,
    subAvailableMicros: 5_000_000,
    packBalanceMicros: 1_000_000,
    packAvailableMicros: 1_000_000,
    totalAvailableMicros: 6_000_000,
  },
  subscription: {
    active: true,
    status: "ACTIVE",
    planCode: "reader-pro",
    planName: "书友专业版",
    periodEnd: "2027-01-30T00:00:00Z",
    periodRemainingMicros: 5_000_000,
  },
  recentUsage: [
    {
      requestId: "r1",
      model: "cloud-flash",
      promptTokens: 120,
      completionTokens: 30,
      costMicros: 45_000,
      usageSource: "REPORTED",
      status: "COMPLETED",
      createdAt: "2026-12-31T01:00:00Z",
    },
  ],
  notices: {
    unreadCount: 2,
    items: [
      {
        id: 11,
        kind: "QUOTA_WARN",
        title: "本期额度已使用 80%",
        body: "本期订阅额度即将用完。",
        read: false,
        createdAt: "2026-12-31T02:00:00Z",
      },
      {
        id: 12,
        kind: "RENEWAL_FAILED",
        title: "自动续费扣款失败",
        body: "将在 6 小时后重试。",
        read: true,
        createdAt: "2026-12-31T02:10:00Z",
      },
    ],
  },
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
  ],
  capabilities: { wallet: true, usage: true, notices: true, orders: true },
  login: null,
  lastError: null,
};

const SERVICE_TOKEN_CONNECTED: CloudStatusPayload = {
  ...DISCONNECTED,
  connected: true,
  mode: "service-token",
  models: CONNECTED.models,
};

function renderPanel(health: HealthPayload | null) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return render(
    <QueryClientProvider client={client}>
      <CloudPanel health={health} />
    </QueryClientProvider>,
  );
}

function fetchRoute(
  routes: Record<string, CloudStatusPayload | ((init?: RequestInit) => CloudStatusPayload)>,
) {
  return vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const key = `${init?.method ?? "GET"} ${String(input)}`;
    const handler = routes[key];
    if (!handler) return jsonResponse(404, { error: { code: "NOT_FOUND", message: key } });
    const payload = typeof handler === "function" ? handler(init) : handler;
    return jsonResponse(200, payload);
  });
}

class FakeEventSource {
  static instances: FakeEventSource[] = [];
  readonly url: string;
  closed = false;
  onerror: ((event: Event) => void) | null = null;
  private readonly listeners = new Map<string, Set<(event: MessageEvent<string>) => void>>();

  constructor(url: string) {
    this.url = url;
    FakeEventSource.instances.push(this);
  }

  addEventListener(type: string, listener: (event: MessageEvent<string>) => void) {
    const set = this.listeners.get(type) ?? new Set();
    set.add(listener);
    this.listeners.set(type, set);
  }

  removeEventListener(type: string, listener: (event: MessageEvent<string>) => void) {
    this.listeners.get(type)?.delete(listener);
  }

  close() {
    this.closed = true;
  }

  emitStatus(payload: CloudStatusPayload) {
    for (const listener of [...(this.listeners.get("status") ?? [])]) {
      listener({ data: JSON.stringify(payload) } as MessageEvent<string>);
    }
  }
}

afterEach(() => {
  vi.unstubAllGlobals();
  FakeEventSource.instances = [];
});

describe("CloudPanel", () => {
  it("stays hidden when the cloud is not configured", () => {
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
    renderPanel(healthWithCloud(false, false));
    expect(screen.queryByRole("button", { name: "打开云端服务面板" })).toBeNull();
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("connects with a device code, then shows account, balance and usage and disconnects", async () => {
    const user = userEvent.setup();
    const fetchMock = fetchRoute({
      "GET /api/cloud/status": DISCONNECTED,
      "POST /api/cloud/connect/start": PENDING,
      "POST /api/cloud/disconnect": DISCONNECTED,
    });
    vi.stubGlobal("fetch", fetchMock);
    vi.stubGlobal("EventSource", FakeEventSource);
    renderPanel(healthWithCloud(true, false));

    await user.click(screen.getByRole("button", { name: "打开云端服务面板" }));
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    await user.click(await screen.findByRole("button", { name: "使用设备码连接" }));

    expect(await screen.findByText("WXYZ-2345")).toBeInTheDocument();
    const link = screen.getByRole("link", { name: "http://cloud.test/device" });
    expect(link).toHaveAttribute("href", "http://cloud.test/device");

    // Progress arrives over the local SSE stream; the panel does not poll while waiting.
    const source = FakeEventSource.instances[0];
    expect(source?.url).toBe("/api/cloud/connect/events");
    expect(source?.closed).toBe(false);
    source?.emitStatus(CONNECTED);

    expect(await screen.findByText("reader@cloud.test")).toBeInTheDocument();
    expect(source?.closed).toBe(true);
    expect(screen.getByText("¥6.0000")).toBeInTheDocument();
    expect(screen.getByText("cloud-flash")).toBeInTheDocument();
    expect(screen.getByText(/120\+30 tokens · ¥0\.0450/)).toBeInTheDocument();
    expect(screen.getByText(/书友专业版/)).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "断开连接" }));
    expect(await screen.findByRole("button", { name: "使用设备码连接" })).toBeInTheDocument();
    expect(screen.queryByText("reader@cloud.test")).toBeNull();

    const calls = fetchMock.mock.calls.map(
      ([input, init]) => `${(init as RequestInit | undefined)?.method ?? "GET"} ${String(input)}`,
    );
    expect(calls).toContain("POST /api/cloud/connect/start");
    expect(calls).not.toContain("POST /api/cloud/connect/poll");
    expect(calls).toContain("POST /api/cloud/disconnect");
  });

  it("accepts a service token, explains unavailable balance, and reports errors", async () => {
    const user = userEvent.setup();
    const fetchMock = fetchRoute({
      "GET /api/cloud/status": DISCONNECTED,
      "POST /api/cloud/token": (init) => {
        const body = JSON.parse(String(init?.body ?? "{}")) as { token?: string };
        if (body.token === "sk-bf-cloudstub") return SERVICE_TOKEN_CONNECTED;
        return DISCONNECTED;
      },
    });
    vi.stubGlobal("fetch", fetchMock);
    renderPanel(healthWithCloud(true, false));

    await user.click(screen.getByRole("button", { name: "打开云端服务面板" }));
    const input = await screen.findByLabelText("服务令牌");
    await user.type(input, "sk-bf-cloudstub");
    await user.click(screen.getByRole("button", { name: "保存令牌" }));

    expect(await screen.findByText("服务令牌")).toBeInTheDocument();
    expect(screen.getByText(/服务令牌模式下不读取余额与账单/)).toBeInTheDocument();
    expect(screen.queryByText("最近消费")).toBeNull();
    const tokenCall = fetchMock.mock.calls.find(([input]) => String(input) === "/api/cloud/token");
    expect(JSON.parse(String((tokenCall?.[1] as RequestInit).body))).toEqual({
      token: "sk-bf-cloudstub",
    });
  });

  it("links to the gateway web page, shows notices and marks them read", async () => {
    const user = userEvent.setup();
    const readOne = {
      ...CONNECTED,
      notices: {
        unreadCount: 1,
        items: [{ ...CONNECTED.notices!.items[0]!, read: true }, CONNECTED.notices!.items[1]!],
      },
    };
    const allRead = {
      ...CONNECTED,
      notices: {
        unreadCount: 0,
        items: CONNECTED.notices!.items.map((item) => ({ ...item, read: true })),
      },
    };
    const fetchMock = fetchRoute({
      "GET /api/cloud/status": CONNECTED,
      "POST /api/cloud/notices/11/read": readOne,
      "POST /api/cloud/notices/read-all": allRead,
    });
    vi.stubGlobal("fetch", fetchMock);
    renderPanel(healthWithCloud(true, true));

    expect(await screen.findByLabelText("未读通知 2 条")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "打开云端服务面板" }));

    const webLink = await screen.findByRole("link", {
      name: "打开云端网页（套餐、充值、账单与通知）",
    });
    expect(webLink).toHaveAttribute("href", "http://cloud.test/reader");
    expect(webLink).toHaveAttribute("target", "_blank");
    expect(webLink).toHaveAttribute("rel", "noreferrer noopener");

    expect(screen.getByText("通知（2 未读）")).toBeInTheDocument();
    expect(screen.getByText(/额度预警 · 本期额度已使用 80%/)).toBeInTheDocument();
    expect(screen.getByText(/续费失败 · 自动续费扣款失败/)).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "标为已读" }));
    expect(await screen.findByText("通知（1 未读）")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "全部已读" }));
    expect(await screen.findByText(/暂无通知|通知$/)).toBeInTheDocument();
    const calls = fetchMock.mock.calls.map(
      ([input, init]) => `${(init as RequestInit | undefined)?.method ?? "GET"} ${String(input)}`,
    );
    expect(calls).toContain("POST /api/cloud/notices/11/read");
    expect(calls).toContain("POST /api/cloud/notices/read-all");
  });

  it("places an order from the panel, opens the cashier and reflects payment", async () => {
    const user = userEvent.setup();
    const openSpy = vi.spyOn(window, "open").mockReturnValue(null);
    let paid = false;
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const key = `${init?.method ?? "GET"} ${String(input)}`;
      if (key === "GET /api/cloud/status") return jsonResponse(200, CONNECTED);
      if (key === "POST /api/cloud/orders") {
        const body = JSON.parse(String(init?.body ?? "{}")) as { productCode?: string };
        expect(body.productCode).toBe("pack-10");
        return jsonResponse(200, {
          orderNo: "BFP202612310001",
          status: "CREATED",
          productCode: "pack-10",
          productType: "PACK",
          amountFen: 1000,
          payUrl: "http://cloud.test/vp/cashier/BFP202612310001",
          createdAt: "2026-12-31T03:00:00Z",
          paidAt: null,
        });
      }
      if (key === "GET /api/cloud/orders/BFP202612310001") {
        return jsonResponse(200, {
          orderNo: "BFP202612310001",
          status: paid ? "PAID" : "CREATED",
          productCode: "pack-10",
          productType: "PACK",
          amountFen: 1000,
          payUrl: "http://cloud.test/vp/cashier/BFP202612310001",
          createdAt: "2026-12-31T03:00:00Z",
          paidAt: paid ? "2026-12-31T03:01:00Z" : null,
        });
      }
      if (key === "POST /api/cloud/refresh") return jsonResponse(200, CONNECTED);
      return jsonResponse(404, { error: { code: "NOT_FOUND", message: key } });
    });
    vi.stubGlobal("fetch", fetchMock);
    renderPanel(healthWithCloud(true, true));

    await user.click(screen.getByRole("button", { name: "打开云端服务面板" }));
    expect(await screen.findByText("充值 / 套餐")).toBeInTheDocument();
    const buyButtons = screen.getAllByRole("button", { name: "购买" });
    expect(buyButtons).toHaveLength(2);
    await user.click(buyButtons[0]!);

    expect(await screen.findByTestId("cloud-order-state")).toHaveTextContent(
      "订单 BFP202612310001：CREATED",
    );
    expect(openSpy).toHaveBeenCalledWith(
      "http://cloud.test/vp/cashier/BFP202612310001",
      "_blank",
      "noopener,noreferrer",
    );

    paid = true;
    expect(
      await screen.findByText(/支付成功，余额已更新/, undefined, { timeout: 4000 }),
    ).toBeInTheDocument();
    expect(screen.getByTestId("cloud-order-state")).toHaveTextContent("PAID");
    const calls = fetchMock.mock.calls.map(
      ([input, init]) => `${(init as RequestInit | undefined)?.method ?? "GET"} ${String(input)}`,
    );
    expect(calls).toContain("POST /api/cloud/orders");
    expect(calls).toContain("GET /api/cloud/orders/BFP202612310001");
    expect(calls).toContain("POST /api/cloud/refresh");
    openSpy.mockRestore();
  });

  it("shows single-request cost detail including estimates and price snapshot", async () => {
    const user = userEvent.setup();
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const key = `${init?.method ?? "GET"} ${String(input)}`;
      if (key === "GET /api/cloud/status") return jsonResponse(200, CONNECTED);
      if (key === "GET /api/cloud/usage/r1") {
        return jsonResponse(200, {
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
        });
      }
      return jsonResponse(404, { error: { code: "NOT_FOUND", message: key } });
    });
    vi.stubGlobal("fetch", fetchMock);
    renderPanel(healthWithCloud(true, true));

    await user.click(screen.getByRole("button", { name: "打开云端服务面板" }));
    await user.click(await screen.findByRole("button", { name: "查看 r1 的费用明细" }));

    expect(await screen.findByText(/估算计费/)).toBeInTheDocument();
    expect(screen.getByText(/实扣 ¥0\.0450 · 预冻结 ¥0\.5000/)).toBeInTheDocument();
    expect(screen.getByText(/价格版本 #3/)).toBeInTheDocument();
  });

  it("changes password and lists / revokes signed-in devices", async () => {
    const user = userEvent.setup();
    const accountStatus: CloudStatusPayload = {
      ...CONNECTED,
      capabilities: { wallet: true, usage: true, notices: true, orders: true, account: true },
    };
    const passwordBodies: Array<{ currentPassword: string; newPassword: string }> = [];
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const key = `${init?.method ?? "GET"} ${String(input)}`;
      if (key === "GET /api/cloud/status") return jsonResponse(200, accountStatus);
      if (key === "GET /api/cloud/sessions") {
        return jsonResponse(200, {
          sessions: [
            {
              familyId: "fam0123456789abcdef",
              clientName: "BookFriend",
              userAgent: "pytest",
              createdAt: "2026-12-31T01:00:00Z",
              lastSeenAt: "2026-12-31T02:00:00Z",
            },
            {
              familyId: "famfedcba9876543210",
              clientName: "web-browser",
              userAgent: "Mozilla/5.0",
              createdAt: "2026-12-30T01:00:00Z",
              lastSeenAt: "2026-12-30T02:00:00Z",
            },
          ],
        });
      }
      if (key === "DELETE /api/cloud/sessions/famfedcba9876543210") {
        return jsonResponse(200, {
          sessions: [
            {
              familyId: "fam0123456789abcdef",
              clientName: "BookFriend",
              userAgent: "pytest",
              createdAt: "2026-12-31T01:00:00Z",
              lastSeenAt: "2026-12-31T02:00:00Z",
            },
          ],
        });
      }
      if (key === "POST /api/cloud/password") {
        const body = JSON.parse(String(init?.body ?? "{}")) as {
          currentPassword: string;
          newPassword: string;
        };
        passwordBodies.push(body);
        if (body.currentPassword !== "Reader#Passw0rd") {
          return jsonResponse(400, {
            error: { code: "INVALID_REQUEST", message: "当前密码不正确", retryable: false },
          });
        }
        return jsonResponse(200, accountStatus);
      }
      return jsonResponse(404, { error: { code: "NOT_FOUND", message: key } });
    });
    vi.stubGlobal("fetch", fetchMock);
    renderPanel(healthWithCloud(true, true));

    await user.click(screen.getByRole("button", { name: "打开云端服务面板" }));
    expect(await screen.findByText("账号安全")).toBeInTheDocument();
    // Device list loads and shows labels + revoke buttons.
    expect(
      await screen.findByRole("button", { name: "退出设备 BookFriend" }, { timeout: 4000 }),
    ).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "退出设备 web-browser" }));
    await waitFor(
      () => expect(screen.queryByRole("button", { name: "退出设备 web-browser" })).toBeNull(),
      { timeout: 4000 },
    );
    expect(screen.getByRole("button", { name: "退出设备 BookFriend" })).toBeInTheDocument();

    // Mismatched confirmation never calls the API.
    await user.type(screen.getByLabelText("当前密码"), "Reader#Passw0rd");
    await user.type(screen.getByLabelText("新密码"), "NewReader#Passw0rd");
    await user.type(screen.getByLabelText("确认新密码"), "NewReader#Passw0rX");
    await user.click(screen.getByRole("button", { name: "修改密码" }));
    expect(
      await screen.findByText("两次输入的新密码不一致。", undefined, { timeout: 4000 }),
    ).toBeInTheDocument();
    expect(passwordBodies).toHaveLength(0);

    // Wrong current password surfaces the gateway message.
    await user.clear(screen.getByLabelText("确认新密码"));
    await user.type(screen.getByLabelText("确认新密码"), "NewReader#Passw0rd");
    await user.clear(screen.getByLabelText("当前密码"));
    await user.type(screen.getByLabelText("当前密码"), "WrongOld#Passw0rd");
    await user.click(screen.getByRole("button", { name: "修改密码" }));
    expect(
      await screen.findByText("当前密码不正确", undefined, { timeout: 4000 }),
    ).toBeInTheDocument();
    expect(passwordBodies).toHaveLength(1);

    // Correct current password succeeds and clears the form.
    await user.clear(screen.getByLabelText("当前密码"));
    await user.type(screen.getByLabelText("当前密码"), "Reader#Passw0rd");
    await user.click(screen.getByRole("button", { name: "修改密码" }));
    expect(
      await screen.findByText("密码已修改，其他设备的登录已失效。", undefined, { timeout: 4000 }),
    ).toBeInTheDocument();
    expect(passwordBodies[1]).toEqual({
      currentPassword: "Reader#Passw0rd",
      newPassword: "NewReader#Passw0rd",
    });
    expect((screen.getByLabelText("当前密码") as HTMLInputElement).value).toBe("");
    expect(screen.getByText(/忘记密码时可在云端登录页用邮箱验证码自助重置/)).toBeInTheDocument();
  }, 15000);

  it("creates an advance renewal order and opens the cashier", async () => {
    const user = userEvent.setup();
    const openSpy = vi.spyOn(window, "open").mockReturnValue(null);
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const key = `${init?.method ?? "GET"} ${String(input)}`;
      if (key === "GET /api/cloud/status") return jsonResponse(200, CONNECTED);
      if (key === "POST /api/cloud/subscription/renew") {
        return jsonResponse(200, {
          orderNo: "BFP202612310777",
          status: "PAYING",
          productCode: null,
          productType: null,
          amountFen: 1990,
          payUrl: "http://cloud.test/vp/cashier/BFP202612310777",
          createdAt: null,
          paidAt: null,
        });
      }
      return jsonResponse(404, { error: { code: "NOT_FOUND", message: key } });
    });
    vi.stubGlobal("fetch", fetchMock);
    renderPanel(healthWithCloud(true, true));

    await user.click(screen.getByRole("button", { name: "打开云端服务面板" }));
    await user.click(await screen.findByRole("button", { name: "提前续费" }, { timeout: 4000 }));
    expect(
      await screen.findByTestId("cloud-order-state", undefined, { timeout: 4000 }),
    ).toHaveTextContent("订单 BFP202612310777：PAYING");
    expect(screen.getByText(/到期时间会顺延/)).toBeInTheDocument();
    expect(openSpy).toHaveBeenCalledWith(
      "http://cloud.test/vp/cashier/BFP202612310777",
      "_blank",
      "noopener,noreferrer",
    );
    openSpy.mockRestore();
  });

  it("shows the pending channel release hint after a local auto-renew cancellation", async () => {
    const pendingStatus: CloudStatusPayload = {
      ...CONNECTED,
      notices: {
        unreadCount: 1,
        items: [
          {
            id: 21,
            kind: "RENEWAL_AFTER_CANCEL",
            title: "取消自动续费后仍完成了一次续费扣款",
            body: "如不需要这次续期，请携带订单号联系运营按未使用周期申请退款。",
            read: false,
            createdAt: "2026-12-31T05:00:00Z",
          },
        ],
      },
      subscription: {
        ...CONNECTED.subscription,
        autoRenew: false,
        agreementSigned: false,
        agreementReleasePending: true,
      },
    };
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => jsonResponse(200, pendingStatus)),
    );
    const user = userEvent.setup();
    renderPanel(healthWithCloud(true, true));
    await user.click(screen.getByRole("button", { name: "打开云端服务面板" }));
    expect(
      await screen.findByText(/自动续费已关闭，支付渠道解约确认中/, undefined, { timeout: 4000 }),
    ).toBeInTheDocument();
    expect(
      await screen.findByText(/取消后续费 · 取消自动续费后仍完成了一次续费扣款/, undefined, {
        timeout: 4000,
      }),
    ).toBeInTheDocument();
    // Pending release is not a signed auto-renew subscription: advance renewal stays available.
    expect(screen.getByRole("button", { name: "提前续费" })).toBeInTheDocument();
  });

  it("copies the request id from the usage detail for charge disputes", async () => {
    const user = userEvent.setup();
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", {
      configurable: true,
      value: { writeText },
    });
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const key = `${init?.method ?? "GET"} ${String(input)}`;
      if (key === "GET /api/cloud/status") return jsonResponse(200, CONNECTED);
      if (key === "GET /api/cloud/usage/r1") {
        return jsonResponse(200, {
          requestId: "r1",
          model: "cloud-flash",
          promptTokens: 120,
          completionTokens: 30,
          costMicros: 45_000,
          usageSource: "ESTIMATED",
          status: "COMPLETED",
          createdAt: "2026-12-31T01:00:00Z",
          priceRuleId: 3,
          inputUnitPriceMicrosPerMillion: 2_000_000,
          outputUnitPriceMicrosPerMillion: 8_000_000,
          holdMicros: 500_000,
          estimated: true,
        });
      }
      return jsonResponse(404, { error: { code: "NOT_FOUND", message: key } });
    });
    vi.stubGlobal("fetch", fetchMock);
    renderPanel(healthWithCloud(true, true));

    await user.click(screen.getByRole("button", { name: "打开云端服务面板" }));
    await user.click(
      await screen.findByRole("button", { name: "查看 r1 的费用明细" }, { timeout: 4000 }),
    );
    expect(await screen.findByText(/对这笔扣费有疑问/)).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "复制请求编号" }));
    expect(writeText).toHaveBeenCalledWith("r1");
    expect(await screen.findByText("已复制，可发给运营核对")).toBeInTheDocument();

    // Clipboard unavailable: the reader is told to copy the id manually instead of failing silently.
    writeText.mockRejectedValueOnce(new Error("denied"));
    await user.click(screen.getByRole("button", { name: "复制请求编号" }));
    expect(await screen.findByText("无法自动复制，请手动选中上方的请求编号。")).toBeInTheDocument();
  });

  it("requests a next-period plan change and withdraws it", async () => {
    const user = userEvent.setup();
    const withPending: CloudStatusPayload = {
      ...CONNECTED,
      subscription: {
        ...CONNECTED.subscription,
        pendingChange: {
          planCode: "reader-monthly",
          planName: "读者月卡",
          priceCents: 1990,
          includedMicros: 10_000_000,
          periodDays: 30,
          requestedAt: "2026-12-31T06:00:00Z",
        },
      },
    };
    const clearedPending: CloudStatusPayload = {
      ...CONNECTED,
      subscription: { ...CONNECTED.subscription, pendingChange: null },
    };
    const changeBodies: unknown[] = [];
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const key = `${init?.method ?? "GET"} ${String(input)}`;
      if (key === "GET /api/cloud/status") return jsonResponse(200, CONNECTED);
      if (key === "POST /api/cloud/subscription/change-plan") {
        changeBodies.push(JSON.parse(String(init?.body ?? "{}")));
        return jsonResponse(200, withPending);
      }
      if (key === "DELETE /api/cloud/subscription/change-plan") {
        return jsonResponse(200, clearedPending);
      }
      return jsonResponse(404, { error: { code: "NOT_FOUND", message: key } });
    });
    vi.stubGlobal("fetch", fetchMock);
    renderPanel(healthWithCloud(true, true));

    await user.click(screen.getByRole("button", { name: "打开云端服务面板" }));
    expect(await screen.findByText("变更套餐（下期生效）")).toBeInTheDocument();
    expect(screen.getByText(/不折算、不退差额/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "下期改用 读者月卡" }));
    expect(changeBodies).toEqual([{ planCode: "reader-monthly" }]);
    expect(await screen.findByText(/下期将改用「读者月卡」/)).toBeInTheDocument();
    // The pending change does not alter the current plan label or balance.
    expect(screen.getByText(/套餐：书友专业版/)).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "撤销变更" }));
    await waitFor(() => expect(screen.queryByText(/下期将改用「读者月卡」/)).toBeNull());
    expect(screen.getByRole("button", { name: "下期改用 读者月卡" })).toBeInTheDocument();
    const calls = fetchMock.mock.calls.map(
      ([input, init]) => `${(init as RequestInit | undefined)?.method ?? "GET"} ${String(input)}`,
    );
    expect(calls).toContain("DELETE /api/cloud/subscription/change-plan");
  });

  it("opens a dispute ticket prefilled from the usage detail", async () => {
    const user = userEvent.setup();
    const withTickets: CloudStatusPayload = {
      ...CONNECTED,
      capabilities: { ...CONNECTED.capabilities, tickets: true },
    };
    const detail = {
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
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method ?? "GET";
      if (method === "GET" && url === "/api/cloud/status") return jsonResponse(200, withTickets);
      if (method === "GET" && url === "/api/cloud/usage/r1") return jsonResponse(200, detail);
      if (method === "GET" && url.startsWith("/api/cloud/tickets?")) {
        return jsonResponse(200, { items: [], nextBeforeId: null });
      }
      return jsonResponse(404, { error: { code: "NOT_FOUND", message: `${method} ${url}` } });
    });
    vi.stubGlobal("fetch", fetchMock);
    renderPanel(healthWithCloud(true, true));

    await user.click(screen.getByRole("button", { name: "打开云端服务面板" }));
    await user.click(
      await screen.findByRole("button", { name: "查看 r1 的费用明细" }, { timeout: 4000 }),
    );
    await user.click(await screen.findByRole("button", { name: "为此笔提交工单" }));
    await waitFor(() => expect(screen.getByLabelText("关联请求编号")).toHaveValue("r1"));
    expect(screen.getByRole("button", { name: "提交工单" })).toBeInTheDocument();
    // The costs section and the ticket form are both visible without leaving the panel.
    expect(screen.getByText(/实扣/)).toBeInTheDocument();
  });

  it("formats micros with four decimals", () => {
    expect(formatMicros(6_000_000)).toBe("¥6.0000");
    expect(formatMicros(45_000)).toBe("¥0.0450");
    expect(formatMicros(null)).toBe("—");
  });
});
