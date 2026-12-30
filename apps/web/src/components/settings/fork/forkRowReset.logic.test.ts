import { FORK_SETTINGS_SEARCH_ITEMS } from "../forkSettingsSearchItems";
import {
  showBlock,
  showRow,
  subjectFor,
  subjectIds,
  subjects,
  unknownAnchor,
} from "./subjects/places";
import {
  DEFAULT_CLIENT_SETTINGS,
  EnvironmentId,
  ForkClientSettingsFields,
} from "@t3tools/contracts";
import { changedDeviceExtras, deviceExtraDefaults, deviceOnlyScope } from "./deviceRestore";
import { failedTargetsOnly } from "./scopedSaveFailure";
import { planScopedSettingsPatch } from "../scopedSettings";
import { resolveSettingsScope } from "../settingsScope";

import { ServerSettings } from "@t3tools/contracts";
import * as Schema from "effect/Schema";
import { describe, expect, it } from "vite-plus/test";

import { subRowResetValue, withFieldsFrom } from "./forkRowReset.logic";

const fromFile = Schema.decodeUnknownSync(ServerSettings);
const STEPS = {
  claim: { argv: ["/usr/local/bin/game", "claim"] },
  renew: { argv: ["/usr/local/bin/game", "renew"] },
  push: [{ name: "deploy", argv: ["/usr/local/bin/game", "deploy"] }],
  release: { argv: ["/usr/local/bin/game", "release"] },
};

describe("withFieldsFrom", () => {
  it("puts back only the row's own fields, and removes one the environment lacks", () => {
    const project = fromFile({
      handoff: {
        mode: "handoff",
        idleTokens: 0,
        threads: { "thread-1": "compact" },
        source: "command",
        command: ["/usr/local/bin/write"],
      },
    }).handoff;
    const environment = fromFile({ handoff: { mode: "compact" } }).handoff;

    expect(withFieldsFrom(project, environment, ["idleTokens"])).toEqual({
      ...project,
      idleTokens: environment.idleTokens,
    });
    const source = withFieldsFrom(project, environment, ["source", "command"]);
    expect(source).toEqual({ ...project, source: environment.source, command: undefined });
    expect(source).not.toHaveProperty("command");
  });

  it("is null when the row already reads as the environment's", () => {
    const value = fromFile({ playtest: { renewMinutes: 5 } }).playtest;
    expect(withFieldsFrom(value, { ...value }, ["renewMinutes"])).toBeNull();
  });

  it("compares object and list fields by value, not by reference", () => {
    const handoff = fromFile({ handoff: { threads: { "thread-1": "compact" } } }).handoff;
    const sameThreads = fromFile({ handoff: { threads: { "thread-1": "compact" } } }).handoff;
    expect(sameThreads.threads).not.toBe(handoff.threads);
    expect(withFieldsFrom(handoff, sameThreads, ["threads"])).toBeNull();
    const otherThreads = fromFile({ handoff: { threads: { "thread-1": "handoff" } } }).handoff;
    expect(withFieldsFrom(handoff, otherThreads, ["threads"])).toEqual(otherThreads);

    const playtest = fromFile({ playtest: STEPS }).playtest;
    const samePush = fromFile({ playtest: STEPS }).playtest;
    expect(samePush.push).not.toBe(playtest.push);
    expect(withFieldsFrom(playtest, samePush, ["push"])).toBeNull();
    const otherPush = fromFile({
      playtest: { ...STEPS, push: [{ name: "ship", argv: ["/usr/local/bin/game", "ship"] }] },
    }).playtest;
    expect(withFieldsFrom(playtest, otherPush, ["push"])).toEqual({
      ...playtest,
      push: otherPush.push,
    });
  });
});

