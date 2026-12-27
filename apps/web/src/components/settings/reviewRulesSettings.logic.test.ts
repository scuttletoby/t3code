import { type ProjectId } from "@t3tools/contracts/baseSchemas";
import {
  REVIEW_RULES_RECOMMENDED,
  ServerSettings,
  type ReviewRules,
  effectiveReviewRules,
} from "@t3tools/contracts/settings";
import { applyServerSettingsPatch } from "@t3tools/shared/serverSettings";
import * as Schema from "effect/Schema";
import { describe, expect, it } from "vite-plus/test";

import {
  REVIEW_RULES_BUTTON_VALUE,
  effectiveReviewRulesRows,
  handSetFields,
  planReviewRulesOverrideClear,
  planReviewRulesWrite,
  reviewRulesDescription,
  reviewRulesRepoRow,
  reviewRulesSaveError,
  reviewRulesState,
  reviewRulesSummary,
  unreadableReviewRulesText,
} from "./reviewRulesSettings.logic";

const decodeSettings = Schema.decodeUnknownSync(ServerSettings);
const fromFile = (value: unknown): ReviewRules =>
  decodeSettings(value === undefined ? {} : { reviewRules: value }).reviewRules;
const environment = { isProjectScope: false, projectOverrides: false };

describe("old, empty and bad settings files", () => {
  it("shows recommended for a settings file without the key, and off when explicitly off or undefined", () => {
    const value = fromFile(undefined);
    expect(reviewRulesState(value)).toBe("on");
    expect(reviewRulesSummary(value)).toBe("On: recommended preset");
    expect(reviewRulesDescription(value, environment)).toBe(
      "Needs GitHub. On: agents can start a review of a pull request by another agent (a review lens), with the models below. No review starts by itself just because this is on. Off: agents cannot start one here and nothing is checked. Default: recommended.",
    );
    expect(effectiveReviewRulesRows(value).length).toBeGreaterThan(0);
    const off = fromFile({ preset: "off" });
    expect(reviewRulesState(off)).toBe("off");
    expect(reviewRulesSummary(off)).toBe("Off");
    expect(effectiveReviewRulesRows(off)).toEqual([]);
    // Undefined (a server too old to send the key) reads as off.
    expect(reviewRulesState(undefined)).toBe("off");
  });

  it("shows a bad stored value as off, with its text, never as on", () => {
    const value = fromFile({ preset: "recommended", laterField: true });
    expect(reviewRulesState(value)).toBe("unreadable");
    expect(reviewRulesSummary(value)).toBe("Off: the stored value cannot be read");
    expect(effectiveReviewRulesRows(value)).toEqual([]);
    expect(unreadableReviewRulesText(value)).toBe('{"preset":"recommended","laterField":true}');
    expect(unreadableReviewRulesText(fromFile({ preset: "off" }))).toBeNull();
  });

  it("shortens a long unreadable value", () => {
    const text = unreadableReviewRulesText(fromFile({ preset: "x".repeat(2000) }));
    expect(text?.length).toBe(601);
    expect(text?.endsWith("…")).toBe(true);
  });
});

