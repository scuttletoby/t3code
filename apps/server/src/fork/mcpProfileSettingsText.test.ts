import { ProjectId } from "@t3tools/contracts/baseSchemas";
import { DEFAULT_SERVER_SETTINGS, type ServerSettings } from "@t3tools/contracts/settings";
import { describe, expect, it } from "@effect/vitest";

import {
  isWholeObjectText,
  mcpProfileFileKeysOf,
  readMcpProfileKeysFromText,
  withMcpProfileFileKeys,
} from "./mcpProfileSettingsText.ts";

const asIs = (persisted: unknown) => persisted;
const read = (raw: string, withDefaults: (persisted: unknown) => unknown = asIs) =>
  readMcpProfileKeysFromText(raw, withDefaults);
const keysOf = (raw: string) => {
  const result = read(raw);
  if (result._tag !== "keys") throw new Error(`${result._tag}: ${result.issue}`);
  return result.keys;
};

describe("readMcpProfileKeysFromText (#681)", () => {
  it("text that is not a JSON object and names no key cannot say, so it is not read as none", () => {
    // An empty file, one cut off half-way through a write (before its keys), garbage, a list:
    // each may have held a profile, so the caller keeps the keys it last read (or refuses).
    const cases: ReadonlyArray<readonly [string, string]> = [
      ["", "it is empty"],
      ["  \n", "it is empty"],
      ["{ not json", "it is not valid JSON"],
      ['{ "theme": "dark", ', "it is not valid JSON"],
      ['{ "theme": "da', "it is not valid JSON"],
      ["\u0000\u0001 zz", "it is not valid JSON"],
      ["[1, 2]", "it holds a list, not an object"],
      ["null", "it holds null, not an object"],
      ["5", "it holds number, not an object"],
    ];
    for (const [raw, issue] of cases) expect(read(raw)).toEqual({ _tag: "unknown", issue });
  });

  it("a whole file with a JSON typo and no key sets none, as upstream gives it all", () => {
    // Braces balance and it ends with `}`: nothing was cut off, so nothing is hidden.
    const typos = [
      '{ "theme": "dark" "defaultRuntimeMode": "full-access" }',
      "{ theme: 'dark' }",
      '{ "theme": "da}rk", "x": [1 2] }',
      '// note {\n{ "theme": "dark" /* } */ "x": 1 }\n',
      '{ "a": { "b": "\\"}" } "c": 1 }',
    ];
    const withDefaults = (persisted: unknown) => ({
      mcpProfile: "t3-only",
      ...(persisted as object),
    });
    for (const raw of typos) {
      expect(isWholeObjectText(raw), raw).toBe(true);
      expect(read(raw), raw).toEqual(read("{}"));
      // The managed policy's defaults apply to it as to `{}`.
      expect(read(raw, withDefaults), raw).toMatchObject({
        _tag: "keys",
        keys: { mcpProfile: "t3-only" },
      });
    }
    // Whole but naming a key still refuses: its key cannot be read.
    expect(read('{ "theme": "dark" "mcpProfile": "t3-only" }')).toEqual({
      _tag: "unreadable",
      issue: "it is not valid JSON",
    });
  });

  it("no strict prefix of a file is whole, so a cut-off file still cannot say", () => {
    const files = [
      JSON.stringify({ theme: "dark", mcpProfile: "t3-only" }, null, 2),
      JSON.stringify({ a: { b: "}" }, c: ["{", "}"], d: '\\"}' }),
      '{ "theme": "dark" "x": { "y": "}" } } ',
      '{ /* } */ "a": 1, // }\n "b": { "c": 2 } }',
    ];
    for (const file of files) {
      expect(isWholeObjectText(file), file).toBe(true);
      for (let end = 0; end < file.trimEnd().length; end += 1) {
        expect(isWholeObjectText(file.slice(0, end)), file.slice(0, end)).toBe(false);
      }
    }
    // Not one object: a list, two objects, text before or after, an unclosed string or comment.
    for (const raw of [
      "[1, 2]",
      "{} }",
      "{ } { }",
      'x { "a": 1 }',
      '"a" {}',
      '{ "a": "}',
      "{ /* }",
    ]) {
      expect(isWholeObjectText(raw), raw).toBe(false);
    }
  });

  it("a JSON object that names no key sets none: the defaults, as a full decode reads it", () => {
    const keys = keysOf('{ "theme": "dark" }');
    expect(keys).toMatchObject({ mcpProfiles: {}, mcpThreadProfiles: {} });
    expect(keys.mcpProfile ?? "all").toBe("all");
    expect(keys.projectSettingsOverrides).toEqual({});
    // The managed policy's defaults still apply to it.
    const withDefaults = (persisted: unknown) => ({
      mcpProfile: "t3-only",
      ...(persisted as object),
    });
    expect(read("{}", withDefaults)).toMatchObject({
      _tag: "keys",
      keys: { mcpProfile: "t3-only" },
    });
  });

  it("refuses text that names a profile key but cannot be read, never reading it as all", () => {
    const halfWritten = '{ "mcpProfile": "t3-only", "theme": ';
    expect(read(halfWritten)).toEqual({ _tag: "unreadable", issue: "it is not valid JSON" });
    expect(read('["mcpProfile"]')).toEqual({
      _tag: "unreadable",
      issue: "it holds a list, not an object",
    });
    expect(read('"mcpThreadProfiles"')).toEqual({
      _tag: "unreadable",
      issue: "it holds string, not an object",
    });
    expect(read('{ "mcpProfile": "docs", "projectSettingsOverrides": 5 }')).toEqual({
      _tag: "unreadable",
      issue: "its projectSettingsOverrides holds number, not a map",
    });
    // A key spelled with an escape counts as named.
    expect(read('{ "\\u006dcpProfile": "t3-only", ')).toEqual({
      _tag: "unreadable",
      issue: "it is not valid JSON",
    });
  });

  it("reads the profile keys of a file another setting breaks, as a full decode reads them", () => {
    const keys = keysOf(
      JSON.stringify({
        // A setting a full decode refuses; the profile keys do not depend on it.
        providers: 5,
        mcpProfile: "docs",
        mcpSubagentProfile: "t3-only",
        mcpProfiles: { docs: { servers: ["docs"], t3Tools: "all" } },
        mcpThreadProfiles: { "thread:a": "t3-only" },
        projectSettingsOverrides: {
          "project:a": { mcpProfile: "t3-only", defaultModelSelection: 7 },
          "project:b": { autoPull: true },
        },
      }),
    );
    expect(keys).toMatchObject({
      mcpProfile: "docs",
      mcpSubagentProfile: "t3-only",
      mcpProfiles: { docs: { servers: ["docs"], t3Tools: "all" } },
      mcpThreadProfiles: { "thread:a": "t3-only" },
    });
    expect(keys?.projectSettingsOverrides["project:a"]?.mcpProfile).toBe("t3-only");
    expect(keys?.projectSettingsOverrides["project:b"]?.mcpProfile).toBeUndefined();
    // JSON with comments and a trailing comma reads as the load reads it.
    expect(keysOf('{ // owner\n "mcpProfile": "t3-only", }')?.mcpProfile).toBe("t3-only");
    expect(keysOf('{ "\\u006dcpProfile": "t3-only" }')?.mcpProfile).toBe("t3-only");
  });

  it("a project entry or value it cannot read becomes a marker no profile has", () => {
    const keys = keysOf(
      JSON.stringify({
        mcpProfile: "all",
        projectSettingsOverrides: { "project:a": 5, "project:b": { mcpProfile: 9 } },
      }),
    );
    expect(keys?.projectSettingsOverrides["project:a"]).toEqual({
      mcpProfile: "(unreadable number)",
      mcpSubagentProfile: "(unreadable number)",
    });
    expect(keys?.projectSettingsOverrides["project:b"]?.mcpProfile).toMatch(/^\(unreadable/);
    // No projects, or null: none.
    expect(keysOf('{ "mcpProfile": "all", "projectSettingsOverrides": null }')).toMatchObject({
      projectSettingsOverrides: {},
    });
  });

  it("fills in the managed policy's defaults as a load does", () => {
    const withDefaults = (persisted: unknown) => ({
      mcpProfile: "t3-only",
      ...(persisted as object),
    });
    expect(read('{ "mcpThreadProfiles": {} }', withDefaults)).toMatchObject({
      _tag: "keys",
      keys: { mcpProfile: "t3-only" },
    });
  });
});

describe("withMcpProfileFileKeys (#681)", () => {
  it("lays the file's profile keys over the service's, keeping each project's other overrides", () => {
    const base = {
      ...DEFAULT_SERVER_SETTINGS,
      mcpProfile: "all",
      projectSettingsOverrides: {
        [ProjectId.make("project:a")]: { mcpProfile: "all", autoPull: true },
        [ProjectId.make("project:gone")]: { mcpProfile: "all" },
      },
    } as unknown as ServerSettings;
    const keys = keysOf(
      JSON.stringify({
        mcpProfile: "t3-only",
        projectSettingsOverrides: { "project:a": { mcpProfile: "t3-only" } },
      }),
    );
    const laid = withMcpProfileFileKeys(base, keys);
    expect(laid.mcpProfile).toBe("t3-only");
    expect(laid.projectSettingsOverrides[ProjectId.make("project:a")]).toEqual({
      autoPull: true,
      mcpProfile: "t3-only",
    });
    // A project the file does not list has no profile of its own, as the file says.
    expect(
      laid.projectSettingsOverrides[ProjectId.make("project:gone")]?.mcpProfile,
    ).toBeUndefined();
    // Pure: the service's settings are left as they were.
    expect(base.mcpProfile).toBe("all");
  });
});

describe("mcpProfileFileKeysOf (#681)", () => {
  it("gives a decoded file's keys as its text gives them, so either can stand for the other", () => {
    const settings = {
      ...DEFAULT_SERVER_SETTINGS,
      mcpProfile: "t3-only",
      mcpThreadProfiles: { "thread:a": "all" },
      projectSettingsOverrides: {
        [ProjectId.make("project:a")]: { mcpSubagentProfile: "t3-only", autoPull: true },
        [ProjectId.make("project:b")]: { autoPull: true },
      },
    } as unknown as ServerSettings;
    const keys = mcpProfileFileKeysOf(settings);
    expect(keys).toMatchObject({ mcpProfile: "t3-only", mcpThreadProfiles: { "thread:a": "all" } });
    // Only a project's MCP keys; a project with none is left out, as the text reader leaves none.
    expect(keys.projectSettingsOverrides).toEqual({
      "project:a": { mcpSubagentProfile: "t3-only" },
    });
    // Laid over settings that lost them (a broken load's defaults), they come back.
    const laid = withMcpProfileFileKeys(DEFAULT_SERVER_SETTINGS, keys);
    expect(laid.mcpProfile).toBe("t3-only");
    expect(laid.projectSettingsOverrides[ProjectId.make("project:a")]?.mcpSubagentProfile).toBe(
      "t3-only",
    );
  });
});

describe("the assistant pointer counts as an MCP profile key (#953)", () => {
  it("a file that does not decode still gives assistant.enabled and threadRoles.assistant, laid over a broken load", () => {
    // `"theme": 5` makes the full decode fail; the text reader still gives the profile keys.
    const keys = keysOf(
      JSON.stringify({
        theme: 5,
        assistant: { enabled: true },
        threadRoles: { assistant: "thread:a", orchestrators: 3 },
      }),
    );
    expect(keys.assistant).toEqual({ enabled: true });
    expect(keys.threadRoles).toEqual({ assistant: "thread:a", orchestrators: {} });
    const laid = withMcpProfileFileKeys(DEFAULT_SERVER_SETTINGS, keys);
    expect(laid.assistant.enabled).toBe(true);
    expect(laid.threadRoles.assistant).toBe("thread:a");
    // A decoded file gives the same, so the keys last read keep it too.
    const decoded = {
      ...DEFAULT_SERVER_SETTINGS,
      assistant: keys.assistant,
      threadRoles: keys.threadRoles,
    } as ServerSettings;
    expect(mcpProfileFileKeysOf(decoded).assistant.enabled).toBe(true);
    expect(mcpProfileFileKeysOf(decoded).threadRoles.assistant).toBe("thread:a");
  });
});
