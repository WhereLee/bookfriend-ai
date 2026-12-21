import { useRef, type KeyboardEvent } from "react";

import type { NovelSessionMode } from "@/api/novel";
import { cn } from "@/lib/cn";
import { NOVEL_MODE_OPTIONS } from "./novelConfig";

export interface NovelModeSelectorProps {
  mode: NovelSessionMode;
  onChange: (mode: NovelSessionMode) => void;
}

export function NovelModeSelector({ mode, onChange }: NovelModeSelectorProps) {
  const optionRefs = useRef<Array<HTMLButtonElement | null>>([]);
  const activeOption = NOVEL_MODE_OPTIONS.find((option) => option.value === mode);
  const hint = activeOption?.hint ?? NOVEL_MODE_OPTIONS[0]?.hint;

  function selectAndFocus(index: number) {
    const next = NOVEL_MODE_OPTIONS[index];
    if (!next) return;
    onChange(next.value);
    optionRefs.current[index]?.focus();
  }

  function handleKeyDown(event: KeyboardEvent<HTMLButtonElement>, index: number) {
    const count = NOVEL_MODE_OPTIONS.length;
    let nextIndex: number | null = null;
    if (event.key === "ArrowRight" || event.key === "ArrowDown") {
      nextIndex = (index + 1) % count;
    } else if (event.key === "ArrowLeft" || event.key === "ArrowUp") {
      nextIndex = (index - 1 + count) % count;
    } else if (event.key === "Home") {
      nextIndex = 0;
    } else if (event.key === "End") {
      nextIndex = count - 1;
    }
    if (nextIndex === null) return;
    event.preventDefault();
    selectAndFocus(nextIndex);
  }

  return (
    <div data-testid="mode-selector">
      <div
        role="radiogroup"
        aria-label="讨论模式"
        className="border-line inline-flex rounded-md border p-0.5"
      >
        {NOVEL_MODE_OPTIONS.map((option, index) => {
          const active = option.value === mode;
          return (
            <button
              key={option.value}
              ref={(element) => {
                optionRefs.current[index] = element;
              }}
              type="button"
              role="radio"
              aria-checked={active}
              data-mode={option.value}
              tabIndex={active ? 0 : -1}
              onClick={() => onChange(option.value)}
              onKeyDown={(event) => handleKeyDown(event, index)}
              className={cn(
                "focus-visible:ring-accent rounded px-2.5 py-1 text-xs transition-colors focus-visible:ring-2 focus-visible:outline-none",
                active
                  ? "bg-surface-strong text-fg font-medium"
                  : "text-fg-muted hover:bg-surface hover:text-fg",
              )}
            >
              {option.label}
              <span className="text-fg-subtle ml-1.5 font-normal">{option.summary}</span>
            </button>
          );
        })}
      </div>
      <p className="text-fg-subtle mt-2 text-xs leading-5">{hint}</p>
    </div>
  );
}
