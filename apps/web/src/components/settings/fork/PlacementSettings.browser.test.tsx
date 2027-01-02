import { ServerSettings } from "@t3tools/contracts";
import * as Schema from "effect/Schema";
import { useSyncExternalStore } from "react";
import { describe, expect, it, vi } from "vite-plus/test";
import { page, userEvent } from "vite-plus/test/browser";

import "~/index.css";
import { render } from "../../../../test/render";

type Settings = ServerSettings;
type UpdateOptions = { readonly onFailed?: () => void; readonly onSaved?: () => void };

const state = vi.hoisted(() => ({
  settings: {} as Settings,
  environmentIds: ["env-a"] as Array<string>,
  os: "linux" as string,
  linked: new Map<string, string>(),
  update: vi.fn((_patch: unknown, _options?: UpdateOptions) => {}),
  version: 0,
  listeners: new Set<() => void>(),
}));

/** A route change: the scope's machines change and every component using it renders again. */
function routeTo(environmentIds: Array<string>) {
  state.environmentIds = environmentIds;
  state.version += 1;
  for (const listener of state.listeners) listener();
}

const subscribe = (listener: () => void) => {
  state.listeners.add(listener);
  return () => state.listeners.delete(listener);
};

function scope() {
  useSyncExternalStore(subscribe, () => state.version);
  const environments = state.environmentIds.map((environmentId) => ({
    environmentId,
    label: environmentId,
    connection: { phase: "connected" },
    serverConfig: {
      settings: state.settings,
      environment: {
        capabilities: {},
        platform: { os: state.os, arch: "x64", machine: "server" },
      },
    },
  }));
  const targets = environments.map(({ environmentId }) => ({
    environmentId,
    label: environmentId,
    projectId: null,
    settings: state.settings,
    sources: {},
  }));
  return {
    scope: { kind: "all", label: "All", members: [], environmentIds: state.environmentIds },
    environments,
    connectedEnvironments: environments,
    environment: environments[0] ?? null,
    targets,
    target: targets.length === 1 ? targets[0] : null,
  };
}

vi.mock(import("../SettingsScopeContext"), async (original) => ({
  ...(await original()),
  useSettingsScope: scope as never,
  useOptionalSettingsScope: scope as never,
}));
vi.mock(import("../useScopedSettings"), async (original) => ({
  ...(await original()),
  useScopedSettings: ((select: (settings: Settings) => unknown) => select(state.settings)) as never,
  useScopedSettingsMixed: () => false,
  useScopedSettingsWriteAllowed: () => true,
  useUpdateScopedSettings: (() => state.update) as never,
  useClearScopedSettings: (() => vi.fn()) as never,
}));
vi.mock(import("../../../state/peerLinks"), async (original) => ({
  ...(await original()),
  useLinkedEnvironments: (() => state.linked) as never,
}));
vi.mock(import("../../../state/session"), async (original) => ({
  ...(await original()),
  useEnvironmentsWithScope: ((environments: ReadonlyArray<{ environmentId: string }>) =>
    new Set(environments.map(({ environmentId }) => environmentId))) as never,
}));

import { PlacementSettings } from "./PlacementSettings";

const decodeServerSettings = Schema.decodeUnknownSync(ServerSettings);

/** The settings a server reads from `file`, so an old, empty or bad file is tested as it loads. */
function setup(
  file: object,
  options: {
    environmentIds?: Array<string>;
    os?: string;
    linked?: Map<string, string>;
  } = {},
) {
  state.settings = decodeServerSettings(file);
  state.environmentIds = options.environmentIds ?? ["env-a"];
  state.os = options.os ?? "linux";
  state.linked = options.linked ?? new Map();
  state.update.mockReset();
}

const patches = () => state.update.mock.calls.map((call) => call[0]);

