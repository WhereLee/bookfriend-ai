import { useState } from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { Composer, type ComposerProps } from "./Composer";

function Harness(props: Partial<ComposerProps>) {
  const [value, setValue] = useState(props.value ?? "");
  return (
    <Composer
      value={value}
      onChange={(next) => {
        setValue(next);
        props.onChange?.(next);
      }}
      onSend={props.onSend ?? vi.fn()}
      sending={props.sending ?? false}
      running={props.running ?? false}
      needsResume={props.needsResume ?? false}
      approvalCount={props.approvalCount ?? 0}
      modelConfigured={props.modelConfigured ?? true}
      inputDisabled={props.inputDisabled ?? false}
      disabledReason={props.disabledReason}
    />
  );
}

describe("Composer", () => {
  it("sends on Enter and keeps Shift+Enter as a newline", async () => {
    const user = userEvent.setup();
    const onSend = vi.fn();
    render(<Harness onSend={onSend} />);
    const input = screen.getByLabelText("输入消息");
    await user.type(input, "第一行{Shift>}{Enter}{/Shift}第二行");
    expect(onSend).not.toHaveBeenCalled();
    expect(input).toHaveValue("第一行\n第二行");
    await user.keyboard("{Enter}");
    expect(onSend).toHaveBeenCalledWith("第一行\n第二行");
  });

  it("does not submit while an IME composition is active", async () => {
    const onSend = vi.fn();
    render(<Harness value="中文输入" onSend={onSend} />);
    const input = screen.getByLabelText("输入消息");
    fireEvent.keyDown(input, { key: "Enter", isComposing: true });
    fireEvent.keyDown(input, { key: "Enter", keyCode: 229 });
    expect(onSend).not.toHaveBeenCalled();
    fireEvent.keyDown(input, { key: "Enter" });
    expect(onSend).toHaveBeenCalledWith("中文输入");
  });

  it("supports Ctrl+Enter and trims empty messages", async () => {
    const user = userEvent.setup();
    const onSend = vi.fn();
    render(<Harness value="  发送内容  " onSend={onSend} />);
    const input = screen.getByLabelText("输入消息");
    fireEvent.keyDown(input, { key: "Enter", ctrlKey: true });
    expect(onSend).toHaveBeenCalledWith("发送内容");
    onSend.mockClear();
    await user.clear(input);
    await user.type(input, "   ");
    await user.keyboard("{Enter}");
    expect(onSend).not.toHaveBeenCalled();
  });

  it("shows queue and resume states with explicit hints", () => {
    const { rerender } = render(<Harness value="排队内容" running />);
    expect(screen.getByRole("button", { name: "排队发送消息" })).toHaveTextContent("排队发送");
    expect(screen.getByLabelText("输入消息")).toHaveAttribute("placeholder", "输入消息…");
    expect(screen.getByText("当前回合进行中，新消息会排队")).toBeInTheDocument();

    rerender(<Harness value="排队内容" needsResume />);
    expect(screen.getByRole("button", { name: "发送消息" })).toBeDisabled();
    expect(screen.getByText("需先恢复执行")).toBeInTheDocument();
    expect(screen.getByLabelText("输入消息")).toHaveAttribute("placeholder", "恢复执行后继续输入…");
  });

  it("surfaces disabled reasons and sending state", () => {
    const { rerender } = render(
      <Harness inputDisabled disabledReason="模型未配置：请先配置 .env" />,
    );
    const input = screen.getByLabelText("输入消息");
    expect(input).toBeDisabled();
    expect(input).toHaveAttribute("placeholder", "模型未配置：请先配置 .env");
    expect(screen.getByRole("button", { name: "发送消息" })).toBeDisabled();

    rerender(<Harness value="内容" sending inputDisabled />);
    expect(screen.getByRole("button", { name: "正在发送" })).toHaveTextContent("发送中");
    expect(screen.getByLabelText("输入消息")).toBeDisabled();
  });
});
