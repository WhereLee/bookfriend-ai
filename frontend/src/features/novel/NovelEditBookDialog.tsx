import { useState, type FormEvent } from "react";

import { updateNovelBook, type NovelBook } from "@/api/novel";
import { Button } from "@/components/ui/Button";
import { Dialog } from "@/components/ui/Dialog";

export interface NovelEditBookDialogProps {
  book: NovelBook | null;
  onOpenChange: (open: boolean) => void;
  onSaved: (book: NovelBook) => void;
}

const MAX_TITLE_CHARS = 200;
const MAX_AUTHOR_CHARS = 120;

export function NovelEditBookDialog({ book, onOpenChange, onSaved }: NovelEditBookDialogProps) {
  const [title, setTitle] = useState(book?.title ?? "");
  const [author, setAuthor] = useState(book?.author ?? "");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!book || busy) return;
    const cleanedTitle = title.trim();
    const cleanedAuthor = author.trim();
    if (!cleanedTitle) {
      setError("书名不能为空。");
      return;
    }
    if (cleanedTitle.length > MAX_TITLE_CHARS) {
      setError(`书名不能超过 ${MAX_TITLE_CHARS} 个字符。`);
      return;
    }
    if (cleanedAuthor.length > MAX_AUTHOR_CHARS) {
      setError(`作者不能超过 ${MAX_AUTHOR_CHARS} 个字符。`);
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const result = await updateNovelBook(book.id, {
        title: cleanedTitle,
        author: cleanedAuthor,
      });
      onSaved(result.book);
      onOpenChange(false);
    } catch (caught) {
      setError(caught instanceof Error && caught.message ? caught.message : "保存失败，请重试。");
    } finally {
      setBusy(false);
    }
  }

  return (
    <Dialog
      open={Boolean(book)}
      onOpenChange={(next) => {
        if (!busy) onOpenChange(next);
      }}
      title="编辑书籍信息"
      description="修改书名或作者不会改变书籍 ID，也不会影响章节、会话和记忆。"
      size="sm"
    >
      <form onSubmit={(event) => void handleSubmit(event)} className="space-y-3 p-4">
        <div className="space-y-1.5">
          <label className="text-fg block text-xs font-medium" htmlFor="edit-book-title">
            书名
          </label>
          <input
            id="edit-book-title"
            value={title}
            maxLength={MAX_TITLE_CHARS + 20}
            onChange={(event) => setTitle(event.target.value)}
            disabled={busy}
            className="border-line bg-surface text-fg focus-visible:ring-accent w-full rounded-md border px-3 py-2 text-sm focus-visible:ring-2 focus-visible:outline-none"
          />
        </div>
        <div className="space-y-1.5">
          <label className="text-fg block text-xs font-medium" htmlFor="edit-book-author">
            作者
          </label>
          <input
            id="edit-book-author"
            value={author}
            maxLength={MAX_AUTHOR_CHARS + 20}
            onChange={(event) => setAuthor(event.target.value)}
            disabled={busy}
            className="border-line bg-surface text-fg focus-visible:ring-accent w-full rounded-md border px-3 py-2 text-sm focus-visible:ring-2 focus-visible:outline-none"
          />
        </div>
        {error ? (
          <p role="alert" className="text-danger text-xs">
            {error}
          </p>
        ) : null}
        <div className="flex justify-end gap-2 pt-1">
          <Button type="button" variant="ghost" disabled={busy} onClick={() => onOpenChange(false)}>
            取消
          </Button>
          <Button type="submit" variant="primary" disabled={busy}>
            {busy ? "保存中…" : "保存"}
          </Button>
        </div>
      </form>
    </Dialog>
  );
}
