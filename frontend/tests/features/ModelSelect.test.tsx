import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import type { ModelRouteInfo } from "@/api/types";
import { ModelSelect } from "@/features/runtime/ModelSelect";
import { makeHealth } from "../support/factories";

const routeP: ModelRouteInfo = {
  provider: "p",
  model: "m",
  protocol: "chat_completions",
  contextWindow: 128_000,
  maxOutputTokens: 4096,
};
const routeQ: ModelRouteInfo = {
  provider: "q",
  model: "m2",
  protocol: "chat_completions",
  contextWindow: 128_000,
  maxOutputTokens: 4096,
};

describe("ModelSelect", () => {
  it("opens from the composer trigger, shows the current route and switches routes", async () => {
    const user = userEvent.setup();
    const onSelectModel = vi.fn();
    render(
      <ModelSelect
        health={makeHealth({ provider: "p", model: "m", routes: [routeP, routeQ] })}
        onSelectModel={onSelectModel}
      />,
    );
    const trigger = screen.getByRole("button", { name: "选择模型，当前 p / m" });
    expect(trigger).toBeEnabled();
    await user.click(trigger);
    expect(screen.getByRole("radiogroup", { name: "选择模型" })).toBeInTheDocument();
    expect(screen.getByRole("radio", { name: "当前模型 p / m" })).toHaveAttribute(
      "aria-checked",
      "true",
    );
    expect(screen.getByRole("radio", { name: "当前模型 p / m" })).toBeDisabled();
    await user.click(screen.getByRole("radio", { name: "切换模型到 q / m2" }));
    expect(onSelectModel).toHaveBeenCalledWith(routeQ);
    expect(screen.queryByRole("radiogroup", { name: "选择模型" })).toBeNull();
  });

  it("filters a larger route list and disables switching while running", async () => {
    const user = userEvent.setup();
    const routes = [
      routeP,
      routeQ,
      { ...routeP, provider: "r", model: "m3" },
      { ...routeP, provider: "s", model: "m4" },
    ];
    const { rerender } = render(
      <ModelSelect
        health={makeHealth({ provider: "p", model: "m", routes })}
        onSelectModel={vi.fn()}
      />,
    );
    await user.click(screen.getByRole("button", { name: "选择模型，当前 p / m" }));
    const search = screen.getByLabelText("搜索模型");
    await user.type(search, "m3");
    expect(screen.getByRole("radio", { name: "切换模型到 r / m3" })).toBeInTheDocument();
    expect(screen.queryByRole("radio", { name: "切换模型到 q / m2" })).toBeNull();
    await user.clear(search);
    await user.type(search, "zzz");
    expect(screen.getByText("没有匹配的模型。")).toBeInTheDocument();

    rerender(
      <ModelSelect
        health={makeHealth({ provider: "p", model: "m", routes })}
        running
        onSelectModel={vi.fn()}
      />,
    );
    expect(screen.getByRole("button", { name: "选择模型，当前 p / m" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "选择模型，当前 p / m" })).toHaveAttribute(
      "title",
      "当前会话运行中，无法切换模型",
    );
  });

  it("stays hidden when no model route is configured", () => {
    const { container } = render(
      <ModelSelect
        health={makeHealth({ modelConfigured: false, routes: [] })}
        onSelectModel={vi.fn()}
      />,
    );
    expect(container).toBeEmptyDOMElement();
  });

  it("marks cloud subscription routes with a 云端 badge and matches them in search", async () => {
    const user = userEvent.setup();
    const cloudRoute: ModelRouteInfo = {
      provider: "bookfriend-cloud",
      model: "cloud-pro",
      protocol: "chat_completions",
      contextWindow: 256_000,
      maxOutputTokens: 16_384,
      cloud: true,
    };
    const onSelectModel = vi.fn();
    render(
      <ModelSelect
        health={makeHealth({
          provider: "p",
          model: "m",
          routes: [routeP, routeQ, cloudRoute, { ...routeP, provider: "s", model: "m4" }],
        })}
        onSelectModel={onSelectModel}
      />,
    );
    await user.click(screen.getByRole("button", { name: "选择模型，当前 p / m" }));
    const cloudRadio = screen.getByRole("radio", {
      name: "切换模型到 bookfriend-cloud / cloud-pro",
    });
    expect(cloudRadio).toHaveTextContent("云端");
    await user.type(screen.getByLabelText("搜索模型"), "云端");
    expect(screen.getByText("cloud-pro")).toBeInTheDocument();
    expect(screen.queryByText("m2")).toBeNull();
    await user.click(cloudRadio);
    expect(onSelectModel).toHaveBeenCalledWith(cloudRoute);
  });
});
