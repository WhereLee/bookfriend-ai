import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import * as novelApi from "@/api/novel";
import { NovelEditBookDialog } from "@/features/novel/NovelEditBookDialog";
import { SidebarContent, type SidebarProps } from "@/features/sessions/Sidebar";
import { makeHealth, makeNovelBook, makeSessionSummary } from "../support/factories";

function sidebarProps(overrides: Partial<SidebarProps> = {}): SidebarProps {
  return {
    sessions: [makeSessionSummary({ id: "s-1", title: "旧会话名", updatedAt: Date.now() })],
    sessionsLoading: false,
    sessionsError: null,
    activeSessionId: "s-1",
    health: makeHealth(),
    healthLoading: false,
    healthError: null,
    theme: "dark",
    onToggleTheme: vi.fn(),
    onNewChat: vi.fn(),
    onSelectSession: vi.fn(),
    onDeleteSession: vi.fn(),
    onCopySessionId: vi.fn(),
    onOpenInspector: vi.fn(),
    onRefreshSessions: vi.fn(),
    ...overrides,
  };
}

describe("RenameSessionDialog via Sidebar", () => {
  it("renames a session from the row menu with trimmed title", async () => {
    const user = userEvent.setup();
    const onRenameSession = vi.fn().mockResolvedValue(undefined);
    render(<SidebarContent {...sidebarProps({ onRenameSession })} />);
    await user.click(screen.getByRole("button", { name: "会话操作：旧会话名" }));
    await user.click(await screen.findByRole("menuitem", { name: /重命名会话/ }));
    const input = await screen.findByLabelText("会话名称");
    await user.clear(input);
    await user.type(input, "  新会话名  ");
    await user.click(screen.getByRole("button", { name: "保存" }));
    await waitFor(() =>
      expect(onRenameSession).toHaveBeenCalledWith(
        expect.objectContaining({ id: "s-1" }),
        "新会话名",
      ),
    );
  });

  it("rejects blank title without calling rename", async () => {
    const user = userEvent.setup();
    const onRenameSession = vi.fn();
    render(<SidebarContent {...sidebarProps({ onRenameSession })} />);
    await user.click(screen.getByRole("button", { name: "会话操作：旧会话名" }));
    await user.click(await screen.findByRole("menuitem", { name: /重命名会话/ }));
    const input = await screen.findByLabelText("会话名称");
    await user.clear(input);
    await user.click(screen.getByRole("button", { name: "保存" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("不能为空");
    expect(onRenameSession).not.toHaveBeenCalled();
  });
});

describe("NovelEditBookDialog", () => {
  it("submits edited title and author and reports saved book", async () => {
    const user = userEvent.setup();
    const spy = vi.spyOn(novelApi, "updateNovelBook").mockResolvedValue({
      book: makeNovelBook({ id: "book-1", title: "新书名", author: "新作者" }),
    });
    const onSaved = vi.fn();
    const onOpenChange = vi.fn();
    render(
      <NovelEditBookDialog
        book={makeNovelBook({ id: "book-1", title: "旧书名", author: "旧作者" })}
        onOpenChange={onOpenChange}
        onSaved={onSaved}
      />,
    );
    await user.clear(screen.getByLabelText("书名"));
    await user.type(screen.getByLabelText("书名"), "新书名");
    await user.clear(screen.getByLabelText("作者"));
    await user.type(screen.getByLabelText("作者"), "新作者");
    await user.click(screen.getByRole("button", { name: "保存" }));
    await waitFor(() =>
      expect(spy).toHaveBeenCalledWith("book-1", { title: "新书名", author: "新作者" }),
    );
    expect(onSaved).toHaveBeenCalledWith(expect.objectContaining({ title: "新书名" }));
    expect(onOpenChange).toHaveBeenCalledWith(false);
    spy.mockRestore();
  });

  it("rejects empty title and shows error", async () => {
    const user = userEvent.setup();
    const spy = vi.spyOn(novelApi, "updateNovelBook");
    render(
      <NovelEditBookDialog
        book={makeNovelBook({ id: "book-1", title: "旧书名", author: "旧作者" })}
        onOpenChange={vi.fn()}
        onSaved={vi.fn()}
      />,
    );
    await user.clear(screen.getByLabelText("书名"));
    await user.click(screen.getByRole("button", { name: "保存" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("书名不能为空");
    expect(spy).not.toHaveBeenCalled();
    spy.mockRestore();
  });
});
