export interface CitationRef {
  seq: number;
  startLine: number;
  endLine: number;
}

export const CITATION_MARKER = "\u200b";

const CITATION_HREF_RE = /^cite:(\d+):(\d+)(?:-(\d+))?$/;
const CITATION_LINK_RE = /\[((?:\\.|[^\]\\])*)\]\(cite:(\d+):(\d+)(?:-(\d+))?\)/g;
const RAW_CITATION_RE = /\[cite:(\d+):(\d+)(?:-(\d+))?\]/g;
const FENCE_RE = /^\s*(```|~~~)/;
const DUPLICATE_QUOTE_LINK_RE =
  /“([^”\n]{6,})”\s*\[(?:“([^”\n]{6,})”|"([^"\n]{6,})")\]\((cite:\d+:\d+(?:-\d+)?)\)/g;

function longestCommonSubstringLength(left: string, right: string): number {
  let best = 0;
  const previous = new Array<number>(right.length + 1).fill(0);
  for (let i = 1; i <= left.length; i += 1) {
    let diagonal = 0;
    for (let j = 1; j <= right.length; j += 1) {
      const saved = previous[j] ?? 0;
      if (left[i - 1] === right[j - 1]) {
        const current = diagonal + 1;
        previous[j] = current;
        if (current > best) best = current;
      } else {
        previous[j] = 0;
      }
      diagonal = saved;
    }
  }
  return best;
}

function collapseDuplicateCitationQuotes(line: string): string {
  return line.replace(
    DUPLICATE_QUOTE_LINK_RE,
    (
      full,
      first: string,
      secondQuoted: string | undefined,
      secondPlain: string | undefined,
      href: string,
    ) => {
      const second = secondQuoted ?? secondPlain ?? "";
      const common = longestCommonSubstringLength(first, second);
      const shorter = Math.min(first.length, second.length);
      if (common < 8 || shorter === 0 || common / shorter < 0.6) return full;
      return `[“${first}”](${href})`;
    },
  );
}

function positiveInt(value: string): number | null {
  const parsed = Number(value);
  return Number.isSafeInteger(parsed) && parsed > 0 ? parsed : null;
}

export function parseCitationHref(href: string | null | undefined): CitationRef | null {
  if (!href) return null;
  const match = CITATION_HREF_RE.exec(href.trim());
  if (!match) return null;
  const seq = positiveInt(match[1] ?? "");
  const startLine = positiveInt(match[2] ?? "");
  const endLine = match[3] ? positiveInt(match[3]) : startLine;
  if (seq === null || startLine === null || endLine === null || endLine < startLine) {
    return null;
  }
  return { seq, startLine, endLine };
}

export function formatCitationHref(reference: CitationRef): string {
  const range =
    reference.endLine > reference.startLine
      ? `${reference.startLine}-${reference.endLine}`
      : String(reference.startLine);
  return `cite:${reference.seq}:${range}`;
}

export function normalizeCitationSyntax(content: string): string {
  if (!content.includes("cite:")) return content;
  let inFence = false;
  return content
    .split("\n")
    .map((line) => {
      if (FENCE_RE.test(line)) {
        inFence = !inFence;
        return line;
      }
      if (inFence) return line;
      const normalized = line.replace(
        /\[cite:(\d+):(\d+)(?:-(\d+))?\](?!\()/g,
        (full, seq: string, start: string, end?: string) => {
          const reference = parseCitationHref(`cite:${seq}:${start}${end ? `-${end}` : ""}`);
          return reference
            ? `[${CITATION_MARKER}](cite:${seq}:${start}${end ? `-${end}` : ""})`
            : full;
        },
      );
      return collapseDuplicateCitationQuotes(normalized);
    })
    .join("\n");
}

export function fallbackCitationLabel(reference: CitationRef): string {
  const lines =
    reference.endLine > reference.startLine
      ? `第 ${reference.startLine}–${reference.endLine} 行`
      : `第 ${reference.startLine} 行`;
  return `第 ${reference.seq} 节 · ${lines}`;
}

export function formatCitationLinks(
  text: string,
  formatLabel: (reference: CitationRef) => string = fallbackCitationLabel,
): string {
  if (!text) return text;
  return text
    .replace(RAW_CITATION_RE, (full, seqText: string, startText: string, endText?: string) => {
      const reference = parseCitationHref(
        `cite:${seqText}:${startText}${endText ? `-${endText}` : ""}`,
      );
      return reference ? `（${formatLabel(reference)}）` : full;
    })
    .replace(
      CITATION_LINK_RE,
      (full, label: string, seqText: string, startText: string, endText?: string) => {
        const reference = parseCitationHref(
          `cite:${seqText}:${startText}${endText ? `-${endText}` : ""}`,
        );
        if (!reference) return full;
        const formatted = formatLabel(reference);
        const plain = label.replace(/\\([\\[\]])/g, "$1");
        if (!plain || plain === CITATION_MARKER) return `（${formatted}）`;
        return `${plain}（${formatted}）`;
      },
    );
}

export function stripCitationLinks(text: string): string {
  if (!text) return text;
  return text
    .replace(RAW_CITATION_RE, (full, seqText: string, startText: string, endText?: string) => {
      const reference = parseCitationHref(
        `cite:${seqText}:${startText}${endText ? `-${endText}` : ""}`,
      );
      return reference ? "" : full;
    })
    .replace(
      CITATION_LINK_RE,
      (full, label: string, seqText: string, startText: string, endText?: string) => {
        const reference = parseCitationHref(
          `cite:${seqText}:${startText}${endText ? `-${endText}` : ""}`,
        );
        return reference ? label.replace(/\\([\\[\]])/g, "$1") : full;
      },
    );
}
