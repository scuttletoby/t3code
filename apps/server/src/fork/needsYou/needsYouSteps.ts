/**
 * Fork: the rules for steps only a person at this machine can take. An agent records, reads or
 * withdraws its own; a person marks any done. Each step is settled once, whichever comes first.
 */
import type { NeedsYouStep } from "@t3tools/contracts";

import { redactTokenShapes } from "../../hostTools/hostRedact.ts";

export type StepState = "open" | "done" | "withdrawn";

export interface StepRecord {
  readonly id: string;
  readonly threadId: string;
  readonly step: string;
  readonly link?: string;
  readonly code?: string;
  readonly why: string;
  readonly createdAt: number;
  readonly state: StepState;
  /** When it was done or withdrawn (ms); `null` while open. */
  readonly settledAt: number | null;
}

export const STEP_MAX = 80;
export const WHY_MAX = 300;
/** More open steps than this on one machine is not a person's to-do list: a new one is refused. */
export const MAX_OPEN = 20;
/** One thread's open steps at most: a loop that records a step each turn stops here. */
export const MAX_OPEN_PER_THREAD = 5;
/** A settled step is kept this long, so its thread can still read that it was done. */
export const KEEP_SETTLED_MS = 7 * 24 * 60 * 60 * 1000;

/** Text as one plain line (no control or format characters). */
const oneLine = (text: string): string =>
  text.replace(/[\s\p{Cc}\p{Cf}\p{Zl}\p{Zp}]+/gu, " ").trim();

function safeStepLink(link: string): boolean {
  if (!URL.canParse(link)) return false;
  const url = new URL(link);
  return url.protocol === "https:" && !url.username && !url.password;
}

export const stepFields = ({ link, code }: Pick<StepRecord, "link" | "code">) => ({
  ...(link === undefined ? {} : { link }),
  ...(code === undefined ? {} : { code }),
});

/** Shell status describes the latest run. Stopping a run leaves the chat and its requests open. */
export const inactiveThread = (thread: { archivedAt: unknown; deletedAt: unknown }) =>
  thread.archivedAt != null || thread.deletedAt != null;

/** Drops settled steps older than {@link KEEP_SETTLED_MS}; open ones always stay. */
const pruneSteps = (records: ReadonlyArray<StepRecord>, now: number): ReadonlyArray<StepRecord> =>
  records.filter(
    (record) =>
      record.state === "open" ||
      record.settledAt === null ||
      now - record.settledAt < KEEP_SETTLED_MS,
  );

export type RecordStepResult =
  | { readonly type: "refused"; readonly reason: string }
  /** The same thread already has this step open: nothing new. */
  | { readonly type: "already"; readonly record: StepRecord }
  | {
      readonly type: "recorded";
      readonly record: StepRecord;
      readonly records: ReadonlyArray<StepRecord>;
    };

