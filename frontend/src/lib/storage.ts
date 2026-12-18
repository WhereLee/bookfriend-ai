import { STORAGE_PREFIX } from "./constants";

export function readStorage(key: string): string | null {
  if (typeof window === "undefined") return null;
  try {
    return window.localStorage.getItem(key);
  } catch {
    return null;
  }
}

export function writeStorage(key: string, value: string): void {
  if (typeof window === "undefined") return;
  try {
    window.localStorage.setItem(key, value);
  } catch {
    // Storage can be unavailable in private windows; drafts are best-effort.
  }
}

export function removeStorage(key: string): void {
  if (typeof window === "undefined") return;
  try {
    window.localStorage.removeItem(key);
  } catch {
    // Ignore unavailable storage.
  }
}

export function readBoolean(key: string): boolean | null {
  const value = readStorage(key);
  if (value === "true") return true;
  if (value === "false") return false;
  return null;
}

export function draftKey(sessionId: string | null): string {
  return `${STORAGE_PREFIX}draft:${sessionId ?? "new"}`;
}
