/**
 * Fork: what the screens of a protected project and `t3 protect` have in common: when a machine may
 * be called protected, which questions setup asks, and the words of both. English only, because the
 * server uses it too; the other languages are in `forkProtectedCopy.ts`.
 */
import type {
  ProtectedAgents,
  ProtectedAnswers,
  ProtectedDevice,
  ProtectedDeviceAnswer,
  ProtectedLink,
  ProtectedMachineReport,
  ProtectedNote,
  ProtectedPlace,
  ProtectedPlan,
  ProtectedReason,
  ProtectedReasonSent,
} from "@t3tools/contracts";
import { PROTECTED_REASONS, protectedReasonText } from "@t3tools/contracts";

/** A machine tests every 10 minutes, and a good test counts for 15. After that it says nothing. */
export const PROTECTED_TEST_COUNTS_MS = 15 * 60_000;

/** A system part that never finished a test has no time to name. */
const withTime = (reason: ProtectedReason): ProtectedReason =>
  reason.key === "check-old" && Number.isNaN(Date.parse(reason.blanks.time))
    ? { key: "check-failed" }
    : reason;

export const sendReason = (given: ProtectedReason): ProtectedReasonSent => {
  const reason = withTime(given);
  return {
    key: reason.key,
    ...(reason.blanks === undefined ? {} : { blanks: reason.blanks }),
    text: protectedReasonText(reason),
  };
};

/** What a screen has of one machine right now. */
export interface ProtectedMachineSeen {
  readonly machine: string;
  /** It is connected and answers. Everything it said before is worth nothing once it does not. */
  readonly connected: boolean;
  readonly lastAnswerAt?: string | undefined;
  readonly report?: ProtectedMachineReport | undefined;
  /** This device's own clock when the report arrived. */
  readonly reportArrivedAt?: number | undefined;
  /** This screen asked for a setup, test, repair or undo that has not ended. */
  readonly running?: boolean | undefined;
}

export type ProtectedLine =
  | {
      readonly state: "protected";
      readonly testedAt: string;
      readonly notes: ReadonlyArray<ProtectedNote>;
    }
  | { readonly state: "testing"; readonly testedAt?: string | undefined }
  | { readonly state: "not-set-up" }
  | {
      readonly state: "not-protected";
      readonly reason: ProtectedReasonSent;
      readonly agents: ProtectedAgents;
      readonly staysClosed: boolean;
    }
  | { readonly state: "not-known"; readonly since?: string | undefined };

/**
 * The one place that decides what a machine's line says. "Protected" needs a live machine and a good
 * test that is over and still counts; everything else, also numbers that make no sense, is not it.
 */
export const protectedLine = (seen: ProtectedMachineSeen, now: number): ProtectedLine => {
  const { report, reportArrivedAt } = seen;
  if (!seen.connected || report === undefined || reportArrivedAt === undefined) {
    return { state: "not-known", since: seen.lastAnswerAt };
  }
  if (seen.running === true) return { state: "testing" };
  switch (report.state) {
    case "none":
      return { state: "not-set-up" };
    case "testing":
      return { state: "testing", testedAt: report.testedAt };
    case "refused":
      return {
        state: "not-protected",
        reason: report.reason,
        agents: report.agents,
        staysClosed: report.staysClosed,
      };
    case "closed": {
      // Screens count in whole seconds, so `now` can be just before the arrival.
      const here = now - reportArrivedAt;
      const counts =
        report.testedMsAgo >= 0 &&
        here > -1000 &&
        report.testedMsAgo + here <= PROTECTED_TEST_COUNTS_MS;
      return counts
        ? { state: "protected", testedAt: report.testedAt, notes: report.notes ?? [] }
        : {
            state: "not-protected",
            reason: sendReason({ key: "check-old", blanks: { time: report.testedAt } }),
            agents: "unknown",
            staysClosed: false,
          };
    }
  }
};

export type ProtectedButton = "repair" | "finish" | "test-again" | "protect-here" | "undo";

const buttonOf = (key: string): ProtectedButton | undefined => {
  if (!Object.hasOwn(PROTECTED_REASONS, key)) return undefined;
  const reason = PROTECTED_REASONS[key as keyof typeof PROTECTED_REASONS];
  return "repair" in reason ? reason.repair : undefined;
};

/** What a person can do about a line, the most useful first. */
export const protectedButtons = (line: ProtectedLine): ReadonlyArray<ProtectedButton> => {
  switch (line.state) {
    case "protected":
      return ["test-again", "undo"];
    case "not-set-up":
      return ["protect-here"];
    case "not-protected": {
      const first = buttonOf(line.reason.key);
      // Nothing holds agents back: there is nothing to undo or to test here yet.
      const set = line.agents === "start" ? [] : (["test-again", "undo"] as const);
      return [...new Set([...(first === undefined ? [] : [first]), ...set])];
    }
    case "testing":
    case "not-known":
      return [];
  }
};

