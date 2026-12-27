// Fork ("Waiting on you"): the page's rows at phone width, laid out by the real stylesheet.
import { expect, it } from "vite-plus/test";
import { page } from "vite-plus/test/browser";

import "~/index.css";
import { render } from "../../../../test/render";
import { NEEDS_YOU_ROW, NEEDS_YOU_ROW_TEXT } from "./needsYouRow";

it("at phone width a row's button goes under its text, which keeps the row's width", async () => {
  await page.viewport(390, 800);
  try {
    await using screen = await render(
      <div className={NEEDS_YOU_ROW}>
        <span className="size-4 shrink-0" />
        <div className={NEEDS_YOU_ROW_TEXT}>Claude is signed out on desk</div>
        <button type="button">Provider settings</button>
      </div>,
    );
    const text = screen.getByText("Claude is signed out on desk").element().getBoundingClientRect();
    const button = screen.getByRole("button").element().getBoundingClientRect();
    expect(button.top).toBeGreaterThanOrEqual(text.bottom);
    expect(button.left).toBe(text.left);
    expect(text.width).toBeGreaterThan(300);
  } finally {
    await page.viewport(1280, 800);
  }
});
