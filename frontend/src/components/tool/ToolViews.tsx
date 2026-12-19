import type { ReactNode } from "react";
import { ExternalLink } from "lucide-react";

import type {
  ContentBlock,
  FileDiff,
  SearchMatch,
  SearchMatchGroup,
  ToolCallView,
  ToolCardKind,
  ToolLocation,
  ToolPresentation,
  ToolResultView,
} from "@/api/types";
import { CopyButton } from "@/components/ui/CopyButton";
import { prettyJson } from "@/lib/json";
import { blocksText } from "@/lib/messages";

const VALID_WEB_PROTOCOL = /^https?:\/\//i;

export function safeExternalUrl(value: string | undefined | null): string | null {
  if (typeof value !== "string") return null;
  const trimmed = value.trim();
  if (!trimmed) return null;
  return VALID_WEB_PROTOCOL.test(trimmed) ? trimmed : null;
}

type CallCopyText = (callView: ToolCallView | null | undefined, args: unknown) => string;
type ResultCopyText = (
  presentation: ToolPresentation,
  resultView: ToolResultView | null | undefined,
) => string;

function rawInputText(value: unknown): string {
  return typeof value === "string" ? value : prettyJson(value);
}

function callCopyText(callView: ToolCallView | null | undefined, args: unknown): string {
  if (callView?.raw_input !== undefined && callView.raw_input !== null) {
    return rawInputText(callView.raw_input);
  }
  if (callView?.description) return callView.description;
  if (callView?.diffs?.length) return diffCopyText(callView.diffs);
  const content = blocksText(callView?.content);
  if (content) return content;
  return typeof args === "string" ? args : prettyJson(args);
}

function resultPrefixCopyText(
  presentation: ToolPresentation,
  resultView: ToolResultView | null | undefined,
): string | null {
  if (presentation.resultText) return presentation.resultText;
  if (resultView?.output) return resultView.output;
  return null;
}

function resultErrorCopyText(presentation: ToolPresentation): string {
  if (!presentation.error) return "";
  if (typeof presentation.error === "string") return presentation.error;
  return presentation.error.message ?? "";
}

function resultContentCopyText(presentation: ToolPresentation, view: ToolResultView): string {
  const content = blocksText(view.content);
  if (content) return content;
  return resultErrorCopyText(presentation);
}

// Result adapters share the presentation/resultText/output prefix; each card kind only
// supplies the body fallback used when no prefix exists.
function prefixCopyText(
  build: (presentation: ToolPresentation, resultView: ToolResultView) => string,
): ResultCopyText {
  return (presentation, resultView) => {
    const prefix = resultPrefixCopyText(presentation, resultView);
    if (prefix !== null) return prefix;
    if (!resultView) return resultErrorCopyText(presentation);
    return build(presentation, resultView);
  };
}

const genericResultCopyText: ResultCopyText = prefixCopyText((presentation, view) =>
  resultContentCopyText(presentation, view),
);

const diffResultCopyText: ResultCopyText = prefixCopyText((presentation, view) =>
  view.diffs?.length ? diffCopyText(view.diffs) : resultContentCopyText(presentation, view),
);

const readResultCopyText: ResultCopyText = prefixCopyText((_presentation, view) =>
  (view.lines ?? []).map((line) => `${line.number ?? ""}  ${line.text ?? ""}`).join("\n"),
);

function searchMatchLine(match: SearchMatch): string {
  return `${match.line_number ?? "?"}: ${match.line ?? ""}`;
}

function searchGroupLines(group: SearchMatchGroup): string[] {
  return (group.matches ?? []).map(searchMatchLine);
}

function searchCopyText(view: ToolResultView): string {
  if (view.shape === "matches") {
    return (view.matches ?? [])
      .map((group) => [group.path ?? "", ...searchGroupLines(group)].join("\n"))
      .join("\n\n");
  }
  return (view.paths ?? []).join("\n");
}

