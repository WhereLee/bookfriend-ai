import type {
  ChatMessage,
  ContentBlock,
  ReasoningBlock,
  TextBlock,
  ToolCallBlock,
} from "@/api/types";

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

export function contentBlocks(message: ChatMessage | null | undefined): ContentBlock[] {
  if (!message || !Array.isArray(message.content)) return [];
  return message.content.filter(
    (block): block is ContentBlock => isRecord(block) && typeof block.type === "string",
  );
}

export function textBlocks(message: ChatMessage | null | undefined): TextBlock[] {
  return contentBlocks(message).filter(
    (block): block is TextBlock => block.type === "text" && typeof block.text === "string",
  );
}

export function reasoningBlocks(message: ChatMessage | null | undefined): ReasoningBlock[] {
  return contentBlocks(message).filter(
    (block): block is ReasoningBlock =>
      block.type === "reasoning" && typeof block.text === "string",
  );
}

export function toolCallBlocks(message: ChatMessage | null | undefined): ToolCallBlock[] {
  return contentBlocks(message).filter(
    (block): block is ToolCallBlock =>
      block.type === "tool-call" && typeof block.id === "string" && block.id.length > 0,
  );
}

export function blocksText(blocks: Array<{ type?: string; text?: unknown }> | undefined): string {
  if (!Array.isArray(blocks)) return "";
  return blocks
    .filter((block) => block && block.type === "text" && typeof block.text === "string")
    .map((block) => String(block.text))
    .join("\n")
    .trim();
}

export function messageText(message: ChatMessage | null | undefined): string {
  return blocksText(contentBlocks(message));
}

export function reasoningText(message: ChatMessage | null | undefined): string {
  return reasoningBlocks(message)
    .map((block) => block.text)
    .join("\n\n")
    .trim();
}

export function userMessageText(message: ChatMessage): string {
  return messageText(message);
}

export function toolCallIdOf(message: ChatMessage): string | undefined {
  if (typeof message.toolCallId === "string" && message.toolCallId) return message.toolCallId;
  if (typeof message.tool_call_id === "string" && message.tool_call_id) return message.tool_call_id;
  const sourceCallId = message.source?.callId;
  return typeof sourceCallId === "string" && sourceCallId ? sourceCallId : undefined;
}

export function messageKey(message: ChatMessage, index: number): string {
  if (typeof message.id === "string" && message.id) return `message:${message.id}`;
  const callId = toolCallIdOf(message);
  if (callId) return `tool-result:${callId}`;
  const sourceMessageId = message.source?.messageId;
  if (typeof sourceMessageId === "string" && sourceMessageId) {
    return `message:${sourceMessageId}`;
  }
  return `${message.role}:${index}`;
}

export function isToolMessage(message: ChatMessage): boolean {
  return message.role === "tool";
}

export function isAssistantMessage(message: ChatMessage): boolean {
  return message.role === "assistant";
}
