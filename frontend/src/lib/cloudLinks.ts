/** URL helpers shared by cloud UI pieces. Only http(s) gateway URLs are ever turned into links. */
export function safeExternalUrl(url: string | null | undefined): string | null {
  if (!url) return null;
  try {
    const parsed = new URL(url);
    if (parsed.protocol !== "http:" && parsed.protocol !== "https:") return null;
    return parsed.toString();
  } catch {
    return null;
  }
}

/** Reader web console of the configured gateway (purchase, subscriptions, usage). */
export function cloudReaderUrl(baseUrl: string | null | undefined): string | null {
  const safe = safeExternalUrl(baseUrl);
  if (!safe) return null;
  return `${safe.replace(/\/+$/, "")}/reader`;
}
