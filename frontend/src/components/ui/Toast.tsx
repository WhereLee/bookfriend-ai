import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { AlertTriangle, CheckCircle2, Info, X, XCircle } from "lucide-react";

import { MAX_TOASTS } from "@/lib/constants";
import { cn } from "@/lib/cn";

export type ToastTone = "info" | "success" | "warning" | "error";

export interface ToastInput {
  message: string;
  tone?: ToastTone;
  title?: string;
  detail?: string;
  durationMs?: number;
  dedupeKey?: string;
}

interface ToastItem extends Required<Pick<ToastInput, "message" | "tone">> {
  id: number;
  title?: string;
  detail?: string;
  dedupeKey?: string;
}

interface ToastContextValue {
  push: (input: ToastInput) => number;
  dismiss: (id: number) => void;
}

const ToastContext = createContext<ToastContextValue | null>(null);

const TONE_ICON: Record<ToastTone, ReactNode> = {
  info: <Info aria-hidden="true" className="text-info size-4" />,
  success: <CheckCircle2 aria-hidden="true" className="text-success size-4" />,
  warning: <AlertTriangle aria-hidden="true" className="text-warning size-4" />,
  error: <XCircle aria-hidden="true" className="text-danger size-4" />,
};

const DEFAULT_DURATION: Record<ToastTone, number> = {
  info: 4500,
  success: 3200,
  warning: 7000,
  error: 8000,
};

export function ToastProvider({ children }: { children: ReactNode }) {
  const [toasts, setToasts] = useState<ToastItem[]>([]);
  const nextId = useRef(1);
  const timers = useRef(new Map<number, ReturnType<typeof setTimeout>>());
  const recent = useRef(new Map<string, number>());

  const dismiss = useCallback((id: number) => {
    setToasts((current) => current.filter((toast) => toast.id !== id));
    const timer = timers.current.get(id);
    if (timer) {
      clearTimeout(timer);
      timers.current.delete(id);
    }
  }, []);

  const push = useCallback(
    (input: ToastInput): number => {
      const tone = input.tone ?? "info";
      const key = input.dedupeKey;
      if (key) {
        const now = Date.now();
        const previous = recent.current.get(key);
        if (previous !== undefined && now - previous < 1800) {
          return -1;
        }
        recent.current.set(key, now);
      }
      const id = nextId.current++;
      const item: ToastItem = {
        id,
        message: input.message,
        tone,
        title: input.title,
        detail: input.detail,
        dedupeKey: key,
      };
      setToasts((current) => [...current, item].slice(-MAX_TOASTS));
      const duration = input.durationMs ?? DEFAULT_DURATION[tone];
      if (duration > 0) {
        const timer = setTimeout(() => dismiss(id), duration);
        timers.current.set(id, timer);
      }
      return id;
    },
    [dismiss],
  );

  useEffect(() => {
    const timersMap = timers.current;
    return () => {
      for (const timer of timersMap.values()) clearTimeout(timer);
      timersMap.clear();
    };
  }, []);

  const value = useMemo(() => ({ push, dismiss }), [push, dismiss]);

  return (
    <ToastContext.Provider value={value}>
      {children}
      <div
        role="region"
        aria-label="通知"
        className="pointer-events-none fixed inset-x-3 bottom-3 z-[80] flex flex-col items-end gap-2 sm:inset-x-auto sm:top-6 sm:right-6 sm:bottom-auto sm:w-[380px]"
      >
        {toasts.map((toast) => (
          <div
            key={toast.id}
            role={toast.tone === "error" ? "alert" : "status"}
            aria-live={toast.tone === "error" ? "assertive" : "polite"}
            className={cn(
              "toast border-line-strong bg-surface-strong pointer-events-auto flex w-full items-start gap-3 rounded-xl border px-3.5 py-3 shadow-2xl",
              toast.tone === "error" && "border-danger/30",
              toast.tone === "warning" && "border-warning/30",
            )}
          >
            <span className="mt-0.5 shrink-0">{TONE_ICON[toast.tone]}</span>
            <div className="min-w-0 flex-1">
              {toast.title ? (
                <div className="text-fg text-[13px] font-semibold">{toast.title}</div>
              ) : null}
              <div className="text-fg text-[13px] leading-5 break-words">{toast.message}</div>
              {toast.detail ? (
                <div className="text-fg-muted mt-1 font-mono text-[11px] leading-4 break-words">
                  {toast.detail}
                </div>
              ) : null}
            </div>
            <button
              type="button"
              aria-label="关闭通知"
              onClick={() => dismiss(toast.id)}
              className="text-fg-subtle hover:bg-surface-hover hover:text-fg focus-visible:ring-accent -mt-1 -mr-1 flex size-8 shrink-0 items-center justify-center rounded-lg transition-colors focus-visible:ring-2 focus-visible:outline-none"
            >
              <X aria-hidden="true" className="size-3.5" />
            </button>
          </div>
        ))}
      </div>
    </ToastContext.Provider>
  );
}

export function useToast(): ToastContextValue {
  const context = useContext(ToastContext);
  if (!context) {
    throw new Error("useToast must be used within ToastProvider");
  }
  return context;
}
