import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { useStickToBottom } from "@/features/thread/useStickToBottom";

function ScrollHarness({
  anchorCount,
  streamVersion,
}: {
  anchorCount: number;
  streamVersion: string;
}) {
  const { scrollRef, pinned, unseen, handleScroll } = useStickToBottom({
    anchorCount,
    streamVersion,
    resetKey: "session-1",
    scrollRequest: 0,
  });
  return (
    <div>
      <div ref={scrollRef} data-testid="scroller" onScroll={handleScroll} />
      <span data-testid="pinned">{String(pinned)}</span>
      <span data-testid="unseen">{unseen}</span>
    </div>
  );
}

function makeScroller(height: { scrollHeight: number; clientHeight: number }) {
  const scroller = screen.getByTestId("scroller");
  let top = 0;
  Object.defineProperties(scroller, {
    scrollHeight: { configurable: true, get: () => height.scrollHeight },
    clientHeight: { configurable: true, get: () => height.clientHeight },
    scrollTop: {
      configurable: true,
      get: () => top,
      set: (value: number) => {
        top = value;
      },
    },
  });
  Object.defineProperty(scroller, "scrollTo", {
    configurable: true,
    value: ({ top: next }: { top: number }) => {
      top = next;
    },
  });
  return scroller;
}

describe("useStickToBottom", () => {
  it("stays where the reader scrolled when streaming content shrinks and settles", () => {
    const height = { scrollHeight: 1000, clientHeight: 400 };
    const rendered = render(<ScrollHarness anchorCount={0} streamVersion="a" />);
    const scroller = makeScroller(height);
    scroller.scrollTop = 600;
    fireEvent.scroll(scroller);
    expect(screen.getByTestId("pinned")).toHaveTextContent("true");

    scroller.scrollTop = 300;
    fireEvent.scroll(scroller);
    expect(screen.getByTestId("pinned")).toHaveTextContent("false");

    // The streaming message unmounts before the persisted message arrives: the
    // browser clamps scrollTop to the shorter floor without any reader intent.
    height.scrollHeight = 600;
    scroller.scrollTop = 200;
    fireEvent.scroll(scroller);
    expect(screen.getByTestId("pinned")).toHaveTextContent("false");

    // The persisted assistant message restores the height; the reader stays put.
    height.scrollHeight = 1000;
    rendered.rerender(<ScrollHarness anchorCount={1} streamVersion="b" />);
    expect(scroller.scrollTop).toBe(200);
    expect(screen.getByTestId("pinned")).toHaveTextContent("false");
    expect(screen.getByTestId("unseen")).toHaveTextContent("1");
  });

  it("re-pins only after the reader scrolls back down to the floor", () => {
    const height = { scrollHeight: 1000, clientHeight: 400 };
    render(<ScrollHarness anchorCount={0} streamVersion="a" />);
    const scroller = makeScroller(height);
    scroller.scrollTop = 600;
    fireEvent.scroll(scroller);
    expect(screen.getByTestId("pinned")).toHaveTextContent("true");
    scroller.scrollTop = 250;
    fireEvent.scroll(scroller);
    expect(screen.getByTestId("pinned")).toHaveTextContent("false");

    scroller.scrollTop = 580;
    fireEvent.scroll(scroller);
    expect(screen.getByTestId("pinned")).toHaveTextContent("true");
  });
});
