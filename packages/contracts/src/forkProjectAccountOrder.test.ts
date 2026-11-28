/** Fork: a project's own `accountOrder`, as the file holds it and as a save sends it. */
import * as Schema from "effect/Schema";
import { describe, expect, it } from "vite-plus/test";

import { ProjectId } from "./baseSchemas.ts";
import { ServerSettings, ServerSettingsPatch } from "./settings.ts";

const decodeServerFile = Schema.decodeUnknownSync(ServerSettings);
const decodePatch = Schema.decodeUnknownSync(ServerSettingsPatch);
const PROJECT = ProjectId.make("project:game");

const projectOrder = (entry: object) =>
  decodeServerFile({ projectSettingsOverrides: { [PROJECT]: entry } }).projectSettingsOverrides[
    PROJECT
  ]?.accountOrder;

describe("a project's own accountOrder", () => {
  it("is read from the project's entry, an empty list included (that project moves nothing)", () => {
    expect(projectOrder({ accountOrder: ["claude_b"] })).toEqual(["claude_b"]);
    expect(projectOrder({ accountOrder: [] })).toEqual([]);
  });

  it("left out or null reads as unset, so the project uses the server's", () => {
    expect(projectOrder({})).toBeUndefined();
    expect(projectOrder({ accountOrder: null })).toBeUndefined();
  });

  it("reads a bad entry leniently, as the server's does; a non-list moves nothing there", () => {
    expect(projectOrder({ accountOrder: ["claude_a", 7, "claude_a"] })).toEqual(["claude_a"]);
    expect(projectOrder({ accountOrder: "claude_a" })).toEqual([]);
  });

  it("a save takes a list or null (clear), and refuses a repeat", () => {
    const save = (accountOrder: unknown) =>
      decodePatch({ projectSettingsOverrides: { [PROJECT]: { accountOrder } } })
        .projectSettingsOverrides?.[PROJECT]?.accountOrder;
    expect(save(["claude_a"])).toEqual(["claude_a"]);
    expect(save(null)).toBeNull();
    expect(() => save(["claude_a", "claude_a"])).toThrow(/each account listed once/);
  });
});
