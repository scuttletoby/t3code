// Fork (issue 885): the Host tools section on Settings → Fork. Each test names the question it
// answers; every save must be the whole value, as the server requires.
import { ServerSettings } from "@t3tools/contracts/settings";
import * as Schema from "effect/Schema";
import { page } from "vite-plus/test/browser";
import { describe, expect, it, vi } from "vite-plus/test";
import { userEvent } from "vite-plus/test/browser";

import "~/index.css";
import { render } from "../../../../test/render";

type Links = Array<{ environmentId: string; label: string }> | "loading" | { error: string };

const state = vi.hoisted(() => ({
  settings: {} as ServerSettings,
  targets: 1,
  links: [] as Links,
  update: vi.fn((_patch: unknown) => {}),
  refresh: vi.fn(() => {}),
}));

function scope() {
  const targets = Array.from({ length: state.targets }, (_, index) => ({
    environmentId: `env-${index}`,
    label: `env-${index}`,
    projectId: null,
    settings: state.settings,
    sources: {},
  }));
  const environments = targets.map(({ environmentId }) => ({
    environmentId,
    label: environmentId,
    connection: { phase: "connected" },
    serverConfig: {
      settings: state.settings,
      environment: { capabilities: {}, platform: { os: "linux", arch: "x64", machine: "server" } },
    },
  }));
  return {
    scope: {
      kind: "all",
      label: "All",
      members: [],
      environmentIds: environments.map(({ environmentId }) => environmentId),
    },
    environments,
    connectedEnvironments: environments,
    environment: environments[0] ?? null,
    targets,
    target: targets[0] ?? null,
  };
}

vi.mock(import("../SettingsScopeContext"), async (original) => ({
  ...(await original()),
  useSettingsScope: scope as never,
  useOptionalSettingsScope: scope as never,
}));
vi.mock(import("../useScopedSettings"), async (original) => ({
  ...(await original()),
  useScopedSettingsWriteAllowed: () => true,
  useUpdateScopedSettings: (() => state.update) as never,
}));
vi.mock(import("../../../state/session"), async (original) => ({
  ...(await original()),
  useEnvironmentsWithScope: ((environments: ReadonlyArray<{ environmentId: string }>) =>
    new Set(environments.map(({ environmentId }) => environmentId))) as never,
}));
vi.mock(import("../../../state/query"), async (original) => ({
  ...(await original()),
  useEnvironmentQuery: (() =>
    state.links === "loading"
      ? { data: null, error: null, isPending: true, refresh: state.refresh }
      : "error" in state.links
        ? { data: null, error: state.links.error, isPending: false, refresh: state.refresh }
        : {
            data: { links: state.links },
            error: null,
            isPending: false,
            refresh: state.refresh,
          }) as never,
}));
vi.mock(import("../../../state/entities"), async (original) => ({
  ...(await original()),
  useProjects: (() => [
    { environmentId: "env-0", id: "project-game", title: "Game" },
    { environmentId: "env-0", id: "project-site", title: "Site" },
    { environmentId: "env-1", id: "project-other", title: "Elsewhere" },
  ]) as never,
}));

import { HostToolsSettings } from "./HostToolsSettings";

const decode = Schema.decodeUnknownSync(ServerSettings);

function setup(hostTools: unknown, changes: { targets?: number; links?: Links } = {}) {
  state.settings = decode(hostTools === undefined ? {} : { hostTools });
  state.targets = changes.targets ?? 1;
  state.links = changes.links ?? [{ environmentId: "pc", label: "Desk PC" }];
  state.update.mockReset();
  state.refresh.mockReset();
}

