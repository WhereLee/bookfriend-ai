import { Children, isValidElement, memo, type ReactNode } from "react";
import { ExternalLink, Image as ImageIcon } from "lucide-react";
import ReactMarkdown, { type Components, type UrlTransform } from "react-markdown";
import rehypeHighlight from "rehype-highlight";
import remarkGfm from "remark-gfm";

import { CITATION_MARKER, normalizeCitationSyntax, parseCitationHref } from "@/lib/citations";
import { cn } from "@/lib/cn";
import { normalizeCjkBold } from "@/lib/markdown";

import { CitationLink } from "./CitationLink";
import { CodeBlock } from "./CodeBlock";

const ALLOWED_PROTOCOL = /^(https?:|mailto:|tel:)/i;

function safeUrl(value: string): string | null {
  const trimmed = value.trim();
  if (!trimmed) return null;
  if (trimmed.startsWith("#")) return trimmed;
  if (parseCitationHref(trimmed)) return trimmed;
  if (!ALLOWED_PROTOCOL.test(trimmed)) return null;
  return trimmed;
}

const urlTransform: UrlTransform = (url) => {
  const safe = safeUrl(url);
  if (safe) return safe;
  if (url.startsWith("#")) return url;
  return "";
};

function extractText(node: ReactNode): string {
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(extractText).join("");
  if (isValidElement<{ children?: ReactNode }>(node)) {
    return extractText(node.props.children);
  }
  return "";
}

const components: Components = {
  pre({ children }) {
    const child = Children.toArray(children)[0];
    if (isValidElement<{ className?: string; children?: ReactNode }>(child)) {
      const className = child.props.className ?? "";
      const language = /language-([\w-]+)/.exec(className)?.[1];
      const code = extractText(child.props.children).replace(/\n$/, "");
      return (
        <CodeBlock language={language} code={code}>
          {child.props.children}
        </CodeBlock>
      );
    }
    return <pre>{children}</pre>;
  },
  code({ className, children }) {
    if (/language-[\w-]+/.test(className ?? "")) {
      return <code className={className}>{children}</code>;
    }
    return <code className="md-inline-code">{children}</code>;
  },
  a({ href, children, title }) {
    const citation = href ? parseCitationHref(href) : null;
    if (citation) {
      const marker = extractText(children) === CITATION_MARKER;
      return (
        <CitationLink href={href as string} marker={marker}>
          {children}
        </CitationLink>
      );
    }
    const safe = href ? safeUrl(href) : null;
    if (!safe) return <span>{children}</span>;
    const external = !safe.startsWith("#");
    return (
      <a
        href={safe}
        title={title}
        className="md-link"
        {...(external ? { target: "_blank", rel: "noopener noreferrer" } : {})}
      >
        {children}
        {external ? (
          <ExternalLink
            aria-hidden="true"
            className="ml-0.5 inline size-3 align-[-0.1em] opacity-60"
          />
        ) : null}
      </a>
    );
  },
  img({ src, alt, title }) {
    const source = typeof src === "string" ? safeUrl(src) : null;
    const label = alt?.trim() || "图片";
    if (!source) {
      return <span className="md-image-fallback">{label}</span>;
    }
    return (
      <a
        href={source}
        title={title}
        target="_blank"
        rel="noopener noreferrer"
        className="md-image-link"
      >
        <ImageIcon aria-hidden="true" className="size-3.5 shrink-0" />
        <span>图片：{label}</span>
      </a>
    );
  },
  table({ children }) {
    return (
      <div className="md-table-wrap">
        <table>{children}</table>
      </div>
    );
  },
};

export interface MarkdownProps {
  content: string;
  className?: string;
}

export const Markdown = memo(function Markdown({ content, className }: MarkdownProps) {
  if (!content) return null;
  return (
    <div className={cn("markdown", className)}>
      <ReactMarkdown
        remarkPlugins={[remarkGfm]}
        rehypePlugins={[[rehypeHighlight, { detect: false, ignoreMissing: true }]]}
        urlTransform={urlTransform}
        skipHtml
        components={components}
      >
        {normalizeCjkBold(normalizeCitationSyntax(content))}
      </ReactMarkdown>
    </div>
  );
});
