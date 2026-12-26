import { useEffect, useRef, type FormEvent, type KeyboardEvent, type ReactNode } from "react";
import { ArrowUp, CornerDownLeft } from "lucide-react";

import { Button } from "@/components/ui/Button";
import { Spinner } from "@/components/ui/Spinner";
import { usePrefersCoarsePointer } from "@/hooks/useMediaQuery";
import { COMPOSER_MAX_HEIGHT } from "@/lib/constants";
import { composerViewState } from "@/lib/sessionState";

export interface ComposerProps {
  value: string;
  onChange: (value: string) => void;
  onSend: (text: string) => void;
  sending: boolean;
  running: boolean;
  researching?: boolean;
  needsResume: boolean;
  approvalCount: number;
  modelConfigured: boolean;
  inputDisabled: boolean;
  disabledReason?: string | null;
  modelControl?: ReactNode;
  contextControl?: ReactNode;
}

export function Composer({
  value,
  onChange,
  onSend,
  sending,
  running,
  researching = false,
  needsResume,
  approvalCount,
  modelConfigured,
  inputDisabled,
  disabledReason,
  modelControl,
  contextControl,
}: ComposerProps) {
  const textareaRef = useRef<HTMLTextAreaElement | null>(null);
  const coarsePointer = usePrefersCoarsePointer();
  const { trimmed, canSend, placeholder, hint, sendLabel, sendText } = composerViewState({
    value,
    sending,
    running,
    researching,
    needsResume,
    approvalCount,
    modelConfigured,
    inputDisabled,
    disabledReason,
    coarsePointer,
  });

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
              className="text-fg-subtle flex min-w-0 items-center gap-2 text-xs"
            >
              {modelControl ? <span className="min-w-0 shrink-0">{modelControl}</span> : null}
              {contextControl ? <span className="shrink-0">{contextControl}</span> : null}
              <span className="truncate">{hint}</span>
            </div>
            <div className="flex shrink-0 items-center gap-1.5">
              <Button
                type="submit"
                variant="primary"
                size="sm"
                disabled={!canSend}
                className="send-button min-w-[64px]"
                aria-label={sendLabel}
              >
                {sending ? (
                  <Spinner />
                ) : running ? (
                  <CornerDownLeft aria-hidden="true" className="size-3.5" />
                ) : (
                  <ArrowUp aria-hidden="true" className="size-3.5" />
                )}
                {sendText}
              </Button>
            </div>
          </div>
        </form>
      </div>
    </div>
  );
}
