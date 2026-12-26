const FENCE_RE = /^\s*(```|~~~)/;
const INLINE_CODE_SPLIT_RE = /(`+[^`]*?`+)/g;
const CJK_CLOSING_BOLD_RE = /(\*\*[^*\n]*?\p{P})\*\*(?=[^\s*\p{P}])/gu;

function repairSegment(segment: string): string {
  return segment.replace(CJK_CLOSING_BOLD_RE, "$1**&#8203;");
}

/**
 * CommonMark requires a closing `**` after CJK punctuation to be followed by
 * whitespace/punctuation; models often write `**中文。**下一句`. Insert a
 * zero-width-space entity in that case so the bold renders instead of leaking
 * raw asterisks. Code spans and fences are left untouched.
 */
export function normalizeCjkBold(content: string): string {
  if (!content.includes("**")) return content;
  let inFence = false;
  return content
    .split("\n")
    .map((line) => {
      if (FENCE_RE.test(line)) {
        inFence = !inFence;
        return line;
      }
      if (inFence) return line;
      const parts = line.split(INLINE_CODE_SPLIT_RE);
      return parts.map((part, index) => (index % 2 === 0 ? repairSegment(part) : part)).join("");
    })
    .join("\n");
}
