// Fork: how long a diagonal wheel may still explain an upward scroll of the timeline.

const WINDOW_MS = 150;
// The same time at 60 Hz. A busy page paints these late, so its stalls do not use the window up.
const WINDOW_FRAMES = 9;

/**
 * Upstream compares the scroll with the time of the input. On a busy page both wait in the queue,
 * so a reader's own scroll came "too late": follow was never let go and "Scroll to end" stayed away.
 */
export function createDiagonalWheelWindow(view: Window) {
  let frame: number | null = null;
  const close = () => {
    if (frame !== null) view.cancelAnimationFrame(frame);
    frame = null;
  };
  const open = () => {
    close();
    const openedAt = performance.now();
    let frames = 0;
    const tick = () => {
      frames += 1;
      const over = frames >= WINDOW_FRAMES && performance.now() - openedAt >= WINDOW_MS;
      frame = over ? null : view.requestAnimationFrame(tick);
    };
    frame = view.requestAnimationFrame(tick);
  };
  return { open, close, isOpen: () => frame !== null };
}
