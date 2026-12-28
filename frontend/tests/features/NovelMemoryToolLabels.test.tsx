import { render } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { NOVEL_TOOL_LABELS } from "@/features/novel/novelConfig";
import { StreamingMessage } from "@/features/thread/StreamingMessage";

const MEMORY_TOOL_LABELS: Readonly<Record<string, string>> = {
  read_wiki_page: "正在准备读取长期记忆",
  save_memory: "正在准备保存长期记忆",
  search_conversation: "正在准备检索历史对话",
  search_wiki: "正在准备检索长期记忆",
};

describe("memory tool preparing labels", () => {
  it("maps every memory tool name to its Chinese preparing label", () => {
    for (const [name, label] of Object.entries(MEMORY_TOOL_LABELS)) {
      expect(NOVEL_TOOL_LABELS[name]).toBe(label);
    }
    expect(NOVEL_TOOL_LABELS.search_text).toBe("正在准备搜索原文");
  });

  it("renders memory tool preparing rows with Chinese labels", () => {
    const liveTools = Object.keys(MEMORY_TOOL_LABELS).map((name, index) => ({
      index,
      callId: `call-${index}`,
      name,
      detail: "",
      argsChars: 0,
      argsComplete: false,
      phase: "preparing" as const,
    }));
    const rendered = render(
      <StreamingMessage liveText="" liveTools={liveTools} toolLabels={NOVEL_TOOL_LABELS} />,
    );
    const rows = rendered.getAllByTestId("preparing-tool");
    expect(rows).toHaveLength(4);
    Object.values(MEMORY_TOOL_LABELS).forEach((label, index) => {
      expect(rows[index]).toHaveTextContent(label);
      expect(rows[index]).not.toHaveTextContent("正在准备调用");
    });
  });
});
