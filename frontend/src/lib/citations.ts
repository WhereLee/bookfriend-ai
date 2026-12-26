export interface CitationRef {
  seq: number;
  startLine: number;
  endLine: number;
}

export const CITATION_MARKER = "\u200b";

const CITATION_HREF_RE = /^cite:(\d+):(\d+)(?:-(\d+))?$/;
const CITATION_LINK_RE = /\[((?:\\.|[^\]\\])*)\]\(cite:(\d+):(\d+)(?:-(\d+))?\)/g;
const RAW_CITATION_RE = /\[cite:(\d+):(\d+)(?:-(\d+))?\]/g;
const RAW_BRACKET_CITATION_RE = /\[cite:(\d+):(\d+)(?:-(\d+))?\](?!\()/g;
const NUMERIC_CITATION_LABEL_RE = /^\d+:\d+(?:[-–]\d+)?$/;
const PARENTHESIZED_CITATION_LINK_RE =
  /[（(][ \t]*\[((?:\\.|[^\]\\\n])*)\]\((cite:\d+:\d+(?:-\d+)?)\)[ \t]*[）)]/g;
const PARENTHESIZED_RAW_CITATION_RE = /[（(][ \t]*\[cite:(\d+):(\d+)(?:-(\d+))?\][ \t]*[）)]/g;
const PARENTHESIZED_MARKER_RE = /[（(][ \t]*\[\u200b\]\((cite:\d+:\d+(?:-\d+)?)\)[ \t]*[）)]/g;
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

function plainCitationLabel(label: string): string {
  return label.replace(/\\([\\[\]])/g, "$1");
}

function isPlaceholderCitationLabel(label: string): boolean {
  const plain = plainCitationLabel(label).trim();
  return NUMERIC_CITATION_LABEL_RE.test(plain);
}

function isHiddenCitationLabel(label: string): boolean {
  return plainCitationLabel(label).trim() === CITATION_MARKER || isPlaceholderCitationLabel(label);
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
      const rawMarkers = line.replace(
        RAW_BRACKET_CITATION_RE,
        (full, seq: string, start: string, end?: string) => {
          const reference = parseCitationHref(`cite:${seq}:${start}${end ? `-${end}` : ""}`);
          return reference
            ? `[${CITATION_MARKER}](cite:${seq}:${start}${end ? `-${end}` : ""})`
            : full;
        },
      );
      const normalized = rawMarkers
        .replace(
          CITATION_LINK_RE,
          (full, label: string, seq: string, start: string, end?: string) => {
            if (!isPlaceholderCitationLabel(label)) return full;
            const href = `cite:${seq}:${start}${end ? `-${end}` : ""}`;
            return parseCitationHref(href) ? `[${CITATION_MARKER}](${href})` : full;
          },
        )
        .replace(PARENTHESIZED_MARKER_RE, (_full, href: string) => `[${CITATION_MARKER}](${href})`);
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
  if (!text || !text.includes("cite:")) return text;
  return text
    .replace(PARENTHESIZED_CITATION_LINK_RE, (full, label: string, href: string) => {
      if (!isHiddenCitationLabel(label)) return full;
      const reference = parseCitationHref(href);
      return reference ? `（${formatLabel(reference)}）` : full;
    })
    .replace(
      PARENTHESIZED_RAW_CITATION_RE,
      (full, seqText: string, startText: string, endText?: string) => {
        const reference = parseCitationHref(
          `cite:${seqText}:${startText}${endText ? `-${endText}` : ""}`,
        );
        return reference ? `（${formatLabel(reference)}）` : full;
      },
    )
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
        if (!plainCitationLabel(label) || isHiddenCitationLabel(label)) {
          return `（${formatted}）`;
        }
        return `${plainCitationLabel(label)}（${formatted}）`;
      },
    );
}

export function stripCitationLinks(text: string): string {
  if (!text || !text.includes("cite:")) return text;
  return text
    .replace(PARENTHESIZED_CITATION_LINK_RE, (full, label: string, href: string) => {
      if (!isHiddenCitationLabel(label)) return full;
      return parseCitationHref(href) ? "" : full;
    })
    .replace(
      PARENTHESIZED_RAW_CITATION_RE,
      (full, seqText: string, startText: string, endText?: string) => {
        const reference = parseCitationHref(
          `cite:${seqText}:${startText}${endText ? `-${endText}` : ""}`,
        );
        return reference ? "" : full;
      },
    )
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
        if (!reference) return full;
        return isHiddenCitationLabel(label) ? "" : plainCitationLabel(label);
      },
    );
}