describe("HostToolsSettings", () => {
  it("is one row with no linked computer and nothing set, and lists a stored entry in full", async () => {
    setup(undefined, { links: [] });
    {
      await using screen = await render(<HostToolsSettings />);
      await expect.element(screen.getByText(/For a second computer/)).toBeInTheDocument();
      expect(screen.getByText("Game").query()).toBeNull();
    }
    setup({ computers: { pc: "off" }, projects: [] }, { links: [] });
    await using screen = await render(<HostToolsSettings />);
    await expect.element(screen.getByText("Game")).toBeInTheDocument();
  });

  it("lists the machine's linked computers, on by default, and its own projects, off by default", async () => {
    setup(undefined);
    {
      await using screen = await render(<HostToolsSettings />);
      await expect.element(screen.getByText("Desk PC")).toBeInTheDocument();
      await expect.element(screen.getByText("On", { exact: true }).first()).toBeInTheDocument();
      const game = screen.getByRole("switch", { name: "Game may use host tools" });
      await expect.element(game).not.toBeChecked();
      await expect
        .element(screen.getByRole("switch", { name: "Site may use host tools" }))
        .not.toBeChecked();
      // Another machine's project is not this machine's to allow.
      await expect.element(screen.getByText("Elsewhere")).not.toBeInTheDocument();
    }
  });

  it("allowing a project saves the whole value with it added", async () => {
    setup({ computers: { pc: "off" }, projects: ["project-site"] });
    {
      await using screen = await render(<HostToolsSettings />);
      await userEvent.click(screen.getByRole("switch", { name: "Game may use host tools" }));
      expect(state.update).toHaveBeenCalledWith({
        hostTools: { computers: { pc: "off" }, projects: ["project-site", "project-game"] },
      });
    }
  });

  it("switching a computer off saves it; on again removes its entry", async () => {
    setup({ computers: {}, projects: ["project-game"] });
    {
      await using screen = await render(<HostToolsSettings />);
      await userEvent.click(screen.getByRole("combobox", { name: "Host tools on Desk PC" }));
      await userEvent.click(page.getByRole("option", { name: "Off", exact: true }));
      expect(state.update).toHaveBeenLastCalledWith({
        hostTools: { computers: { pc: "off" }, projects: ["project-game"] },
      });
    }
    setup({ computers: { pc: "off" }, projects: [] });
    {
      await using again = await render(<HostToolsSettings />);
      await userEvent.click(again.getByRole("combobox", { name: "Host tools on Desk PC" }));
      await userEvent.click(page.getByRole("option", { name: "On", exact: true }));
      expect(state.update).toHaveBeenLastCalledWith({
        hostTools: { computers: {}, projects: [] },
      });
    }
  });

  it("Off until saves nothing until a time ahead is set, then saves it as an ISO time", async () => {
    setup({ computers: {}, projects: [] });
    {
      await using screen = await render(<HostToolsSettings />);
      await userEvent.click(screen.getByRole("combobox", { name: "Host tools on Desk PC" }));
      await userEvent.click(page.getByRole("option", { name: "Off until…" }));
      expect(state.update).not.toHaveBeenCalled();
      const field = screen.getByLabelText("Host tools on Desk PC: off until");
      await userEvent.fill(field, "2020-01-01T08:00");
      await userEvent.click(screen.getByRole("button", { name: "Set" }));
      await expect.element(screen.getByText(/Pick a time ahead/)).toBeInTheDocument();
      expect(state.update).not.toHaveBeenCalled();
      await userEvent.fill(field, "2099-06-01T08:30");
      await userEvent.click(screen.getByRole("button", { name: "Set" }));
      expect(state.update).toHaveBeenCalledWith({
        hostTools: {
          computers: { pc: { offUntil: new Date("2099-06-01T08:30").toISOString() } },
          projects: [],
        },
      });
    }
  });

  it("an entry for a computer no longer linked shows, and Remove deletes it", async () => {
    setup({ computers: { gone: "off" }, projects: [] });
    {
      await using screen = await render(<HostToolsSettings />);
      await expect.element(screen.getByText(/no longer linked/)).toBeInTheDocument();
      await userEvent.click(screen.getByRole("button", { name: "Remove" }));
      expect(state.update).toHaveBeenCalledWith({ hostTools: { computers: {}, projects: [] } });
    }
  });

  it("an unreadable value shows its text, hides the switches, and Reset replaces it whole", async () => {
    setup({ computers: { pc: "maybe" }, projects: ["project-game"] });
    {
      await using screen = await render(<HostToolsSettings />);
      await expect.element(screen.getByRole("alert")).toMatchTextContent("cannot be read");
      await expect.element(screen.getByText(/"maybe"/)).toBeInTheDocument();
      await expect
        .element(screen.getByRole("switch", { name: "Game may use host tools" }))
        .not.toBeInTheDocument();
      await userEvent.click(screen.getByRole("button", { name: "Reset host tools to default" }));
      expect(state.update).toHaveBeenCalledWith({ hostTools: { computers: {}, projects: [] } });
    }
  });

  it("while the linked computers load, shows no computer row, so no Remove of a stored entry", async () => {
    setup({ computers: { pc: "off" }, projects: [] }, { links: "loading" });
    {
      await using screen = await render(<HostToolsSettings />);
      await expect.element(screen.getByText("Loading linked computers…")).toBeInTheDocument();
      await expect
        .element(screen.getByRole("list", { name: "Linked computers" }))
        .not.toBeInTheDocument();
      await expect.element(screen.getByText(/no longer linked/)).not.toBeInTheDocument();
      await expect.element(screen.getByRole("button", { name: "Remove" })).not.toBeInTheDocument();
      expect(state.update).not.toHaveBeenCalled();
    }
  });

  it("when the linked computers fail to load, shows the error and Retry and no computer row", async () => {
    setup({ computers: { pc: "off" }, projects: [] }, { links: { error: "Machine offline." } });
    {
      await using screen = await render(<HostToolsSettings />);
      await expect
        .element(screen.getByRole("alert"))
        .toMatchTextContent("Could not load this machine's linked computers: Machine offline.");
      await expect
        .element(screen.getByRole("list", { name: "Linked computers" }))
        .not.toBeInTheDocument();
      await expect.element(screen.getByRole("button", { name: "Remove" })).not.toBeInTheDocument();
      await userEvent.click(screen.getByRole("button", { name: "Retry" }));
      expect(state.refresh).toHaveBeenCalledTimes(1);
      expect(state.update).not.toHaveBeenCalled();
    }
  });

  it("an Off until time that has passed shows On in the picker, with when it came back on", async () => {
    setup({ computers: { pc: { offUntil: "2020-01-01T08:00:00Z" } }, projects: [] });
    {
      await using screen = await render(<HostToolsSettings />);
      await expect.element(screen.getByText(/^On again since /)).toBeInTheDocument();
      await expect
        .element(screen.getByRole("combobox", { name: "Host tools on Desk PC" }))
        .toMatchTextContent(/^\s*On\s*$/);
      await expect
        .element(screen.getByLabelText("Host tools on Desk PC: off until"))
        .not.toBeInTheDocument();
    }
  });

  it("a listed project id this machine does not know stays listed, and switching it off removes it", async () => {
    setup({ computers: {}, projects: ["project-gone", "project-game"] });
    {
      await using screen = await render(<HostToolsSettings />);
      await expect
        .element(screen.getByText(/not a project here; kept as written/))
        .toBeInTheDocument();
      const gone = screen.getByRole("switch", { name: "project-gone may use host tools" });
      await expect.element(gone).toBeChecked();
      await userEvent.click(gone);
      expect(state.update).toHaveBeenCalledWith({
        hostTools: { computers: {}, projects: ["project-game"] },
      });
    }
  });

  it("a computer whose id is an Object name such as constructor reads and saves as its own entry", async () => {
    setup(undefined, { links: [{ environmentId: "constructor", label: "Odd PC" }] });
    {
      await using screen = await render(<HostToolsSettings />);
      const picker = screen.getByRole("combobox", { name: "Host tools on Odd PC" });
      await expect.element(picker).toMatchTextContent(/^\s*On\s*$/);
      await userEvent.click(picker);
      await userEvent.click(page.getByRole("option", { name: "Off", exact: true }));
      expect(state.update).toHaveBeenLastCalledWith({
        hostTools: { computers: { constructor: "off" }, projects: [] },
      });
    }
    setup(
      { computers: { constructor: "off" }, projects: [] },
      { links: [{ environmentId: "constructor", label: "Odd PC" }] },
    );
    {
      await using again = await render(<HostToolsSettings />);
      const picker = again.getByRole("combobox", { name: "Host tools on Odd PC" });
      await expect.element(picker).toMatchTextContent(/^\s*Off\s*$/);
      await userEvent.click(picker);
      await userEvent.click(page.getByRole("option", { name: "On", exact: true }));
      expect(state.update).toHaveBeenLastCalledWith({ hostTools: { computers: {}, projects: [] } });
    }
  });

  it("with two machines selected, asks for one and offers no switch", async () => {
    setup(undefined, { targets: 2 });
    {
      await using screen = await render(<HostToolsSettings />);
      await expect.element(screen.getByText(/Select one environment/)).toBeInTheDocument();
      await expect.element(screen.getByText("Desk PC")).not.toBeInTheDocument();
    }
  });
});
