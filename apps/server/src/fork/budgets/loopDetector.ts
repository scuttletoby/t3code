/**
 * Fork: the loop detector. For one task's pushed heads, in push order, it says whether the
 * task goes on or stops because it is going round in circles: the same failure red on several heads
 * in a row, or several pushes that bring no fewer failures than the best head so far. Pure: the
 * caller reads the heads' results and tells the parent.
 */

/** What CI and the lenses said about one pushed head. */
export interface PushedHead {
  /** The commit; compared without case. */
  readonly head: string;
  /** `pending`: not judged yet (running, cancelled, not read). */
  readonly result: "green" | "red" | "pending";
  /**
   * What is red on this head, one key per failure, chosen by the caller so that one failure has
   * one key on every head (for example `check:<name>`, `test:<file>`, `lens:<lens>:<finding>`).
   * Empty or absent on a red head: its failures are not known.
   */
  readonly failures?: ReadonlyArray<string>;
  /**
   * A re-run of this head's checks, not a new push: it gives the head its newest result and keeps
   * the head's place. Absent: a push, so a head pushed again (a force-push back to an older commit)
   * moves to this place and can be the newest head.
   */
  readonly rerun?: boolean;
}

export interface LoopLimits {
  /** Stop when one failure is red on this many judged heads in a row. */
  readonly sameFailure: number;
  /** Stop when this many pushes after the head with the fewest failures bring no fewer. */
  readonly noProgress: number;
}

const DEFAULT_LOOP_LIMITS: LoopLimits = { sameFailure: 3, noProgress: 3 };

export interface LoopInput {
  /** The task the heads belong to; part of the stop's key. */
  readonly task: string;
  /**
   * Every push of the task in push order; a head may repeat (pushed again, or a re-run of its
   * checks marked `rerun`). A head sits at its last push.
   */
  readonly heads: ReadonlyArray<PushedHead>;
  /** A limit that is not a whole number of at least 2 reads as its default. */
  readonly limits?: Partial<LoopLimits>;
  /**
   * The parent let the task go on past this head: it and every head before it are not counted.
   * A head the task never pushed changes nothing.
   */
  readonly continuedAfter?: string;
}

export type LoopVerdict =
  | { readonly kind: "continue" }
  | {
      readonly kind: "stop";
      readonly reason: "sameFailure" | "noProgress";
      /** The newest judged head, where the task stops. */
      readonly head: string;
      /** The judged heads the stop counts, oldest first. */
      readonly heads: ReadonlyArray<string>;
      /** sameFailure: the failures red on every one of `heads`; noProgress: the newest head's. */
      readonly failures: ReadonlyArray<string>;
      /** Why, in plain words. */
      readonly why: string;
      /** What lets the task go on; names the full head, to give as `continuedAfter`. */
      readonly toContinue: string;
      /**
       * One stop per task and head: a repeat with the same key tells nobody again, also when a
       * re-run of an older head changes the reason.
       */
      readonly key: string;
    };

interface Judged {
  readonly head: string;
  readonly result: "green" | "red";
  /** Undefined: red with failures not known. */
  readonly failures: ReadonlySet<string> | undefined;
}

const short = (head: string) => head.slice(0, 7);

function limit(value: number | undefined, fallback: number): number {
  return value !== undefined && Number.isInteger(value) && value >= 2 ? value : fallback;
}

/**
 * One entry per head at its last push (a re-run keeps the place), with the newest judged result
 * of that head (a later result replaces an earlier one; a pending one keeps it). A head that was
 * never judged is left out.
 */
