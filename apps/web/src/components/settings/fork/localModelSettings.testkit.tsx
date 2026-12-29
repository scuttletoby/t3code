import { AsyncResult } from "effect/reactivity";
import type { ReactElement } from "react";
import { expect, type Mock } from "vite-plus/test";
import { page, userEvent } from "vite-plus/test/browser";
import { render } from "../../../../test/render";

export async function checkLocalSetup(
  setup: () => Promise<void>,
  panel: () => ReactElement,
  environmentId: string,
  state: { localModel: Mock; mutateProviderInstance: Mock },
) {
  await setup();
  const summary = "Test graphics card";
  state.localModel.mockReset().mockResolvedValue(
    AsyncResult.success({
      summary,
      choices: [
        {
          id: "large",
          name: "Large",
          fits: false,
          suggested: false,
          reason: "Needs more memory.",
          downloadGB: 25,
        },
        {
          id: "small",
          name: "Small",
          fits: true,
          suggested: true,
          reason: "Fits.",
          downloadGB: 6,
        },
      ],
    }),
  );
  await using _screen = await render(panel());
  await userEvent.click(page.getByRole("button", { name: "Local model", exact: true }));
  await expect.element(page.getByText("Suggested for this computer.")).toBeVisible();
  expect(document.body.innerText).toContain(summary);
  expect(state.localModel.mock.calls[0]?.[0]).toEqual({
    environmentId,
    input: { action: "inspect", mode: "room" },
  });
  expect(state.mutateProviderInstance).not.toHaveBeenCalled();
  const buttons = page.getByRole("button", { name: "Set up", exact: true });
  await expect.element(buttons.first()).toBeDisabled();
  await userEvent.click(buttons.last());
  expect(state.mutateProviderInstance.mock.calls[0]?.[0]).toMatchObject({
    operation: "upsert",
    instanceId: "pi_t3_local",
    instance: {
      driver: "pi",
      enabled: true,
      usageAccess: "denied",
      config: { managedLocal: { mode: "room", model: "small" } },
    },
  });
}
