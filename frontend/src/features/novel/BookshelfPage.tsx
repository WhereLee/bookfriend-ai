import { useCallback, useRef, useState } from "react";
import {
  AlertTriangle,
  BookOpen,
  Bookmark,
  ChevronRight,
  History,
  MoreHorizontal,
  Pencil,
  Moon,
  RefreshCw,
  Sun,
  Trash2,
  Upload,
} from "lucide-react";

import {
  deleteNovelBook,
  listNovelRules,
  novelErrorMessage,
  removeNovelRule,
  type NovelBook,
  type NovelBookIssue,
  type NovelImportResult,
  type NovelRule,
  type NovelSessionSummary,
} from "@/api/novel";
import type { SessionListIssue } from "@/api/types";
import { ConfirmDialog } from "@/components/ui/AlertDialog";
import { Button } from "@/components/ui/Button";
import { Menu, MenuContent, MenuItem, MenuTrigger } from "@/components/ui/DropdownMenu";
import { IconButton } from "@/components/ui/IconButton";
import { Spinner } from "@/components/ui/Spinner";
import { useToast } from "@/components/ui/Toast";
import { formatSessionTime } from "@/lib/format";
import { formatCount } from "@/features/novel/novelUtils";
import { SessionIssuesBanner } from "@/features/sessions/SessionIssuesBanner";
import { NovelEditBookDialog } from "./NovelEditBookDialog";
import { NovelRulesDialog } from "./NovelRulesDialog";
import { NovelUploadDialog } from "./NovelUploadDialog";

export interface BookshelfPageProps {
  books: NovelBook[];
  bookErrors?: NovelBookIssue[];
  sessionErrors?: SessionListIssue[];
  loading: boolean;
  error: string | null;
  onRetry: () => void;
  onRefreshBooks: () => Promise<unknown> | void;
  onBookRemoved?: (bookId: string) => void;
  onOpenBook: (book: NovelBook) => void;
  onOpenMemory?: () => void;
  legacySessions?: NovelSessionSummary[];
  onOpenLegacySession?: (session: NovelSessionSummary) => void;
  theme: "dark" | "light";
  onToggleTheme: () => void;
}

function ShelfSkeleton() {
  return (
    <div role="status" aria-label="正在加载书架" className="space-y-2 py-2">
      {[0, 1, 2].map((index) => (
        <div key={index} className="bg-surface/60 h-14 animate-pulse rounded-md" />
      ))}
    </div>
  );
}

