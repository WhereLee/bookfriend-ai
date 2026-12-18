import { useEffect, useRef, type FormEvent, type KeyboardEvent, type RefObject } from "react";
import { ArrowUp, CornerDownLeft } from "lucide-react";

import { Button } from "@/components/ui/Button";
import { Spinner } from "@/components/ui/Spinner";
import { usePrefersCoarsePointer } from "@/hooks/useMediaQuery";
import { COMPOSER_MAX_HEIGHT } from "@/lib/constants";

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
      ? "恢复执行后继续输入…"
      : "输入消息…";

  const hint = inputDisabled
    ? disabledReason || "当前不可发送"
    : needsResume
      ? "需先恢复执行"
      : approvalCount > 0
        ? "等待审批；新消息会排队"
        : running
          ? "当前回合进行中，新消息会排队"
          : coarsePointer
            ? "点击发送"
            : "Enter 发送 · Shift+Enter 换行";

  return (
    <div className="composer-dock shrink-0">
      <div className="safe-bottom mx-auto w-full max-w-[760px] px-3 sm:px-6">
        <form
          onSubmit={handleSubmit}
          className={`composer border-line bg-surface focus-within:border-line-strong rounded-[10px] border transition-colors ${
            needsResume ? "border-warning/40" : ""
          }`}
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
            className="text-fg placeholder:text-fg-subtle block max-h-[220px] min-h-[44px] w-full resize-none bg-transparent px-3.5 pt-2.5 pb-0.5 text-[14px] leading-6 outline-none disabled:cursor-not-allowed disabled:opacity-60"
            autoComplete="off"
          />
          <div className="flex min-h-10 items-center justify-between gap-2 px-2.5 pb-1.5 sm:px-3">
            <div
              id="composer-hint"
              className="text-fg-subtle flex min-w-0 items-center gap-2 truncate text-xs"
            >
              <span className="truncate">{hint}</span>
            </div>
            <div className="flex shrink-0 items-center gap-1.5">
              <Button
                type="submit"
                variant="primary"
                size="sm"
                disabled={!canSend}
                className="send-button min-w-[64px]"
                aria-label={sending ? "正在发送" : running ? "排队发送消息" : "发送消息"}
              >
                {sending ? (
                  <Spinner />
                ) : running ? (
                  <CornerDownLeft aria-hidden="true" className="size-3.5" />
                ) : (
                  <ArrowUp aria-hidden="true" className="size-3.5" />
                )}
                {sending ? "发送中" : running ? "排队发送" : "发送"}
              </Button>
            </div>
          </div>
        </form>
      </div>
    </div>
  );
}
