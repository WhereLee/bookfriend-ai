import { useCallback, useRef, useState } from "react";
import {
  AlertTriangle,
  BookOpen,
  Bookmark,
  ChevronRight,
  Moon,
  RefreshCw,
  Sun,
  Upload,
} from "lucide-react";

import {
  listNovelRules,
  novelErrorMessage,
  removeNovelRule,
  type NovelBook,
  type NovelImportResult,
  type NovelRule,
} from "@/api/novel";
import { ConfirmDialog } from "@/components/ui/AlertDialog";
import { Button } from "@/components/ui/Button";
import { IconButton } from "@/components/ui/IconButton";
import { Spinner } from "@/components/ui/Spinner";
import { useToast } from "@/components/ui/Toast";
import { formatCount } from "@/lib/novel";
import { NovelRulesDialog } from "./NovelRulesDialog";
import { NovelUploadDialog } from "./NovelUploadDialog";

export interface BookshelfPageProps {
  books: NovelBook[];
  loading: boolean;
  error: string | null;
  onRetry: () => void;
  onRefreshBooks: () => Promise<unknown> | void;
  onOpenBook: (book: NovelBook) => void;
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
  loading,
  error,
  onRetry,
  onRefreshBooks,
  onOpenBook,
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

  return (
    <div className="bg-canvas text-fg flex min-h-dvh flex-col">
      <header className="border-line border-b">
        <div className="mx-auto flex min-h-[56px] w-full max-w-[920px] items-center gap-1.5 px-4 py-2 sm:gap-2 sm:px-8">
          <div className="flex min-w-0 flex-1 items-center gap-2 px-1">
            <BookOpen aria-hidden="true" className="text-fg-muted size-4 shrink-0" />
            <h1 className="text-fg truncate text-[14px] font-semibold tracking-[-0.01em]">书友</h1>
            <span className="text-fg-subtle hidden text-xs sm:inline">书架</span>
          </div>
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

      <main className="bg-canvas mx-auto flex w-full max-w-[920px] min-w-0 flex-1 flex-col px-4 py-7 sm:px-8 sm:py-10">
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
                <li key={book.id}>
                  <button
                    type="button"
                    onClick={() => onOpenBook(book)}
                    aria-label={`打开《${book.title}》`}
                    className="group focus-visible:ring-accent hover:bg-surface/60 flex w-full items-center gap-3 px-1.5 py-3.5 text-left transition-colors focus-visible:ring-2 focus-visible:outline-none sm:px-2.5"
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
                    <ChevronRight
                      aria-hidden="true"
                      className="text-fg-subtle size-4 shrink-0 transition-transform group-hover:translate-x-0.5"
                    />
                  </button>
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
      </main>

      <NovelUploadDialog
        open={uploadOpen}
        onOpenChange={setUploadOpen}
        onImported={handleImported}
      />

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