describe("PlacementSettings", () => {
  it("folds with no linked computer and nothing set, and saves only the mode a person picks", async () => {
    setup({});
    await using screen = await render(<PlacementSettings isProjectScope={false} />);

    expect(screen.getByRole("combobox", { name: "Placement mode" }).query()).toBeNull();
    expect(screen.getByRole("textbox", { name: "Labels the work needs" }).query()).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Show anyway" }));

    const mode = screen.getByRole("combobox", { name: "Placement mode" });
    const reset = screen.getByRole("button", { name: "Reset placement to default" });
    await expect.element(mode).toHaveTextContent("Enforce");
    await expect.element(reset).not.toBeInTheDocument();
    await userEvent.click(mode);
    await userEvent.click(page.getByRole("option", { name: "Advise" }));
    expect(patches()).toEqual([{ placement: { mode: "advise" } }]);

    state.settings = decodeServerSettings({ placement: { mode: "off" } });
    await screen.rerender(<PlacementSettings key="upgraded" isProjectScope={false} />);
    await expect.element(mode).toHaveTextContent("Off");
    await userEvent.click(reset);
    expect(patches()[1]).toEqual({
      placement: { mode: "enforce", labels: [], factsCommand: "", never: [], weights: {} },
    });
  });

  it("saves labels and the facts command in the stored form, and refuses another OS's path without a save", async () => {
    setup({ placement: { mode: "advise" } });
    await using screen = await render(<PlacementSettings isProjectScope={false} />);

    await userEvent.type(screen.getByRole("textbox", { name: "Placement labels" }), "GPU, cuda");
    await userEvent.tab();
    expect(patches()).toEqual([{ placement: { labels: ["gpu", "cuda"] } }]);

    const command = screen.getByRole("textbox", { name: "Facts command" });
    await userEvent.type(command, "C:\\t3\\facts.exe");
    await userEvent.tab();
    await expect.element(screen.getByRole("alert")).toBeVisible();
    expect(screen.getByRole("alert").element().textContent).toContain(
      "is not a full path on this server's OS",
    );
    expect(patches()).toHaveLength(1);

    await userEvent.clear(command);
    await userEvent.type(command, "/opt/t3-placement/facts.sh");
    await userEvent.tab();
    expect(patches()[1]).toEqual({ placement: { factsCommand: "/opt/t3-placement/facts.sh" } });
  });

  it("shows a value the file could not read, and a change sends every field so the server takes it", async () => {
    setup({ placement: { mode: "advise", label: ["typo"] } });
    await using screen = await render(<PlacementSettings isProjectScope={false} />);

    await expect.element(screen.getByText('{"mode":"advise","label":["typo"]}')).toBeVisible();
    await expect
      .element(screen.getByRole("combobox", { name: "Placement mode" }))
      .toHaveTextContent("Off");
    await userEvent.click(screen.getByRole("combobox", { name: "Placement mode" }));
    await userEvent.click(page.getByRole("option", { name: "Advise" }));
    expect(patches()).toEqual([
      {
        placement: {
          mode: "advise",
          labels: [],
          factsCommand: "",
          never: [],
          weights: {},
          unreadable: { mode: "advise", label: ["typo"] },
        },
      },
    ]);
  });

  it("lists each linked machine by name under Advanced and saves its weight", async () => {
    setup(
      { placement: { weights: { "env-gone": "manual" } } },
      { linked: new Map([["env-b", "Build box"]]) },
    );
    await using screen = await render(<PlacementSettings isProjectScope={false} />);

    await userEvent.click(screen.getByRole("button", { name: /Advanced/ }));
    await expect.element(screen.getByText("(not linked now)")).toBeVisible();
    await userEvent.click(screen.getByRole("combobox", { name: "Weight of Build box" }));
    await userEvent.click(page.getByRole("option", { name: "Prefer" }));
    // Only that machine's weight, so another window's weight for another machine stays.
    expect(patches()).toEqual([{ placement: { weights: { "env-b": "prefer" } } }]);
    await userEvent.click(screen.getByRole("button", { name: "Remove the weight of env-gone" }));
    expect(patches()[1]).toEqual({ placement: { weights: { "env-gone": null } } });
  });

  it("never saves a typed draft to another machine after a route change with no blur", async () => {
    setup({ placement: { mode: "advise" } });
    const savedTo: Array<string> = [];
    state.update.mockImplementation(() => {
      savedTo.push(state.environmentIds.join(","));
    });
    await using screen = await render(<PlacementSettings isProjectScope={false} />);

    // Typed in env-a, still focused; the route moves to env-b (same empty labels), no blur.
    await userEvent.type(screen.getByRole("textbox", { name: "Placement labels" }), "gpu");
    routeTo(["env-b"]);
    await expect.element(screen.getByRole("textbox", { name: "Placement labels" })).toHaveValue("");
    await userEvent.click(screen.getByRole("textbox", { name: "Placement labels" }));
    await userEvent.tab();
    expect(savedTo).not.toContain("env-b");
  });

  it("asks for one environment when several are selected, since placement describes one machine", async () => {
    setup({}, { environmentIds: ["env-a", "env-b"] });
    await using screen = await render(<PlacementSettings isProjectScope={false} />);

    await expect.element(screen.getByText(/Select one environment to see it/)).toBeVisible();
    expect(screen.getByRole("combobox", { name: "Placement mode" }).query()).toBeNull();
  });

  it("shows only the needs on a project screen, and saves them as labels", async () => {
    setup({ placementNeeds: ["gpu"] });
    await using screen = await render(<PlacementSettings isProjectScope />);

    expect(screen.getByRole("combobox", { name: "Placement mode" }).query()).toBeNull();
    const needs = screen.getByRole("textbox", { name: "Labels the work needs" });
    await expect.element(needs).toHaveValue("gpu");
    await userEvent.type(needs, " CUDA");
    await userEvent.tab();
    expect(patches()).toEqual([{ placementNeeds: ["gpu", "cuda"] }]);
  });
});