/** Records `step` for `threadId`, unless it is empty, already open, or over a limit. */
export const recordStep = (
  records: ReadonlyArray<StepRecord>,
  input: {
    readonly threadId: string;
    readonly step: string;
    readonly link?: string;
    readonly code?: string;
    readonly why: string;
    readonly now: number;
    readonly newId: string;
  },
): RecordStepResult => {
  const stepLine = oneLine(input.step);
  if (stepLine === "") return { type: "refused", reason: "the step is empty" };
  const whyLine = oneLine(input.why);

  if (
    [stepLine, whyLine, input.link ?? "", input.code ?? ""].some(
      (value) => redactTokenShapes(value) !== value,
    )
  ) {
    return {
      type: "refused",
      reason:
        "a step field looks like it holds a token or key; never put a secret in a step, ask for it with request_secret",
    };
  }
  if (Array.from(stepLine).length > STEP_MAX || Array.from(whyLine).length > WHY_MAX)
    return {
      type: "refused",
      reason: `use a title up to ${STEP_MAX} characters and a reason up to ${WHY_MAX}. Put the link and code or command in their own fields`,
    };
  if (input.link !== undefined && !safeStepLink(input.link))
    return { type: "refused", reason: "use an HTTPS link without credentials" };
  if (input.code !== undefined && (!input.code.trim() || /[\p{Cf}]/u.test(input.code)))
    return { type: "refused", reason: "give a visible command or code" };
  const step = stepLine;
  const kept = pruneSteps(records, input.now);
  const open = kept.filter((record) => record.state === "open");
  const same = open.find(
    (record) =>
      record.threadId === input.threadId &&
      record.step === step &&
      record.link === input.link &&
      record.code === input.code,
  );
  if (same !== undefined) return { type: "already", record: same };
  if (open.filter((record) => record.threadId === input.threadId).length >= MAX_OPEN_PER_THREAD) {
    return {
      type: "refused",
      reason: `this thread already has ${MAX_OPEN_PER_THREAD} open steps; withdraw one it no longer needs`,
    };
  }
  if (open.length >= MAX_OPEN) {
    return { type: "refused", reason: `this machine already has ${MAX_OPEN} open steps` };
  }
  const record: StepRecord = {
    id: input.newId,
    threadId: input.threadId,
    step,
    why: whyLine,
    ...stepFields(input),
    createdAt: input.now,
    state: "open",
    settledAt: null,
  };
  return { type: "recorded", record, records: [...kept, record] };
};

/** Who settles a step: a person (Done, any step) or a thread (withdraw, its own steps only). */
export type Settler =
  | { readonly kind: "person" }
  | { readonly kind: "thread"; readonly threadId: string };

export type SettleStepResult =
  /** No such step, or (for a thread) not one it recorded: the same answer, so ids do not leak. */
  | { readonly type: "unknown" }
  /** It was done or withdrawn before: nothing changes. */
  | { readonly type: "already"; readonly record: StepRecord }
  | {
      readonly type: "settled";
      readonly record: StepRecord;
      readonly records: ReadonlyArray<StepRecord>;
    };

export const settleStep = (
  records: ReadonlyArray<StepRecord>,
  input: { readonly id: string; readonly by: Settler; readonly now: number },
): SettleStepResult => {
  const kept = pruneSteps(records, input.now);
  const found = kept.find((record) => record.id === input.id);
  if (found === undefined) return { type: "unknown" };
  if (input.by.kind === "thread" && found.threadId !== input.by.threadId)
    return { type: "unknown" };
  if (found.state !== "open") return { type: "already", record: found };
  const record: StepRecord = {
    ...found,
    state: input.by.kind === "person" ? "done" : "withdrawn",
    settledAt: input.now,
  };
  return {
    type: "settled",
    record,
    records: kept.map((each) => (each.id === input.id ? record : each)),
  };
};

/** A thread's own step by id; `null` for another thread's or a missing one. */
export const ownStep = (
  records: ReadonlyArray<StepRecord>,
  input: { readonly id: string; readonly threadId: string; readonly now: number },
): StepRecord | null =>
  pruneSteps(records, input.now).find(
    (record) => record.id === input.id && record.threadId === input.threadId,
  ) ?? null;

/** The open steps for the page, oldest first, each with its thread's title now. */
export const openStepsForPage = (
  records: ReadonlyArray<StepRecord>,
  titleOf: (threadId: string) => string | null,
  projectOf: (threadId: string) => string | undefined = () => undefined,
): ReadonlyArray<NeedsYouStep> =>
  records
    .filter((record) => record.state === "open")
    .toSorted((a, b) => a.createdAt - b.createdAt || a.id.localeCompare(b.id))
    .map((record) => {
      const project = projectOf(record.threadId);
      return {
        id: record.id,
        step: record.step,
        ...stepFields(record),
        why: record.why,
        threadId: record.threadId as NeedsYouStep["threadId"],
        threadTitle: titleOf(record.threadId),
        ...(project === undefined ? {} : { project }),
        createdAt: record.createdAt,
      };
    });
