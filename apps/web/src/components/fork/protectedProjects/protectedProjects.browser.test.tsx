import "../../../index.css";

import {
  ProjectId,
  type ProtectedAnswers,
  type ProtectedOutcome,
  type ProtectedPlan,
  ProviderDriverKind,
  ProviderInstanceId,
} from "@t3tools/contracts";
import { page, userEvent } from "vite-plus/test/browser";
import { describe, expect, it, vi } from "vite-plus/test";

import { render } from "../../../../test/render";
import { ProtectProjectDialog } from "./ProtectProjectDialog";
import { ProtectedMachines, type ProtectedMachineRow } from "./ProtectedMachines";

const NOW = 1_800_000_000_000;
const stopClock = () => vi.spyOn(Date, "now").mockReturnValue(NOW);

const officeServer = (more: Partial<ProtectedMachineRow> = {}): ProtectedMachineRow => ({
  id: "office",
  machine: "Office server",
  connected: true,
  report: { state: "closed", testedAt: new Date(NOW).toISOString(), testedMsAgo: 0 },
  reportArrivedAt: NOW,
  ...more,
});

const secretPlan = (more: Partial<ProtectedPlan> = {}): ProtectedPlan => ({
  machine: "Office server",
  host: "windows-pc",
  setup: "screen",
  project: { id: ProjectId.make("secret"), title: "Sensitive project", folder: "D:\\secret" },
  accounts: [
    {
      instanceId: ProviderInstanceId.make("codex"),
      driver: ProviderDriverKind.make("codex"),
      provider: "Codex",
      name: "work account",
      proven: true,
    },
    {
      instanceId: ProviderInstanceId.make("claude"),
      driver: ProviderDriverKind.make("claudeAgent"),
      provider: "Claude",
      name: "my account",
      proven: true,
    },
    {
      instanceId: ProviderInstanceId.make("cursor"),
      driver: ProviderDriverKind.make("cursor"),
      provider: "Cursor",
      name: "my account",
      proven: false,
    },
  ],
  otherProjects: [
    { id: ProjectId.make("game"), title: "Game mod" },
    { id: ProjectId.make("site"), title: "Old site" },
  ],
  links: [],
  oldCopies: false,
  devices: [
    { id: "phone", name: "iPhone", kind: "phone" },
    { id: "browser", name: "Browser on laptop", kind: "browser" },
    { id: "mac", name: "T3 app on laptop", kind: "desktop-app" },
  ],
  ...more,
});

const list = (
  machines: ReadonlyArray<ProtectedMachineRow>,
  more: Partial<Parameters<typeof ProtectedMachines>[0]> = {},
) => (
  <ProtectedMachines
    title="Sensitive project"
    machines={machines}
    setUp={vi.fn()}
    repair={async () => ({ result: "done" })}
    test={async () => ({ result: "done" })}
    undo={async () => ({ result: "done" })}
    {...more}
  />
);
const shields = (container: HTMLElement) =>
  container.querySelectorAll(".lucide-shield-check").length;

