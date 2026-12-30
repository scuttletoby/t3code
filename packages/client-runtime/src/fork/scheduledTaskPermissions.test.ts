import { describe, expect, it } from "@effect/vitest";
import { ProjectId } from "@t3tools/contracts/baseSchemas";
import type { ServerConfig } from "@t3tools/contracts/server";
import { DEFAULT_SERVER_SETTINGS } from "@t3tools/contracts/settings";
import { scheduledTaskRuntimeMode, taskDefault, defaultDraft } from "./scheduledTaskPermissions.ts";

import { SCHEDULED_TASK_TEMPLATES } from "../scheduledTaskTemplates.ts";

const projectId = ProjectId.make("project");

describe("scheduledTaskRuntimeMode", () => {
  it("uses the destination default until a choice is made and enforces the destination limit", () => {
    const source = {
      settings: {
        ...DEFAULT_SERVER_SETTINGS,
        defaultRuntimeMode: "auto",
        projectSettingsOverrides: { [projectId]: { defaultRuntimeMode: "full-access" } },
      },
    } as const;
    const partial = { projectId, title: "Check issues", runtimeMode: "auto-accept-edits" };
    expect(defaultDraft(source, partial, true)).toEqual({ ...partial, runtimeMode: "full-access" });
    expect(defaultDraft(source, partial, false)).toBeNull();
    expect(taskDefault(source, projectId, false)).toEqual({});
    expect(scheduledTaskRuntimeMode(source, ProjectId.make("other"), null)).toBe("auto");
    const managed = {
      settings: DEFAULT_SERVER_SETTINGS,
      managedPolicy: {
        organization: "Example",
        lockedSettings: [],
        limits: { maxRuntimeMode: "auto" },
      },
    } as const;
    expect(scheduledTaskRuntimeMode(managed, projectId, "full-access")).toBe("auto");
    expect(scheduledTaskRuntimeMode(managed, projectId, "auto-accept-edits")).toBe(
      "auto-accept-edits",
    );
  });

  it("applies the same permission to a template draft and its save request", () => {
    const source = { settings: DEFAULT_SERVER_SETTINGS };
    for (const template of SCHEDULED_TASK_TEMPLATES) {
      const draft = { ...template, projectId, runtimeMode: "full-access" };
      const shown = defaultDraft(source, draft, true);
      expect(shown).toEqual({ ...draft, runtimeMode: "approval-required" });
      expect(taskDefault(source, projectId, true)).toEqual({ runtimeMode: shown?.runtimeMode });
      const picked = { ...draft, runtimeMode: "auto" };
      expect(defaultDraft(source, picked, false) ?? picked).toEqual(picked);
      expect({ ...picked, ...taskDefault(source, projectId, false) }).toEqual(picked);
    }
  });

  it("uses an older computer's default when known and falls back to Supervised otherwise", () => {
    for (const mode of ["auto", undefined, "unknown"]) {
      const legacy = { settings: { defaultRuntimeMode: mode } } as unknown as ServerConfig;
      expect(scheduledTaskRuntimeMode(legacy, projectId, null)).toBe(
        mode === "auto" ? mode : "approval-required",
      );
    }
    expect(scheduledTaskRuntimeMode(null, projectId, null)).toBe("approval-required");
  });
});