/** A computer whose agents could read what it shows is not let in. Unknown counts as "yes". */
export const deviceRefused = (device: ProtectedDevice) =>
  device.kind === "desktop-app" && device.agents !== "no";

/** What a person chose so far. */
export interface ProtectedChoices {
  readonly account: string | undefined;
  readonly places: ReadonlyMap<string, ProtectedPlace>;
  /** By the folder a link leads to. */
  readonly links: ReadonlyMap<string, boolean>;
  readonly removeOldCopies: boolean;
  readonly devices: ReadonlyMap<string, ProtectedDeviceAnswer>;
}

/** One account only: nothing to choose. Several: the person has to say which. */
export const firstChoices = (plan: ProtectedPlan): ProtectedChoices => {
  const proven = plan.accounts.filter((account) => account.proven);
  return {
    account: proven.length === 1 ? proven[0]?.instanceId : undefined,
    places: new Map(),
    links: new Map(),
    removeOldCopies: false,
    devices: new Map(),
  };
};

export const placeOf = (choices: ProtectedChoices, projectId: string): ProtectedPlace =>
  choices.places.get(projectId) ?? "free-time";

/** Several links can lead to one folder; it is asked about once. */
export const linkTargets = (links: ReadonlyArray<ProtectedLink>): ReadonlyArray<string> => [
  ...new Set(links.map(({ target }) => target)),
];

/** Setup found more to ask. Only what is new joins the plan. */
export const planWithQuestions = (
  plan: ProtectedPlan,
  found: { readonly links: ReadonlyArray<ProtectedLink>; readonly oldCopies: boolean },
): ProtectedPlan => {
  const known = new Set(plan.links.map(({ link }) => link));
  return {
    ...plan,
    links: [...plan.links, ...found.links.filter(({ link }) => !known.has(link))],
    oldCopies: plan.oldCopies || found.oldCopies,
  };
};

/** What setup asks about is open again, also when it was answered: it did not take that answer. */
export const choicesWithQuestions = (
  choices: ProtectedChoices,
  found: { readonly links: ReadonlyArray<ProtectedLink> },
): ProtectedChoices => {
  const asked = new Set(linkTargets(found.links));
  return {
    ...choices,
    links: new Map([...choices.links].filter(([target]) => !asked.has(target))),
    removeOldCopies: false,
  };
};

export type ProtectedMissing = "account" | "links" | "old-copies";

/** The providers of this machine that were tested, for a sentence. Empty: none. */
export const provenProviders = (plan: ProtectedPlan): string =>
  [...new Set(plan.accounts.filter(({ proven }) => proven).map(({ provider }) => provider))].join(
    " or ",
  );

/** What still needs an answer before setup may start. */
export const missingAnswers = (
  plan: ProtectedPlan,
  choices: ProtectedChoices,
): ReadonlyArray<ProtectedMissing> => {
  const proven = plan.accounts.some(
    (account) => account.proven && account.instanceId === choices.account,
  );
  return [
    ...(proven ? [] : (["account"] as const)),
    ...(linkTargets(plan.links).every((target) => choices.links.has(target))
      ? []
      : (["links"] as const)),
    ...(plan.oldCopies && !choices.removeOldCopies ? (["old-copies"] as const) : []),
  ];
};

/** The answers to send, or undefined while one is missing. A device nobody clicked stays out. */
export const protectedAnswers = (
  plan: ProtectedPlan,
  choices: ProtectedChoices,
): ProtectedAnswers | undefined => {
  const account = plan.accounts.find((one) => one.instanceId === choices.account);
  if (account === undefined || missingAnswers(plan, choices).length > 0) return undefined;
  return {
    projectId: plan.project.id,
    account: account.instanceId,
    otherProjects: plan.otherProjects.map(({ id }) => ({ id, place: placeOf(choices, id) })),
    links: linkTargets(plan.links).map((target) => ({
      target,
      protect: choices.links.get(target) === true,
    })),
    removeOldCopies: choices.removeOldCopies,
    devices: plan.devices.map((device) => ({
      id: device.id,
      answer: deviceRefused(device) ? "no" : (choices.devices.get(device.id) ?? "no"),
    })),
  };
};