describe("subRowResetValue", () => {
  const steps = ["claim", "renew", "push", "release"] as const;

  it("puts back the environment's steps on a project whose playtest is off", () => {
    const project = fromFile({ playtest: STEPS }).playtest;
    const environment = fromFile({}).playtest;
    expect(subRowResetValue("playtest", project, environment, steps)).toEqual({
      ...project,
      push: [],
      claim: undefined,
      renew: undefined,
      release: undefined,
    });
  });

  it("offers no reset that the server refuses: a project's playtest on, the environment's steps missing one", () => {
    const project = fromFile({ playtest: { ...STEPS, enabled: true } }).playtest;
    const { claim: _claim, ...withoutClaim } = STEPS;
    const environment = fromFile({ playtest: withoutClaim }).playtest;
    expect(withFieldsFrom(project, environment, steps)).not.toBeNull();
    expect(subRowResetValue("playtest", project, environment, steps)).toBeNull();

    const complete = fromFile({
      playtest: { ...STEPS, push: [{ name: "ship", argv: ["/usr/local/bin/game", "ship"] }] },
    }).playtest;
    expect(subRowResetValue("playtest", project, complete, steps)).toEqual({
      ...project,
      push: complete.push,
    });
  });

  it("is null when the fields already match", () => {
    const value = fromFile({ handoff: { sizeTokens: 90_000 } }).handoff;
    expect(subRowResetValue("handoff", value, { ...value }, ["sizeTokens"])).toBeNull();
  });
});
it("restores device preferences without carrying computer or project values", () => {
  const keys = Object.keys(ForkClientSettingsFields) as Array<
    keyof typeof ForkClientSettingsFields
  >;
  const changed = { ...DEFAULT_CLIENT_SETTINGS };
  for (const key of keys) changed[key] = !DEFAULT_CLIENT_SETTINGS[key];
  const mixed = {
    language: "en",
    defaultRuntimeMode: "full-access" as const,
    enableAgentBrowserAccess: true,
  };
  const plan = planScopedSettingsPatch(
    deviceOnlyScope.scope,
    deviceOnlyScope.environments,
    { ...mixed, ...deviceExtraDefaults },
    deviceOnlyScope,
  );
  expect(plan.serverWrites).toEqual([]);
  const patch = plan.clientPatch;
  expect(changedDeviceExtras(changed)).toHaveLength(keys.length);
  expect(changedDeviceExtras({ ...changed, ...patch })).toEqual([]);
  expect(patch).toEqual({
    language: "en",
    ...Object.fromEntries(keys.map((key) => [key, DEFAULT_CLIENT_SETTINGS[key]])),
  });
});

it("replans just the failed computers and never replays a device change", () => {
  const machines = ["one", "two"].map((label) => ({
    environmentId: EnvironmentId.make(label),
    label,
    connection: { phase: "connected" as const },
    serverConfig: { settings: fromFile({}) },
  }));
  const scope = resolveSettingsScope({}, [], machines);
  const retry = failedTargetsOnly(
    (current) => planScopedSettingsPatch(scope, current, { language: "en", defaultAutoPull: true }),
    new Set([machines[1]!.environmentId]),
  );
  expect(retry(machines).serverWrites.map((entry) => entry.label)).toEqual(["two"]);
  expect(retry(machines).hasClientWrite).toBe(false);
  expect(retry([]).serverWrites).toEqual([]);
});

describe("settings subjects", () => {
  it("round trips each subject through an old address and keeps fork search targets on their owning page", () => {
    for (const id of subjectIds) {
      const [, , path, hash] = subjects[id];
      expect(subjectFor(path, hash)).toBe(id);
    }
    for (const { id, to } of FORK_SETTINGS_SEARCH_ITEMS) {
      expect(unknownAnchor(to, id), id).toBe(false);
      if (to !== "/settings/fork") continue;
      const owners = subjectIds.filter((subject) => showRow({ subject, source: "fork" }, id));
      expect(owners, id).toEqual([subjectFor(to, id)]);
    }
    expect(subjectFor("/settings/fork", "")).toBe("help");
    expect(subjectFor("/settings/general/", "#thread-notifications")).toBe("alerts");
    expect(subjectFor("/settings/threads", "default-model")).toBe("accounts");
    expect(subjectFor("/settings/fork", "update-command")).toBe("upkeep");
  });

  it("keeps a new or unnamed row with one block, even on a split page", () => {
    for (const block of ["display", "notifications", "new-section"]) {
      for (const id of ["new-setting", ""]) {
        const owners = subjectIds.filter((subject) => {
          const part = { subject, source: "general" as const, block };
          return showBlock(part, block) && showRow(part, id);
        });
        expect(owners, block).toEqual([block === "notifications" ? "alerts" : "look"]);
      }
    }
    expect(unknownAnchor("/settings/general", "new-setting")).toBe(true);
  });
});