const searchResultCopyText: ResultCopyText = prefixCopyText((_presentation, view) =>
  searchCopyText(view),
);

export function callViewCopyText(callView: ToolCallView | null | undefined, args: unknown): string {
  return callViewAdapter(callView?.card).copyText(callView, args);
}

export function resultViewCopyText(
  presentation: ToolPresentation,
  resultView: ToolResultView | null | undefined,
): string {
  return resultViewAdapter(resultView?.card).copyText(presentation, resultView);
}

function diffCopyText(diffs: FileDiff[]): string {
  return diffs
    .map((diff) => {
      const old = typeof diff.old_text === "string" ? diff.old_text : "";
      const fresh = typeof diff.new_text === "string" ? diff.new_text : "";
      return [
        diff.path ?? "(unknown)",
        ...old.split("\n").map((line) => `- ${line}`),
        ...fresh.split("\n").map((line) => `+ ${line}`),
      ].join("\n");
    })
    .join("\n\n");
}

export function ToolLocations({ locations }: { locations?: ToolLocation[] }) {
  if (!Array.isArray(locations) || !locations.length) return null;
  return (
    <div className="mt-2 flex flex-wrap gap-1.5">
      {locations.map((location, index) => {
        const suffix =
          location.line !== null && location.line !== undefined ? `:${location.line}` : "";
        return (
          <span
            key={`${location.path ?? "location"}-${suffix}-${index}`}
            className="border-line bg-surface-strong text-fg-muted rounded-md border px-1.5 py-0.5 font-mono text-xs"
          >
            {location.path ?? "?"}
            {suffix}
          </span>
        );
      })}
    </div>
  );
}

export function DiffList({ diffs }: { diffs?: FileDiff[] }) {
  if (!Array.isArray(diffs) || !diffs.length) {
    return <div className="text-fg-subtle text-xs">（空变更）</div>;
  }
  return (
    <div>
      {diffs.map((diff, index) => {
        const oldText = typeof diff.old_text === "string" ? diff.old_text : "";
        const newText = typeof diff.new_text === "string" ? diff.new_text : "";
        return (
          <div key={`${diff.path ?? "diff"}-${index}`} className="diff-block">
            <div className="diff-path">{diff.path || "(unknown)"}</div>
            {oldText ? (
              <pre className="diff-old">
                {oldText
                  .split("\n")
                  .map((line) => `- ${line}`)
                  .join("\n")}
              </pre>
            ) : null}
            {newText ? (
              <pre className="diff-new">
                {newText
                  .split("\n")
                  .map((line) => `+ ${line}`)
                  .join("\n")}
              </pre>
            ) : null}
            {!oldText && !newText ? (
              <div className="text-fg-subtle px-2.5 py-2 text-xs">（空变更）</div>
            ) : null}
          </div>
        );
      })}
    </div>
  );
}

function TextContent({ content }: { content?: ContentBlock[] }) {
  const text = blocksText(content);
  if (!text) return null;
  return <pre className="tool-pre">{text}</pre>;
}

export function normalizeToolCard(card: string | null | undefined): ToolCardKind {
  switch (card) {
    case "diff":
    case "terminal":
    case "read":
    case "search":
    case "web":
    case "generic":
      return card;
    default:
      return "generic";
  }
}

interface CallViewAdapter {
  render: (callView: ToolCallView) => ReactNode;
  copyText: CallCopyText;
}

interface ResultViewAdapter {
  render: (view: ToolResultView) => ReactNode;
  copyText: ResultCopyText;
}

function renderDiffView(view: { diffs?: FileDiff[]; locations?: ToolLocation[] }): ReactNode {
  return (
    <>
      <DiffList diffs={view.diffs} />
      <ToolLocations locations={view.locations} />
    </>
  );
}

function renderCallTerminal(callView: ToolCallView): ReactNode {
  return (
    <>
      {callView.description ? <pre className="tool-pre">{callView.description}</pre> : null}
      {callView.cwd ? (
        <div className="text-fg-subtle mt-1.5 font-mono text-xs">cwd: {callView.cwd}</div>
      ) : null}
    </>
  );
}

