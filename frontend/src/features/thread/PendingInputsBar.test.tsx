import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { PendingInputsBar } from "./PendingInputsBar";

describe("PendingInputsBar", () => {
  it("renders queued follow-up hints while a turn is running", () => {
    render(
      <PendingInputsBar
        pendingInputs={[{ id: "p1", text: "第二条消息" }]}
        needsResume={false}
        resumeBusy={false}
        onResume={vi.fn()}
      />,
    );
    expect(screen.getByText("已排队 1 条")).toBeInTheDocument();
    expect(screen.getByText("第二条消息")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "恢复执行" })).toBeNull();
  });

  it("makes explicit resume prominent when pending inputs await recovery", async () => {
    const user = userEvent.setup();
    const onResume = vi.fn();
    render(
      <PendingInputsBar
        pendingInputs={[
          { id: "p1", text: "第一条待恢复" },
          { id: "p2", text: "第二条待恢复" },
        ]}
        needsResume
        resumeBusy={false}
        onResume={onResume}
      />,
    );
    expect(screen.getByText("有 2 条输入等待恢复")).toBeInTheDocument();
    expect(screen.getByText(/恢复前发送新消息会被拒绝/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "恢复执行" }));
    expect(onResume).toHaveBeenCalledOnce();
  });

  it("shows busy state and renders nothing without pending inputs", () => {
    const { rerender, container } = render(
      <PendingInputsBar
        pendingInputs={[{ text: "待恢复" }]}
        needsResume
        resumeBusy
        onResume={vi.fn()}
      />,
    );
    expect(screen.getByRole("button", { name: "恢复执行" })).toBeDisabled();
    rerender(
      <PendingInputsBar
        pendingInputs={[]}
        needsResume={false}
        resumeBusy={false}
        onResume={vi.fn()}
      />,
    );
    expect(container).toBeEmptyDOMElement();
  });
});
