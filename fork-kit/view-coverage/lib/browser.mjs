// view-coverage: the browser behind a run. It uses the Playwright the fork already has (apps/web's devDependency):
// no new browser dependency. Text zoom is the browser's own default font size (what a person changes in the
// browser's settings), so text set in rem or em grows and text set in px does not, as in a real browser.
import * as NodeModule from "node:module";

export class BrowserError extends Error {}

function loadPlaywright() {
  const bases = [
    new URL("../../../apps/web/package.json", import.meta.url),
    `${process.cwd()}/package.json`,
  ];
  for (const base of bases) {
    try {
      return NodeModule.createRequire(base)("playwright");
    } catch {}
  }
  throw new BrowserError(
    "Playwright is not installed: run `pnpm install` in the fork's checkout (apps/web brings it), then " +
      "`node apps/web/node_modules/playwright/cli.js install --only-shell chromium`",
  );
}

// { newPage(viewport, zoom, appearance) -> page, close() }; a page: goto(url, settleMs), evaluate(fn, arg), screenshot(), close().
export async function openBrowser() {
  const { chromium } = loadPlaywright();
  let browser;
  try {
    browser = await chromium.launch();
  } catch (e) {
    throw new BrowserError(`Chromium does not start: ${String(e.message).split("\n")[0]}`);
  }
  return {
    async newPage(viewport, zoom, appearance) {
      const context = await browser.newContext({
        viewport: { width: viewport.width, height: viewport.height },
        deviceScaleFactor: 1,
        isMobile: Boolean(viewport.mobile),
        hasTouch: Boolean(viewport.mobile),
        reducedMotion: "reduce",
        colorScheme: appearance,
      });
      const page = await context.newPage();
      if (zoom !== 100) {
        const cdp = await context.newCDPSession(page);
        await cdp.send("Page.setFontSizes", {
          fontSizes: {
            standard: Math.round((16 * zoom) / 100),
            fixed: Math.round((13 * zoom) / 100),
          },
        });
      }
      return {
        async goto(url, settleMs) {
          try {
            await page.goto(url, { waitUntil: "load" });
          } catch (e) {
            throw new BrowserError(`${url} does not load: ${String(e.message).split("\n")[0]}`);
          }
          await page.evaluate(() => document.fonts?.ready.then(() => true));
          if (settleMs > 0) await page.waitForTimeout(settleMs);
        },
        evaluate: (fn, arg) => page.evaluate(fn, arg),
        screenshot: () => page.screenshot({ type: "png", animations: "disabled", caret: "hide" }),
        close: () => context.close(),
      };
    },
    close: () => browser.close(),
  };
}
