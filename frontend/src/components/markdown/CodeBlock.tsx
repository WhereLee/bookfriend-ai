import { useEffect, useRef, useState, type ReactNode } from "react";
import { Check, Copy } from "lucide-react";

import { copyText } from "@/lib/clipboard";
import { cn } from "@/lib/cn";

export function CodeBlock({
  language,
  code,
  children,
  className,
}: {
  language?: string;
  code: string;
  children?: ReactNode;
  className?: string;
}) {
  const [copied, setCopied] = useState(false);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    return () => {
      if (timer.current) clearTimeout(timer.current);
    };
  }, []);

  async function handleCopy() {
    const ok = await copyText(code);
    if (!ok) return;
    setCopied(true);
    if (timer.current) clearTimeout(timer.current);
    timer.current = setTimeout(() => setCopied(false), 1800);
  }

  const languageLabel = language ? language.toLowerCase() : "code";

  return (
    <div className={cn("code-block not-prose", className)}>
      <div className="code-block-head">
        <span className="code-block-lang">{languageLabel}</span>
        <button
          type="button"
          onClick={handleCopy}
          aria-label={copied ? "已复制代码" : "复制代码"}
          className="code-block-copy"
        >
          {copied ? (
            <Check aria-hidden="true" className="text-success size-3.5" />
          ) : (
            <Copy aria-hidden="true" className="size-3.5" />
          )}
          <span>{copied ? "已复制" : "复制"}</span>
        </button>
      </div>
      {/* eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex -- keyboard users need to focus this scrollable region */}
      <pre className="code-block-pre" tabIndex={0}>
        <code className={language ? `hljs language-${language}` : "hljs"}>{children ?? code}</code>
      </pre>
    </div>
  );
}
