/* oxlint-disable effecttsgo/node-builtin-import -- The test reads the catalogs of both apps. */
import * as NodeFS from "node:fs";
import * as NodeURL from "node:url";

import {
  PROTECTED_REASONS,
  type ProtectedReason,
  ProjectId,
  ProviderDriverKind,
  ProviderInstanceId,
  type ProtectedMachineReport,
  type ProtectedPlan,
} from "@t3tools/contracts";
import { mSource } from "gt-i18n";
import { describe, expect, it } from "vite-plus/test";

import {
  choicesWithQuestions,
  firstChoices,
  missingAnswers,
  planWithQuestions,
  PROTECTED_TEST_COUNTS_MS,
  PROTECTED_WORDS,
  protectedAnswers,
  protectedButtons,
  protectedLine,
  type ProtectedMachineSeen,
  type ProtectedWord,
  refusedWords,
  sendReason,
} from "./forkProtected.ts";
import {
  type ProtectedReading,
  protectedReasonCopy,
  protectedWordCopy,
} from "./forkProtectedCopy.ts";
import "./testing/i18n.ts";

const ARRIVED = 1_800_000_000_000;
const TESTED = "2027-01-02T14:02:00.000Z";
const closed: ProtectedMachineReport = { state: "closed", testedAt: TESTED, testedMsAgo: 0 };
const seen = (more: Partial<ProtectedMachineSeen>): ProtectedMachineSeen => ({
  machine: "Office server",
  connected: true,
  report: closed,
  reportArrivedAt: ARRIVED,
  ...more,
});

const asWritten: ProtectedReading = {
  time: (at) => at,
  either: (names) => names.join(" or "),
};

describe("a machine's line", () => {
  it("is protected after a good test that still counts, and names its time", () => {
    for (const now of [ARRIVED - 999, ARRIVED, ARRIVED + PROTECTED_TEST_COUNTS_MS]) {
      expect(protectedLine(seen({}), now)).toEqual({
        state: "protected",
        testedAt: TESTED,
        notes: [],
      });
    }
  });

  const old = { ...closed, testedMsAgo: PROTECTED_TEST_COUNTS_MS + 1 };
  it.each<[string, Partial<ProtectedMachineSeen>, number, string]>([
    ["no report", { report: undefined }, ARRIVED, "not-known"],
    ["a report nobody knows the arrival of", { reportArrivedAt: undefined }, ARRIVED, "not-known"],
    ["a machine that does not answer", { connected: false }, ARRIVED, "not-known"],
    [
      "a test that runs there",
      { report: { state: "testing", testedAt: TESTED } },
      ARRIVED,
      "testing",
    ],
    ["work this screen started", { running: true }, ARRIVED, "testing"],
    ["nothing set up", { report: { state: "none" } }, ARRIVED, "not-set-up"],
    ["a test that was old on arrival", { report: old }, ARRIVED, "not-protected"],
    ["a test that got old here", {}, ARRIVED + PROTECTED_TEST_COUNTS_MS + 1, "not-protected"],
    ["a clock that was set back", {}, ARRIVED - 60_000, "not-protected"],
    ["a test in the future", { report: { ...closed, testedMsAgo: -1 } }, ARRIVED, "not-protected"],
    [
      "an age that is no number",
      { report: { ...closed, testedMsAgo: Number.NaN } },
      ARRIVED,
      "not-protected",
    ],
    [
      "a refusal",
      {
        report: {
          state: "refused",
          reason: sendReason({ key: "setup-not-finished" }),
          agents: "held-back",
          staysClosed: false,
        },
      },
      ARRIVED,
      "not-protected",
    ],
  ])("is never protected with %s", (_, more, now, state) => {
    expect(protectedLine(seen(more), now).state).toBe(state);
  });

  it("does not claim that agents are held back where nothing is set up", () => {
    expect(refusedWords({ agents: "start", staysClosed: false }).after).toEqual(["agents-start"]);
    const refused = { state: "not-protected", staysClosed: false } as const;
    const reason = sendReason({ key: "file-open", blanks: { file: "a.txt" } });
    expect(protectedButtons({ ...refused, reason, agents: "start" })).toEqual(["repair"]);
    expect(protectedButtons({ ...refused, reason, agents: "held-back" })).toEqual([
      "repair",
      "test-again",
      "undo",
    ]);
  });
});

const plan: ProtectedPlan = {
  machine: "Office server",
  host: "windows-server",
  setup: "screen",
  project: { id: ProjectId.make("secret"), title: "Sensitive project", folder: "D:\\secret" },
  accounts: [
    {
      instanceId: ProviderInstanceId.make("codex"),
      driver: ProviderDriverKind.make("codex"),
      provider: "Codex",
      name: "work",
      proven: true,
    },
    {
      instanceId: ProviderInstanceId.make("cursor"),
      driver: ProviderDriverKind.make("cursor"),
      provider: "Cursor",
      name: "home",
      proven: false,
    },
  ],
  otherProjects: [{ id: ProjectId.make("game"), title: "Game mod" }],
  links: [
    { link: "D:\\secret\\a", target: "D:\\shared" },
    { link: "D:\\secret\\b", target: "D:\\shared" },
  ],
  oldCopies: false,
  devices: [
    { id: "mac", name: "Mac app", kind: "desktop-app" },
    { id: "phone", name: "Phone", kind: "phone" },
  ],
};

