/// <reference types="vite-plus/client" />

import * as Effect from "effect/Effect";
import * as Logger from "effect/Logger";
import * as Schema from "effect/Schema";
import { describe, expect, it } from "@effect/vitest";

import {
  DEFAULT_REVIEW_RULES,
  REVIEW_RULES_RECOMMENDED,
  ReviewRulesFromSettingsFile,
  ReviewRulesPatch,
  type ReviewRules,
  isReviewRulesRepo,
  effectiveReviewRules,
  reviewLensRunner,
  reviewSecondRunner,
} from "./reviewRules.ts";
import { ProjectId } from "./baseSchemas.ts";
import { ProjectSettingsOverrides, ServerSettings, ServerSettingsPatch } from "./settings.ts";

const decodeServer = Schema.decodeUnknownSync(ServerSettings);
const encodeServer = Schema.encodeSync(ServerSettings);
const decodeProject = Schema.decodeUnknownSync(ProjectSettingsOverrides);
const decodePatch = Schema.decodeUnknownSync(ServerSettingsPatch);
const decodeFileEffect = Schema.decodeUnknownEffect(ReviewRulesFromSettingsFile);
const decodeStrict = Schema.decodeUnknownSync(ReviewRulesPatch);

const RUNNER = { driver: "codex", model: "gpt-review", effort: "medium" };
const ON = { preset: "recommended" } as const;
const QUESTION = "What breaks when the network drops in the middle of a save?";
const RECOMMENDED = { preset: "recommended", ...REVIEW_RULES_RECOMMENDED };

/** Bad values: each reads as off, never half on, and is kept as written. */
const BAD: ReadonlyArray<readonly [string, unknown]> = [
  ["an unknown preset from a newer build", { preset: "strict" }],
  ["a key from a newer build", { ...ON, lenses: ["review"] }],
  ["a misspelt key", { ...ON, statequestion: QUESTION }],
  ["a runner without a model", { ...ON, runner: { driver: "claudeAgent", effort: "high" } }],
  ["a runner with a misspelt key", { ...ON, runner: { ...RUNNER, efort: "high" } }],
  [
    "a runner with an invalid effortOption",
    { ...ON, runner: { ...RUNNER, effortOption: "bad option" } },
  ],
  ["a runner with an empty effortOption", { ...ON, runner: { ...RUNNER, effortOption: "" } }],
  [
    "a lens runner without an effort",
    { ...ON, lensRunners: { approach: { driver: "codex", model: "m" } } },
  ],
  ["a bad lens name", { ...ON, lensRunners: { Approach: RUNNER } }],
  // A tier the gate has not (a typo, or one from a newer build): never read as "no entry", so medium.
  ["an unknown weight", { ...ON, weightRunners: { heavy: RUNNER } }],
  ["a misspelt weight", { ...ON, weightRunners: { Critical: RUNNER } }],
  [
    "a weight runner without an effort",
    { ...ON, weightRunners: { critical: { driver: "codex", model: "m" } } },
  ],
  ["a weight runner that is null", { ...ON, weightRunners: { critical: null } }],
  ["weight runners as a list", { ...ON, weightRunners: [RUNNER] }],
  ["an unknown second reviewer weight", { ...ON, secondReviewers: { heavy: RUNNER } }],
  [
    "a second reviewer without a model",
    { ...ON, secondReviewers: { critical: { driver: "codex", effort: "high" } } },
  ],
  ["a second reviewer that is null", { ...ON, secondReviewers: { normal: null } }],
  // A reader that looks a lens up by name would find Object.prototype's own function.
  ["a lens named after an object built-in", { ...ON, lensRunners: { constructor: RUNNER } }],
  ["a short state question", { ...ON, stateQuestion: "  Does it rerun?        " }],
  ["a long state question", { ...ON, stateQuestion: "x".repeat(601) }],
  ["an unknown minors", { ...ON, minors: "later" }],
  ["a path out of the repo", { ...ON, configPath: "../other/pr-queue.json" }],
  ["an absolute path", { ...ON, configPath: "/etc/pr-queue.json" }],
  ["a drive path", { ...ON, configPath: "C:\\pr-queue.json" }],
  ["a report cap too large", { ...ON, reportMaxChars: 70000 }],
  ["a report cap that is not whole", { ...ON, reportMaxChars: 1500.5 }],
  // The lens tools' repo is the project's own `reviewRulesRepo`, never a review rule.
  ["a repo", { ...ON, repo: "owner/name" }],
  ["a bare string", "recommended"],
  ["null", null],
  ["an array", []],
];

