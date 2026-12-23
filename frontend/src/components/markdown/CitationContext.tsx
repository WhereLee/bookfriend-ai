import { createContext, useContext, type ReactNode } from "react";

import type { CitationRef } from "@/lib/citations";

export type CitationRenderer = (
  reference: CitationRef,
  children: ReactNode,
  marker?: boolean,
) => ReactNode;

const CitationRendererContext = createContext<CitationRenderer | null>(null);

export function CitationProvider({
  renderer,
  children,
}: {
  renderer: CitationRenderer | null;
  children: ReactNode;
}) {
  return (
    <CitationRendererContext.Provider value={renderer}>{children}</CitationRendererContext.Provider>
  );
}

export function useCitationRenderer(): CitationRenderer | null {
  return useContext(CitationRendererContext);
}