describe("the effective values", () => {
  it("shows every preset value, marked as the preset's", () => {
    const rows = effectiveReviewRulesRows(fromFile({ preset: "recommended" }));
    expect(rows.map((row) => row.key)).toEqual([
      "runner",
      "lensRunners.approach",
      "stateQuestion",
      "minors",
      "configPath",
      "reportMaxChars",
    ]);
    expect(rows.every((row) => row.fromPreset)).toBe(true);
    const value = (key: string) => rows.find((row) => row.key === key)?.value;
    const { runner, lensRunners } = REVIEW_RULES_RECOMMENDED;
    expect(value("runner")).toBe(`${runner.driver} · ${runner.model} · high effort`);
    expect(value("lensRunners.approach")).toBe(
      `${lensRunners.approach!.driver} · ${lensRunners.approach!.model} · high effort`,
    );
    expect(value("stateQuestion")).toBe(REVIEW_RULES_RECOMMENDED.stateQuestion);
    expect(value("minors")).toBe("Fixed in the pull request or dropped (same-round)");
    expect(value("configPath")).toBe(REVIEW_RULES_RECOMMENDED.configPath);
    expect(value("reportMaxChars")).toBe("60000 characters");
  });

  it("marks hand-set fields and shows their values, hand-set lenses after approach", () => {
    const stored = fromFile({
      preset: "recommended",
      minors: "free",
      reportMaxChars: 2000,
      lensRunners: {
        security: { driver: "codex", model: "gpt-x", effort: "high" },
        // Sorts before "approach" by name: approach still comes first.
        accessibility: { driver: "codex", model: "gpt-x", effort: "high" },
      },
    });
    const rows = effectiveReviewRulesRows(stored);
    const row = (key: string) => rows.find((candidate) => candidate.key === key)!;
    expect(rows.map((candidate) => candidate.key).slice(1, 4)).toEqual([
      "lensRunners.approach",
      "lensRunners.accessibility",
      "lensRunners.security",
    ]);
    expect(row("minors")).toMatchObject({ value: "No rule (free)", fromPreset: false });
    expect(row("reportMaxChars")).toMatchObject({ value: "2000 characters", fromPreset: false });
    expect(row("lensRunners.security").fromPreset).toBe(false);
    expect(row("lensRunners.approach").fromPreset).toBe(true);
    expect(row("runner").fromPreset).toBe(true);
    // The rows are the contract's effective values, not a second copy of the rule.
    expect(row("configPath").value).toBe(
      (effectiveReviewRules(stored) as { configPath: string }).configPath,
    );
  });

  it("shows each weight's second reviewer after the weight runners, and asks before a save drops them", () => {
    const codex = { driver: "codex", model: "gpt-5.5", effort: "high" };
    const stored = fromFile({ preset: "recommended", secondReviewers: { critical: codex } });
    const rows = effectiveReviewRulesRows(stored);
    expect(rows.map((row) => row.key).slice(0, 3)).toEqual([
      "runner",
      "lensRunners.approach",
      "secondReviewers.critical",
    ]);
    expect(rows.find((row) => row.key === "secondReviewers.critical")).toMatchObject({
      label: "Second reviewer of a critical change",
      value: "codex · gpt-5.5 · high effort",
      fromPreset: false,
    });
    // The preset gives none: no row without the field.
    expect(
      effectiveReviewRulesRows(fromFile({ preset: "recommended" })).some((row) =>
        row.key.startsWith("secondReviewers."),
      ),
    ).toBe(false);
    expect(handSetFields(stored)).toEqual(["secondReviewers"]);
    expect(planReviewRulesWrite([stored], "recommended")).toEqual({
      kind: "confirm",
      reasons: ["Saving removes the fields set by hand: second reviewers."],
    });
  });

  it("shows each weight's runner after the lens runners, and asks before a save drops them", () => {
    const high = { driver: "claudeAgent", model: "claude-opus-5-5", effort: "high" };
    const stored = fromFile({
      preset: "recommended",
      runner: { ...high, effort: "medium" },
      weightRunners: { critical: high },
    });
    const rows = effectiveReviewRulesRows(stored);
    expect(rows.map((row) => row.key).slice(0, 3)).toEqual([
      "runner",
      "lensRunners.approach",
      "weightRunners.critical",
    ]);
    expect(rows.find((row) => row.key === "weightRunners.critical")).toMatchObject({
      label: "Runner for every lens of a critical change",
      value: "claudeAgent · claude-opus-5-5 · high effort",
      fromPreset: false,
    });
    expect(handSetFields(stored)).toEqual(["runner", "weightRunners"]);
    // The preset button replaces the value whole: never a silent drop of critical's high effort.
    expect(planReviewRulesWrite([stored], "recommended")).toEqual({
      kind: "confirm",
      reasons: ["Saving removes the fields set by hand: lens runner, runners by weight."],
    });
  });

  it("says hand-set fields do nothing while the preset is off", () => {
    const value = fromFile({ preset: "off", minors: "free" });
    expect(handSetFields(value)).toEqual(["minors"]);
    expect(effectiveReviewRulesRows(value)).toEqual([]);
    expect(reviewRulesDescription(value, environment)).toContain("do nothing while the preset");
  });

  it("names the project's override, or that it uses the environment's", () => {
    const on = fromFile({ preset: "recommended" });
    expect(reviewRulesDescription(on, { isProjectScope: true, projectOverrides: true })).toMatch(
      /^This project overrides the environment's review rules\. Needs GitHub\. On:/u,
    );
    expect(reviewRulesDescription(on, { isProjectScope: true, projectOverrides: false })).toMatch(
      /^This project uses the environment's review rules\. Needs GitHub\. On:/u,
    );
  });
});