function renderGenericView({
  rawText,
  content,
  locations,
}: {
  rawText?: string;
  content?: ContentBlock[];
  locations?: ToolLocation[];
}): ReactNode {
  return (
    <>
      {rawText ? <pre className="tool-pre">{rawText}</pre> : null}
      <TextContent content={content} />
      <ToolLocations locations={locations} />
    </>
  );
}

function renderCallGeneric(callView: ToolCallView): ReactNode {
  const rawText =
    callView.raw_input !== undefined && callView.raw_input !== null
      ? rawInputText(callView.raw_input)
      : "";
  return renderGenericView({
    rawText,
    content: callView.content,
    locations: callView.locations,
  });
}

// Call views share one card-agnostic copy chain (raw_input → description → diffs → content → args).
const CALL_VIEW_ADAPTERS: Record<ToolCardKind, CallViewAdapter> = {
  diff: { render: renderDiffView, copyText: callCopyText },
  terminal: { render: renderCallTerminal, copyText: callCopyText },
  read: { render: renderCallGeneric, copyText: callCopyText },
  search: { render: renderCallGeneric, copyText: callCopyText },
  web: { render: renderCallGeneric, copyText: callCopyText },
  generic: { render: renderCallGeneric, copyText: callCopyText },
};

export function CallViewBody({
  callView,
  args,
}: {
  callView: ToolCallView | null | undefined;
  args: unknown;
}) {
  if (!callView) {
    const raw = typeof args === "string" ? args : prettyJson(args);
    return raw ? <pre className="tool-pre">{raw}</pre> : null;
  }
  return <>{callViewAdapter(callView.card).render(callView)}</>;
}

function ReadLines({ lines }: { lines?: Array<{ number?: number | null; text?: string }> }) {
  if (!Array.isArray(lines) || !lines.length) {
    return <div className="text-fg-subtle text-xs">（空文件）</div>;
  }
  const width = Math.max(2, ...lines.map((line) => String(line.number ?? "").length));
  return (
    <pre className="tool-pre read-lines">
      {lines
        .map((line) => `${String(line.number ?? "").padStart(width, " ")}  ${line.text ?? ""}`)
        .join("\n")}
    </pre>
  );
}

function SearchResultBody({ view }: { view: ToolResultView }) {
  if (view.shape === "matches") {
    const matches = Array.isArray(view.matches) ? view.matches : [];
    if (!matches.length) return <div className="text-fg-subtle text-xs">（无匹配）</div>;
    return (
      <div className="space-y-2">
        {matches.map((group, index) => (
          <div key={`${group.path ?? "matches"}-${index}`} className="diff-block">
            <div className="diff-path">{group.path || "(unknown)"}</div>
            <pre className="tool-pre rounded-none border-0 bg-transparent">
              {searchGroupLines(group).join("\n")}
            </pre>
          </div>
        ))}
      </div>
    );
  }
  const paths = Array.isArray(view.paths) ? view.paths : [];
  if (!paths.length) return <div className="text-fg-subtle text-xs">（无路径）</div>;
  return (
    <div className="space-y-1">
      {paths.map((path, index) => (
        <div key={`${path}-${index}`} className="text-fg-muted font-mono text-xs">
          {path}
        </div>
      ))}
    </div>
  );
}

function renderResultTerminal(view: ToolResultView): ReactNode {
  const meta: string[] = [];
  if (view.exit_code !== null && view.exit_code !== undefined) {
    meta.push(`exit ${view.exit_code}`);
  }
  if (view.signal) meta.push(`signal ${view.signal}`);
  return (
    <>
      {view.output ? <pre className="tool-pre">{view.output}</pre> : null}
      {meta.length ? (
        <div className="text-fg-subtle mt-1.5 font-mono text-xs">{meta.join(" · ")}</div>
      ) : null}
    </>
  );
}

