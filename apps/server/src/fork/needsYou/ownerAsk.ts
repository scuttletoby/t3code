/**
 * Fork (issue 3377): the one rule for a card an agent puts before the owner, a step or a command a
 * guard refused: it says what work stops without it, why, and what would make it unnecessary. What
 * blocks nothing never becomes a card. Decided from these fields alone, never from words in a text.
 */
import { redactTokenShapes } from "../../hostTools/hostRedact.ts";

/**
 * `this_task`: only the asking thread's own task, so the card leaves when that work is over.
 * `more`: later or other work needs it too (a sign-in, a PIN), so only a person or an agent ends it.
 */
export type AskBlocks = "this_task" | "more";
export const ASK_BLOCKS = ["this_task", "more", "nothing"] as const;

export interface OwnerAsk {
  readonly blocks: AskBlocks;
  readonly why: string;
  readonly until: string;
  /** The other ways it tried: a refused command only. */
  readonly tried?: string;
}

export const WHY_MAX = 300;
export const SECRET_REASON =
  "a field looks like it holds a token or key; never put a secret in a card, ask for it with request_secret";

/** Text as one plain line (no control or format characters). */
export const oneLine = (text: string): string =>
  text.replace(/[\s\p{Cc}\p{Cf}\p{Zl}\p{Zp}]+/gu, " ").trim();

export type AskCheck =
  | { readonly type: "ask"; readonly ask: OwnerAsk }
  /** It blocks nothing: no card, and its text is the parent's. */
  | { readonly type: "optional" }
  | { readonly type: "refused"; readonly reason: string };

export const checkAsk = (input: {
  readonly blocks?: (typeof ASK_BLOCKS)[number] | undefined;
  readonly why?: string | undefined;
  readonly until?: string | undefined;
  readonly tried?: string | undefined;
  /** A refused command: it also says which other ways were tried. */
  readonly needsTried: boolean;
}): AskCheck => {
  const why = oneLine(input.why ?? "");
  const until = oneLine(input.until ?? "");
  const tried = oneLine(input.tried ?? "");
  if ([why, until, tried].some((text) => redactTokenShapes(text) !== text))
    return { type: "refused", reason: SECRET_REASON };
  if (input.blocks === "nothing") return { type: "optional" };
  const missing = [
    ...(input.blocks === undefined ? ["`blocks` (this_task, more or nothing)"] : []),
    ...(why === "" ? ["`why` (the work that stops without it)"] : []),
    ...(until === "" ? ["`until` (what would make it unnecessary)"] : []),
    ...(input.needsTried && tried === "" ? ["`tried` (the other ways you tried)"] : []),
  ];
  if (input.blocks === undefined || missing.length > 0)
    return { type: "refused", reason: `give ${missing.join(", ")}` };
  if ([why, until, tried].some((text) => Array.from(text).length > WHY_MAX))
    return { type: "refused", reason: `keep each reason up to ${WHY_MAX} characters` };
  return {
    type: "ask",
    ask: { blocks: input.blocks, why, until, ...(input.needsTried ? { tried } : {}) },
  };
};