describe("what a button saves", () => {
  it("writes exactly the preset, which the patch replaces whole", () => {
    expect(REVIEW_RULES_BUTTON_VALUE.recommended).toEqual({ preset: "recommended" });
    expect(REVIEW_RULES_BUTTON_VALUE.off).toEqual({ preset: "off" });
    const handSet = applyServerSettingsPatch(decodeSettings({}), {
      reviewRules: { preset: "recommended", minors: "free" },
    });
    const saved = applyServerSettingsPatch(handSet, {
      reviewRules: { ...REVIEW_RULES_BUTTON_VALUE.recommended },
    });
    expect(saved.reviewRules).toEqual({ preset: "recommended" });
  });

  it("saves nothing on a second click: the value is already there", () => {
    expect(planReviewRulesWrite([fromFile({ preset: "recommended" })], "recommended")).toEqual({
      kind: "same",
    });
    // A file without the key defaults to recommended, so Recommended has nothing to save, Off writes.
    expect(planReviewRulesWrite([fromFile(undefined)], "recommended")).toEqual({ kind: "same" });
    expect(planReviewRulesWrite([fromFile(undefined)], "off")).toEqual({ kind: "write" });
  });

  it("writes a project's first override, even when the environment's value is the same", () => {
    expect(planReviewRulesWrite([undefined], "off")).toEqual({ kind: "write" });
    expect(planReviewRulesWrite([], "off")).toEqual({ kind: "write" });
  });

  it("asks first before it drops hand-set fields", () => {
    const plan = planReviewRulesWrite(
      [fromFile({ preset: "recommended", minors: "free", configPath: "ci/q.json" })],
      "recommended",
    );
    expect(plan).toEqual({
      kind: "confirm",
      reasons: ["Saving removes the fields set by hand: small findings, repository config."],
    });
  });

  it("asks first before it replaces an unreadable value, on any selected environment", () => {
    const plan = planReviewRulesWrite(
      [fromFile({ preset: "off" }), fromFile({ preset: "strict" })],
      "off",
    );
    expect(plan.kind).toBe("confirm");
    expect(plan.kind === "confirm" && plan.reasons[0]).toContain("cannot be read");
  });

  it("asks first before clearing an unreadable project override, not a readable one", () => {
    expect(planReviewRulesOverrideClear([fromFile({ preset: "recommended" })])).toEqual({
      kind: "write",
    });
    expect(planReviewRulesOverrideClear([fromFile({ preset: 3 })]).kind).toBe("confirm");
  });
});

describe("a failed save", () => {
  it("says nothing changed only when no environment saved", () => {
    const nothing = "Not saved. The review rules stay as they were.";
    expect(reviewRulesSaveError(undefined)).toBe(nothing);
    expect(reviewRulesSaveError({ failed: ["Laptop"], saved: [] })).toBe(nothing);
    expect(reviewRulesSaveError({ failed: ["Laptop", "Box"], saved: ["Server"] })).toBe(
      "Not saved on Laptop, Box. Saved on Server.",
    );
  });
});

describe("the project's reviewRulesRepo row", () => {
  const PROJECT = "project-a" as ProjectId;
  const settings = (overrides: Record<string, unknown>) =>
    decodeSettings({ projectSettingsOverrides: { [PROJECT]: overrides } });

  it("shows only a project's own value, never in the environment's panel", () => {
    const named = settings({ reviewRulesRepo: "code-owner/code" });
    expect(reviewRulesRepoRow({ projectId: PROJECT, settings: named })).toEqual({
      key: "reviewRulesRepo",
      label: "GitHub repository (when the workspace has no GitHub remote)",
      value: "code-owner/code",
      fromPreset: false,
    });
    expect(reviewRulesRepoRow({ projectId: null, settings: named })).toBeNull();
    expect(reviewRulesRepoRow({ projectId: "project-b" as ProjectId, settings: named })).toBeNull();
    expect(reviewRulesRepoRow(undefined)).toBeNull();
  });

  it("says a bad hand edit is not used, and the review rules rows never list a repo", () => {
    const bad = settings({
      reviewRulesRepo: "owner/name.git",
      reviewRules: { preset: "recommended" },
    });
    expect(reviewRulesRepoRow({ projectId: PROJECT, settings: bad })?.value).toBe(
      '"owner/name.git" is not owner/name: the lens tools refuse until it is fixed in the settings file',
    );
    expect(
      effectiveReviewRulesRows(fromFile({ preset: "recommended" })).map((row) => row.key),
    ).not.toContain("repo");
  });
});
