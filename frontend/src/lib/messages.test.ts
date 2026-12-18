import { describe, expect, it } from "vitest";

import {
  blocksText,
  contentBlocks,
  messageKey,
  messageText,
  reasoningText,
  toolCallBlocks,
  toolCallIdOf,
} from "./messages";
import { makeMessage } from "@/test/factories";

describe("message helpers", () => {
  it("extracts text and reasoning blocks in order", () => {
    const message = makeMessage({
      content: [
        { type: "reasoning", text: "先想一想" },
        { type: "text", text: "第一段" },
        { type: "text", text: "第二段" },
      ],
    });
    expect(messageText(message)).toBe("第一段\n第二段");
    expect(reasoningText(message)).toBe("先想一想");
    expect(contentBlocks(message)).toHaveLength(3);
  });

  it("extracts tool calls and tool call ids", () => {
    const message = makeMessage({
      content: [
        { type: "text", text: "我来保存" },
        {
          type: "tool-call",
          id: "call-1",
          name: "save_note",
          arguments: { text: "hello" },
        },
      ],
    });
    expect(toolCallBlocks(message)).toEqual([
      {
        type: "tool-call",
        id: "call-1",
        name: "save_note",
        arguments: { text: "hello" },
      },
    ]);
    expect(toolCallIdOf(makeMessage({ role: "tool", toolCallId: "call-2" }))).toBe("call-2");
    expect(toolCallIdOf(makeMessage({ role: "tool", tool_call_id: "call-3" }))).toBe("call-3");
    expect(toolCallIdOf(makeMessage({ role: "tool", source: { callId: "call-4" } }))).toBe(
      "call-4",
    );
  });

  it("ignores malformed blocks and derives stable keys", () => {
    const message = makeMessage({
      content: [null as never, { type: "text", text: 5 as never }, { type: "text", text: "ok" }],
    });
    expect(blocksText(message.content)).toBe("ok");
    expect(messageKey(makeMessage({ id: "u1" }), 0)).toBe("message:u1");
    expect(messageKey(makeMessage({ role: "tool", toolCallId: "call-9" }), 3)).toBe(
      "tool-result:call-9",
    );
    expect(messageKey(makeMessage({ source: { messageId: "m2" } }), 1)).toBe("message:m2");
    expect(messageKey(makeMessage({ role: "assistant" }), 4)).toBe("assistant:4");
  });
});