export function BookshelfPage({
  books,
  bookErrors = [],
  sessionErrors = [],
  loading,
  error,
  onRetry,
  onRefreshBooks,
  onBookRemoved,
  onOpenBook,
  onOpenMemory,
  legacySessions = [],
  onOpenLegacySession,
  theme,
  onToggleTheme,
}: BookshelfPageProps) {
  const { push: pushToast } = useToast();
  const [uploadOpen, setUploadOpen] = useState(false);
  const [rulesOpen, setRulesOpen] = useState(false);
  const [rules, setRules] = useState<NovelRule[]>([]);
  const [rulesLoading, setRulesLoading] = useState(false);
  const [rulesError, setRulesError] = useState<string | null>(null);
  const [ruleToRemove, setRuleToRemove] = useState<NovelRule | null>(null);
  const [ruleRemoveBusy, setRuleRemoveBusy] = useState(false);
  const [bookToRemove, setBookToRemove] = useState<NovelBook | null>(null);
  const [bookToEdit, setBookToEdit] = useState<NovelBook | null>(null);
  const [bookRemoveBusy, setBookRemoveBusy] = useState(false);
  const rulesTokenRef = useRef(0);

  const loadRules = useCallback(async () => {
    const token = ++rulesTokenRef.current;
    setRulesLoading(true);
    setRulesError(null);
    try {
      const next = await listNovelRules();
      if (token !== rulesTokenRef.current) return;
      setRules(next);
      setRulesLoading(false);
    } catch (caught) {
      if (token !== rulesTokenRef.current) return;
      setRulesLoading(false);
      setRulesError(novelErrorMessage(caught, "规则库读取失败，请重试。"));
    }
  }, []);

  const openRules = useCallback(() => {
    setRulesOpen(true);
    void loadRules();
  }, [loadRules]);

  const handleImported = useCallback(
    (result: NovelImportResult) => {
      setUploadOpen(false);
      pushToast({
        tone: "success",
        title: "已导入小说",
        message: `《${result.book.title}》共 ${result.book.chapterCount} 章。${
          result.learnedRule ? "已学习章节规则，供以后的小说使用。" : ""
        }`,
      });
      void Promise.resolve(onRefreshBooks());
    },
    [onRefreshBooks, pushToast],
  );

  const confirmRemoveRule = useCallback(async () => {
    const target = ruleToRemove;
    if (!target || ruleRemoveBusy) return;
    setRuleRemoveBusy(true);
    try {
      await removeNovelRule(target.id);
      await loadRules();
      setRuleToRemove(null);
      pushToast({
        tone: "success",
        title: "已移除规则",
        message: "以后上传的小说不再使用这条规则。",
      });
    } catch (caught) {
      setRuleToRemove(null);
      pushToast({
        tone: "error",
        title: "移除规则失败",
        message: novelErrorMessage(caught, "请稍后重试。"),
      });
    } finally {
      setRuleRemoveBusy(false);
    }
  }, [loadRules, pushToast, ruleRemoveBusy, ruleToRemove]);

  const confirmRemoveBook = useCallback(async () => {
    const target = bookToRemove;
    if (!target || bookRemoveBusy) return;
    setBookRemoveBusy(true);
    let removedTitle = target.title;
    try {
      const result = await deleteNovelBook(target.id);
      removedTitle = result?.removed?.title || target.title;
    } catch (caught) {
      setBookRemoveBusy(false);
      setBookToRemove(null);
      pushToast({
        tone: "error",
        title: "移除小说失败",
        message: novelErrorMessage(caught, "请稍后重试。"),
      });
      return;
    }
    onBookRemoved?.(target.id);
    setBookRemoveBusy(false);
    setBookToRemove(null);
    pushToast({
      tone: "success",
      title: "已移除小说",
      message: `《${removedTitle}》已从本机删除。`,
    });
    try {
      await Promise.resolve(onRefreshBooks());
    } catch {
      // Deletion already succeeded and the book is gone from the cached shelf; a failed
      // refresh must not bring the removed row back or retract the success toast.
    }
  }, [bookRemoveBusy, bookToRemove, onBookRemoved, onRefreshBooks, pushToast]);

  return (
    <div className="bg-canvas text-fg flex min-h-dvh flex-col">
      <a
        href="#bookshelf-main"
        onClick={(event) => {
          event.preventDefault();
          const main = document.getElementById("bookshelf-main");
          main?.focus();
          main?.scrollIntoView({ block: "start" });
        }}
        className="focus:bg-accent focus:text-accent-fg sr-only focus:not-sr-only focus:fixed focus:top-4 focus:left-4 focus:z-[100] focus:rounded-lg focus:px-3 focus:py-2 focus:text-[13px] focus:font-medium"
      >
        跳到书架内容
      </a>
      <header className="border-line border-b">
        <div className="mx-auto flex min-h-[56px] w-full max-w-[920px] items-center gap-1.5 px-4 py-2 sm:gap-2 sm:px-8">
          <div className="flex min-w-0 flex-1 items-center gap-2 px-1">
            <BookOpen aria-hidden="true" className="text-fg-muted size-4 shrink-0" />
            <h1 className="text-fg truncate text-[14px] font-semibold tracking-[-0.01em]">书友</h1>
            <span className="text-fg-subtle hidden text-xs sm:inline">书架</span>
          </div>
          {onOpenMemory ? (
            <Button variant="ghost" size="sm" onClick={onOpenMemory}>
              <History aria-hidden="true" className="size-3.5" />
              记忆
            </Button>
          ) : null}
          <Button variant="ghost" size="sm" onClick={openRules}>
            <Bookmark aria-hidden="true" className="size-3.5" />
            规则库
          </Button>
          <Button variant="primary" size="sm" onClick={() => setUploadOpen(true)}>
            <Upload aria-hidden="true" className="size-3.5" />
            上传小说
          </Button>
          <IconButton
            label={theme === "dark" ? "切换到浅色主题" : "切换到深色主题"}
            tooltip={theme === "dark" ? "切换到浅色主题" : "切换到深色主题"}
            size="icon-sm"
            variant="ghost"
            onClick={onToggleTheme}
          >
            {theme === "dark" ? (
              <Sun aria-hidden="true" className="size-4" />
            ) : (
              <Moon aria-hidden="true" className="size-4" />
            )}
          </IconButton>
        </div>
      </header>

      <main
        id="bookshelf-main"
        tabIndex={-1}
        className="bg-canvas mx-auto flex w-full max-w-[920px] min-w-0 flex-1 flex-col px-4 py-7 focus:outline-none sm:px-8 sm:py-10"
      >
        {bookErrors.length > 0 ? (
          <section
            role="status"
            aria-label={`部分小说无法显示（${bookErrors.length} 本）`}
            className="border-warning/25 bg-warning-soft mb-6 rounded-lg border px-3 py-2.5"
          >
            <div className="flex items-start gap-2">
              <AlertTriangle aria-hidden="true" className="text-warning mt-0.5 size-4 shrink-0" />
              <div className="min-w-0 flex-1">
                <h2 className="text-fg text-[13px] font-semibold">
                  部分小说无法显示（{bookErrors.length} 本）
                </h2>
                <p className="text-fg-muted mt-1 text-xs leading-5">
                  损坏的条目已跳过，不影响其他小说的阅读、导入或移除。
                </p>
                <ul className="text-fg-muted mt-1.5 list-disc space-y-0.5 pl-4 text-xs leading-5">
                  {bookErrors.map((issue, index) => (
                    <li key={`${issue.id}-${index}`} className="break-words">
                      {issue.message}
                    </li>
                  ))}
                </ul>
              </div>
            </div>
          </section>
        ) : null}

        <SessionIssuesBanner issues={sessionErrors} className="mb-6" />

        {loading && books.length === 0 ? (
          <ShelfSkeleton />
        ) : error && books.length === 0 ? (
          <div role="alert" className="max-w-[420px]">
            <div className="flex items-start gap-2">
              <AlertTriangle aria-hidden="true" className="text-danger mt-0.5 size-4 shrink-0" />
              <div className="min-w-0">
                <h2 className="text-fg text-[15px] font-semibold">书架加载失败</h2>
                <p className="text-fg-muted mt-1.5 text-xs leading-5 break-words">{error}</p>
              </div>
            </div>
            <Button variant="outline" size="sm" onClick={onRetry} className="mt-3">
              <RefreshCw aria-hidden="true" className="size-3.5" />
              重试
            </Button>
          </div>
        ) : books.length === 0 ? (
          <div className="max-w-[520px]">
            <h2 className="text-fg text-[17px] font-semibold tracking-[-0.01em]">还没有小说</h2>
            <p className="text-fg-muted mt-2 text-[13px] leading-6">
              上传一本 TXT
              小说，识别章节后就可以和书友讨论。章节由内置规则识别；识别不了时会请你给出第一章标题的写法，学到的规则会用于以后的小说。
            </p>
            <Button
              variant="primary"
              size="lg"
              onClick={() => setUploadOpen(true)}
              className="mt-5"
            >
              <Upload aria-hidden="true" className="size-4" />
              上传小说
            </Button>
          </div>
        ) : (
          <section aria-labelledby="shelf-heading">
            <div className="flex items-baseline justify-between gap-2 pb-2">
              <h2 id="shelf-heading" className="text-fg text-[13px] font-semibold">
                书架
              </h2>
            </div>
            <ul className="border-line divide-line divide-y border-y">
              {books.map((book) => (
                <li key={book.id} className="relative">
                  <button
                    type="button"
                    onClick={() => onOpenBook(book)}
                    aria-label={`打开《${book.title}》`}
                    className="group focus-visible:ring-accent hover:bg-surface/60 flex w-full items-center gap-3 px-1.5 py-3.5 pr-12 text-left transition-colors focus-visible:ring-2 focus-visible:outline-none sm:px-2.5 sm:pr-12"
                  >
                    <BookOpen
                      aria-hidden="true"
                      className="text-fg-subtle group-hover:text-fg-muted size-4 shrink-0"
                    />
                    <span className="min-w-0 flex-1">
                      <span className="text-fg block truncate text-[13.5px] font-medium">
                        {book.title}
                      </span>
                      <span className="text-fg-subtle mt-0.5 block truncate text-xs">
                        {book.author ? `${book.author} · ` : ""}
                        {book.chapterCount} 章 · {formatCount(book.charCount)}
                      </span>
                    </span>
                  </button>
                  <div className="absolute top-1/2 right-1.5 -translate-y-1/2">
                    <Menu>
                      <MenuTrigger asChild>
                        <IconButton
                          label={`小说操作：${book.title}`}
                          tooltip="小说操作"
                          size="icon-sm"
                          variant="ghost"
                          className="text-fg-subtle hover:text-fg"
                        >
                          <MoreHorizontal aria-hidden="true" className="size-4" />
                        </IconButton>
                      </MenuTrigger>
                      <MenuContent>
                        <MenuItem
                          icon={<Pencil aria-hidden="true" className="size-3.5" />}
                          onSelect={() => setBookToEdit(book)}
                        >
                          编辑书名和作者
                        </MenuItem>
                        <MenuItem
                          icon={<Trash2 aria-hidden="true" className="size-3.5" />}
                          danger
                          onSelect={() => setBookToRemove(book)}
                        >
                          移除小说
                        </MenuItem>
                      </MenuContent>
                    </Menu>
                  </div>
                </li>
              ))}
            </ul>
            {loading ? (
              <div role="status" className="text-fg-subtle mt-3 flex items-center gap-2 text-xs">
                <Spinner className="size-3" />
                正在刷新书架…
              </div>
            ) : null}
          </section>
        )}

        {legacySessions.length > 0 ? (
          <section aria-labelledby="legacy-sessions-heading" className="mt-9 max-w-[720px]">
            <div className="flex items-baseline justify-between gap-2 pb-2">
              <h2 id="legacy-sessions-heading" className="text-fg text-[13px] font-semibold">
                旧会话
              </h2>
              <span className="text-fg-subtle text-xs">只读浏览</span>
            </div>
            <p className="text-fg-subtle pb-2 text-xs leading-5">
              这些会话没有可用的关联小说，可查看历史记录或删除，不会继续发送消息。
            </p>
            <ul className="border-line divide-line divide-y border-y">
              {legacySessions.map((session) => (
                <li key={session.id}>
                  <button
                    type="button"
                    onClick={() => onOpenLegacySession?.(session)}
                    aria-label={`打开旧会话：${session.title || "新对话"}`}
                    className="group focus-visible:ring-accent hover:bg-surface/60 flex w-full items-center gap-3 px-1.5 py-3.5 text-left transition-colors focus-visible:ring-2 focus-visible:outline-none sm:px-2.5"
                  >
                    <History
                      aria-hidden="true"
                      className="text-fg-subtle group-hover:text-fg-muted size-4 shrink-0"
                    />
                    <span className="min-w-0 flex-1">
                      <span className="text-fg block truncate text-[13.5px] font-medium">
                        {session.title || "新对话"}
                      </span>
                      <span className="text-fg-subtle mt-0.5 block truncate text-xs">
                        仅查看历史 · {formatSessionTime(session.updatedAt)}
                      </span>
                    </span>
                    <ChevronRight
                      aria-hidden="true"
                      className="text-fg-subtle size-4 shrink-0 transition-transform group-hover:translate-x-0.5"
                    />
                  </button>
                </li>
              ))}
            </ul>
          </section>
        ) : null}
      </main>

      <NovelUploadDialog
        open={uploadOpen}
        onOpenChange={setUploadOpen}
        onImported={handleImported}
      />

      {bookToEdit ? (
        <NovelEditBookDialog
          key={bookToEdit.id}
          book={bookToEdit}
          onOpenChange={(open) => {
            if (!open) setBookToEdit(null);
          }}
          onSaved={(updated) => {
            pushToast({
              tone: "success",
              title: "已保存书籍信息",
              message: `《${updated.title}》${updated.author ? ` · ${updated.author}` : ""}`,
            });
            void Promise.resolve(onRefreshBooks());
          }}
        />
      ) : null}

      <NovelRulesDialog
        open={rulesOpen}
        onOpenChange={(open) => {
          setRulesOpen(open);
          if (open) void loadRules();
        }}
        rules={rules}
        loading={rulesLoading}
        error={rulesError}
        onRetry={() => void loadRules()}
        onRequestRemove={setRuleToRemove}
      />

      <ConfirmDialog
        open={Boolean(bookToRemove)}
        onOpenChange={(open) => {
          if (!open && !bookRemoveBusy) setBookToRemove(null);
        }}
        title="移除这本小说？"
        description={
          bookToRemove
            ? `《${bookToRemove.title}》及其章节会从本机删除，且不可恢复；已学习的规则不受影响。`
            : ""
        }
        confirmLabel="移除小说"
        tone="danger"
        busy={bookRemoveBusy}
        onConfirm={() => void confirmRemoveBook()}
      />

      <ConfirmDialog
        open={Boolean(ruleToRemove)}
        onOpenChange={(open) => {
          if (!open && !ruleRemoveBusy) setRuleToRemove(null);
        }}
        title="移除这条规则？"
        description={
          ruleToRemove
            ? `“${ruleToRemove.sample || ruleToRemove.name || ruleToRemove.id}”移除后，以后上传的小说不再使用这条规则；已经导入的小说不受影响。`
            : ""
        }
        confirmLabel="移除规则"
        tone="danger"
        busy={ruleRemoveBusy}
        onConfirm={() => void confirmRemoveRule()}
      />
    </div>
  );
}
