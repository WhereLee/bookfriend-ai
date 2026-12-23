import type { ReactNode } from "react";

import { parseCitationHref } from "@/lib/citations";

import { useCitationRenderer } from "./CitationContext";

export function CitationLink({
  href,
  children,
  marker = false,
}: {
  href: string;
  children: ReactNode;
  marker?: boolean;
}) {
  const renderer = useCitationRenderer();
  const reference = parseCitationHref(href);
  if (!reference || !renderer) return marker ? null : <span>{children}</span>;
  return <>{renderer(reference, children, marker)}</>;
}
