import { useCallback, useLayoutEffect, useRef, useState } from "react";

import { SCROLL_PIN_THRESHOLD } from "@/lib/constants";

export interface StickToBottomOptions {
  anchorCount: number;
  streamVersion: string;
  auxiliaryKey?: string;
  resetKey: string;
  scrollRequest: number;
}

export function useStickToBottom({
  anchorCount,
  streamVersion,
  auxiliaryKey = "",
  resetKey,
  scrollRequest,
}: StickToBottomOptions) {
  const scrollRef = useRef<HTMLDivElement | null>(null);
  const pinnedRef = useRef(true);
  const [pinned, setPinned] = useState(true);
  const [unseen, setUnseen] = useState(0);
  const anchorRef = useRef(anchorCount);
  const baselineRef = useRef(anchorCount);

  useLayoutEffect(() => {
    anchorRef.current = anchorCount;
  }, [anchorCount]);

  const scrollToBottom = useCallback((behavior: ScrollBehavior = "auto") => {
    const element = scrollRef.current;
    if (!element) return;
    element.scrollTo({ top: element.scrollHeight, behavior });
    pinnedRef.current = true;
    baselineRef.current = anchorRef.current;
    setPinned(true);
    setUnseen(0);
  }, []);

  const handleScroll = useCallback(() => {
    const element = scrollRef.current;
    if (!element) return;
    const distance = element.scrollHeight - element.scrollTop - element.clientHeight;
    const nearBottom = distance <= SCROLL_PIN_THRESHOLD;
    if (nearBottom === pinnedRef.current) return;
    pinnedRef.current = nearBottom;
    setPinned(nearBottom);
    baselineRef.current = anchorRef.current;
    if (nearBottom) setUnseen(0);
  }, []);

  useLayoutEffect(() => {
    pinnedRef.current = true;
    baselineRef.current = anchorRef.current;
    const element = scrollRef.current;
    if (element) element.scrollTop = element.scrollHeight;
  }, [resetKey]);

  useLayoutEffect(() => {
    const element = scrollRef.current;
    if (!element) return;
    if (pinnedRef.current) {
      element.scrollTop = element.scrollHeight;
      return;
    }
    if (anchorCount > baselineRef.current) {
      setUnseen(anchorCount - baselineRef.current);
    }
  }, [anchorCount, streamVersion, auxiliaryKey]);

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
