import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { CloudTickets } from "@/features/cloud/CloudTickets";

function jsonResponse(status: number, body: unknown): Response {
  const text = JSON.stringify(body);
  return {
    ok: status >= 200 && status < 300,
    status,
    text: async () => text,
  } as Response;
}

const OPEN_SUMMARY = {
  ticketNo: "btk_t00000000000000000001",
  category: "BILLING",
  subject: "这笔扣费看不懂",
  status: "OPEN",
  requestId: "bfreq_r1",
  orderNo: null,
  assignedOpsId: null,
  createdAt: "2026-12-31T08:00:00Z",
  updatedAt: "2026-12-31T08:00:00Z",
  resolvedAt: null,
};

const CREATED = {
  ...OPEN_SUMMARY,
  status: "OPEN",
  resolution: null,
  resolutionNote: null,
  closedAt: null,
  messages: [
    {
      id: 1,
      authorRole: "READER",
      body: "这条回答为什么扣两次？",
      createdAt: "2026-12-31T08:00:00Z",
    },
  ],
};

const AFTER_REPLY = {
  ...CREATED,
  status: "IN_PROGRESS",
  messages: [
    ...CREATED.messages,
    {
      id: 2,
      authorRole: "READER",
      body: "补充：是上午那条回复。",
      createdAt: "2026-12-31T08:10:00Z",
    },
  ],
};

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("CloudTickets", () => {
  it("opens the create form from a reply's request id and posts the thread", async () => {
    const user = userEvent.setup();
    const onDraftConsumed = vi.fn();
    const createBodies: unknown[] = [];
    const replyBodies: unknown[] = [];
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method ?? "GET";
      if (method === "GET" && url.startsWith("/api/cloud/tickets?")) {
        return jsonResponse(200, { items: [], nextBeforeId: null });
      }
      if (method === "POST" && url === "/api/cloud/tickets") {
        createBodies.push(JSON.parse(String(init?.body ?? "{}")));
        return jsonResponse(200, CREATED);
      }
      if (method === "POST" && url === "/api/cloud/tickets/btk_t00000000000000000001/messages") {
        replyBodies.push(JSON.parse(String(init?.body ?? "{}")));
        return jsonResponse(200, AFTER_REPLY);
      }
      return jsonResponse(404, { error: { code: "NOT_FOUND", message: `${method} ${url}` } });
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<CloudTickets draftRequestId="bfreq_r1" onDraftConsumed={onDraftConsumed} />);

    // The draft opened the create form with the request id prefilled.
    expect(screen.getByLabelText("关联请求编号")).toHaveValue("bfreq_r1");
    expect(screen.getByRole("button", { name: "提交工单" })).toBeInTheDocument();

    await user.type(screen.getByLabelText("工单标题"), "这笔扣费看不懂");
    await user.type(screen.getByLabelText("问题描述"), "这条回答为什么扣两次？");
    await user.click(screen.getByRole("button", { name: "提交工单" }));

    expect(createBodies).toEqual([
      {
        category: "BILLING",
        subject: "这笔扣费看不懂",
        description: "这条回答为什么扣两次？",
        requestId: "bfreq_r1",
      },
    ]);
    await waitFor(() => expect(onDraftConsumed).toHaveBeenCalled());
    expect(await screen.findByText("btk_t00000000000000000001")).toBeInTheDocument();
    expect(screen.getByText("这条回答为什么扣两次？")).toBeInTheDocument();
    expect(screen.getByText("待处理")).toBeInTheDocument();

    await user.type(screen.getByLabelText("回复工单"), "补充：是上午那条回复。");
    await user.click(screen.getByRole("button", { name: "发送回复" }));
    expect(replyBodies).toEqual([{ body: "补充：是上午那条回复。" }]);
    expect(await screen.findByText("补充：是上午那条回复。")).toBeInTheDocument();
    expect(screen.getByText("处理中")).toBeInTheDocument();
  });

  it("lists tickets and shows a closed ticket as read-only", async () => {
    const user = userEvent.setup();
    const closedSummary = { ...OPEN_SUMMARY, status: "CLOSED" };
    const closedDetail = {
      ...CREATED,
      status: "CLOSED",
      resolution: "EXPLAINED",
      resolutionNote: "已核对账单，按上游返回 usage 结算。",
      resolvedAt: "2026-12-31T09:00:00Z",
      closedAt: "2026-12-31T09:30:00Z",
      messages: [
        ...CREATED.messages,
        {
          id: 2,
          authorRole: "OPS",
          body: "已核对：这笔请求预冻结后按实际用量结算。",
          createdAt: "2026-12-31T08:30:00Z",
        },
      ],
    };
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method ?? "GET";
      if (method === "GET" && url.startsWith("/api/cloud/tickets?")) {
        return jsonResponse(200, { items: [closedSummary], nextBeforeId: null });
      }
      if (method === "GET" && url === `/api/cloud/tickets/${closedSummary.ticketNo}`) {
        return jsonResponse(200, closedDetail);
      }
      return jsonResponse(404, { error: { code: "NOT_FOUND", message: `${method} ${url}` } });
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<CloudTickets />);
    const entry = await screen.findByRole("button", {
      name: `打开工单 ${closedSummary.ticketNo}`,
    });
    expect(screen.getByText(/已结案/)).toBeInTheDocument();
    await user.click(entry);

    expect(await screen.findByText(/已核对账单，按上游返回 usage 结算。/)).toBeInTheDocument();
    expect(screen.getByText("工单已结案，如需继续请新开工单。")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "发送回复" })).toBeNull();
    expect(screen.getByText("已说明", { exact: false })).toBeInTheDocument();
  });

  it("keeps the gateway error message when creation is refused", async () => {
    const user = userEvent.setup();
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method ?? "GET";
      if (method === "GET" && url.startsWith("/api/cloud/tickets?")) {
        return jsonResponse(200, { items: [], nextBeforeId: null });
      }
      if (method === "POST" && url === "/api/cloud/tickets") {
        return jsonResponse(400, {
          error: {
            code: "INVALID_REQUEST",
            message: "未结案的工单过多（最多 5 个），请等待运营回复或结案后再提交",
          },
        });
      }
      return jsonResponse(404, { error: { code: "NOT_FOUND", message: `${method} ${url}` } });
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<CloudTickets />);
    await user.click(await screen.findByRole("button", { name: "新建工单" }));
    await user.type(screen.getByLabelText("工单标题"), "第二个问题");
    await user.type(screen.getByLabelText("问题描述"), "还有一个问题想咨询。");
    await user.click(screen.getByRole("button", { name: "提交工单" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("未结案的工单过多");
    // Stays on the form so the reader does not lose what they typed.
    expect(screen.getByRole("button", { name: "提交工单" })).toBeInTheDocument();
  });

  it("uploads an evidence attachment and downloads it through the local proxy", async () => {
    const user = userEvent.setup();
    const createObjectURL = vi.fn(() => "blob:mock-attachment");
    const revokeObjectURL = vi.fn();
    Object.defineProperty(URL, "createObjectURL", {
      value: createObjectURL,
      configurable: true,
      writable: true,
    });
    Object.defineProperty(URL, "revokeObjectURL", {
      value: revokeObjectURL,
      configurable: true,
      writable: true,
    });
    const clickSpy = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});

    let uploads = 0;
    const attachment = {
      id: 7,
      fileName: "扣费截图.png",
      contentType: "image/png",
      sizeBytes: 2048,
      uploaderRole: "READER",
      createdAt: "2026-12-31T08:05:00Z",
    };
    const withAttachment = { ...CREATED, attachments: [attachment] };
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method ?? "GET";
      if (method === "GET" && url.startsWith("/api/cloud/tickets?")) {
        return jsonResponse(200, { items: [OPEN_SUMMARY], nextBeforeId: null });
      }
      if (method === "GET" && url === `/api/cloud/tickets/${OPEN_SUMMARY.ticketNo}`) {
        return jsonResponse(200, uploads > 0 ? withAttachment : { ...CREATED, attachments: [] });
      }
      if (method === "POST" && url === `/api/cloud/tickets/${OPEN_SUMMARY.ticketNo}/attachments`) {
        uploads += 1;
        expect(init?.body).toBeInstanceOf(FormData);
        return jsonResponse(201, attachment);
      }
      if (method === "GET" && url === `/api/cloud/tickets/${OPEN_SUMMARY.ticketNo}/attachments/7`) {
        return {
          ok: true,
          status: 200,
          blob: async () => new Blob([new Uint8Array([1, 2, 3])]),
        } as Response;
      }
      return jsonResponse(404, { error: { code: "NOT_FOUND", message: `${method} ${url}` } });
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<CloudTickets />);
    await user.click(
      await screen.findByRole("button", { name: `打开工单 ${OPEN_SUMMARY.ticketNo}` }),
    );
    expect(await screen.findByText("暂无附件")).toBeInTheDocument();

    const file = new File([new Uint8Array([0x89, 0x50, 0x4e, 0x47])], "扣费截图.png", {
      type: "image/png",
    });
    await user.upload(screen.getByLabelText("上传附件"), file);
    expect(await screen.findByText(/扣费截图\.png · 2\.0 KB/)).toBeInTheDocument();
    expect(uploads).toBe(1);

    await user.click(screen.getByRole("button", { name: "下载 扣费截图.png" }));
    await waitFor(() => expect(createObjectURL).toHaveBeenCalledTimes(1));
    expect(clickSpy).toHaveBeenCalledTimes(1);
    expect(revokeObjectURL).toHaveBeenCalledWith("blob:mock-attachment");
  });

  it("rates a resolved ticket and searches the knowledge base before creating", async () => {
    const user = userEvent.setup();
    const ratedBodies: unknown[] = [];
    const feedbackBodies: unknown[] = [];
    const kbQueries: string[] = [];
    const resolvedDetail = {
      ...CREATED,
      status: "RESOLVED",
      staffName: "小王",
      priority: "P1",
      resolution: "EXPLAINED",
      resolutionNote: "已说明计费规则。",
      resolvedAt: "2026-12-31T09:00:00Z",
      satisfaction: null,
      satisfactionNote: null,
    };
    const ratedDetail = { ...resolvedDetail, satisfaction: 1, satisfactionNote: "解释清楚" };
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method ?? "GET";
      if (method === "GET" && url.startsWith("/api/cloud/tickets?")) {
        return jsonResponse(200, {
          items: [{ ...OPEN_SUMMARY, status: "RESOLVED" }],
          nextBeforeId: null,
        });
      }
      if (method === "GET" && url === `/api/cloud/tickets/${OPEN_SUMMARY.ticketNo}`) {
        return jsonResponse(200, ratedBodies.length > 0 ? ratedDetail : resolvedDetail);
      }
      if (method === "POST" && url === `/api/cloud/tickets/${OPEN_SUMMARY.ticketNo}/satisfaction`) {
        ratedBodies.push(JSON.parse(String(init?.body ?? "{}")));
        return jsonResponse(200, ratedDetail);
      }
      if (method === "GET" && url.startsWith("/api/cloud/kb?q=")) {
        kbQueries.push(decodeURIComponent(url.split("q=")[1] ?? ""));
        return jsonResponse(200, [
          {
            id: 1,
            slug: "dup-charge",
            title: "为什么会出现重复扣费",
            bodyMd: "一次回答只会结算一次。",
            tags: ["扣费"],
            score: 5,
          },
        ]);
      }
      if (method === "POST" && url === "/api/cloud/kb/1/feedback") {
        feedbackBodies.push(JSON.parse(String(init?.body ?? "{}")));
        return jsonResponse(200, { id: 1, helpfulCount: 1, unhelpfulCount: 0 });
      }
      return jsonResponse(404, { error: { code: "NOT_FOUND", message: `${method} ${url}` } });
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<CloudTickets />);
    await user.click(
      await screen.findByRole("button", { name: `打开工单 ${OPEN_SUMMARY.ticketNo}` }),
    );
    expect(await screen.findByText(/处理人：工作人员（小王）/)).toBeInTheDocument();
    await user.type(screen.getByLabelText("评价说明"), "解释清楚");
    await user.click(screen.getByRole("button", { name: "满意" }));
    expect(ratedBodies).toEqual([{ satisfied: true, note: "解释清楚" }]);
    expect(await screen.findByText(/我的评价：满意/)).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "返回列表" }));
    await user.click(screen.getByRole("button", { name: "新建工单" }));
    await user.type(screen.getByLabelText("工单标题"), "扣费被扣了两次");
    await user.type(screen.getByLabelText("问题描述"), "这条回答是不是重复扣费了？");
    await user.click(screen.getByRole("button", { name: "先搜知识库" }));
    expect(await screen.findByText("为什么会出现重复扣费")).toBeInTheDocument();
    expect(kbQueries[0]).toContain("扣费被扣了两次");
    await user.click(screen.getByRole("button", { name: "有帮助（已解决）" }));
    expect(feedbackBodies).toEqual([{ helpful: true }]);
    expect(await screen.findByText(/已记录：《为什么会出现重复扣费》有帮助/)).toBeInTheDocument();
  });
});