describe("reviewRules in the settings file", () => {
  it("defaults to off and preserves the recommended preset in older sparse blocks", () => {
    expect(decodeServer({}).reviewRules).toEqual(DEFAULT_REVIEW_RULES);
    expect(decodeServer({ reviewRules: {} }).reviewRules).toEqual({ preset: "recommended" });
    expect(effectiveReviewRules(decodeServer({}).reviewRules)).toEqual({ preset: "off" });
    expect(decodeServer({ reviewRules: { preset: "off" } }).reviewRules).toEqual({ preset: "off" });
    expect(
      effectiveReviewRules(decodeServer({ reviewRules: { preset: "off" } }).reviewRules),
    ).toEqual({
      preset: "off",
    });
  });

  it("keeps explicit preset and hand-set fields through a save", () => {
    const settings = decodeServer({ reviewRules: ON });
    expect(effectiveReviewRules(settings.reviewRules)).toEqual(RECOMMENDED);
    expect(encodeServer(settings).reviewRules).toEqual(ON);
    // An omitted preset uses the default (`recommended`); explicit `off` stays `off`.
    expect(decodeServer({ reviewRules: { stateQuestion: QUESTION } }).reviewRules).toEqual({
      preset: "recommended",
      stateQuestion: QUESTION,
    });
    expect(
      decodeServer({ reviewRules: { preset: "off", stateQuestion: QUESTION } }).reviewRules,
    ).toEqual({
      preset: "off",
      stateQuestion: QUESTION,
    });
  });

  it.each(BAD)("reads %s as off, keeps every other setting, and saves it back", (_name, bad) => {
    const settings = decodeServer({ enableAgentBrowserAccess: false, reviewRules: bad });
    expect(settings.reviewRules.preset).toBe("off");
    expect(effectiveReviewRules(settings.reviewRules)).toEqual({ preset: "off" });
    expect(settings.enableAgentBrowserAccess).toBe(false);
    // A save of another key encodes the settings; twice in a row, still as written.
    const saved = encodeServer(settings);
    expect(saved.reviewRules).toEqual(bad);
    expect(encodeServer(decodeServer(saved)).reviewRules).toEqual(bad);
  });

  it("reads a bad project value as off for that project, never as the server's", () => {
    const project = decodeProject({ reviewRules: { preset: "strict" } }).reviewRules;
    const server = decodeServer({ reviewRules: ON }).reviewRules;
    expect(effectiveReviewRules(server, project)).toEqual({ preset: "off" });
  });

  it.effect("warns when it reads a bad value", () =>
    Effect.gen(function* () {
      const logged: Array<unknown> = [];
      const logger = Logger.make(({ message }) => logged.push(message));
      yield* decodeFileEffect({ preset: "strict" }).pipe(
        Effect.provide(Logger.layer([logger], { mergeWithExisting: false })),
      );
      expect(JSON.stringify(logged)).toContain("invalid reviewRules read as off");
    }),
  );
});

