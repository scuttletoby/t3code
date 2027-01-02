/**
 * Fork: the system part of protected projects, one shape for every kind of computer. It closes the
 * folders, keeps the account of "Free time" (the agents of all other projects), checks, repairs,
 * stops and takes everything back. T3 above it only asks; nothing in the app calls it yet.
 */
import type * as Effect from "effect/Effect";

/** A key of PROTECTED_REASONS with its blanks (contracts, the record of protected projects). */
export interface ProtectedPartReason {
  readonly key: string;
  readonly blanks?: Readonly<Record<string, string>>;
}

/** It did not happen, or the folder is not closed. Everything but a clean answer ends here. */
export interface ProtectedPartRefusal {
  readonly closed: false;
  readonly reason?: ProtectedPartReason;
  /** A sentence of its own: this folder or this input can never work. */
  readonly notPossible?: string;
  /** Nobody foresaw it. Never shown as more than "could not be tested". */
  readonly error?: string;
  /** The person did not say yes to the computer's own question. */
  readonly declined?: true;
  /** For the log. */
  readonly detail?: string;
}

/** Closed right now, seen at this moment. Nothing is remembered from an earlier look. */
export interface ProtectedPartClosed {
  readonly closed: true;
  /** Somebody is signed in at a window of this computer. */
  readonly window: boolean;
  /** The file system of each closed folder's drive, by the folder's path. */
  readonly drives: Readonly<Record<string, string>>;
  /** "stopped": its account is switched off, so nobody could be asked to try the folder. */
  readonly freeTime: "ready" | "stopped";
}
export type ProtectedPartCheck = ProtectedPartClosed | ProtectedPartRefusal;

export interface ProtectedPartWanted {
  /** The account the projects are protected for: the one T3 runs in, not the administrator's. */
  readonly person: string;
  /** Every project that is to be protected, also those that are already. */
  readonly projects: ReadonlyArray<{
    readonly path: string;
    /** Goes into the record as it is. */
    readonly account: unknown;
    /** Folders a link in the project leads to, closed together with it. */
    readonly linkedFolders?: ReadonlyArray<string>;
  }>;
  /** What Free time starts, and the folder its projects live in. */
  readonly freeTime: {
    readonly folder: string;
    readonly command: string;
    readonly arguments?: string;
  };
  /** T3's own folder. It has to be closed already. */
  readonly t3Home: string;
  /** Answers to the questions setup came back with. No answer: not protected. */
  readonly leftOpen?: ReadonlyArray<string>;
  readonly removeOldCopies?: boolean;
}

/** What only the person can answer. Nothing was changed yet. */
export interface ProtectedPartQuestions {
  readonly done: false;
  readonly questions: {
    /** Links out of the project: close what they lead to as well, or leave it open. */
    readonly links: ReadonlyArray<{ readonly link: string; readonly target: string }>;
    /** Old copies the system keeps of the drive. The project can be read in them, so they have to go. */
    readonly oldCopies: number;
  };
}
export interface ProtectedPartDone {
  readonly done: true;
  readonly check: ProtectedPartClosed;
}

export interface ProtectedPart {
  /** Where the record lives. Only administrators write there. */
  readonly recordPath: string;
  /**
   * "unfinished": a setup or an undo stopped half-way. There may be no record then, and no agent may
   * start. "unknown" is what an account sees that may not look.
   */
  readonly state: Effect.Effect<"none" | "unfinished" | "set-up" | "unknown">;
  /** Asks for an administrator once. Running it again repairs, adds projects, or finishes. */
  readonly setup: (
    wanted: ProtectedPartWanted,
  ) => Effect.Effect<ProtectedPartDone | ProtectedPartQuestions | ProtectedPartRefusal>;
  readonly check: Effect.Effect<ProtectedPartCheck>;
  /** Without an administrator. What only setup can put right stays a refusal. */
  readonly repair: Effect.Effect<ProtectedPartCheck>;
  /** True only when the system saw that nothing of Free time runs any more. */
  readonly stop: Effect.Effect<{ readonly stopped: true } | ProtectedPartRefusal>;
  /** Lets Free time start again, after a good check, and waits until its account can. */
  readonly allow: Effect.Effect<ProtectedPartCheck>;
  /**
   * Asks for an administrator. `left` names what could not be put back. `atNextStart`: the system removes the last of
   * Free time's account, its own folder, when the computer starts again.
   */
  readonly undo: Effect.Effect<
    | {
        readonly undone: true;
        readonly left: ReadonlyArray<string>;
        readonly atNextStart: boolean;
      }
    | ProtectedPartRefusal
  >;
}
