import type { ReactNode } from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, renderHook, screen, waitFor } from "@testing-library/react";
import { expect, vi } from "vitest";
import { App } from "@/App";
import { api, ApiError } from "@/api/client";
import * as novelApi from "@/api/novel";
import type { SessionView } from "@/api/types";
import { ToastProvider } from "@/components/ui/Toast";
import type { NovelSessionSummary } from "@/api/novel";
import { useThread, type ThreadController } from "@/features/thread/useThread";
import { makeHealth, makeNovelBook, makeSessionSummary, makeView } from "./factories";
const originalEventSource = (globalThis as { EventSource?: typeof EventSource }).EventSource;
const originalMatchMedia = window.matchMedia;
export class MockEventSource {
  static instances: MockEventSource[] = [];
  static autoOpen = false;
  url: string;
  onopen: ((event: Event) => void) | null = null;
  onmessage: ((event: MessageEvent) => void) | null = null;
  onerror: ((event: Event) => void) | null = null;
  closed = false;
  constructor(url: string) {
    this.url = url;
    MockEventSource.instances.push(this);
    if (MockEventSource.autoOpen) {
      queueMicrotask(() => {
        if (!this.closed) this.open();
      });
    }
  }
  close() {
    this.closed = true;
  }
  open() {
    this.onopen?.(new Event("open"));
  }
  emit(message: unknown) {
    this.onmessage?.({ data: JSON.stringify(message) } as MessageEvent);
  }
  static lastFor(sessionId: string): MockEventSource {
    const matches = this.instances.filter((item) =>
      item.url.includes(`/sessions/${encodeURIComponent(sessionId)}/events`),
    );
    const found = matches.at(-1);
    if (!found) throw new Error(`no EventSource for ${sessionId}`);
    return found;
  }
}
export const TEST_BOOK_ID = "book-1";
export const testBook = makeNovelBook({ id: TEST_BOOK_ID });
export const summaryA = makeSessionSummary({
  id: "A",
  title: "会话 A",
  bookId: TEST_BOOK_ID,
  updatedAt: Date.now() - 1000,
});
export const summaryB = makeSessionSummary({
  id: "B",
  title: "会话 B",
  bookId: TEST_BOOK_ID,
  updatedAt: Date.now() - 2000,
});
export const viewA = makeView({ id: "A", title: "会话 A" });
export const viewB = makeView({ id: "B", title: "会话 B" });
export function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}
export function captureFallbackTimers() {
  const realSet = window.setTimeout;
  const realClear = window.clearTimeout;
  const pending = new Map<number, () => void>();
  const cleared: number[] = [];
  let next = 900_000;
  vi.spyOn(window, "setTimeout").mockImplementation((handler, delay, ...args) => {
    // React Query schedules its own staleTime=3000 timers; capture only the
    // first-message fallback timer owned by the app shell.
    const fromFallback =
      delay === 3000 && (new Error("timer").stack ?? "").includes("NovelApp.tsx");
    if (!fromFallback) {
      return realSet(handler, delay, ...args) as unknown as ReturnType<typeof window.setTimeout>;
    }
    const id = next++;
    pending.set(id, () => typeof handler === "function" && handler(...args));
    return id as unknown as ReturnType<typeof window.setTimeout>;
  });
  vi.spyOn(window, "clearTimeout").mockImplementation((id) => {
    if (typeof id === "number" && pending.delete(id)) cleared.push(id);
    else realClear(id);
  });
  return { pending, cleared };
}
function Wrapper({ children }: { children: ReactNode }) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return (
    <QueryClientProvider client={client}>
      <ToastProvider>{children}</ToastProvider>
    </QueryClientProvider>
  );
}
export function setupAppTestEnv() {
  MockEventSource.instances = [];
  MockEventSource.autoOpen = false;
  Object.defineProperty(globalThis, "EventSource", {
    value: MockEventSource,
    configurable: true,
    writable: true,
  });
  localStorage.clear();
  window.history.replaceState(null, "", "/");
}
export function teardownAppTestEnv() {
  vi.restoreAllMocks();
  Object.defineProperty(globalThis, "EventSource", {
    value: originalEventSource,
    configurable: true,
    writable: true,
  });
  window.matchMedia = originalMatchMedia;
  localStorage.clear();
}
export function renderThreadHook(sessionId: string | null) {
  return renderHook(({ id }: { id: string | null }) => useThread(id), {
    initialProps: { id: sessionId },
    wrapper: Wrapper,
  });
}
export async function awaitThreadLive(
  hook: { result: { current: ThreadController } },
  sessionId: string,
) {
  await waitFor(() => expect(hook.result.current.state.view?.id).toBe(sessionId));
  await waitFor(() =>
    expect(
      MockEventSource.instances.some((item) =>
        item.url.includes(`/sessions/${encodeURIComponent(sessionId)}/events`),
      ),
    ).toBe(true),
  );
  act(() => {
    MockEventSource.lastFor(sessionId).open();
  });
  await waitFor(() => expect(hook.result.current.connection).toBe("live"));
}
export function setMatchMediaMode(mode: "desktop" | "mobile") {
  window.matchMedia = vi.fn((query: string) => ({
    matches:
      query.includes("prefers-color-scheme: dark") ||
      (mode === "desktop" &&
        (query.includes("min-width: 768px") ||
          query.includes("min-width: 1024px") ||
          query.includes("min-width: 1280px"))),
    media: query,
    onchange: null,
    addListener: () => undefined,
    removeListener: () => undefined,
    addEventListener: () => undefined,
    removeEventListener: () => undefined,
    dispatchEvent: () => false,
  })) as unknown as typeof window.matchMedia;
}
export function mockAppApi(
  views: Record<string, SessionView> = { A: viewA, B: viewB },
  sessions: NovelSessionSummary[] = [summaryA, summaryB],
) {
  vi.spyOn(api, "health").mockResolvedValue(makeHealth());
  vi.spyOn(api, "listSessions").mockResolvedValue(
    sessions.map((session) => ({
      ...session,
      bookId: session.bookId === undefined ? TEST_BOOK_ID : session.bookId,
    })),
  );
  vi.spyOn(novelApi, "listNovelBooks").mockResolvedValue([testBook]);
  vi.spyOn(novelApi, "listNovelChapters").mockResolvedValue({
    book: testBook,
    chapters: [
      {
        seq: 35,
        title: "第35章 铁枪庙中",
        kind: "chapter",
        volume: null,
        lineCount: 500,
        charCount: 12_000,
      },
      {
        seq: 36,
        title: "第36章 大军西征",
        kind: "chapter",
        volume: null,
        lineCount: 447,
        charCount: 11_000,
      },
    ],
  });
  window.history.replaceState(null, "", `/?book=${encodeURIComponent(TEST_BOOK_ID)}`);
  vi.spyOn(api, "getSession").mockImplementation((sessionId) => {
    const view = views[sessionId];
    return view
      ? Promise.resolve(view)
      : Promise.reject(
          new ApiError("会话不存在", { code: "SESSION_NOT_FOUND", status: 404, retryable: false }),
        );
  });
}
export function renderApp() {
  return render(
    <Wrapper>
      <App />
    </Wrapper>,
  );
}
export async function waitForComposerEnabled() {
  await waitFor(() => expect(screen.getByLabelText("输入消息")).toBeEnabled());
}
export function sidebarEl(): HTMLElement {
  return document.querySelector("aside.sidebar-canvas") as HTMLElement;
}
