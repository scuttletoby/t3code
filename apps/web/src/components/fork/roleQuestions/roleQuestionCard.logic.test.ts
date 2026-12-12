import type { RoleQuestionCard } from "@t3tools/contracts";
import { describe, expect, it } from "vite-plus/test";

import {
  actionNote,
  answersOf,
  hasAnswer,
  pickOption,
  type RoleQuestionDraft,
  takesText,
  typeAnswer,
} from "./roleQuestionCard.logic";

type Question = RoleQuestionCard["questions"][number];

const option = (label: string) => ({ label, description: `${label} option` });
const single: Question = {
  id: "branch",
  header: "Branch",
  question: "Which branch?",
  options: [option("main"), option("next")],
};
const multi: Question = { ...single, id: "checks", multiSelect: true };
const closed: Question = { ...single, id: "closed", allowCustomAnswer: false };
const open: Question = { id: "why", header: "Why", question: "Why now?", options: [] };

describe("role question card form (#808)", () => {
  it("picks, toggles and types into the answers the server gets", () => {
    let draft: RoleQuestionDraft = {};
    expect(hasAnswer([single, multi, open], draft)).toBe(false);

    // A single-select keeps the last pick; a second press on it unpicks it.
    draft = pickOption(draft, single, "main");
    draft = pickOption(draft, single, "next");
    expect(answersOf([single], draft)).toEqual({ branch: "next" });
    expect(answersOf([single], pickOption(draft, single, "next"))).toEqual({});

    // A multi-select toggles each; typed text joins the picks; blank text is no answer.
    draft = pickOption(draft, multi, "main");
    draft = pickOption(draft, multi, "next");
    draft = typeAnswer(draft, multi.id, "  both  ");
    draft = typeAnswer(draft, open.id, "   ");
    expect(answersOf([single, multi, open], draft)).toEqual({
      branch: "next",
      checks: ["main", "next", "both"],
    });
    expect(hasAnswer([open], draft)).toBe(false);

    // A question that takes no text of its own ignores what was typed.
    expect(takesText(closed)).toBe(false);
    expect(takesText(open)).toBe(true);
    expect(answersOf([closed], typeAnswer({}, closed.id, "mine"))).toEqual({});
  });

  it("drops the card once the question is closed, keeps it with a note otherwise", () => {
    const rows = [
      ["answered", null],
      ["dismissed", null],
      ["already_answered", null],
      ["withdrawn", null],
      ["unknown", null],
      ["empty", /at least one/],
      ["unknown_question", /changed/],
      ["unsent", /could not be sent/],
      ["unreadable", /not sent twice/],
    ] as const;
    for (const [state, note] of rows) {
      const got = actionNote(state);
      if (note === null) expect(got, state).toBeNull();
      else expect(got, state).toMatch(note);
    }
  });
});
