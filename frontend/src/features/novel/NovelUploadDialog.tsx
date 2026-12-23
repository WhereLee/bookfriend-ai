import {
  useEffect,
  useRef,
  useState,
  type ChangeEvent,
  type DragEvent,
  type KeyboardEvent,
} from "react";
import { AlertTriangle, FileText, Upload } from "lucide-react";

import type { NovelImportResult } from "@/api/novel";
import { Button } from "@/components/ui/Button";
import { Dialog } from "@/components/ui/Dialog";
import { Spinner } from "@/components/ui/Spinner";
import { formatBytes } from "@/features/novel/novelUtils";
import { useNovelImport } from "./useNovelImport";

export interface NovelUploadDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onImported: (result: NovelImportResult) => void;
}

const ENCODINGS: ReadonlyArray<{ value: string; label: string }> = [
  { value: "", label: "自动识别" },
  { value: "utf-8", label: "UTF-8" },
  { value: "gb18030", label: "GB18030 / GBK" },
  { value: "big5", label: "Big5" },
  { value: "utf-16-le", label: "UTF-16 LE" },
  { value: "utf-16-be", label: "UTF-16 BE" },
];

function ErrorNote({ message }: { message: string }) {
  return (
    <div
      role="alert"
      className="border-danger/30 bg-danger-soft text-fg flex items-start gap-2 rounded-md border px-3 py-2 text-xs leading-5"
    >
      <AlertTriangle aria-hidden="true" className="text-danger mt-0.5 size-3.5 shrink-0" />
      <span className="min-w-0 break-words">{message}</span>
    </div>
  );
}

