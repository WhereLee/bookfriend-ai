import { ExternalLink } from "lucide-react";

import type {
  ContentBlock,
  FileDiff,
  ToolCallView,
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

export function callViewCopyText(callView: ToolCallView | null | undefined, args: unknown): string {
  if (callView?.raw_input !== undefined && callView.raw_input !== null) {
    return typeof callView.raw_input === "string"
      ? callView.raw_input
      : prettyJson(callView.raw_input);
  }
  if (callView?.description) return callView.description;
  if (callView?.diffs?.length) return diffCopyText(callView.diffs);
  const content = blocksText(callView?.content);
  if (content) return content;
  return typeof args === "string" ? args : prettyJson(args);
}

export function resultViewCopyText(
  presentation: ToolPresentation,
  resultView: ToolResultView | null | undefined,
): string {
  if (presentation.resultText) return presentation.resultText;
  if (resultView) {
    if (resultView.output) return resultView.output;
    if (resultView.card === "diff" && resultView.diffs?.length) {
      return diffCopyText(resultView.diffs);
    }
    if (resultView.card === "read") {
      return (resultView.lines ?? [])
        .map((line) => `${line.number ?? ""}  ${line.text ?? ""}`)
        .join("\n");
    }
    if (resultView.card === "search") {
      if (resultView.shape === "matches") {
        return (resultView.matches ?? [])
          .map((group) =>
            [
              group.path ?? "",
              ...(group.matches ?? []).map(
                (match) => `${match.line_number ?? "?"}: ${match.line ?? ""}`,
              ),
            ].join("\n"),
          )
          .join("\n\n");
      }
      return (resultView.paths ?? []).join("\n");
    }
    const content = blocksText(resultView.content);
    if (content) return content;
  }
  if (presentation.error) {
    if (typeof presentation.error === "string") return presentation.error;
    return presentation.error.message ?? "";
  }
  return "";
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
            className="border-line bg-surface-strong text-fg-muted rounded-md border px-1.5 py-0.5 font-mono text-[11px]"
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
  if (callView.card === "diff") {
    return (
      <>
        <DiffList diffs={callView.diffs} />
        <ToolLocations locations={callView.locations} />
      </>
    );
  }
  if (callView.card === "terminal") {
    return (
      <>
        {callView.description ? <pre className="tool-pre">{callView.description}</pre> : null}
        {callView.cwd ? (
          <div className="text-fg-subtle mt-1.5 font-mono text-[11px]">cwd: {callView.cwd}</div>
        ) : null}
      </>
    );
  }
  const raw =
    callView.raw_input !== undefined && callView.raw_input !== null
      ? typeof callView.raw_input === "string"
        ? callView.raw_input
        : prettyJson(callView.raw_input)
      : "";
  return (
    <>
      {raw ? <pre className="tool-pre">{raw}</pre> : null}
      <TextContent content={callView.content} />
      <ToolLocations locations={callView.locations} />
    </>
  );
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
              {(group.matches ?? [])
                .map((match) => `${match.line_number ?? "?"}: ${match.line ?? ""}`)
                .join("\n")}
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

export function ResultViewBody({ view }: { view: ToolResultView }) {
  if (view.card === "diff") {
    return (
      <>
        <DiffList diffs={view.diffs} />
        <ToolLocations locations={view.locations} />
      </>
    );
  }
  if (view.card === "terminal") {
    const meta: string[] = [];
    if (view.exit_code !== null && view.exit_code !== undefined) {
      meta.push(`exit ${view.exit_code}`);
    }
    if (view.signal) meta.push(`signal ${view.signal}`);
    return (
      <>
        {view.output ? <pre className="tool-pre">{view.output}</pre> : null}
        {meta.length ? (
          <div className="text-fg-subtle mt-1.5 font-mono text-[11px]">{meta.join(" · ")}</div>
        ) : null}
      </>
    );
  }
  if (view.card === "search") return <SearchResultBody view={view} />;
  if (view.card === "read") {
    return (
      <>
        {view.path ? (
          <div className="text-fg-subtle mb-1.5 font-mono text-[11px]">{view.path}</div>
        ) : null}
        <ReadLines lines={view.lines} />
      </>
    );
  }
  if (view.card === "web") {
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
  return (
    <>
      <TextContent content={view.content} />
      <ToolLocations locations={view.locations} />
    </>
  );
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
        <span className="border-danger/25 bg-surface-strong text-danger mt-1.5 inline-flex rounded-full border px-2 py-0.5 font-mono text-[10px]">
          {record.code}
        </span>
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
    <div className="border-warning/25 bg-warning-soft text-warning mt-2 flex flex-wrap items-center gap-x-2 gap-y-1 rounded-lg border px-2.5 py-1.5 text-[11px]">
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
