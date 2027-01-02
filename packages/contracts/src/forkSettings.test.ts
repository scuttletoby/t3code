/// <reference types="vite-plus/client" />

import * as Schema from "effect/Schema";
import { describe, expect, it } from "vite-plus/test";

import { ProjectId } from "./baseSchemas.ts";
import {
  DEFAULT_PULL_REQUEST_SKIP_LABELS,
  FORK_AGENT_WRITABLE_KEYS,
  FORK_INLINE_SERVER_KEYS,
  FORK_PATCH_RULES,
  FORK_PERSON_ONLY_KEYS,
  FORK_PROJECT_ONLY_KEYS,
  FORK_PROJECT_SCOPED_KEYS,
  ForkClientSettingsFields,
  ForkProjectOverrideFields,
  ForkServerSettingsFields,
  ForkServerSettingsPatchFields,
  effectivePullRequestHold,
  isPullRequestHeldOnPurpose,
} from "./forkSettings.ts";
// The source texts, to pin the fork's lines in upstream's file and keep forkSettings.ts its own.
import FORK_SOURCE from "./forkSettings.ts?raw";
import {
  ClientSettingsSchema,
  PROJECT_SCOPED_SERVER_SETTING_KEYS,
  ProjectSettingsOverrides,
  ServerSettings,
  ServerSettingsPatch,
} from "./settings.ts";
import SETTINGS_SOURCE from "./settings.ts?raw";
import { PROJECT_FILE_BACKED_SETTINGS, T3ProjectFile } from "./t3ProjectFile.ts";

const decodePatch = Schema.decodeUnknownSync(ServerSettingsPatch);
const decodeProjectOverrides = Schema.decodeUnknownSync(ProjectSettingsOverrides);
const decodeServerSettings = Schema.decodeUnknownSync(ServerSettings);
const encodeServerSettings = Schema.encodeSync(ServerSettings);
const PROJECT = ProjectId.make("project-1");

/**
 * Person-only keys that a repository's t3.json could set. That file is in the repo, so an agent
 * edits it like any other file: a key read from it is agent-writable, whatever the tools allow.
 */
const personOnlyKeysFromRepoFile = (
  fileFields: Readonly<Record<string, unknown>>,
  backed: Readonly<Record<string, { readonly field: string }>>,
) =>
  FORK_PERSON_ONLY_KEYS.filter(
    (key) =>
      key in fileFields ||
      key in backed ||
      Object.values(backed).some((setting) => setting.field === key),
  );

const sameFields = (
  struct: Readonly<Record<string, unknown>>,
  fork: Readonly<Record<string, unknown>>,
) => {
  for (const [key, field] of Object.entries(fork)) {
    // The same object: upstream's struct has no key of its own that hides the fork's.
    expect(struct[key], key).toBe(field);
  }
};

// Does a device's client settings file, old or new, draw the assistant's thread as texting, and
// can a save turn it off?
describe("assistantChatView", () => {
  const decodeClient = Schema.decodeUnknownSync(ClientSettingsSchema);

  it("is on for a device whose file never named it", () => {
    expect(decodeClient({}).assistantChatView).toBe(true);
  });

  it("keeps a device's saved off", () => {
    expect(decodeClient({ assistantChatView: false }).assistantChatView).toBe(false);
  });
});

// Does a device's client settings file, old or new, open the owner-questions page, and can a save
// turn it off (fork issue 828)?
describe("ownerQuestionsPage", () => {
  const decodeClient = Schema.decodeUnknownSync(ClientSettingsSchema);

  it("is on for a device whose file never named it", () => {
    expect(decodeClient({}).ownerQuestionsPage).toBe(true);
  });

  it("keeps a device's saved off", () => {
    expect(decodeClient({ ownerQuestionsPage: false }).ownerQuestionsPage).toBe(false);
  });
});

