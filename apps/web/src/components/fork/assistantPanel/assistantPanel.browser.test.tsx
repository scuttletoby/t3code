// Fork (assistant panel): the panel is one box that moves; what it uncovers stands still.
import "~/index.css";
import "./assistantPanel.css";

import { useRef } from "react";
import { expect, it, vi } from "vite-plus/test";

import { render } from "../../../../test/render";
import { AssistantPanelFrame } from "./AssistantPanelFrame";
import { useAssistantPanelMotion } from "./useAssistantPanelMotion";

function Corner(props: { readonly open: boolean; readonly big?: boolean; readonly width: number }) {
  const cornerRef = useRef<HTMLDivElement | null>(null);
  const { big = false, open, width } = props;
  const motion = useAssistantPanelMotion({ cornerRef, open, big, place: "side", width });
  return (
    <div data-fork-assistant-view="side" style={{ position: "relative", width: 1000, height: 700 }}>
      <div ref={cornerRef} data-fork-assistant-corner="" data-open={motion.shown}>
        <AssistantPanelFrame motion={motion}>
          <p>What it says</p>
        </AssistantPanelFrame>
      </div>
    </div>
  );
}

const at = (selector: string) => {
  const { left, top } = document.querySelector(selector)!.getBoundingClientRect();
  return [Math.round(left), Math.round(top)];
};
const panel = () => at("[data-fork-assistant-moving]");
const text = () => at("[data-fork-assistant-content] p");

/** The transitions that just started, stopped at `time`. */
async function stopAt(time: number) {
  const moves = await vi.waitFor(() => {
    const running = document
      .getAnimations()
      .filter((move) => move instanceof CSSTransition && move.transitionProperty === "transform");
    expect(running).toHaveLength(2);
    return running;
  });
  for (const move of moves) {
    move.pause();
    move.currentTime = time;
  }
  return moves;
}

it("opens, turns round half-way and widens without moving its text", async () => {
  await using screen = await render(<Corner open={false} width={300} />);
  expect(document.querySelector("[data-fork-assistant-window]")).toBeNull();

  await screen.rerender(<Corner open width={300} />);
  const opening = await stopAt(100);
  const place = text();
  const [left, halfWay] = panel();
  for (const move of opening) move.currentTime = 299.9;
  const [, top] = panel();
  expect(halfWay).toBeGreaterThan(top! + 50);
  expect(text()).toEqual(place);

  for (const move of opening) move.currentTime = 100;
  await screen.rerender(<Corner open={false} width={300} />);
  const closing = await stopAt(0);
  expect(panel()).toEqual([left, halfWay]);
  expect(text()).toEqual(place);
  for (const move of closing) move.finish();
  await vi.waitFor(() =>
    expect(
      getComputedStyle(document.querySelector("[data-fork-assistant-window]")!).visibility,
    ).toBe("hidden"),
  );

  await screen.rerender(<Corner open width={300} />);
  for (const move of await stopAt(0)) move.finish();
  await screen.rerender(<Corner open big width={600} />);
  const widening = await stopAt(0);
  // The text took its new width in the first frame, and only the edge still slides.
  const wide = text();
  expect(panel()).toEqual([left, top]);
  for (const move of widening) move.currentTime = 299.9;
  expect(text()).toEqual(wide);
  expect(panel()).toEqual([left! - 300, top]);
});

/** The boxes ChatView draws in the panel, as far as they decide what scrolls. */
function Chat() {
  return (
    <div data-fork-assistant-body="" style={{ width: 400, height: 500 }}>
      <div data-chat-column="" className="flex min-h-0 min-w-0 flex-1 flex-col overflow-x-hidden">
        <div data-chat-canvas="" className="relative flex min-h-0 min-w-0 flex-1 flex-col">
          <div className="messages-timeline-scroll h-full min-h-0 overflow-x-hidden">
            <div style={{ height: 2000 }} />
          </div>
          <div data-chat-composer-overlay="true" className="absolute inset-x-0 bottom-0">
            <div className="chat-composer-lane w-full">
              <div data-chat-composer-stack="true">
                <div>
                  <div data-chat-composer-main-surface="true" style={{ height: 48 }} />
                  <div aria-hidden className="h-5" />
                </div>
              </div>
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}

it("only the messages scroll, with the message box just above the panel's bottom line", async () => {
  await using screen = await render(<Chat />);
  const scrollers = [...screen.container.querySelectorAll("*")].filter(
    (box) =>
      box.scrollHeight > box.clientHeight && /auto|scroll/.test(getComputedStyle(box).overflowY),
  );
  expect(scrollers.map((box) => box.className)).toEqual([
    expect.stringContaining("messages-timeline-scroll"),
  ]);
  const bottom = (selector: string) =>
    screen.container.querySelector(selector)!.getBoundingClientRect().bottom;
  expect(
    bottom("[data-fork-assistant-body]") - bottom("[data-chat-composer-main-surface]"),
  ).toBeCloseTo(7);
});