describe("reviewRulesRepo (a project's repo for the lens tools)", () => {
  it.each([
    ["owner/name"],
    ["Owner-1/my.repo_x"],
    [`${"o".repeat(39)}/${"n".repeat(100)}`],
    ["owner/.github"],
  ])("takes %s", (repo) => {
    expect(isReviewRulesRepo(repo)).toBe(true);
  });

  it.each([
    ["empty", ""],
    ["a URL", "https://github.com/owner/name"],
    ["no owner", "name"],
    ["a name that leaves its owner", "owner/.."],
    ["a name of a dot", "owner/."],
    ["a name ending .git", "owner/name.git"],
    ["a name ending .GIT", "owner/name.GIT"],
    ["an owner starting with -", "-owner/name"],
    ["an owner of 40 characters", `${"o".repeat(40)}/name`],
    ["a name of 101 characters", `owner/${"n".repeat(101)}`],
    ["a trailing newline", "owner/name\n"],
    ["a space", " owner/name"],
    ["a third part", "owner/name/x"],
  ])("refuses %s", (_name, repo) => {
    expect(isReviewRulesRepo(repo)).toBe(false);
  });

  it("is its own project key: setting it keeps the project's review rules as they were", () => {
    const project = decodeProject({ reviewRulesRepo: "code-owner/code" });
    expect(project.reviewRulesRepo).toBe("code-owner/code");
    expect(project.reviewRules).toBeUndefined();
    const server = decodeServer({ reviewRules: { ...ON, minors: "issue" } }).reviewRules;
    expect(effectiveReviewRules(server, project.reviewRules)).toEqual({
      ...RECOMMENDED,
      minors: "issue",
    });
  });

  it("keeps a bad hand edit as written, and the project's review rules stay on", () => {
    for (const bad of ["https://github.com/owner/name", "owner/name.git", ""]) {
      const project = decodeProject({ reviewRules: ON, reviewRulesRepo: bad });
      expect(project.reviewRulesRepo).toBe(bad);
      expect(effectiveReviewRules(undefined, project.reviewRules)).toEqual(RECOMMENDED);
    }
    // Not text: read as a value no repo can have, and the rest of the entry still loads.
    const odd = decodeProject({ reviewRules: ON, reviewRulesRepo: 42 });
    expect(isReviewRulesRepo(odd.reviewRulesRepo ?? "")).toBe(false);
    expect(odd.reviewRulesRepo).not.toBeUndefined();
    expect(effectiveReviewRules(undefined, odd.reviewRules)).toEqual(RECOMMENDED);
    // `null` reads as not set.
    expect(decodeProject({ reviewRulesRepo: null }).reviewRulesRepo).toBeUndefined();
  });

  it("is refused in the review rules, at server and at project level", () => {
    const p = ProjectId.make("p");
    expect(() => decodePatch({ reviewRules: { ...ON, repo: "owner/name" } })).toThrow();
    expect(() =>
      decodePatch({
        projectSettingsOverrides: { [p]: { reviewRules: { ...ON, repo: "owner/name" } } },
      }),
    ).toThrow();
    expect(
      decodePatch({ projectSettingsOverrides: { [p]: { reviewRulesRepo: "owner/name" } } })
        .projectSettingsOverrides?.[p]?.reviewRulesRepo,
    ).toBe("owner/name");
    expect(
      decodePatch({ projectSettingsOverrides: { [p]: { reviewRulesRepo: null } } })
        .projectSettingsOverrides?.[p]?.reviewRulesRepo,
    ).toBeNull();
  });
});

