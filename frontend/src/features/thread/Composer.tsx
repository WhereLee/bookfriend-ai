import { useEffect, useRef, type FormEvent, type KeyboardEvent, type RefObject } from "react";
import { CornerDownLeft, Send, Sparkles } from "lucide-react";

import { Button } from "@/components/ui/Button";
import { Kbd } from "@/components/ui/Kbd";
import { Spinner } from "@/components/ui/Spinner";
import { usePrefersCoarsePointer } from "@/hooks/useMediaQuery";
import { COMPOSER_MAX_HEIGHT } from "@/lib/constants";
import { cn } from "@/lib/cn";

export interface ComposerProps {
  value: string;
  onChange: (value: string) => void;
  onSend: (text: string) => void;
  sending: boolean;
  running: boolean;
  needsResume: boolean;
  approvalCount: number;
  modelConfigured: boolean;
  inputDisabled: boolean;
  disabledReason?: string | null;
  inputRef?: RefObject<HTMLTextAreaElement | null>;
}

export function Composer({
  value,
  onChange,
  onSend,
  sending,
  running,
  needsResume,
  approvalCount,
  modelConfigured,
  inputDisabled,
  disabledReason,
  inputRef,
}: ComposerProps) {
  const ownRef = useRef<HTMLTextAreaElement | null>(null);
  const textareaRef = inputRef ?? ownRef;
  const coarsePointer = usePrefersCoarsePointer();
  const trimmed = value.trim();
  const canSend = Boolean(trimmed) && !sending && !needsResume && !inputDisabled && modelConfigured;

  useEffect(() => {
    const element = textareaRef.current;
    if (!element) return;
    element.style.height = "auto";
    const nextHeight = Math.min(element.scrollHeight, COMPOSER_MAX_HEIGHT);
    element.style.height = `${nextHeight}px`;
    element.style.overflowY = element.scrollHeight > COMPOSER_MAX_HEIGHT ? "auto" : "hidden";
  }, [value, textareaRef]);

  function submit() {
    if (!canSend) return;
    onSend(trimmed);
  }

  function handleKeyDown(event: KeyboardEvent<HTMLTextAreaElement>) {
    if (event.key !== "Enter") return;
    if (event.nativeEvent.isComposing || event.keyCode === 229) return;
    if (event.metaKey || event.ctrlKey) {
      event.preventDefault();
      submit();
      return;
    }
    if (event.shiftKey) return;
    if (coarsePointer) return;
    event.preventDefault();
    submit();
  }

  function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    submit();
  }

  const placeholder = inputDisabled
    ? disabledReason || "当前暂时无法发送消息"
    : needsResume
      ? "有排队输入等待恢复；恢复后即可继续发送…"
      : approvalCount > 0
        ? "等待审批；可先处理审批，新消息会进入队列…"
        : running
          ? "当前回合进行中，发送将进入队列…"
          : coarsePointer
            ? "输入消息，点击右侧按钮发送…"
            : "输入消息，Enter 发送，Shift+Enter 换行…";

  const hint = inputDisabled
    ? disabledReason || "输入暂时不可用"
    : needsResume
      ? "恢复执行后可继续输入"
      : running
        ? "当前回合进行中，新消息会排队"
        : approvalCount > 0
          ? "等待审批时仍可输入，发送会排队"
          : null;

  return (
    <div className="composer-dock shrink-0">
      <div className="safe-bottom mx-auto w-full max-w-[820px] px-3 sm:px-6">
        <form
          onSubmit={handleSubmit}
          className={cn(
            "composer border-line-strong bg-surface focus-within:border-accent/55 rounded-2xl border shadow-[var(--shadow-float)] transition-[border-color,box-shadow]",
            needsResume && "border-warning/35",
          )}
          aria-label="发送消息"
        >
          <label htmlFor="composer-input" className="sr-only">
            输入消息
          </label>
          <textarea
            id="composer-input"
            ref={textareaRef}
            value={value}
            onChange={(event) => onChange(event.target.value)}
            onKeyDown={handleKeyDown}
            disabled={inputDisabled}
            rows={1}
            placeholder={placeholder}
            aria-describedby="composer-hint"
            className="text-fg placeholder:text-fg-subtle block max-h-[220px] min-h-[48px] w-full resize-none bg-transparent px-4 pt-3.5 pb-1 text-[14.5px] leading-6 outline-none disabled:cursor-not-allowed disabled:opacity-60"
            autoComplete="off"
          />
          <div className="flex min-h-11 items-center justify-between gap-2 px-2.5 pb-2 sm:px-3">
            <div
              id="composer-hint"
              className="text-fg-subtle flex min-w-0 items-center gap-2 truncate text-[11px]"
            >
              {hint ? (
                <span className="inline-flex min-w-0 items-center gap-1.5">
                  <Sparkles aria-hidden="true" className="size-3 shrink-0" />
                  <span className="truncate">{hint}</span>
                </span>
              ) : coarsePointer ? (
                <span>点击发送</span>
              ) : (
                <>
                  <span className="inline-flex items-center gap-1">
                    <Kbd>Enter</Kbd>
                    <span>发送</span>
                  </span>
                  <span className="hidden items-center gap-1 sm:inline-flex">
                    <Kbd>Shift</Kbd>
                    <span>+</span>
                    <Kbd>Enter</Kbd>
                    <span>换行</span>
                  </span>
                  <span className="hidden items-center gap-1 lg:inline-flex">
                    <Kbd>Ctrl</Kbd>
                    <span>+</span>
                    <Kbd>Enter</Kbd>
                    <span>强制发送</span>
                  </span>
                </>
              )}
            </div>
            <div className="flex shrink-0 items-center gap-1.5">
              {needsResume ? (
                <span className="text-warning hidden items-center gap-1 text-[11px] sm:inline-flex">
                  <CornerDownLeft aria-hidden="true" className="size-3" />
                  需先恢复执行
                </span>
              ) : null}
              <Button
                type="submit"
                variant="primary"
                size="md"
                disabled={!canSend}
                className="send-button min-w-[84px]"
                aria-label={sending ? "正在发送" : running ? "排队发送消息" : "发送消息"}
              >
                {sending ? (
                  <Spinner />
                ) : running ? (
                  <CornerDownLeft aria-hidden="true" className="size-4" />
                ) : (
                  <Send aria-hidden="true" className="size-4" />
                )}
                {sending ? "发送中" : running ? "排队发送" : "发送"}
              </Button>
            </div>
          </div>
        </form>
        <p className="text-fg-subtle mt-2 hidden text-center text-[10.5px] sm:block">
          内容与工具结果仅保存在本机；非只读工具执行前需要你的审批。
        </p>
      </div>
    </div>
  );
}