/** The sentences both sides show, with their blanks. Reasons are in PROTECTED_REASONS. */
export const PROTECTED_WORDS = {
  "not-protected": "Not protected on this machine.",
  "agents-held-back": "No agents start on this project here.",
  "agents-start": "Agents still start here, and they can read this project.",
  "stays-closed": "The folder stays closed to Free time.",
  protected: "Protected: tested at {time}",
  testing: "Testing now. Until that is done, this machine does not count as protected.",
  "not-set-up": "T3 has not been set up for this here.",
  "not-known-ever": "Not known: {machine} has not answered yet.",
  "on-machines": "Protected on {count} of {total} machines",

  "note-localhost-open": "Agents in Free time can open local web pages of this computer.",
  "note-watcher-off": "Files that arrive in the project are only tested every 10 minutes.",
  "note-links-out": "Links in the project lead to folders outside it that Free time may read.",

  "may-system":
    "Agents in Free time on this machine cannot open this project. The system keeps them out, and T3 tests it before every start.",
  "may-account": "T3 sends this project only to the account you picked.",
  "may-open":
    "Agents you start outside T3, Free-time files you open yourself, and agents on other computers you use can still reach it.",
  "not-certified":
    "T3 is not a certified security product. Whoever is responsible for this project decides whether you may use AI on it, and on which machines and devices.",

  "ask-account": "Only this account may see the project:",
  "ask-projects": "Your other projects:",
  "ask-link": "Linked folder {folder}: protect it as well?",
  "link-left-open": "If not, agents in Free time may be able to read it through the link.",
  "ask-old-copies":
    "This computer keeps older copies of its drive, and the project can be read in them. Setup removes them.",
  "ask-old-copies-mac":
    "Setup removes this Mac's local restore points, and every repair removes them again, because they keep old, open copies. Backups on other disks stay.",
  "ask-devices": "Devices that may open it:",
  "ask-device": "Allow this device?",
  "ask-device-about":
    "What you open on it travels through T3 Connect. T3's makers and Cloudflare could technically read it. A copy of recent threads stays on the device.",
  "browser-agents": "Agents on that computer could read what it shows.",
  "ask-places":
    "Free time: agents work on it in their own account. No agents: nothing starts on it on this machine.",
  "no-account": "No account on this machine can be picked.",
  "not-tested-provider": "T3 has not been tested with {provider} on a protected project.",
  "more-questions": "Nothing was changed yet. Setup found more to ask. Answer it, then go on.",
  "no-devices": "No other device of yours is known here. You can allow one later.",
  "setting-up": "Setting up. This can take some minutes. The computer may ask for permission.",
  "answer-missing": "Answer every question first. Without an answer the project is not protected.",
  "asks-once": "The computer asks once for permission.",
  "use-command":
    "Nobody sits at this machine. Open an administrator window on it and run {command} there.",

  "undo-about":
    "This takes the protection off every protected project on this machine. Agents of all your projects can open them again. The computer asks once for permission.",
  "undo-files": "Free time has {count} files in {folder}. Undo deletes them.",
  undone: "The protection was taken back.",
  "undone-left": "T3 could not put back the old rights of {file}.",
  "undone-next-start":
    "The last files of the Free-time account go when the computer starts the next time.",
  declined: "The computer did not get your permission. Nothing was changed.",
  "no-result": "T3 got no answer. Look at the state of this machine before you try again.",

  "button-repair": "Repair",
  "button-finish": "Finish",
  "button-test-again": "Test again",
  "button-protect-here": "Protect here",
  "button-undo": "Undo",
  "button-protect": "Protect",
  "button-allow": "Allow",
  "button-own-network": "Only in my own network",
  "button-no": "No",
  "button-link-yes": "Protect it as well",
  "button-link-no": "Leave it as it is",
  "chosen-allow": "Allowed",
  "chosen-own-network": "Own network only",
  "chosen-no": "Not allowed",
  "button-free-time": "Free time",
  "button-no-agents": "No agents",
} as const;
export type ProtectedWord = keyof typeof PROTECTED_WORDS;

/** The names between braces in a word. */
type BlanksIn<Text extends string> = Text extends `${string}{${infer Name}}${infer Rest}`
  ? Name | BlanksIn<Rest>
  : never;
export type ProtectedWordBlanks<Word extends ProtectedWord> = Readonly<
  Record<BlanksIn<(typeof PROTECTED_WORDS)[Word]>, string>
>;

const fill = (text: string, blanks: Readonly<Record<string, string>>) =>
  text.replace(/\{(\w+)\}/g, (whole, name: string) => blanks[name] ?? whole);

export const protectedWord = <Word extends ProtectedWord>(
  word: Word,
  ...[blanks]: [keyof ProtectedWordBlanks<Word>] extends [never]
    ? []
    : [blanks: ProtectedWordBlanks<Word>]
) => fill(PROTECTED_WORDS[word], blanks ?? {});

/** A whole refusal: always what it is, why, and what that means for agents, in this order. */
export const refusedWords = (refused: {
  readonly agents: ProtectedAgents;
  readonly staysClosed: boolean;
}): {
  readonly before: "not-protected";
  readonly after: ReadonlyArray<"agents-held-back" | "agents-start" | "stays-closed">;
} => ({
  before: "not-protected",
  after: [
    ...(refused.agents === "unknown"
      ? []
      : ([refused.agents === "start" ? "agents-start" : "agents-held-back"] as const)),
    ...(refused.staysClosed ? (["stays-closed"] as const) : []),
  ],
});
