// Fork (calm sidebar): `threadRoles` and `calmSidebarEnabled` as the settings files hold them. An old
// file reads as no roles and the calm view off; a bad entry drops alone; a save's patch is strict.
import * as Schema from "effect/Schema";
import { describe, expect, it } from "vite-plus/test";

import { FORK_AGENT_WRITABLE_KEYS, FORK_PERSON_ONLY_KEYS } from "./forkSettings.ts";
import {
  ClientSettingsPatch,
  ClientSettingsSchema,
  ServerSettings,
  ServerSettingsPatch,
} from "./settings.ts";
import {
  EMPTY_THREAD_ROLES,
  type ThreadRoleSubject,
  ThreadRolesFromSettingsFile,
  threadRoleProblem,
  threadRoleTitle,
} from "./threadRoles.ts";

const decodeServer = Schema.decodeUnknownSync(ServerSettings);
const encodeServer = Schema.encodeSync(ServerSettings);
const decodeClient = Schema.decodeUnknownSync(ClientSettingsSchema);
const decodePatch = Schema.decodeUnknownSync(ServerSettingsPatch);
const decodeRoles = Schema.decodeUnknownSync(ThreadRolesFromSettingsFile);

describe("threadRoles in the server's settings file", () => {
  it("reads an old file without the key as no roles", () => {
    expect(decodeServer({}).threadRoles).toEqual(EMPTY_THREAD_ROLES);
    expect(decodeServer({ enableAgentBrowserAccess: false }).threadRoles).toEqual({
      assistant: null,
      orchestrators: {},
    });
  });

  it("reads a good value as written, and writes it back the same", () => {
    for (const roles of [
      { assistant: "thread-a", orchestrators: { "project-1": "thread-o" } },
      {
        assistant: null,
        orchestrators: { "project-1": "thread-o" },
        subOrchestrators: { "thread-s": "thread-o" },
        gardeners: { "thread-g": "thread-o" },
      },
    ]) {
      const settings = decodeServer({ threadRoles: roles });
      expect(settings.threadRoles).toEqual(roles);
      expect(encodeServer(settings).threadRoles).toEqual(roles);
    }
  });

  it("drops a bad entry alone and keeps the rest of the file", () => {
    const settings = decodeServer({
      enableAgentBrowserAccess: false,
      threadRoles: {
        assistant: "thread-a",
        orchestrators: {
          "project-1": "thread-o",
          "project-2": 42,
          "project-3": "",
          "project-4": " padded ",
          "": "thread-x",
          "project-5": null,
        },
        subOrchestrators: { "thread-s": "thread-o", "thread-t": 9, " ": "thread-o" },
        gardeners: { "thread-g": "thread-o", "thread-h": "" },
      },
    });
    expect(settings.enableAgentBrowserAccess).toBe(false);
    expect(settings.threadRoles).toEqual({
      assistant: "thread-a",
      orchestrators: { "project-1": "thread-o" },
      subOrchestrators: { "thread-s": "thread-o" },
      gardeners: { "thread-g": "thread-o" },
    });
  });

  it("keeps a key it does not know as written, so a save here never drops a newer server's role", () => {
    const threadRoles = {
      assistant: "thread-a",
      orchestrators: { "project-1": "thread-o" },
      laterRoles: { "thread-l": { kind: "x" } },
    };
    const settings = decodeServer({ threadRoles });
    expect(settings.threadRoles).toEqual(threadRoles);
    expect(encodeServer(settings).threadRoles).toEqual(threadRoles);
  });

  it("reads a bad assistant as none and keeps the orchestrators", () => {
    for (const assistant of [7, "", "  ", { id: "thread-a" }, ["thread-a"]]) {
      expect(decodeRoles({ assistant, orchestrators: { "project-1": "thread-o" } })).toEqual({
        assistant: null,
        orchestrators: { "project-1": "thread-o" },
      });
    }
  });

  it("reads a value that is not an object, or a bad orchestrators map, as no roles there", () => {
    for (const raw of [null, "thread-a", 3, [], true]) {
      expect(decodeRoles(raw)).toEqual(EMPTY_THREAD_ROLES);
    }
    expect(decodeRoles({ assistant: "thread-a", orchestrators: ["thread-o"] })).toEqual({
      assistant: "thread-a",
      orchestrators: {},
    });
    // A known role that is not a map reads as none: it is not kept as written like an unknown key.
    for (const key of ["subOrchestrators", "gardeners"]) {
      expect(decodeRoles({ assistant: "thread-a", orchestrators: {}, [key]: "thread-g" })).toEqual({
        assistant: "thread-a",
        orchestrators: {},
      });
    }
  });
});