export function NovelUploadDialog({ open, onOpenChange, onImported }: NovelUploadDialogProps) {
  const controller = useNovelImport({ onImported });
  const inputRef = useRef<HTMLInputElement>(null);
  const sampleRef = useRef<HTMLInputElement>(null);
  const [dragActive, setDragActive] = useState(false);
  const busy = controller.busy;
  const isFormatStep = controller.step === 2;

  useEffect(() => {
    if (!isFormatStep || busy) return;
    const id = window.setTimeout(() => sampleRef.current?.focus(), 0);
    return () => window.clearTimeout(id);
  }, [busy, isFormatStep]);

  function pickFile() {
    if (busy) return;
    inputRef.current?.click();
  }

  function close() {
    if (busy) return;
    controller.reset();
    setDragActive(false);
    onOpenChange(false);
  }

  function handleOpenChange(next: boolean) {
    if (!next) {
      close();
      return;
    }
    onOpenChange(true);
  }

  function handleFileChosen(file: File | null) {
    setDragActive(false);
    controller.chooseFile(file);
  }

  function handleInputChange(event: ChangeEvent<HTMLInputElement>) {
    const next = event.target.files?.[0] ?? null;
    handleFileChosen(next);
    event.target.value = "";
  }

  function handleDrop(event: DragEvent<HTMLDivElement>) {
    event.preventDefault();
    setDragActive(false);
    if (busy) return;
    const next = event.dataTransfer.files?.[0] ?? null;
    if (next) handleFileChosen(next);
  }

  function handleSampleKeyDown(event: KeyboardEvent<HTMLInputElement>) {
    if (event.key !== "Enter" || event.nativeEvent.isComposing) return;
    event.preventDefault();
    if (!busy && controller.sample.trim()) void controller.submitSample();
  }

  return (
    <Dialog
      open={open}
      onOpenChange={handleOpenChange}
      title={isFormatStep ? "需要第一章标题写法" : "上传小说"}
      description={
        isFormatStep ? "没有自动识别到足够的章节标题。" : "支持 TXT 文件，本地保存并识别章节。"
      }
      size="md"
      hideClose={busy}
      footer={
        isFormatStep ? (
          <>
            <Button variant="ghost" onClick={close} disabled={busy}>
              取消
            </Button>
            <Button variant="ghost" onClick={controller.goBack} disabled={busy}>
              上一步
            </Button>
            <Button
              variant="primary"
              onClick={() => void controller.submitSample()}
              disabled={!controller.sample.trim() || busy}
            >
              {busy ? (
                <>
                  <Spinner />
                  正在识别全书…
                </>
              ) : (
                "识别并导入"
              )}
            </Button>
          </>
        ) : (
          <>
            <Button variant="ghost" onClick={close} disabled={busy}>
              取消
            </Button>
            <Button
              variant="primary"
              onClick={() => void controller.submit()}
              disabled={!controller.file || busy}
            >
              {busy ? (
                <>
                  <Spinner />
                  正在上传并识别…
                </>
              ) : (
                "上传并识别"
              )}
            </Button>
          </>
        )
      }
    >
      <div className="space-y-4">
        <input
          ref={inputRef}
          id="novel-file-input"
          data-testid="novel-file-input"
          type="file"
          accept=".txt,text/plain"
          className="sr-only"
          aria-label="选择本地 TXT 文件"
          tabIndex={-1}
          disabled={busy}
          onChange={handleInputChange}
        />

        {isFormatStep ? (
          <div className="space-y-4">
            <p className="text-fg-muted text-[13px] leading-6">
              请贴出第一章标题那一行的原文。识别成功后，规则会保存到全局规则库，供以后的小说使用。
            </p>
            <div className="border-line bg-surface/60 rounded-md border px-3 py-2 text-xs leading-5">
              <div className="text-fg truncate font-medium">
                {controller.title.trim() || controller.file?.name || "未命名小说"}
              </div>
              <div className="text-fg-subtle mt-0.5 truncate">
                {controller.file?.name}
                {controller.file ? ` · ${formatBytes(controller.file.size)}` : ""}
              </div>
            </div>
            <div>
              <label htmlFor="novel-sample" className="text-fg mb-1.5 block text-xs font-medium">
                第一章标题行原文
              </label>
              <input
                ref={sampleRef}
                id="novel-sample"
                type="text"
                value={controller.sample}
                onChange={(event) => controller.setSample(event.target.value)}
                onKeyDown={handleSampleKeyDown}
                placeholder="例如：第一章 初遇"
                autoComplete="off"
                spellCheck={false}
                maxLength={120}
                disabled={busy}
                aria-describedby="novel-sample-hint"
                className="border-line bg-surface text-fg placeholder:text-fg-subtle focus:border-line-strong h-10 w-full rounded-md border px-3 text-[13px] outline-none"
              />
              <p id="novel-sample-hint" className="text-fg-subtle mt-1.5 text-xs leading-5">
                例如：第一章 初遇、第1回 风起、Chapter 1: The Beginning、【第一话】初遇。
                需包含章节序号。
              </p>
            </div>
            {controller.error ? <ErrorNote message={controller.error} /> : null}
          </div>
        ) : (
          <>
            <div
              onDragOver={(event) => {
                event.preventDefault();
                if (!busy) setDragActive(true);
              }}
              onDragLeave={() => setDragActive(false)}
              onDrop={handleDrop}
              className={
                dragActive
                  ? "border-accent bg-accent-soft rounded-lg border border-dashed px-4 py-4"
                  : "border-line-strong bg-surface/40 rounded-lg border border-dashed px-4 py-4"
              }
            >
              {controller.file ? (
                <div className="flex min-w-0 items-center gap-2.5">
                  <FileText aria-hidden="true" className="text-fg-muted size-4 shrink-0" />
                  <div className="min-w-0 flex-1">
                    <div
                      className="text-fg truncate text-xs font-medium"
                      title={controller.file.name}
                    >
                      {controller.file.name}
                    </div>
                    <div className="text-fg-subtle mt-0.5 text-xs">
                      {formatBytes(controller.file.size)}
                    </div>
                  </div>
                  <Button variant="ghost" size="sm" onClick={pickFile} disabled={busy}>
                    更换文件
                  </Button>
                </div>
              ) : (
                <div className="flex flex-col items-center gap-2 py-2 text-center">
                  <Upload aria-hidden="true" className="text-fg-subtle size-5" />
                  <p className="text-fg-muted text-xs leading-5">
                    将 TXT 文件拖到这里，或选择本地文件
                  </p>
                  <Button variant="secondary" size="sm" onClick={pickFile} disabled={busy}>
                    选择 TXT 文件
                  </Button>
                </div>
              )}
            </div>

            <div className="grid gap-3 sm:grid-cols-2">
              <div>
                <label htmlFor="novel-title" className="text-fg mb-1.5 block text-xs font-medium">
                  书名
                </label>
                <input
                  id="novel-title"
                  type="text"
                  value={controller.title}
                  onChange={(event) => controller.setTitle(event.target.value)}
                  placeholder="默认使用文件名"
                  autoComplete="off"
                  maxLength={100}
                  disabled={busy}
                  className="border-line bg-surface text-fg placeholder:text-fg-subtle focus:border-line-strong h-10 w-full rounded-md border px-3 text-[13px] outline-none"
                />
              </div>
              <div>
                <label htmlFor="novel-author" className="text-fg mb-1.5 block text-xs font-medium">
                  作者（可选）
                </label>
                <input
                  id="novel-author"
                  type="text"
                  value={controller.author}
                  onChange={(event) => controller.setAuthor(event.target.value)}
                  placeholder="可留空"
                  autoComplete="off"
                  maxLength={60}
                  disabled={busy}
                  className="border-line bg-surface text-fg placeholder:text-fg-subtle focus:border-line-strong h-10 w-full rounded-md border px-3 text-[13px] outline-none"
                />
              </div>
            </div>

            <div>
              <label htmlFor="novel-encoding" className="text-fg mb-1.5 block text-xs font-medium">
                文本编码
              </label>
              <select
                id="novel-encoding"
                value={controller.encoding}
                onChange={(event) => controller.setEncoding(event.target.value)}
                disabled={busy}
                className="border-line bg-surface text-fg focus:border-line-strong h-10 w-full rounded-md border px-3 text-[13px] outline-none"
              >
                {ENCODINGS.map((item) => (
                  <option key={item.value} value={item.value}>
                    {item.label}
                  </option>
                ))}
              </select>
              <p className="text-fg-subtle mt-1.5 text-xs leading-5">
                自动识别失败时可手动指定编码重试。
              </p>
            </div>

            {controller.error ? <ErrorNote message={controller.error} /> : null}
          </>
        )}
      </div>
    </Dialog>
  );
}
