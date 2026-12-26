import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { BookOpen } from "lucide-react";
import { Popover as PopoverPrimitive } from "radix-ui";

import { listNovelChapters, readNovelChapter, type NovelChapter } from "@/api/novel";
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

function hasTextSelection(): boolean {
  const selection = window.getSelection();
  return Boolean(selection && !selection.isCollapsed && selection.toString().trim());
}

function lineLabel(reference: CitationRef): string {
  if (reference.endLine > reference.startLine) {
    return `第 ${reference.startLine}–${reference.endLine} 行`;
  }
  return `第 ${reference.startLine} 行`;
}

function excerptText(lines: readonly { text: string }[] | undefined): string {
  return (lines ?? [])
    .map((entry) => entry.text.trim())
    .filter(Boolean)
    .join("\n");
}

function CitationExcerpt({ bookId, reference }: { bookId: string; reference: CitationRef }) {
  const query = useQuery({
    queryKey: [
      "novel-chapter-excerpt",
      bookId,
      reference.seq,
      reference.startLine,
      reference.endLine,
    ],
    queryFn: ({ signal }) =>
      readNovelChapter(
        bookId,
        reference.seq,
        { startLine: reference.startLine, endLine: reference.endLine },
        signal,
      ),
    staleTime: 300_000,
    retry: false,
  });

  if (query.isPending) {
    return <p className="text-fg-subtle mt-1.5 text-xs leading-5">正在读取原文…</p>;
  }
  if (query.isError) {
    return <p className="text-fg-subtle mt-1.5 text-xs leading-5">原文读取失败</p>;
  }
  const text = excerptText(query.data?.lines);
  if (!text) {
    return <p className="text-fg-subtle mt-1.5 text-xs leading-5">未读取到原文</p>;
  }
  return (
    <div
      role="group"
      aria-label="引用原文"
      className="citation-excerpt border-line text-fg-muted mt-1.5 max-h-48 overflow-y-auto rounded-sm border-t pt-1.5 text-xs leading-5 break-words whitespace-pre-wrap"
    >
      {text}
    </div>
  );
}

function NovelCitation({
  reference,
  bookId,
  bookTitle,
  chapter,
  chaptersLoaded,
  chaptersFailed,
  marker = false,
  children,
}: {
  reference: CitationRef;
  bookId: string | null;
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
      if (!hasTextSelection()) setOpen(true);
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
      {marker ? (
        <PopoverPrimitive.Trigger asChild>
          <button
            type="button"
            className={cn("citation-marker", unresolved && "citation-unresolved")}
            aria-label="引用出处"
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
            <BookOpen aria-hidden="true" className="size-3" />
          </button>
        </PopoverPrimitive.Trigger>
      ) : (
        <PopoverPrimitive.Anchor asChild>
          <span
            role="button"
            tabIndex={0}
            aria-haspopup="dialog"
            aria-expanded={open}
            className={cn("citation-link", unresolved && "citation-unresolved")}
            onPointerEnter={scheduleOpen}
            onPointerLeave={scheduleClose}
            onFocus={(event) => {
              if (event.currentTarget.matches?.(":focus-visible")) {
                cancelClose();
                setOpen(true);
              }
            }}
            onBlur={scheduleClose}
            onClick={() => {
              if (hasTextSelection()) return;
              setOpen((current) => !current);
            }}
            onKeyDown={(event) => {
              if (event.key !== "Enter" && event.key !== " ") return;
              event.preventDefault();
              setOpen((current) => !current);
            }}
          >
            {children}
          </span>
        </PopoverPrimitive.Anchor>
      )}
      <PopoverPrimitive.Portal>
        <PopoverPrimitive.Content
          side="top"
          align="center"
          sideOffset={7}
          collisionPadding={10}
          aria-label="引用出处"
          className="citation-card border-line-strong bg-surface-strong text-fg z-[70] w-[min(440px,calc(100vw-24px))] rounded-lg border px-2.5 py-1.5 text-xs leading-5 shadow-[var(--shadow-float)]"
          onOpenAutoFocus={(event) => event.preventDefault()}
          onPointerEnter={cancelClose}
          onPointerLeave={scheduleClose}
        >
          <div className="citation-card-row flex min-w-0 items-center gap-1.5 whitespace-nowrap">
            {bookTitle ? (
              <>
                <span className="text-fg-subtle min-w-0 truncate">《{bookTitle}》</span>
                <span aria-hidden="true" className="text-fg-subtle shrink-0">
                  ·
                </span>
              </>
            ) : null}
            <span
              className={cn(
                "min-w-0 truncate font-medium",
                unresolved ? "text-warning" : "text-fg",
              )}
            >
              {cardTitle}
            </span>
            <span aria-hidden="true" className="text-fg-subtle shrink-0">
              ·
            </span>
            <span className="text-fg-muted shrink-0 font-mono text-[12px]">
              {lineLabel(reference)}
            </span>
          </div>
          {bookId && chaptersLoaded && !unresolved ? (
            <CitationExcerpt bookId={bookId} reference={reference} />
          ) : null}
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
        bookId={bookId}
        bookTitle={resolvedBookTitle}
        chapter={chapterMap.get(reference.seq) ?? null}
        chaptersLoaded={chaptersLoaded}
        chaptersFailed={chaptersFailed}
        marker={marker}
      >
        {label}
      </NovelCitation>
    ),
    [bookId, resolvedBookTitle, chapterMap, chaptersLoaded, chaptersFailed],
  );

  return <CitationProvider renderer={bookId ? renderer : null}>{children}</CitationProvider>;
}
