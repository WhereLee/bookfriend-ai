import { render } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { MEMORY_ADMIN_TOOL_LABELS } from "@/features/memoryAdmin/memoryAdminConfig";
import { StreamingMessage } from "@/features/thread/StreamingMessage";

// 契约锚点：docs/memory-admin-architecture.md §2.4 / §6 工具准备态中文标签（管理员白名单 15 个工具）。
const EXPECTED_LABELS: ReadonlyArray<readonly [string, string]> = [
  ["list_memory_pages", "正在准备查看记忆列表"],
  ["list_memory_points", "正在准备查看记忆点列表"],
  ["read_memory_page", "正在准备读取记忆页"],
  ["read_memory_point", "正在准备读取记忆点"],
  ["update_memory_page", "正在准备修改记忆页"],
  ["merge_memory_pages", "正在准备合并记忆页"],
  ["retire_memory_page", "正在准备遗忘记忆页"],
  ["restore_memory_page", "正在准备恢复记忆页"],
  ["revert_memory_page", "正在准备回退记忆页"],
  ["update_memory_point", "正在准备修改记忆点"],
  ["retire_memory_point", "正在准备遗忘记忆点"],
  ["restore_memory_point", "正在准备恢复记忆点"],
  ["revert_memory_point", "正在准备回退记忆点"],
  ["search_conversation", "正在准备检索历史对话"],
  ["search_wiki", "正在准备检索长期记忆"],
];

describe("memory admin tool preparing labels", () => {
  it("maps all fifteen whitelist tools to Chinese preparing labels", () => {
    for (const [name, label] of EXPECTED_LABELS) {
      expect(MEMORY_ADMIN_TOOL_LABELS[name]).toBe(label);
      expect(MEMORY_ADMIN_TOOL_LABELS[name]).not.toContain("正在准备调用");
    }
    expect(Object.keys(MEMORY_ADMIN_TOOL_LABELS).sort()).toEqual(
      EXPECTED_LABELS.map(([name]) => name).sort(),
    );
  });

  it("renders all fifteen preparing rows with Chinese labels and never the fallback copy", () => {
    const liveTools = EXPECTED_LABELS.map(([name], index) => ({
      index,
      callId: `call-${index}`,
      name,
      detail: "",
      argsChars: 0,
      argsComplete: false,
      phase: "preparing" as const,
    }));
    const rendered = render(
      <StreamingMessage liveText="" liveTools={liveTools} toolLabels={MEMORY_ADMIN_TOOL_LABELS} />,
    );
    const rows = rendered.getAllByTestId("preparing-tool");
    expect(rows).toHaveLength(EXPECTED_LABELS.length);
    EXPECTED_LABELS.forEach(([, label], index) => {
      expect(rows[index]).toHaveTextContent(label);
      expect(rows[index]).not.toHaveTextContent("正在准备调用");
    });
  });
});
