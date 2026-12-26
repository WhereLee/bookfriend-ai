import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { ContextUsage } from "@/features/runtime/ContextUsage";
import { makeView } from "../support/factories";

describe("ContextUsage", () => {
  it("shows the context percentage and opens capacity details", async () => {
    const user = userEvent.setup();
    render(
      <ContextUsage
        view={makeView({
          contextTokens: 110_000,
          contextWindow: 128_000,
        })}
      />,
    );

    const trigger = screen.getByRole("button", {
      name: "上下文容量，已用 86%（110,000 / 128,000）",
    });
    expect(trigger).toHaveTextContent("86%");
    await user.click(trigger);

    const dialog = await screen.findByRole("dialog", { name: "上下文容量" });
    expect(within(dialog).getByText("上下文容量")).toBeInTheDocument();
    expect(within(dialog).getByText("110,000 / 128,000（86%）")).toBeInTheDocument();
    expect(within(dialog).getByRole("progressbar", { name: "上下文占用" })).toHaveAttribute(
      "aria-valuenow",
      "86",
    );
    expect(within(dialog).getByText("102,400")).toBeInTheDocument();
    expect(within(dialog).getByText("19,824")).toBeInTheDocument();
    expect(within(dialog).getByText("4,096")).toBeInTheDocument();
    expect(within(dialog).getByText(/已达到自动压缩阈值/)).toBeInTheDocument();

    await user.keyboard("{Escape}");
    await waitFor(() =>
      expect(screen.queryByRole("dialog", { name: "上下文容量" })).not.toBeInTheDocument(),
    );
  });

  it("stays hidden until context usage is available", () => {
    const { container, rerender } = render(<ContextUsage view={null} />);
    expect(container).toBeEmptyDOMElement();
    rerender(<ContextUsage view={makeView({ contextTokens: null })} />);
    expect(container).toBeEmptyDOMElement();
  });

  it("marks over-window usage as danger", () => {
    render(<ContextUsage view={makeView({ contextTokens: 140_000, contextWindow: 128_000 })} />);
    const trigger = screen.getByRole("button", { name: /上下文容量，已用 100%/ });
    expect(trigger.querySelector(".text-danger")).not.toBeNull();
  });
});