// Does a role thread's question wait (upstream) for a file that never named the setting, or named it
// badly, and does a save refuse a bad value (fork issue 808)?
describe("checkoutCleanupCommand", () => {
  const decodeServer = Schema.decodeUnknownSync(ServerSettings);
  const decodeServerPatch = Schema.decodeUnknownSync(ServerSettingsPatch);

  it("is off by default; a bad value in the file reads as off and keeps the other settings", () => {
    const command = ["/usr/bin/python3", "-I", "/opt/cleanup"];
    expect(decodeServer({}).checkoutCleanupCommand).toEqual([]);
    expect(decodeServer({ checkoutCleanupCommand: command }).checkoutCleanupCommand).toEqual(
      command,
    );
    for (const value of [null, "/opt/cleanup", [""], [1], ["/opt/a\0b"], {}]) {
      const settings = decodeServer({ checkoutCleanupCommand: value, activityProbe: true });
      expect(settings.checkoutCleanupCommand).toEqual([]);
      expect(settings.activityProbe).toBe(true);
      expect(() => decodeServerPatch({ checkoutCleanupCommand: value })).toThrow();
    }
    expect(decodeServerPatch({ checkoutCleanupCommand: [] })).toEqual({
      checkoutCleanupCommand: [],
    });
  });
});

describe("roleQuestionsWait", () => {
  const decodeServer = Schema.decodeUnknownSync(ServerSettings);
  const decodeServerPatch = Schema.decodeUnknownSync(ServerSettingsPatch);

  it("waits for a file that never named it, and keeps a saved false", () => {
    expect(decodeServer({}).roleQuestionsWait).toBe(true);
    expect(decodeServer({ roleQuestionsWait: false }).roleQuestionsWait).toBe(false);
  });

  it("reads anything but false as waiting, without failing the rest of the file", () => {
    for (const value of ["no", null, 0, "false", {}]) {
      const settings = decodeServer({ roleQuestionsWait: value, activityProbe: true });
      expect(settings.roleQuestionsWait).toBe(true);
      expect(settings.activityProbe).toBe(true);
    }
  });

  it("is a field a save may name, strictly", () => {
    expect(decodeServerPatch({ roleQuestionsWait: false })).toEqual({ roleQuestionsWait: false });
    expect(() => decodeServerPatch({ roleQuestionsWait: "no" })).toThrow();
  });
});

// Which checks does the armed sweep's loop check treat as aggregates (fork issue 860): a file that
// never named it gets `fork-ci-result`, a bad list reads as that default, and a save is strict.
describe("armedSweep.aggregateChecks", () => {
  const decodeServer = Schema.decodeUnknownSync(ServerSettings);
  const decodeServerPatch = Schema.decodeUnknownSync(ServerSettingsPatch);

  it("reads a missing or bad list as fork-ci-result, keeps a saved one, and saves strictly", () => {
    expect(decodeServer({}).armedSweep.aggregateChecks).toEqual(["fork-ci-result"]);
    for (const value of ["fork-ci-result", [""], [3], null]) {
      const settings = decodeServer({ armedSweep: { mode: "dry", aggregateChecks: value } });
      expect(settings.armedSweep).toMatchObject({
        mode: "dry",
        aggregateChecks: ["fork-ci-result"],
      });
    }
    const none = decodeServer({ armedSweep: { aggregateChecks: [] } });
    expect(none.armedSweep.aggregateChecks).toEqual([]);
    expect(decodeServerPatch({ armedSweep: { aggregateChecks: ["ci-gate"] } })).toEqual({
      armedSweep: { aggregateChecks: ["ci-gate"] },
    });
    expect(() => decodeServerPatch({ armedSweep: { aggregateChecks: [""] } })).toThrow();
  });
});