describe("the machines of a protected project", () => {
  it("give the shield to one machine's line, and take it away while a test runs or nobody answers", async () => {
    using _now = stopClock();
    let end: (outcome: ProtectedOutcome) => void = () => {};
    const test = () => new Promise<ProtectedOutcome>((resolve) => (end = resolve));
    const laptop: ProtectedMachineRow = {
      id: "laptop",
      machine: "Laptop",
      connected: true,
      report: { state: "none" },
      reportArrivedAt: NOW,
    };
    await using screen = await render(list([officeServer(), laptop], { test }));
    await expect.element(screen.getByText(/^Protected: tested at/)).toBeVisible();
    await expect.element(screen.getByText("Protected on 1 of 2 machines")).toBeVisible();
    await expect
      .element(screen.getByText(/This project is protected on Office server, not here\./))
      .toBeVisible();
    expect(shields(screen.container)).toBe(1);

    await userEvent.click(screen.getByRole("button", { name: "Test again" }));
    await expect.element(screen.getByText("Protected on 0 of 2 machines")).toBeVisible();
    expect(shields(screen.container)).toBe(0);
    end({ result: "done" });
    await expect.element(screen.getByText("Protected on 1 of 2 machines")).toBeVisible();

    await screen.rerender(
      list([officeServer({ connected: false, lastAnswerAt: new Date(NOW).toISOString() }), laptop]),
    );
    await expect
      .element(screen.getByText(/^Not known: Office server has not answered since/))
      .toBeVisible();
    expect(shields(screen.container)).toBe(0);
  });

  it("ask before they undo, and again before files of Free time go", async () => {
    using _now = stopClock();
    const undo = vi.fn(async (_id: string, deleteFiles: boolean): Promise<ProtectedOutcome> =>
      deleteFiles
        ? { result: "undone", left: [], atNextStart: true }
        : { result: "undo-questions", freeTimeFiles: 12, folder: "C:\\Free time" },
    );
    await using screen = await render(list([officeServer()], { undo }));
    await userEvent.click(screen.getByRole("button", { name: "Undo" }));
    expect(undo).not.toHaveBeenCalled();
    await userEvent.click(page.getByRole("alertdialog").getByRole("button", { name: "Undo" }));
    await userEvent.click(page.getByRole("button", { name: "Undo and delete the files" }));
    expect(undo.mock.calls.map(([, deleteFiles]) => deleteFiles)).toEqual([false, true]);
    await expect.element(screen.getByText(/^The protection was taken back\./)).toBeVisible();
  });
});

describe("the setup of a protected project", () => {
  it("asks every question, asks again for what setup finds, and shows what the machine says at the end", async () => {
    using _now = stopClock();
    const sent: Array<ProtectedAnswers> = [];
    const protect = async (answers: ProtectedAnswers): Promise<ProtectedOutcome> => {
      sent.push(answers);
      return sent.length === 1
        ? {
            result: "questions",
            links: [{ link: "D:\\secret\\a", target: "D:\\shared" }],
            oldCopies: true,
          }
        : { result: "done" };
    };
    await using _screen = await render(
      <ProtectProjectDialog
        plan={secretPlan()}
        line={{ state: "testing" }}
        protect={protect}
        onClose={vi.fn()}
      />,
    );
    const next = page.getByRole("button", { name: "Next" });
    await expect.element(next).toBeDisabled();
    await userEvent.click(page.getByText("Codex - work account"));
    await userEvent.click(next);

    // The app on a computer with agents has no button; the phone needs its own click.
    expect(page.getByRole("button", { name: "Allow" }).elements()).toHaveLength(2);
    await userEvent.click(page.getByRole("button", { name: "Allow" }).first());
    await expect
      .element(page.getByText(/^What you open on it travels through T3 Connect\./))
      .toBeVisible();
    await userEvent.click(
      page.getByRole("alertdialog").getByRole("button", { name: "Only in my own network" }),
    );
    await userEvent.click(page.getByRole("button", { name: "Protect" }));

    await expect.element(next).toBeDisabled();
    await userEvent.click(page.getByText("Protect it as well"));
    await expect.element(next).toBeDisabled();
    await userEvent.click(page.getByText(/^This computer keeps older copies of its drive/));
    await userEvent.click(next);
    await userEvent.click(page.getByRole("button", { name: "Protect" }));
    await expect.element(page.getByText(/^Testing now\./)).toBeVisible();
    await expect.element(page.getByText(/^Protected: tested/)).not.toBeInTheDocument();
    expect(sent[1]).toMatchObject({
      account: "codex",
      links: [{ target: "D:\\shared", protect: true }],
      removeOldCopies: true,
      devices: [
        { id: "phone", answer: "own-network" },
        { id: "browser", answer: "no" },
        { id: "mac", answer: "no" },
      ],
    });
  });
});
