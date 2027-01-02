import type { ComponentType } from "react";
import { expect, it } from "vite-plus/test";
import { page } from "vite-plus/test/browser";
import { render } from "../../../../test/render";
import { __setClientSettingsForTests, getClientSettings } from "../../../hooks/useSettings";

export const memoryFixture = () => import("./agentMemory.testkit");

export function testAgentMemory<T extends Disposable>(
  setup: (input: { workspaceRoot: string; folder: string }) => T,
  Panel: ComponentType<{ fixture: T }>,
) {
  it("keeps agent memory off by default and shows one fleet bar when enabled", async () => {
    using fixture = setup({ workspaceRoot: "/work/plain", folder: "/work/plain" });
    using cleanup = new DisposableStack();
    const previous = getClientSettings();
    cleanup.defer(() => __setClientSettingsForTests(previous));
    await using screen = await render(<Panel fixture={fixture} />);
    const meter = page.getByRole("meter", { name: "Agent memory" });
    await expect.element(meter).not.toBeInTheDocument();
    __setClientSettingsForTests({ ...previous, threadDetailsItems: { agentMemory: true } });
    await screen.rerender(<Panel key="enabled" fixture={fixture} />);
    await expect.element(meter).toHaveAttribute("aria-valuetext", "21 / 38 GB");
    await expect.element(page.getByText("2 of 3 machines")).toBeVisible();
    await page.getByRole("button", { name: /^Agent memory/ }).click();
    await expect.element(page.getByText("Offline laptop")).toBeVisible();
  });
}
