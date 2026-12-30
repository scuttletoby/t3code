import { LOCAL_MODEL_INSTANCE } from "@t3tools/contracts/rpc";
import type { ProviderInstanceId } from "@t3tools/contracts/providerInstance";
import * as AsyncResult from "effect/reactivity/AsyncResult";
import type { ReactElement } from "react";
import { expect, type Mock } from "vite-plus/test";
import { page, userEvent } from "vite-plus/test/browser";
import { render } from "../../../../test/render";

export async function checkLocalSetup(
  setup: () => Promise<void>,
  panel: (options?: { openInstanceId: ProviderInstanceId }) => ReactElement,
  environmentId: string,
  state: { openInstance: Mock; localModel: Mock; mutateProviderInstance: Mock },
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
          abilities: ["Coding"],
          fits: false,
          suggested: false,
          reason: "Needs more memory.",
          downloadGB: 25,
        },
        {
          id: "small",
          name: "Small",
          abilities: ["Writing and questions", "Coding"],
          fits: true,
          suggested: true,
          reason: "Fits.",
          downloadGB: 6,
        },
      ],
    }),
  );
  await using screen = await render(panel());
  await userEvent.click(page.getByRole("button", { name: "Local model", exact: true }));
  expect(state.openInstance).toHaveBeenCalledWith(LOCAL_MODEL_INSTANCE);
  await screen.rerender(panel({ openInstanceId: LOCAL_MODEL_INSTANCE }));
  await expect.element(page.getByText("Suggested for this computer.")).toBeVisible();
  expect(document.body.innerText).toContain(summary);
  expect(state.localModel.mock.calls[0]?.[0]).toEqual({
    environmentId,
    input: { action: "inspect", mode: "room", wish: "Coding" },
  });
  expect(state.mutateProviderInstance).not.toHaveBeenCalled();
  const blocked = page.getByRole("button", { name: "Set up Large" });
  await expect.element(blocked).toHaveAttribute("aria-disabled", "true");
  await expect.element(blocked).toHaveAccessibleDescription(/Needs more memory/);
  const wish = page.getByRole("combobox", { name: "What do you want to do?" });
  wish.element().focus();
  await userEvent.tab();
  await expect.element(blocked).toHaveFocus();
  await userEvent.keyboard("{Enter}");
  const again = page.getByRole("button", { name: "Check again" });
  const pending = Promise.withResolvers<ReturnType<typeof AsyncResult.success>>();
  state.localModel.mockReturnValueOnce(pending.promise);
  await userEvent.click(again);
  await expect.element(page.getByText("Checking this computer…")).toBeVisible();
  await userEvent.click(again);
  await expect.element(blocked).toBeVisible();
  const stale = "Previous graphics card";
  pending.resolve(AsyncResult.success({ summary: stale, choices: [] }));
  await userEvent.click(wish);
  await userEvent.click(page.getByRole("option", { name: "Writing and questions" }));
  await expect.element(blocked).toBeVisible();
  expect(state.localModel.mock.calls.at(-1)?.[0].input.wish).toBe("Writing and questions");
  expect(document.body.innerText).not.toContain(stale);
  expect(state.mutateProviderInstance).not.toHaveBeenCalled();
  await userEvent.click(page.getByRole("button", { name: "Set up Small" }));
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