describe("the setup questions", () => {
  it("start nothing until every one is answered, and send no for what was not clicked", () => {
    const first = firstChoices(plan);
    expect(missingAnswers(plan, first)).toEqual(["links"]);
    expect(protectedAnswers(plan, first)).toBeUndefined();
    // An account of a provider nobody tested does not count as an answer, also when a screen sends it.
    expect(missingAnswers(plan, { ...first, account: "cursor" })).toContain("account");

    const answered = {
      ...first,
      links: new Map([["D:\\shared", false]]),
      // A computer with agents is refused whatever was clicked.
      devices: new Map([["mac", "allow"] as const]),
    };
    expect(protectedAnswers(plan, answered)).toEqual({
      projectId: "secret",
      account: "codex",
      otherProjects: [{ id: "game", place: "free-time" }],
      links: [{ target: "D:\\shared", protect: false }],
      removeOldCopies: false,
      devices: [
        { id: "mac", answer: "no" },
        { id: "phone", answer: "no" },
      ],
    });

    // Setup found more: other answers stay, and what it asks about is open again.
    const found = { links: [{ link: "D:\\secret\\c", target: "E:\\art" }], oldCopies: true };
    const more = planWithQuestions(planWithQuestions(plan, found), found);
    const after = choicesWithQuestions({ ...answered, removeOldCopies: true }, found);
    expect(more.links).toHaveLength(3);
    expect(missingAnswers(more, after)).toEqual(["links", "old-copies"]);
    expect([...after.links.keys()]).toEqual(["D:\\shared"]);
    expect([...choicesWithQuestions(after, plan).links.keys()]).toEqual([]);
  });
});

describe("the sentences for other languages", () => {
  const filled = (text: string) => text.replace(/\{(\w+)\}/g, "<$1>");
  const blanksOf = (text: string) =>
    Object.fromEntries(
      [...text.matchAll(/\{(\w+)\}/g)].map(([, name = ""]) => [name, `<${name}>`]),
    );

  it("are word for word the server's English", () => {
    for (const [key, { text }] of Object.entries(PROTECTED_REASONS)) {
      expect(
        protectedReasonCopy({ key, blanks: blanksOf(text), text: "" }, mSource, asWritten),
      ).toBe(filled(text));
    }
    const word = protectedWordCopy as (word: string, m: typeof mSource, blanks: object) => string;
    for (const [key, text] of Object.entries(PROTECTED_WORDS)) {
      expect(word(key satisfies string as ProtectedWord, mSource, blanksOf(text))).toBe(
        filled(text),
      );
    }
  });

  it("keep every blank in every language", () => {
    for (const app of ["web", "mobile"]) {
      const folder = NodeURL.fileURLToPath(
        new URL(`../../../apps/${app}/src/i18n/translations/`, import.meta.url),
      );
      const read = (file: string): Record<string, unknown> =>
        JSON.parse(NodeFS.readFileSync(folder + file, "utf8"));
      const blanks = (text: unknown) =>
        typeof text === "string" ? (text.match(/\[[a-z]+\]/g) ?? []).toSorted() : [];
      const english = Object.entries(read("en.json")).filter(([, text]) => blanks(text).length > 0);
      expect(english.length).toBeGreaterThan(30);
      for (const file of NodeFS.readdirSync(folder)) {
        const catalog = read(file);
        for (const [key, text] of english) {
          expect([file, text, blanks(catalog[key])]).toEqual([file, text, blanks(text)]);
        }
      }
    }
  });

  it("fall back to the machine's own sentence for a reason this app does not know", () => {
    const text = "A newer machine says why.";
    expect(protectedReasonCopy({ key: "from-the-future", text }, mSource, asWritten)).toBe(text);
    expect(protectedReasonCopy({ key: "file-open", text }, mSource, asWritten)).toBe(text);
  });

  it("name no time where a machine has none", () => {
    const reason: ProtectedReason = { key: "check-old", blanks: { time: "-" } };
    expect(sendReason(reason).key).toBe("check-failed");
  });

  it("promise no more than is true", () => {
    const all = [
      ...Object.values(PROTECTED_WORDS),
      ...Object.values(PROTECTED_REASONS).map(({ text }) => text),
    ];
    for (const text of all) {
      expect(text).not.toMatch(/nobody can|all your machines|employer|\bsecure\b|\bsafe\b/i);
      // The one time the word is allowed: to say that T3 is not.
      if (/certified/i.test(text))
        expect(text).toContain("T3 is not a certified security product.");
    }
  });
});