describe("threadRoles in a save's patch", () => {
  it("takes a field at a time, and null removes", () => {
    expect(decodePatch({ threadRoles: { assistant: null } }).threadRoles).toEqual({
      assistant: null,
    });
    expect(
      decodePatch({
        threadRoles: { orchestrators: { "project-1": "thread-o", "project-2": null } },
      }).threadRoles,
    ).toEqual({ orchestrators: { "project-1": "thread-o", "project-2": null } });
    expect(
      decodePatch({
        threadRoles: { subOrchestrators: { "thread-s": "thread-o", "thread-t": null } },
      }).threadRoles,
    ).toEqual({ subOrchestrators: { "thread-s": "thread-o", "thread-t": null } });
    expect(
      decodePatch({ threadRoles: { gardeners: { "thread-g": "thread-o", "thread-h": null } } })
        .threadRoles,
    ).toEqual({ gardeners: { "thread-g": "thread-o", "thread-h": null } });
  });

  it("refuses a bad id instead of dropping it", () => {
    for (const threadRoles of [
      { assistant: "" },
      { assistant: 7 },
      { orchestrators: { "project-1": "" } },
      { orchestrators: { "project-1": 7 } },
      { orchestrators: { "": "thread-o" } },
      { subOrchestrators: { "thread-s": "" } },
      { gardeners: { "thread-g": 7 } },
      "thread-a",
    ]) {
      expect(() => decodePatch({ threadRoles })).toThrow();
    }
  });

  it("is person-only: agents cannot change it with the settings tool", () => {
    expect(FORK_PERSON_ONLY_KEYS).toContain("threadRoles");
    expect(FORK_AGENT_WRITABLE_KEYS).not.toContain("threadRoles");
  });
});

describe("calmSidebarEnabled in a client's settings", () => {
  it("is off in an old file and reads as written", () => {
    expect(decodeClient({}).calmSidebarEnabled).toBe(false);
    expect(decodeClient({ calmSidebarEnabled: true }).calmSidebarEnabled).toBe(true);
  });

  it("a client save can change it, and a save without it keeps the stored value", () => {
    const decodeClientPatch = Schema.decodeUnknownSync(ClientSettingsPatch);
    expect(decodeClientPatch({ calmSidebarEnabled: true })).toEqual({ calmSidebarEnabled: true });
    expect(decodeClientPatch({})).toEqual({});
    expect(() => decodeClientPatch({ calmSidebarEnabled: "yes" })).toThrow();
  });
});

describe("threadRoles as the settings writer saves it", () => {
  it("writes a value sparse, with a field at its default left out", () => {
    // The writer strips defaults before it encodes; each field alone must still encode and read back.
    const encodeRoles = Schema.encodeUnknownSync(ThreadRolesFromSettingsFile);
    for (const sparse of [
      { orchestrators: { "project-1": "thread-o" } },
      { assistant: "thread-a" },
      {},
    ]) {
      const encoded = encodeRoles(sparse);
      expect(encoded).toEqual(sparse);
      expect(decodeRoles(encoded)).toEqual({ ...EMPTY_THREAD_ROLES, ...sparse });
    }
  });
});

// The one rule the calm sidebar, its Settings list and the assistant's t3_thread_roles all read.
describe("whether a role pointer's thread holds the role now", () => {
  const WHEN = "2026-11-28T00:00:00.000Z";
  const topLevel = { rootThreadId: "t", parentThreadId: null, relationshipToParent: null } as never;
  const thread = (changes: Partial<ThreadRoleSubject> = {}): ThreadRoleSubject => ({
    projectId: "project-web",
    lineage: topLevel,
    delegatedFrom: null,
    archivedAt: null,
    deletedAt: null,
    ...changes,
  });

  it("gives each pointer one mark, in the rule's order of checks", () => {
    expect(threadRoleProblem(undefined, null)).toBe("missing");
    expect(threadRoleProblem(null, "project-web")).toBe("missing");
    // Deleted wins over every other mark.
    expect(
      threadRoleProblem(
        thread({ deletedAt: WHEN, archivedAt: WHEN, projectId: "project-api" }),
        "project-web",
      ),
    ).toBe("deleted");
    const child = [
      { rootThreadId: "p", parentThreadId: "p", relationshipToParent: "subagent" },
      { rootThreadId: "t", parentThreadId: null, relationshipToParent: null, sideChat: true },
      { rootThreadId: "r", parentThreadId: "r", relationshipToParent: null, workflowStep: true },
    ];
    for (const lineage of child) {
      expect(
        threadRoleProblem(thread({ lineage: lineage as never, archivedAt: WHEN }), "project-web"),
      ).toBe("child");
    }
    expect(threadRoleProblem(thread({ delegatedFrom: { threadId: "p" } }), "project-web")).toBe(
      "child",
    );
    // Moved before archived: an archived thread in another project is moved.
    expect(
      threadRoleProblem(thread({ projectId: "project-api", archivedAt: WHEN }), "project-web"),
    ).toBe("moved");
    expect(threadRoleProblem(thread({ archivedAt: WHEN }), "project-web")).toBe("archived");
    expect(threadRoleProblem(thread(), "project-web")).toBeNull();
    // A shell from an older server may lack the optional fields: it holds the role.
    expect(
      threadRoleProblem({ projectId: "project-web", lineage: topLevel }, "project-web"),
    ).toBeNull();
    // The assistant has no project, so any project fits.
    expect(threadRoleProblem(thread({ projectId: "project-api" }), null)).toBeNull();
  });

  it("shows no title for a missing or deleted thread", () => {
    expect(threadRoleTitle(undefined)).toBeNull();
    expect(threadRoleTitle(null)).toBeNull();
    expect(threadRoleTitle({ ...thread({ deletedAt: WHEN }), title: "Old" })).toBeNull();
    expect(threadRoleTitle({ ...thread({ archivedAt: WHEN }), title: "Paused" })).toBe("Paused");
  });
});
