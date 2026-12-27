// A role thread's kept question as an answer card in the composer's banners: does the card
// show the thread's open question, send the answer once (Enter included, never the composer around
// it; typed text replaces a single pick), keep the card with a note when the answer could not be
// sent or came too late, keep it through a failed read, and go on Dismiss? The server calls and the thread's shell are stubbed.
import type { ScopedThreadRef } from "@t3tools/contracts/environment";
import type { RoleQuestionCard } from "@t3tools/contracts/rpc";
import { describe, expect, it, onTestFinished, vi } from "vite-plus/test";
import { userEvent } from "vite-plus/test/browser";

import "~/index.css";
import { render } from "../../../../test/render";
import { ComposerBannerStack } from "../../chat/ComposerBannerStack";

const state = vi.hoisted(() => ({
  cards: [] as unknown[],
  failed: false,
  reads: 0,
  updatedAt: "2026-12-12T10:00:00.000Z",
  answer: vi.fn(async (_id: string, _answers: unknown) => "answered" as string),
  dismiss: vi.fn(async (_id: string) => "dismissed" as string),
}));

vi.mock(import("../../../state/entities"), async (original) => ({
  ...(await original()),
  useQuietThreadShell: (() => ({ updatedAt: state.updatedAt })) as never,
}));
vi.mock(import("./roleQuestionsApi"), () => ({
  readRoleQuestions: (async () => {
    state.reads += 1;
    return state.failed ? { type: "failed" } : { type: "read", questions: state.cards };
  }) as never,
  answerRoleQuestion: state.answer as never,
  dismissRoleQuestion: state.dismiss as never,
}));

const { useRoleQuestionItems } = await import("./useRoleQuestionItems");

const REF = { environmentId: "env-a", threadId: "thread-orch" } as unknown as ScopedThreadRef;

const card: RoleQuestionCard = {
  id: "owner-question:1",
  threadId: "thread-orch" as RoleQuestionCard["threadId"],
  role: "orchestrator",
  askedAt: "2026-12-12T09:00:00.000Z",
  questions: [
    {
      id: "branch",
      header: "Branch",
      question: "Which branch?",
      options: [
        { label: "main", description: "the default branch" },
        { label: "next", description: "the next release" },
      ],
    },
  ],
};

function Banners() {
  return <ComposerBannerStack items={useRoleQuestionItems(REF)} />;
}

describe("a role thread's kept question card", () => {
  it("sends the answer once, never the composer, and goes", async () => {
    state.cards = [card];
    state.answer.mockClear();
    state.answer.mockResolvedValue("answered");
    const composerSubmit = vi.fn((event: { preventDefault: () => void }) => event.preventDefault());
    const keepPage = (event: Event) => event.preventDefault();
    document.addEventListener("submit", keepPage, true);
    onTestFinished(() => document.removeEventListener("submit", keepPage, true));
    await using screen = await render(
      <form onSubmit={composerSubmit}>
        <Banners />
      </form>,
      { router: false },
    );
    await expect.element(screen.getByText("The orchestrator asked you")).toBeVisible();
    await expect.element(screen.getByRole("button", { name: "Answer" })).toBeDisabled();
    await screen.getByRole("button", { name: "next" }).click();
    await screen.getByLabelText("Branch: your answer").fill("after the freeze");
    await userEvent.keyboard("{Enter}");
    await vi.waitFor(() =>
      expect(state.answer).toHaveBeenCalledWith("env-a", card.id, { branch: "after the freeze" }),
    );
    expect(state.answer).toHaveBeenCalledTimes(1);
    expect(composerSubmit).not.toHaveBeenCalled();
    await expect.element(screen.getByText("The orchestrator asked you")).not.toBeInTheDocument();
  });

  it("keeps the card with a note when the answer was not sent; Dismiss closes it", async () => {
    state.cards = [card];
    state.answer.mockClear();
    state.answer.mockResolvedValue("unsent");
    state.dismiss.mockClear();
    await using screen = await render(<Banners />, { router: false });
    await screen.getByRole("button", { name: "main" }).click();
    await screen.getByRole("button", { name: "Answer" }).click();
    await expect.element(screen.getByRole("alert")).toMatchTextContent("could not be sent");
    await screen.getByRole("button", { name: "Dismiss" }).click();
    await vi.waitFor(() => expect(state.dismiss).toHaveBeenCalledWith("env-a", card.id));
    await expect.element(screen.getByText("The orchestrator asked you")).not.toBeInTheDocument();
  });

  it("keeps the typed text through a failed read, and says so when the answer came too late", async () => {
    state.cards = [card];
    state.answer.mockResolvedValue("already_answered");
    onTestFinished(() => {
      state.failed = false;
    });
    await using screen = await render(<Banners />, { router: false });
    const field = screen.getByLabelText("Branch: your answer");
    await field.fill("release");
    const readAgain = async (updatedAt: string) => {
      const reads = state.reads;
      state.updatedAt = updatedAt;
      await screen.rerender(<Banners />);
      await vi.waitFor(() => expect(state.reads).toBeGreaterThan(reads));
    };
    state.failed = true;
    await readAgain("2026-12-12T10:01:00.000Z");
    await expect.element(field).toHaveValue("release");
    await screen.getByRole("button", { name: "Answer" }).click();
    await expect.element(screen.getByRole("alert")).toMatchTextContent("already has an answer");
    // The server lists it no more: the note stays until it is read.
    state.failed = false;
    state.cards = [];
    await readAgain("2026-12-12T10:02:00.000Z");
    await expect.element(field).toHaveValue("release");
    await screen.getByRole("button", { name: "Close" }).click();
    await expect.element(screen.getByText("The orchestrator asked you")).not.toBeInTheDocument();
  });
});