function judgedHeads(heads: ReadonlyArray<PushedHead>): Judged[] {
  const place = new Map<string, number>();
  const newest = new Map<string, PushedHead>();
  heads.forEach((pushed, index) => {
    const head = pushed.head.trim().toLowerCase();
    if (pushed.rerun !== true || !place.has(head)) place.set(head, index);
    if (pushed.result !== "pending" || !newest.has(head)) newest.set(head, pushed);
  });
  const order = [...place.keys()].toSorted((a, b) => place.get(a)! - place.get(b)!);
  return order.flatMap((head) => {
    const pushed = newest.get(head)!;
    if (pushed.result === "pending") return [];
    const failures = pushed.failures?.filter((failure) => failure.length > 0) ?? [];
    return [
      {
        head,
        result: pushed.result,
        failures: pushed.result === "red" && failures.length > 0 ? new Set(failures) : undefined,
      },
    ];
  });
}

/** The judged heads that count: after the last green head and after the head the parent let past. */
function countedHeads(judged: ReadonlyArray<Judged>, continuedAfter: string | undefined): Judged[] {
  const past = continuedAfter?.trim().toLowerCase();
  let start = 0;
  judged.forEach((entry, index) => {
    if (entry.result === "green" || entry.head === past) start = index + 1;
  });
  return judged.slice(start);
}

function plural(count: number, one: string, many: string): string {
  return `${count} ${count === 1 ? one : many}`;
}

export function detectLoop(input: LoopInput): LoopVerdict {
  const limits = {
    sameFailure: limit(input.limits?.sameFailure, DEFAULT_LOOP_LIMITS.sameFailure),
    noProgress: limit(input.limits?.noProgress, DEFAULT_LOOP_LIMITS.noProgress),
  };
  const counted = countedHeads(judgedHeads(input.heads), input.continuedAfter);
  const newest = counted.at(-1);
  if (newest === undefined) return { kind: "continue" };
  const toContinue = `Fix the cause by hand or change the approach, then let the task go on past ${newest.head}.`;
  const stop = (
    reason: "sameFailure" | "noProgress",
    heads: ReadonlyArray<Judged>,
    failures: ReadonlyArray<string>,
    why: string,
  ): LoopVerdict => ({
    kind: "stop",
    reason,
    head: newest.head,
    heads: heads.map((entry) => entry.head),
    failures,
    why,
    toContinue,
    key: `loop-stop:${input.task}:${newest.head}`,
  });

  // The same failure: red on the newest heads whose failures are known, the newest included. A red
  // head whose failures are not known neither counts nor breaks the run (it may hold them or not).
  const known = counted.filter((entry) => entry.failures !== undefined);
  if (newest.failures !== undefined && known.length >= limits.sameFailure) {
    const window = known.slice(-limits.sameFailure);
    const same = [...newest.failures]
      .filter((failure) => window.every((entry) => entry.failures!.has(failure)))
      .toSorted();
    if (same.length > 0) {
      return stop(
        "sameFailure",
        window,
        same,
        `${same.join(", ")} ${same.length === 1 ? "is" : "are"} red on ${limits.sameFailure} pushes in a row (${window.map((entry) => short(entry.head)).join(", ")}).`,
      );
    }
  }

  // No progress: every counted head is red (a green one starts the count again). The best head is
  // the first with the fewest known failures (the first head when none is known); a later head
  // with failures not known is no closer.
  let best = 0;
  counted.forEach((entry, index) => {
    const fewest = counted[best]!.failures;
    if (
      entry.failures !== undefined &&
      (fewest === undefined || entry.failures.size < fewest.size)
    ) {
      best = index;
    }
  });
  const since = counted.slice(best + 1);
  if (since.length >= limits.noProgress) {
    const bestHead = counted[best]!;
    const count = (entry: Judged) =>
      entry.failures === undefined
        ? "failures not known"
        : plural(entry.failures.size, "failure", "failures");
    return stop(
      "noProgress",
      [bestHead, ...since],
      newest.failures === undefined ? [] : [...newest.failures].toSorted(),
      `${since.length} pushes since ${short(bestHead.head)} (${count(bestHead)}) brought no fewer failures (newest ${short(newest.head)}: ${count(newest)}).`,
    );
  }
  return { kind: "continue" };
}
