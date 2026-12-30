import { EnvironmentId, ProjectId } from "@t3tools/contracts/baseSchemas";
import { IssueTrackerKind } from "@t3tools/contracts/issue";
import { ProviderDriverKind, ProviderInstanceId } from "@t3tools/contracts/providerInstance";
import {
  DEFAULT_OWNER_QUESTION_RULE,
  waitingOnYou,
  type OwnerQuestionEntry,
} from "@t3tools/contracts/settings";
import { expect, it, vi } from "vite-plus/test";
import { page, userEvent } from "vite-plus/test/browser";

import "~/index.css";
import { render } from "../../../../test/render";
import { needsYou } from "./needsYou.logic";
import { NeedsYouOnMachines } from "./NeedsYouOnMachines";
import { WaitingQuestions } from "./WaitingOnYouPage";

it("shows the question without tracker labels and hides it once answered", async () => {
  const issue: OwnerQuestionEntry = {
    environmentId: EnvironmentId.make("desk"),
    projectTitle: "App",
    createdAt: "2026-10-01T00:00:00.000Z",
    closedAt: null,
    projectId: ProjectId.make("app"),
    tracker: IssueTrackerKind.make("github"),
    host: "github.com",
    scope: "example/app",
    key: "7",
    displayKey: "#7",
    url: "https://github.com/example/app/issues/7",
    title: "Owner question: Should we ship today?",
    labels: [
      { name: "status:needs-owner-decision", color: null },
      { name: "release", color: null },
    ],
    state: { category: "open", name: "Open" },
    author: null,
    assignees: [],
    commentCount: 0,
    updatedAt: "2026-10-01T00:00:00.000Z",
  };
  const open = vi.fn();
  const questions = (comments: { body: string }[], complete = true) => (
    <WaitingQuestions
      view={waitingOnYou(
        [issue],
        () => ({ comments, labelEvents: [] }),
        DEFAULT_OWNER_QUESTION_RULE,
      )}
      complete={complete}
      emptyTitle="No question is waiting"
      open={open}
    />
  );
  await using screen = await render(questions([]));
  expect(screen.container.textContent).not.toMatch(
    /Owner question|status:needs-owner-decision|release/i,
  );
  await userEvent.click(screen.getByText("Should we ship today?", { exact: true }));
  expect(open).toHaveBeenCalledWith(expect.objectContaining({ url: issue.url }));
  const answered = [{ body: "Owner decision: Yes." }];
  await screen.rerender(questions(answered));
  expect(screen.container.textContent).not.toContain("Should we ship today?");
  expect(screen.container.textContent).toContain(
    "When an agent needs your help, you’ll see the question or next step here.",
  );
  await screen.rerender(questions(answered, false));
  expect(screen.container.textContent).toContain(
    "Some issues couldn’t be checked. There may still be questions for you.",
  );
  expect(screen.container.textContent).not.toMatch(/Owner question|status:needs-owner-decision/i);
});

it("names a signed-out provider once and keeps its settings button below the text on phones", async () => {
  const view = needsYou(
    [{ environmentId: EnvironmentId.make("desk"), label: "Desk", connected: true }],
    () => [
      {
        instanceId: ProviderInstanceId.make("codex"),
        driver: ProviderDriverKind.make("codex"),
        enabled: true,
        installed: true,
        status: "error",
        auth: { status: "unauthenticated" },
        message: "Codex is signed out.",
        setup: { canAuthenticate: true, canInstall: false },
        checkedAt: "2026-10-01T00:00:00.000Z",
        version: "1.0.0",
        models: [],
        slashCommands: [],
        skills: [],
      },
    ],
  );
  await page.viewport(390, 800);
  try {
    await using screen = await render(<NeedsYouOnMachines view={view} />);
    expect(
      screen.getByText("Codex is signed out on Desk", { exact: true }).element(),
    ).toBeVisible();
    const text = screen
      .getByText("Open provider settings to sign in.", { exact: true })
      .element()
      .getBoundingClientRect();
    const button = screen
      .getByRole("button", { name: "Provider settings" })
      .element()
      .getBoundingClientRect();
    expect(button.top).toBeGreaterThanOrEqual(text.bottom);
    expect(button.left).toBe(text.left);
    expect(text.width).toBeGreaterThan(300);
    expect(screen.container.textContent?.match(/Codex/g)).toHaveLength(1);
  } finally {
    await page.viewport(1280, 800);
  }
});
