import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { makeApproval, makePresentation } from "@/test/factories";

import { ApprovalTray } from "./ApprovalTray";

describe("ApprovalTray", () => {
  it("renders pending approvals with arguments, risk badges and decisions", async () => {
    const user = userEvent.setup();
    const onResolve = vi.fn();
    render(
      <ApprovalTray
        approvals={[
          makeApproval({
            id: "apr_1",
            callId: "call-1",
            toolName: "save_note",
            arguments: { text: "E2E 笔记" },
          }),
        ]}
        presentations={[
          makePresentation({
            callId: "call-1",
            status: "running",
            callView: { title: "保存笔记" },
          }),
        ]}
        busyIds={new Set()}
        onResolve={onResolve}
      />,
    );
    expect(screen.getByRole("heading", { name: "需要你的审批" })).toBeInTheDocument();
    expect(screen.getByText("保存笔记")).toBeInTheDocument();
    expect(screen.getByText("save_note")).toBeInTheDocument();
    expect(screen.getByText("非只读")).toBeInTheDocument();
    expect(screen.getByText("幂等")).toBeInTheDocument();
    expect(screen.getByText("E2E 笔记")).toBeInTheDocument();
    expect(screen.getByText(/"text": "E2E 笔记"/)).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "允许一次" }));
    expect(onResolve).toHaveBeenCalledWith("apr_1", "allow");
    await user.click(screen.getByRole("button", { name: "拒绝" }));
    expect(onResolve).toHaveBeenCalledWith("apr_1", "reject");
  });

  it("disables all approval actions while submitting and avoids duplicate names", () => {
    render(
      <ApprovalTray
        approvals={[makeApproval({ id: "apr_1" })]}
        presentations={[]}
        busyIds={new Set(["apr_1"])}
        onResolve={vi.fn()}
      />,
    );
    expect(screen.getByRole("button", { name: "允许一次" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "拒绝" })).toBeDisabled();
    expect(screen.getAllByText("save_note")).toHaveLength(1);
  });

  it("renders nothing when there are no approvals", () => {
    const { container } = render(
      <ApprovalTray approvals={[]} presentations={[]} busyIds={new Set()} onResolve={vi.fn()} />,
    );
    expect(container).toBeEmptyDOMElement();
  });
});