describe("fork settings seam", () => {
  it("puts every fork field into upstream's structs unchanged", () => {
    sameFields(ServerSettings.fields, ForkServerSettingsFields);
    sameFields(ServerSettingsPatch.fields, ForkServerSettingsPatchFields);
    sameFields(ProjectSettingsOverrides.fields, ForkProjectOverrideFields);
    sameFields(ClientSettingsSchema.fields, ForkClientSettingsFields);
    for (const key of FORK_PROJECT_SCOPED_KEYS) {
      expect(PROJECT_SCOPED_SERVER_SETTING_KEYS).toContain(key);
    }
    for (const key of FORK_INLINE_SERVER_KEYS) {
      expect(Object.keys(ServerSettings.fields)).toContain(key);
      expect(Object.keys(ServerSettingsPatch.fields)).toContain(key);
      expect(Object.keys(ForkServerSettingsFields)).not.toContain(key);
    }
  });

  it("takes a project's fork overrides in a patch, refusing a bad check", () => {
    const patch = (waitChecks: unknown) =>
      decodePatch({
        projectSettingsOverrides: { [PROJECT]: { waitChecks } },
      });
    const good = { "lint-ok": { argv: ["/bin/true"] } };
    expect(patch(good).projectSettingsOverrides?.[PROJECT]).toMatchObject({ waitChecks: good });
    expect(() => patch({ "Bad Name": { argv: ["/bin/true"] } })).toThrow();
  });

  it("reads a project's hand-written null as left out (the server's), never as off or null", () => {
    // `null` is the save's "clear", so a file that holds it means the same thing. It reads as the
    // key left out: a `null` kept would reach readers as the project's own value.
    for (const key of [
      "playtest",
      "handoff",
      "reviewRules",
      "placementNeeds",
      "pullRequestHold",
      "folderLimit",
    ] as const) {
      const project = decodeProjectOverrides({ [key]: null, defaultAutoPull: false });
      expect(Object.hasOwn(project, key), key).toBe(false);
      const settings = decodeServerSettings({
        projectSettingsOverrides: { [PROJECT]: { [key]: null, defaultAutoPull: false } },
      });
      expect(Object.hasOwn(settings.projectSettingsOverrides[PROJECT] ?? {}, key), key).toBe(false);
      // A save of another key writes the file without it (the same meaning), and so does the next.
      const written = encodeServerSettings(settings).projectSettingsOverrides?.[PROJECT];
      expect(written, key).toEqual({ defaultAutoPull: false });
      const again = encodeServerSettings(
        decodeServerSettings({ projectSettingsOverrides: { [PROJECT]: written } }),
      ).projectSettingsOverrides?.[PROJECT];
      expect(again, key).toEqual(written);
      // A project entry that held only the `null` reads as empty.
      expect(decodeProjectOverrides({ [key]: null }), key).toEqual({});
    }
  });

  it("never writes a project's null to the file, while a patch's null (the clear) goes over the wire", () => {
    const encodePatch = Schema.encodeSync(ServerSettingsPatch);
    for (const key of [
      "playtest",
      "handoff",
      "reviewRules",
      "placementNeeds",
      "pullRequestHold",
    ] as const) {
      // No path puts a `null` in memory today; if one ever did, the save drops it (the same
      // meaning: the server's value), so it never reaches the file to be read back.
      const inMemory = (entry: Record<string, unknown>) =>
        ({
          ...decodeServerSettings({}),
          projectSettingsOverrides: { [PROJECT]: entry },
        }) as unknown as ServerSettings;
      const written = encodeServerSettings(inMemory({ [key]: null, defaultAutoPull: false }))
        .projectSettingsOverrides?.[PROJECT];
      expect(written, key).toEqual({ defaultAutoPull: false });
      expect(
        encodeServerSettings(inMemory({ [key]: null })).projectSettingsOverrides?.[PROJECT],
        key,
      ).toEqual({});
      // The written file reads back the same, and writes the same again (runs again).
      const reread = decodeServerSettings(
        JSON.parse(JSON.stringify({ projectSettingsOverrides: { [PROJECT]: written } })),
      );
      expect(encodeServerSettings(reread).projectSettingsOverrides?.[PROJECT], key).toEqual(
        written,
      );
      // The patch has its own schema for these keys: a client's clear keeps its `null` both ways.
      const clear = { projectSettingsOverrides: { [PROJECT]: { [key]: null } } };
      const sent = JSON.parse(JSON.stringify(encodePatch(decodePatch(clear))));
      expect(sent, key).toEqual(clear);
      expect(decodePatch(sent).projectSettingsOverrides?.[PROJECT], key).toEqual({ [key]: null });
    }
  });

  it("gives every fork setting a patch field and a patch rule", () => {
    const keys = Object.keys(ForkServerSettingsFields).toSorted();
    expect(Object.keys(ForkServerSettingsPatchFields).toSorted()).toEqual(keys);
    expect(Object.keys(FORK_PATCH_RULES).toSorted()).toEqual(keys);
    expect(Object.keys(ForkProjectOverrideFields).toSorted()).toEqual(
      [...FORK_PROJECT_SCOPED_KEYS, ...FORK_PROJECT_ONLY_KEYS].toSorted(),
    );
    // A project-only key has no server value to fall back to.
    for (const key of FORK_PROJECT_ONLY_KEYS) {
      expect(Object.keys(ServerSettings.fields)).not.toContain(key);
      expect(PROJECT_SCOPED_SERVER_SETTING_KEYS).not.toContain(key);
    }
    // No agent tool may write a fork setting until a pull request gives the reason.
    expect(FORK_AGENT_WRITABLE_KEYS).toEqual([]);
  });

  it("reads no person-only setting from the repository's t3.json", () => {
    expect(personOnlyKeysFromRepoFile(T3ProjectFile.fields, PROJECT_FILE_BACKED_SETTINGS)).toEqual(
      [],
    );
    // The check catches one: a t3.json field or a file-backed setting named like a fork key.
    expect(personOnlyKeysFromRepoFile({ ...T3ProjectFile.fields, playtest: {} }, {})).toEqual([
      "playtest",
    ]);
    expect(personOnlyKeysFromRepoFile({}, { waitChecks: { field: "scripts" } })).toEqual([
      "waitChecks",
    ]);
  });

  it("reads a folder limit it does not know as the limit, never as no limit", () => {
    expect(decodeProjectOverrides({ folderLimit: "anywhere" }).folderLimit).toBe("anywhere");
    expect(decodeProjectOverrides({ folderLimit: "ask" }).folderLimit).toBe("only");
  });

  it("reads and validates pullRequestHold, keeping bad values off and matching hold rules", () => {
    const valid = decodeProjectOverrides({
      pullRequestHold: { check: "hold-check", labels: ["hold"] },
    });
    expect(valid.pullRequestHold).toEqual({ check: "hold-check", labels: ["hold"] });
    const hold = effectivePullRequestHold(valid.pullRequestHold);
    expect(hold).toEqual({
      check: "hold-check",
      labels: [...DEFAULT_PULL_REQUEST_SKIP_LABELS, "hold"],
    });
    expect(
      isPullRequestHeldOnPurpose({ hold, prLabels: ["Hold"], failedChecks: ["hold-check"] }),
    ).toBe(true);
    expect(
      isPullRequestHeldOnPurpose({
        hold,
        prLabels: ["hold"],
        failedChecks: ["hold-check", "test"],
      }),
    ).toBe(false);
    expect(isPullRequestHeldOnPurpose({ hold, prLabels: [], failedChecks: ["hold-check"] })).toBe(
      false,
    );
    expect(
      isPullRequestHeldOnPurpose({ hold, prLabels: undefined, failedChecks: ["hold-check"] }),
    ).toBe(false);
    expect(
      isPullRequestHeldOnPurpose({
        hold: undefined,
        prLabels: ["hold"],
        failedChecks: ["hold-check"],
      }),
    ).toBe(false);

    const bad = decodeProjectOverrides({ pullRequestHold: { check: "" } });
    expect(effectivePullRequestHold(bad.pullRequestHold)).toBeUndefined();
    expect(() =>
      decodePatch({ projectSettingsOverrides: { [PROJECT]: { pullRequestHold: { check: "" } } } }),
    ).toThrow();
    expect(
      decodePatch({
        projectSettingsOverrides: {
          [PROJECT]: { pullRequestHold: { check: "hold-check", labels: ["hold"] } },
        },
      }).projectSettingsOverrides?.[PROJECT]?.pullRequestHold,
    ).toEqual({ check: "hold-check", labels: ["hold"] });
  });

  it("pins the fork's lines in settings.ts", () => {
    const lines = SETTINGS_SOURCE.split("\n");
    // The import, `export *`, eight spreads and the removed-instance check.
    expect(lines.filter((line) => /forkSettings|ForkSettings/.test(line))).toHaveLength(11);
    // The inline `automaticUpdates` comment, the removed-instance scope line, the new-install
    // defaults (runtime mode, restart, notification mode, notificationsOnlyWhenNeeded).
    expect(lines.filter((line) => line.includes("Fork:"))).toHaveLength(6);
    expect(lines.filter((line) => /^ {2}automaticUpdates:/.test(line))).toHaveLength(2);
    // forkSettings.ts never imports settings.ts, so upstream's file stays the only one with seams.
    expect(FORK_SOURCE).not.toMatch(/from "\.\/settings(\.ts)?"/);
  });
});