function renderResultSearch(view: ToolResultView): ReactNode {
  return <SearchResultBody view={view} />;
}

function renderResultRead(view: ToolResultView): ReactNode {
  return (
    <>
      {view.path ? (
        <div className="text-fg-subtle mb-1.5 font-mono text-xs">{view.path}</div>
      ) : null}
      <ReadLines lines={view.lines} />
    </>
  );
}

function renderResultWeb(view: ToolResultView): ReactNode {
  const safe = safeExternalUrl(view.url);
  return (
    <>
      {safe ? (
        <a
          href={safe}
          target="_blank"
          rel="noopener noreferrer"
          className="text-accent-strong mb-2 inline-flex items-center gap-1 text-xs font-medium underline underline-offset-2"
        >
          {safe}
          <ExternalLink aria-hidden="true" className="size-3" />
        </a>
      ) : view.url ? (
        <div className="text-fg-muted mb-2 font-mono text-xs">{view.url}</div>
      ) : null}
      <TextContent content={view.content} />
    </>
  );
}

function renderResultGeneric(view: ToolResultView): ReactNode {
  return renderGenericView({ content: view.content, locations: view.locations });
}

const RESULT_VIEW_ADAPTERS: Record<ToolCardKind, ResultViewAdapter> = {
  diff: { render: renderDiffView, copyText: diffResultCopyText },
  terminal: { render: renderResultTerminal, copyText: genericResultCopyText },
  read: { render: renderResultRead, copyText: readResultCopyText },
  search: { render: renderResultSearch, copyText: searchResultCopyText },
  web: { render: renderResultWeb, copyText: genericResultCopyText },
  generic: { render: renderResultGeneric, copyText: genericResultCopyText },
};

function callViewAdapter(card: string | null | undefined): CallViewAdapter {
  return CALL_VIEW_ADAPTERS[normalizeToolCard(card)];
}

function resultViewAdapter(card: string | null | undefined): ResultViewAdapter {
  return RESULT_VIEW_ADAPTERS[normalizeToolCard(card)];
}

export function ResultViewBody({ view }: { view: ToolResultView }) {
  return <>{resultViewAdapter(view.card).render(view)}</>;
}

export function ToolErrorBody({
  error,
  fallbackText,
}: {
  error: ToolPresentation["error"];
  fallbackText?: string;
}) {
  const record = typeof error === "object" && error !== null ? error : null;
  const message =
    (typeof error === "string" ? error : record?.message) || fallbackText || "工具执行失败";
  return (
    <div className="border-danger/25 bg-danger-soft rounded-lg border px-3 py-2.5">
      <pre className="tool-pre text-danger border-0 bg-transparent p-0">{message}</pre>
      {record?.code ? (
        <span className="text-danger mt-1.5 inline-flex font-mono text-xs">{record.code}</span>
      ) : null}
    </div>
  );
}

export function TruncationNotice({ presentation }: { presentation: ToolPresentation }) {
  if (!presentation.truncated) return null;
  const parts = ["输出超出内联预算，已截断"];
  if (presentation.originalTokens !== undefined) {
    parts.push(`原始约 ${presentation.originalTokens} tokens`);
  }
  if (presentation.omittedChars !== undefined) {
    parts.push(`省略 ${presentation.omittedChars} 字符`);
  }
  return (
    <div className="border-warning/25 bg-warning-soft text-warning mt-2 flex flex-wrap items-center gap-x-2 gap-y-1 rounded-lg border px-2.5 py-1.5 text-xs">
      <span>{parts.join(" · ")}</span>
      {presentation.spillPath ? (
        <span className="inline-flex min-w-0 items-center gap-1">
          <span className="text-fg-muted truncate font-mono">
            完整输出：{presentation.spillPath}
          </span>
          <CopyButton
            text={presentation.spillPath}
            label="复制完整输出路径"
            iconOnly
            className="text-warning hover:bg-warning-soft"
          />
        </span>
      ) : null}
    </div>
  );
}
