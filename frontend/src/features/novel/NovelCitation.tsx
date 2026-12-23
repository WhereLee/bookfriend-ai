import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { BookOpen } from "lucide-react";
import { Popover as PopoverPrimitive } from "radix-ui";

import { listNovelChapters, type NovelChapter } from "@/api/novel";
import { CitationProvider } from "@/components/markdown/CitationContext";
import { cn } from "@/lib/cn";
import type { CitationRef } from "@/lib/citations";

const HOVER_OPEN_DELAY_MS = 250;
const HOVER_CLOSE_DELAY_MS = 120;

function clearTimer(timer: { current: number | null }) {
  if (timer.current !== null) {
    window.clearTimeout(timer.current);
    timer.current = null;
  }
}

function lineLabel(reference: CitationRef): string {
  if (reference.endLine > reference.startLine) {
    return `第 ${reference.startLine}–${reference.endLine} 行`;
  }
  return `第 ${reference.startLine} 行`;
}

function NovelCitation({
  reference,
  bookTitle,
  chapter,
  chaptersLoaded,
  chaptersFailed,
  marker = false,
  children,
}: {
  reference: CitationRef;
  bookTitle: string | null;
  chapter: NovelChapter | null;
  chaptersLoaded: boolean;
  chaptersFailed: boolean;
  marker?: boolean;
  children: ReactNode;
}) {
  const [open, setOpen] = useState(false);
  const openTimer = useRef<number | null>(null);
  const closeTimer = useRef<number | null>(null);

  useEffect(() => {
    return () => {
      clearTimer(openTimer);
      clearTimer(closeTimer);
    };
  }, []);

  const cancelClose = useCallback(() => clearTimer(closeTimer), []);
  const scheduleOpen = useCallback(() => {
    clearTimer(closeTimer);
    if (openTimer.current !== null) return;
    openTimer.current = window.setTimeout(() => {
      openTimer.current = null;
      setOpen(true);
    }, HOVER_OPEN_DELAY_MS);
  }, []);
  const scheduleClose = useCallback(() => {
    clearTimer(openTimer);
    clearTimer(closeTimer);
    closeTimer.current = window.setTimeout(() => {
      closeTimer.current = null;
      setOpen(false);
    }, HOVER_CLOSE_DELAY_MS);
  }, []);

  const lineInvalid =
    chapter !== null &&
    (!Number.isFinite(chapter.lineCount) ||
      reference.startLine > chapter.lineCount ||
      reference.endLine > chapter.lineCount);
  const unresolved = chaptersFailed || (chaptersLoaded && (chapter === null || lineInvalid));
  const sourceTitle = chapter?.title ?? "章节信息解析中…";
  const cardTitle = unresolved ? "引用出处无法定位" : sourceTitle;

  return (
    <PopoverPrimitive.Root open={open} onOpenChange={setOpen}>
      <PopoverPrimitive.Trigger asChild>
        <button
          type="button"
          className={cn(
            marker ? "citation-marker" : "citation-link",
            unresolved && "citation-unresolved",
          )}
          aria-label={marker ? "引用出处" : undefined}
          onPointerEnter={scheduleOpen}
          onPointerLeave={scheduleClose}
          onFocus={(event) => {
            if (event.currentTarget.matches?.(":focus-visible")) {
              cancelClose();
              setOpen(true);
            }
          }}
          onBlur={scheduleClose}
        >
          {marker ? <BookOpen aria-hidden="true" className="size-3" /> : children}
        </button>
      </PopoverPrimitive.Trigger>
      <PopoverPrimitive.Portal>
        <PopoverPrimitive.Content
          side="top"
          align="center"
          sideOffset={7}
          collisionPadding={10}
          aria-label="引用出处"
          className="citation-card border-line-strong bg-surface-strong text-fg z-[70] w-max max-w-[min(420px,calc(100vw-24px))] truncate rounded-lg border px-2.5 py-1.5 text-xs leading-5 shadow-[var(--shadow-float)]"
          onOpenAutoFocus={(event) => event.preventDefault()}
          onPointerEnter={cancelClose}
          onPointerLeave={scheduleClose}
        >
          <div className="citation-card-row flex items-center gap-1.5 whitespace-nowrap">
            {bookTitle ? (
              <>
                <span className="text-fg-subtle">《{bookTitle}》</span>
                <span aria-hidden="true" className="text-fg-subtle">
                  ·
                </span>
              </>
            ) : null}
            <span className={cn("font-medium", unresolved ? "text-warning" : "text-fg")}>
              {cardTitle}
            </span>
            <span aria-hidden="true" className="text-fg-subtle">
              ·
            </span>
            <span className="text-fg-muted font-mono text-[12px]">{lineLabel(reference)}</span>
          </div>
        </PopoverPrimitive.Content>
      </PopoverPrimitive.Portal>
    </PopoverPrimitive.Root>
  );
}

export function NovelCitationProvider({
  bookId,
  bookTitle,
  children,
}: {
  bookId: string | null;
  bookTitle?: string | null;
  children: ReactNode;
}) {
  const chaptersQuery = useQuery({
    queryKey: ["novel-chapters", bookId],
    queryFn: ({ signal }) => listNovelChapters(bookId as string, signal),
    enabled: Boolean(bookId),
    staleTime: 300_000,
    retry: false,
  });
  const chapters = chaptersQuery.data?.chapters;
  const resolvedBookTitle = chaptersQuery.data?.book.title ?? bookTitle ?? null;
  const chapterMap = useMemo(() => {
    const map = new Map<number, NovelChapter>();
    for (const chapter of chapters ?? []) map.set(chapter.seq, chapter);
    return map;
  }, [chapters]);
  const chaptersLoaded = chaptersQuery.isSuccess;
  const chaptersFailed = chaptersQuery.isError;
  const renderer = useCallback(
    (reference: CitationRef, label: ReactNode, marker = false) => (
      <NovelCitation
        reference={reference}
        bookTitle={resolvedBookTitle}
        chapter={chapterMap.get(reference.seq) ?? null}
        chaptersLoaded={chaptersLoaded}
        chaptersFailed={chaptersFailed}
        marker={marker}
      >
        {label}
      </NovelCitation>
    ),
    [resolvedBookTitle, chapterMap, chaptersLoaded, chaptersFailed],
  );

  return <CitationProvider renderer={bookId ? renderer : null}>{children}</CitationProvider>;
}
