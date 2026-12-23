import { useCallback, useLayoutEffect, useRef, useState } from "react";

import { SCROLL_PIN_THRESHOLD } from "@/lib/constants";

export interface StickToBottomOptions {
  anchorCount: number;
  streamVersion: string;
  auxiliaryKey?: string;
  historyVersion?: number;
  resetKey: string;
  scrollRequest: number;
}

export function useStickToBottom({
  anchorCount,
  streamVersion,
  auxiliaryKey = "",
  historyVersion = 0,
  resetKey,
  scrollRequest,
}: StickToBottomOptions) {
  const scrollRef = useRef<HTMLDivElement | null>(null);
  const pinnedRef = useRef(true);
  const [pinned, setPinned] = useState(true);
  const [unseen, setUnseen] = useState(0);
  const anchorRef = useRef(anchorCount);
  const baselineRef = useRef(anchorCount);
  const historyRef = useRef(historyVersion);
  const lastTopRef = useRef(0);

  useLayoutEffect(() => {
    anchorRef.current = anchorCount;
  }, [anchorCount]);

  const scrollToBottom = useCallback((behavior: ScrollBehavior = "auto") => {
    const element = scrollRef.current;
    if (!element) return;
    element.scrollTo({ top: element.scrollHeight, behavior });
    lastTopRef.current = element.scrollTop;
    pinnedRef.current = true;
    baselineRef.current = anchorRef.current;
    setPinned(true);
    setUnseen(0);
  }, []);

  const handleScroll = useCallback(() => {
    const element = scrollRef.current;
    if (!element) return;
    const top = element.scrollTop;
    const previousTop = lastTopRef.current;
    lastTopRef.current = top;
    const distance = element.scrollHeight - top - element.clientHeight;
    const nearBottom = distance <= SCROLL_PIN_THRESHOLD;
    if (nearBottom) {
      // Re-pin only when the reader actually moved down to the floor. Content
      // shrinkage (e.g. the streaming message folding into the persisted one)
      // can clamp scrollTop to the new floor without any reader intent.
      if (pinnedRef.current || top <= previousTop + 1) return;
      pinnedRef.current = true;
      setPinned(true);
      baselineRef.current = anchorRef.current;
      setUnseen(0);
      return;
    }
    if (!pinnedRef.current || top >= previousTop - 1) return;
    pinnedRef.current = false;
    setPinned(false);
    baselineRef.current = anchorRef.current;
  }, []);

  useLayoutEffect(() => {
    pinnedRef.current = true;
    baselineRef.current = anchorRef.current;
    const element = scrollRef.current;
    if (element) {
      element.scrollTop = element.scrollHeight;
      lastTopRef.current = element.scrollTop;
    }
  }, [resetKey]);

  useLayoutEffect(() => {
    if (historyVersion !== historyRef.current) {
      historyRef.current = historyVersion;
      baselineRef.current = anchorCount;
      return;
    }
    const element = scrollRef.current;
    if (!element) return;
    if (pinnedRef.current) {
      element.scrollTop = element.scrollHeight;
      lastTopRef.current = element.scrollTop;
      return;
    }
    if (anchorCount > baselineRef.current) {
      setUnseen(anchorCount - baselineRef.current);
    }
  }, [anchorCount, streamVersion, auxiliaryKey, historyVersion]);

  useLayoutEffect(() => {
    if (scrollRequest <= 0) return;
    scrollToBottom("auto");
  }, [scrollRequest, scrollToBottom]);

  return {
    scrollRef,
    pinned,
    unseen,
    handleScroll,
    scrollToBottom,
  };
}
