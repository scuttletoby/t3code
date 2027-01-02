// Fork: lets the desktop launch check click a sidebar row the way a person does, once it is still.
// oxlint-disable effecttsgo/global-timers -- runs inside the page, where there is no Effect runtime
import type { Locator } from "playwright-core";

// The sidebar drops presses on a row that moved by itself in the last 500 ms, so a click cannot land
// on the wrong thread (MOVED_ROW_PRESS_DELAY_MS in apps/web/src/components/Sidebar.shiftGuard.ts).
// Rows still arrive and leave while the app starts. Keep this above that delay.
const ROW_STILL_MS = 1_000;

/**
 * Waits until the row has kept its place for ROW_STILL_MS. It reads the row after every change to the
 * page, as the sidebar does, so a row that moves and comes back counts as moved.
 */
export const waitUntilRowIsStill = (row: Locator, timeoutMs: number) =>
  row.evaluate(
    (element: HTMLElement, options: { stillMs: number; timeoutMs: number }) =>
      new Promise<void>((resolve, reject) => {
        const readTop = () => element.offsetTop + (element.parentElement?.offsetTop ?? 0);
        const finish = (settle: () => void) => {
          observer.disconnect();
          clearTimeout(still);
          clearTimeout(deadline);
          settle();
        };
        const startStill = () => setTimeout(() => finish(resolve), options.stillMs);
        let top = readTop();
        let still = startStill();
        const deadline = setTimeout(
          () =>
            finish(() =>
              reject(new Error(`The row was still moving after ${options.timeoutMs}ms.`)),
            ),
          options.timeoutMs,
        );
        const observer = new MutationObserver(() => {
          const next = readTop();
          if (next === top) return;
          top = next;
          clearTimeout(still);
          still = startStill();
        });
        observer.observe(element.ownerDocument, {
          attributes: true,
          childList: true,
          subtree: true,
        });
      }),
    { stillMs: ROW_STILL_MS, timeoutMs },
    { timeout: timeoutMs },
  );
