import { useState, type FormEvent } from "react";

import { Button } from "@/components/ui/Button";
import { Dialog } from "@/components/ui/Dialog";

export interface RenameSessionDialogProps {
  open: boolean;
  initialTitle: string;
  onOpenChange: (open: boolean) => void;
  onSubmit: (title: string) => Promise<void>;
}

const MAX_TITLE_CHARS = 80;

export function RenameSessionDialog({
  open,
  initialTitle,
  onOpenChange,
  onSubmit,
}: RenameSessionDialogProps) {
  const [title, setTitle] = useState(initialTitle);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    const cleaned = title.trim().replace(/\s+/g, " ");
    if (!cleaned) {
      setError("会话名称不能为空。");
      return;
    }
    if (cleaned.length > MAX_TITLE_CHARS) {
      setError(`会话名称不能超过 ${MAX_TITLE_CHARS} 个字符。`);
      return;
    }
    setBusy(true);
    setError(null);
    try {
      await onSubmit(cleaned);
      onOpenChange(false);
    } catch (caught) {
      setError(caught instanceof Error && caught.message ? caught.message : "重命名失败，请重试。");
    } finally {
      setBusy(false);
    }
  }

  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        if (!busy) onOpenChange(next);
      }}
      title="重命名会话"
      description="修改会话名称，不会影响已有对话内容。"
      size="sm"
    >
      <form onSubmit={(event) => void handleSubmit(event)} className="space-y-3 p-4">
        <label className="text-fg block text-xs font-medium" htmlFor="rename-session-title">
          会话名称
        </label>
        <input
          id="rename-session-title"
          value={title}
          maxLength={MAX_TITLE_CHARS + 20}
          onChange={(event) => setTitle(event.target.value)}
          disabled={busy}
          className="border-line bg-surface text-fg focus-visible:ring-accent w-full rounded-md border px-3 py-2 text-sm focus-visible:ring-2 focus-visible:outline-none"
        />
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
