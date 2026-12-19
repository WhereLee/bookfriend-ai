import type { ChatMessage, SubagentDetail } from "@/api/types";
import { makeUsage } from "./factories";
export const MARKDOWN_SAMPLE = `# 标题

这是 **加粗** 与 \`行内代码\`。

[安全链接](https://example.com/docs) 与 [危险链接](javascript:alert(1))。

![示意图](https://example.com/image.png)

<script>window.__xss = 1</script>

<img src="x" onerror="window.__xss = 2" />

| 列 A | 列 B |
| --- | --- |
| 值 1 | 值 2 |

\`\`\`python
def greet(name: str) -> str:
    return f"你好，{name}"
\`\`\``;
export const F2_MESSAGES: ChatMessage[] = [
  { role: "system", content: [{ type: "text", text: "SYSTEM_HIDDEN" }] },
  { role: "developer", content: [{ type: "text", text: "DEV_HIDDEN" }] },
  { role: "user", content: [{ type: "text", text: "问题" }] },
  {
    id: "a1",
    role: "assistant",
    content: [
      { type: "tool-call", id: "c1", name: "save_note", arguments: {} },
      { type: "tool-call", id: "c2", name: "save_note", arguments: {} },
      { type: "text", text: "先调用工具" },
    ],
  },
  { role: "tool", toolCallId: "c1", content: [{ type: "text", text: "TOOL_HIDDEN_C1" }] },
  { role: "tool", tool_call_id: "c2", content: [{ type: "text", text: "TOOL_HIDDEN_C2" }] },
  {
    role: "tool",
    source: { messageId: "m-orphan" },
    content: [{ type: "text", text: "ORPHAN_VISIBLE" }],
  },
];
export const SUBAGENT_DETAIL: SubagentDetail = {
  childId: "child-1",
  parentSessionId: "session-1",
  title: "子代理记录测试",
  run: {
    childId: "child-1",
    name: "researcher",
    label: "调研子任务",
    mode: "subagent",
    status: "completed",
    startedAt: 1_700_000_000_000,
    endedAt: 1_700_000_030_000,
    stopReason: "completed",
    interrupted: false,
  },
  messages: [
    { role: "user", content: [{ type: "text", text: "请调研这个主题" }] },
    { role: "assistant", content: [{ type: "text", text: "子代理结论：可以推进。" }] },
  ],
  presentations: [],
  usage: makeUsage({ calls: 2, totalTokens: 512 }),
  interruptedDraft: null,
};
