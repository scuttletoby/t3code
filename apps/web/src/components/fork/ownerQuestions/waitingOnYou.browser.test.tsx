// Does the list say what waits, and does "Accept all" show every exact answer before it posts one?
// Order, grouping, posting and its failures: waitingList.logic.test.ts, ownerAnswer.logic.test.ts.
import {
  EnvironmentId,
  IssueTrackerKind,
  ProjectId,
  type OwnerQuestionEntry,
} from "@t3tools/contracts";
import { expect, it } from "vite-plus/test";
import { page, userEvent } from "vite-plus/test/browser";

import "~/index.css";
import { render } from "../../../../test/render";
import type { QuestionItem, WaitingList } from "./useWaitingList";
import { waitingGroups } from "./waitingList.logic";
import { WaitingOnYouList } from "./WaitingOnYouPage";

const question = (number: number, text: string, answer: string, quick: boolean): QuestionItem => {
  const entry: OwnerQuestionEntry = {
    environmentId: EnvironmentId.make("desk"),
    projectTitle: "Shop",
    createdAt: "2026-10-01T00:00:00.000Z",
    closedAt: null,
    projectId: ProjectId.make("shop"),
    tracker: IssueTrackerKind.make("github"),
    host: "github.com",
    scope: "example/shop",
    key: `${number}`,
    displayKey: `#${number}`,
    url: `https://github.com/example/shop/issues/${number}`,
    title: `Owner question: ${text}`,
    labels: [{ name: "status:needs-owner-decision", color: null }],
    state: { category: "open", name: "Open" },
    author: null,
    assignees: [],
    commentCount: 0,
    updatedAt: "2026-10-01T00:00:00.000Z",
  };
  return {
    kind: "question",
    key: entry.url,
    stops: false,
    since: null,
    question: {
      entry,
      text,
      recommendation: `${answer} (sure)`,
      answer,
      until: null,
      askedAt: null,
      again: null,
      quick,
      shown: null,
    },
  };
};

const list = (rows: ReadonlyArray<QuestionItem>, incomplete = false): WaitingList => ({
  groups: waitingGroups(rows, (row): row is QuestionItem => row.question.quick),
  guards: {
    rows: [],
    problem: null,
    loading: false,
    pressing: new Set(),
    decide: () => Promise.resolve(),
    dismiss: () => undefined,
    refresh: () => undefined,
  },
  environments: [],
  isPending: false,
  checking: false,
  incomplete,
  requestsHidden: false,
  problems: {
    messages: [],
    cut: [],
    staleAnswers: false,
    hiddenQuestions: false,
    machines: incomplete ? ["Desk"] : [],
  },
  refresh: () => undefined,
});

const PLAN = question(41, "Move to the paid plan?", "yes, the small plan", false);

it("shows a question without tracker words, and never says nothing waits while a machine is unread", async () => {
  await using screen = await render(<WaitingOnYouList list={list([PLAN])} />);
  expect(screen.container.textContent).toContain("1 thing waits on you");
  expect(screen.container.textContent).toContain("Recommended: yes, the small plan (sure)");
  expect(screen.container.textContent).not.toMatch(/Owner question|status:needs-owner-decision/i);

  await screen.rerender(<WaitingOnYouList list={list([], true)} />);
  expect(screen.container.textContent).toContain("Some requests couldn’t be checked.");
  expect(screen.container.textContent).toContain("Not everything could be checked on Desk.");
  expect(screen.container.textContent).not.toContain("Nothing is waiting");

  await screen.rerender(<WaitingOnYouList list={list([])} />);
  expect(screen.container.textContent).toContain("Nothing is waiting on you");
});

it("shows every exact answer before Accept all posts, and leaves out the unticked one", async () => {
  const quick = [
    question(15, "Show prices with tax?", "yes, with tax", true),
    question(21, "Group photos by month?", "yes, by month", true),
  ];
  await using screen = await render(<WaitingOnYouList list={list([PLAN, ...quick])} />);
  await userEvent.click(screen.getByRole("button", { name: "Accept all 2…" }));
  const dialog = page.getByRole("dialog");
  await expect.element(dialog.getByText(/Your answer: yes, with tax$/)).toBeVisible();
  await expect.element(dialog.getByText(/Your answer: yes, by month$/)).toBeVisible();
  // What needs thought is never accepted with the rest.
  expect(dialog.getByText("Move to the paid plan?").elements()).toHaveLength(0);
  await userEvent.click(dialog.getByRole("checkbox", { name: /Group photos/ }));
  await expect.element(dialog.getByRole("button", { name: "Post 1 answer" })).toBeEnabled();
});

it("puts a row's button below its text on a phone", async () => {
  await page.viewport(390, 800);
  try {
    await using screen = await render(<WaitingOnYouList list={list([PLAN])} />);
    const text = screen.getByText("Recommended:").element().closest("p")!.getBoundingClientRect();
    const button = screen
      .getByRole("button", { name: "Answer", exact: true })
      .element()
      .getBoundingClientRect();
    expect(button.top).toBeGreaterThanOrEqual(text.bottom);
    expect(button.left).toBe(text.left);
    expect(text.width).toBeGreaterThan(280);
  } finally {
    await page.viewport(1280, 800);
  }
});