describe("effectiveReviewRules", () => {
  const read = (value: unknown): ReviewRules => decodeServer({ reviewRules: value }).reviewRules;
  const CASES: ReadonlyArray<{
    readonly name: string;
    readonly server?: unknown;
    readonly project?: unknown;
    readonly expected: unknown;
  }> = [
    { name: "no value", expected: { preset: "off" } },
    { name: "off", server: { preset: "off" }, expected: { preset: "off" } },
    {
      name: "off with fields written out",
      server: { preset: "off", runner: RUNNER, stateQuestion: QUESTION },
      expected: { preset: "off" },
    },
    { name: "the preset alone", server: ON, expected: RECOMMENDED },
    {
      name: "explicit fields over the preset",
      server: { ...ON, runner: RUNNER, minors: "issue", reportMaxChars: 2000 },
      expected: { ...RECOMMENDED, runner: RUNNER, minors: "issue", reportMaxChars: 2000 },
    },
    {
      name: "a lens runner beside the preset's",
      server: { ...ON, lensRunners: { security: RUNNER } },
      expected: {
        ...RECOMMENDED,
        lensRunners: { ...REVIEW_RULES_RECOMMENDED.lensRunners, security: RUNNER },
      },
    },
    {
      name: "a lens runner in place of the preset's",
      server: { ...ON, lensRunners: { approach: RUNNER } },
      expected: { ...RECOMMENDED, lensRunners: { approach: RUNNER } },
    },
    {
      name: "a project that turns it off",
      server: ON,
      project: { preset: "off" },
      expected: { preset: "off" },
    },
    {
      name: "a project that turns it on",
      server: { preset: "off" },
      project: ON,
      expected: RECOMMENDED,
    },
    {
      name: "a project value, which replaces the server's whole",
      server: { ...ON, runner: RUNNER, stateQuestion: QUESTION },
      project: { ...ON, minors: "free" },
      expected: { ...RECOMMENDED, minors: "free" },
    },
    {
      name: "an unreadable server value",
      server: { preset: "strict" },
      expected: { preset: "off" },
    },
  ];

  it.each(CASES)("resolves $name", ({ server, project, expected }) => {
    expect(
      effectiveReviewRules(
        server === undefined ? undefined : read(server),
        project === undefined ? undefined : decodeProject({ reviewRules: project }).reviewRules,
      ),
    ).toEqual(expected);
  });

  it("treats a project's null as no override, also when the file holds it", () => {
    expect(effectiveReviewRules(read(ON), null)).toEqual(RECOMMENDED);
    // A hand-written `null` is the save's "clear": it reads as left out, so the server's, not off
    // with a warning.
    const project = decodeProject({ reviewRules: null }).reviewRules;
    expect(project).toBeUndefined();
    expect(effectiveReviewRules(read(ON), project)).toEqual(RECOMMENDED);
  });

  it("reads a value that carries unreadable text as off, whatever its preset says", () => {
    const kept = { preset: "recommended", unreadable: 1 } as unknown as ReviewRules;
    expect(effectiveReviewRules(kept)).toEqual({ preset: "off" });
    expect(effectiveReviewRules(read(ON), kept)).toEqual({ preset: "off" });
  });

  it("adds no weight runner when the value names none, so every lens keeps `runner`", () => {
    // An old file, or one saved by a build before weightRunners: today's runners exactly.
    const rules = effectiveReviewRules(read(ON));
    if (rules.preset === "off") throw new Error("expected the rules on");
    expect(rules.weightRunners).toEqual({});
    for (const weight of ["critical", "normal", "light"] as const) {
      expect(reviewLensRunner(rules, "code", weight)).toEqual(REVIEW_RULES_RECOMMENDED.runner);
    }
    expect(read({ ...ON, weightRunners: {} })).toEqual({ ...ON, weightRunners: {} });
  });

  it("gives a lens its own runner, else its change's weight's, else `runner`", () => {
    const HIGH = { ...RUNNER, effort: "high" };
    const rules = effectiveReviewRules(
      read({
        ...ON,
        runner: RUNNER,
        weightRunners: { critical: HIGH },
        lensRunners: { security: { ...RUNNER, effort: "xhigh" } },
      }),
    );
    if (rules.preset === "off") throw new Error("expected the rules on");
    expect(reviewLensRunner(rules, "code", "critical")).toEqual(HIGH);
    expect(reviewLensRunner(rules, "code", "normal")).toEqual(RUNNER);
    expect(reviewLensRunner(rules, "code")).toEqual(RUNNER);
    expect(reviewLensRunner(rules, "security", "critical")).toEqual({ ...RUNNER, effort: "xhigh" });
    // Never through the prototype: a weight is looked up as an own key only.
    const plain = { ...rules, weightRunners: { ...rules.weightRunners } };
    expect(reviewLensRunner(plain, "code", "constructor" as "critical")).toEqual(RUNNER);
  });

  it("names a second reviewer only for a weight the value gives one", () => {
    const OTHER = { driver: "codex", model: "gpt-5.5", effort: "high" };
    const none = effectiveReviewRules(read(ON));
    if (none.preset === "off") throw new Error("expected the rules on");
    expect(none.secondReviewers).toEqual({});
    for (const weight of ["critical", "normal", "light"] as const) {
      expect(reviewSecondRunner(none, weight)).toBeNull();
    }
    const rules = effectiveReviewRules(read({ ...ON, secondReviewers: { critical: OTHER } }));
    if (rules.preset === "off") throw new Error("expected the rules on");
    expect(reviewSecondRunner(rules, "critical")).toEqual(OTHER);
    expect(reviewSecondRunner(rules, "normal")).toBeNull();
    // A second reviewer is no lens runner: every lens keeps its own.
    expect(reviewLensRunner(rules, "code", "critical")).toEqual(REVIEW_RULES_RECOMMENDED.runner);
    const plain = { ...rules, secondReviewers: { ...rules.secondReviewers } };
    expect(reviewSecondRunner(plain, "constructor" as "critical")).toBeNull();
  });

  it("looks a lens's runner up by its own name only, never through the prototype", () => {
    const rules = effectiveReviewRules(read({ ...ON, lensRunners: { security: RUNNER } }));
    if (rules.preset === "off") throw new Error("expected the rules on");
    expect(reviewLensRunner(rules, "security")).toEqual(RUNNER);
    expect(reviewLensRunner(rules, "approach")).toEqual(
      REVIEW_RULES_RECOMMENDED.lensRunners.approach,
    );
    for (const name of ["review", "constructor", "toString", "__proto__", "hasOwnProperty"]) {
      expect(reviewLensRunner(rules, name), name).toEqual(REVIEW_RULES_RECOMMENDED.runner);
      expect((rules.lensRunners as Record<string, unknown>)[name], name).toBeUndefined();
      // Also for a map built elsewhere, with Object.prototype behind it.
      const plain = { ...rules, lensRunners: { ...rules.lensRunners } };
      expect(reviewLensRunner(plain, name), name).toEqual(REVIEW_RULES_RECOMMENDED.runner);
    }
  });
});

