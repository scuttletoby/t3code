import { expect, it, onTestFinished, vi } from "vite-plus/test";

import { fakeTimers } from "../../../../test/render";
import { attachTimelineViewport } from "../../chat/timelineViewport";

// Each wheel waited this long in the queue of a busy page, past upstream's 150 ms.
const QUEUED_MS = 300;

function mountViewport() {
  const scrollNode = document.createElement("div");
  scrollNode.style.cssText = "height: 200px; width: 200px; overflow-y: auto";
  const content = document.createElement("div");
  content.style.height = "2000px";
  scrollNode.append(content);
  document.body.append(scrollNode);
  scrollNode.scrollTop = 1800;
  const viewport = attachTimelineViewport(scrollNode);
  onTestFinished(() => {
    viewport.dispose();
    scrollNode.remove();
  });
  const heard = vi.fn();
  viewport.subscribe(heard);
  let clock = 0;
  vi.spyOn(performance, "now").mockImplementation(() => clock);
  onTestFinished(() => void vi.restoreAllMocks());
  return {
    heard,
    wheel: () => {
      const event = new WheelEvent("wheel", { deltaX: 180, deltaY: -100, bubbles: true });
      Object.defineProperty(event, "timeStamp", { value: event.timeStamp - QUEUED_MS });
      content.dispatchEvent(event);
    },
    paintFrames: (count: number, msPerFrame: number) => {
      for (let frame = 0; frame < count; frame++) {
        clock += msPerFrame;
        vi.advanceTimersToNextFrame();
      }
    },
    scrollUp: async () => {
      const scrolled = new Promise((resolve) =>
        scrollNode.addEventListener("scroll", resolve, { once: true }),
      );
      scrollNode.scrollTop -= 100;
      await scrolled;
    },
  };
}

it("counts a diagonal wheel's scroll as the reader's on a busy page", async () => {
  using _timers = fakeTimers();
  const { heard, wheel, paintFrames, scrollUp } = mountViewport();
  wheel();
  paintFrames(3, 300);
  await scrollUp();
  expect(heard.mock.calls).toEqual([[{ source: "scroll" }]]);
});

it("does not count a later scroll that the diagonal wheel did not cause", async () => {
  using _timers = fakeTimers();
  const { heard, wheel, paintFrames, scrollUp } = mountViewport();
  wheel();
  paintFrames(5, 16);
  // A second wheel starts the wait again, and the wait still ends.
  wheel();
  paintFrames(10, 16);
  await scrollUp();
  expect(heard).not.toHaveBeenCalled();
});
