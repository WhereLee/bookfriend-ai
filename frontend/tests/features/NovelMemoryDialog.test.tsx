import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ToastProvider } from "@/components/ui/Toast";
import { NovelMemoryDialog } from "@/features/novel/NovelMemoryDialog";

vi.mock("@/features/novel/memoryApi", () => ({
  getMemoryStatus: vi.fn(),
  listMemoryItems: vi.fn(),
  listMemoryJobs: vi.fn(),
  getMemoryItem: vi.fn(),
  feedbackMemoryItem: vi.fn(),
  patchMemoryItem: vi.fn(),
  archiveMemoryItem: vi.fn(),
  restoreMemoryItem: vi.fn(),
  pinMemoryItem: vi.fn(),
  purgeMemoryItem: vi.fn(),
  listMemoryRevisions: vi.fn(),
  createMemoryItem: vi.fn(),
  retryMemoryJob: vi.fn(),
  memoryErrorMessage: (error: unknown) => (error instanceof Error ? error.message : "操作失败"),
}));

import * as memoryApi from "@/features/novel/memoryApi";

const statusEnabled = {
  enabled: true,
  configured: true,
  ready: true,
  embeddingModel: "bge-base-zh-v1.5",
  embeddingDim: 768,
  items: 1,
};

const item = {
  id: "m1",
  kind: "fact",
  factType: "opinion",
  scopeKind: "book",
  bookId: "book-1",
  originSessionId: "sess-1",
  subject: "reader",
  title: "",
  content: "读者认为华筝很可惜",
  details: {},
  status: "active",
  sourceType: "session_user",
  epistemicType: "reported",
  importance: 0.7,
  confidence: 0.8,
  supportScore: 0.8,
  challengeScore: 0,
  evidenceCount: 1,
  eventTime: "2026-12-25T00:00:00Z",
  createdAt: "2026-12-25T00:00:00Z",
  updatedAt: "2026-12-25T00:00:00Z",
  accessCount: 0,
};

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(memoryApi.getMemoryStatus).mockResolvedValue(statusEnabled);
  vi.mocked(memoryApi.listMemoryItems).mockResolvedValue({ items: [item] });
  vi.mocked(memoryApi.listMemoryJobs).mockResolvedValue({ jobs: [] });
  vi.mocked(memoryApi.getMemoryItem).mockResolvedValue({
    item,
    evidence: [
      {
        id: "e1",
        stance: "support",
        sourceType: "session_user",
        sessionId: "sess-1",
        eventSeq: 1,
        speakerRole: "user",
        excerpt: "我觉得华筝很可惜",
        weight: 0.8,
        observedAt: "2026-12-25T00:00:00Z",
      },
    ],
    revisions: [],
    links: [],
  });
  vi.mocked(memoryApi.feedbackMemoryItem).mockResolvedValue({
    item: { ...item, status: "confirmed" },
  });
  vi.mocked(memoryApi.pinMemoryItem).mockResolvedValue({
    item: { ...item, details: { pinned: true } },
  });
  vi.mocked(memoryApi.purgeMemoryItem).mockResolvedValue({
    item: { ...item, status: "purged", content: "[已删除]" },
  });
});

describe("NovelMemoryDialog", () => {
  it("shows disabled explanation when memory is off", async () => {
    vi.mocked(memoryApi.getMemoryStatus).mockResolvedValue({
      enabled: false,
      configured: false,
      ready: false,
      error: "memory disabled",
    });
    render(
      <ToastProvider>
        <NovelMemoryDialog open onOpenChange={() => undefined} />
      </ToastProvider>,
    );
    expect(await screen.findByText("记忆功能当前未启用。")).toBeInTheDocument();
    expect(memoryApi.listMemoryItems).not.toHaveBeenCalled();
  });

  it("lists an item, opens detail, and confirms with feedback", async () => {
    const user = userEvent.setup();
    render(
      <ToastProvider>
        <NovelMemoryDialog open onOpenChange={() => undefined} />
      </ToastProvider>,
    );
    const row = await screen.findByRole("button", { name: /读者认为华筝很可惜/ });
    await user.click(row);
    expect(await screen.findByDisplayValue("读者认为华筝很可惜")).toBeInTheDocument();
    expect(screen.getByText("我觉得华筝很可惜")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "确认" }));
    await waitFor(() => expect(memoryApi.feedbackMemoryItem).toHaveBeenCalledWith("m1", "confirm"));
  });

  it("pins an item and requires confirmation before purging", async () => {
    const user = userEvent.setup();
    render(
      <ToastProvider>
        <NovelMemoryDialog open onOpenChange={() => undefined} />
      </ToastProvider>,
    );
    const row = await screen.findByRole("button", { name: /读者认为华筝很可惜/ });
    await user.click(row);
    await screen.findByDisplayValue("读者认为华筝很可惜");
    await user.click(screen.getByRole("button", { name: "固定" }));
    await waitFor(() => expect(memoryApi.pinMemoryItem).toHaveBeenCalledWith("m1", true));
    await user.click(screen.getByRole("button", { name: "清除" }));
    expect(memoryApi.purgeMemoryItem).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "确认清除" }));
    await waitFor(() => expect(memoryApi.purgeMemoryItem).toHaveBeenCalledWith("m1"));
  });
});