describe("reviewRules saves", () => {
  it("takes the recommended preset written out in full", () => {
    expect(decodeStrict(RECOMMENDED)).toEqual(RECOMMENDED);
    expect(decodePatch({ reviewRules: ON }).reviewRules).toEqual(ON);
  });

  it.each(BAD)("refuses %s", (_name, bad) => {
    expect(() => decodePatch({ reviewRules: bad })).toThrow();
  });

  it("names the unknown weight a save is refused for", () => {
    expect(() => decodePatch({ reviewRules: { ...ON, weightRunners: { heavy: RUNNER } } })).toThrow(
      /heavy/u,
    );
    const saved = { ...ON, weightRunners: { critical: RUNNER, normal: RUNNER, light: RUNNER } };
    expect(decodePatch({ reviewRules: saved }).reviewRules).toEqual(saved);
  });

  it("refuses a save without a preset, so it never turns the rules off by leaving it out", () => {
    for (const partial of [{}, { stateQuestion: QUESTION }]) {
      expect(() => decodePatch({ reviewRules: partial }), JSON.stringify(partial)).toThrow();
    }
  });

  it("takes a project's value back as a client resends it, unreadable text included", () => {
    const project = (reviewRules: unknown) =>
      Object.values(
        decodePatch({ projectSettingsOverrides: { p: { reviewRules } } })
          .projectSettingsOverrides ?? {},
      )[0]?.reviewRules;
    expect(project(ON)).toEqual(ON);
    expect(project(null)).toBeNull();
    const kept = decodeProject({ reviewRules: { preset: "strict" } }).reviewRules;
    expect(project(kept)).toEqual({ preset: "off", unreadable: { preset: "strict" } });
    // Never a way to turn the rules on: kept text that would read as a good value is refused.
    expect(() => project({ preset: "off", unreadable: ON })).toThrow();
    expect(() => project({ preset: "recommended", unreadable: { preset: "strict" } })).toThrow();
    expect(() => project({ preset: "strict" })).toThrow();
    // Only `preset` may stand beside the kept text: a field next to it would be dropped unread.
    expect(() => project({ ...kept, runner: RUNNER })).toThrow();
    expect(() => project({ unreadable: { preset: "strict" }, minors: "free" })).toThrow();
  });
});
