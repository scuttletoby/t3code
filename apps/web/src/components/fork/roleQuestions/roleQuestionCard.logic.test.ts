import type { RoleQuestionCard } from "@t3tools/contracts/rpc";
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
    draft = typeAnswer(draft, multi, "  both  ");
    draft = typeAnswer(draft, open, "   ");
    expect(answersOf([single, multi, open], draft)).toEqual({
      branch: "next",
      checks: ["main", "next", "both"],
    });
    expect(hasAnswer([open], draft)).toBe(false);

    // A single-select sends one answer: text replaces the pick, a pick the text.
    draft = typeAnswer(draft, single, "release");
    expect(answersOf([single], draft)).toEqual({ branch: "release" });
    expect(answersOf([single], pickOption(draft, single, "main"))).toEqual({ branch: "main" });

    // A question that takes no text of its own ignores what was typed.
    expect(takesText(closed)).toBe(false);
    expect(takesText(open)).toBe(true);
    expect(answersOf([closed], typeAnswer({}, closed, "mine"))).toEqual({});
  });

  it("drops the card once a press did its work, says why otherwise", () => {
    const rows = [
      ["answer", "answered", null],
      ["dismiss", "dismissed", null],
      ["dismiss", "withdrawn", null],
      ["dismiss", "unknown", null],
      // Closed before this press: the note says nothing was sent, and the form is over.
      ["answer", "already_answered", /already has an answer/, true],
      ["dismiss", "already_answered", /already has an answer/, true],
      ["answer", "withdrawn", /Nothing was sent/, true],
      ["answer", "unknown", /Nothing was sent/, true],
      ["answer", "empty", /at least one/, false],
      ["answer", "unknown_question", /changed/, false],
      ["answer", "unsent", /could not be sent/, false],
      ["answer", "unreadable", /not sent twice/, false],
    ] as const;
    for (const [press, state, note, over] of rows) {
      const got = actionNote(press, state);
      if (note === null) expect(got, `${press} ${state}`).toBeNull();
      else {
        expect(got?.text, `${press} ${state}`).toMatch(note);
        expect(got?.over, `${press} ${state}`).toBe(over);
      }
    }
  });
});
