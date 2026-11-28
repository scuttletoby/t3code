/** Fork: the `accountOrder` setting as the file holds it and as a save sends it. */
import * as Schema from "effect/Schema";
import { describe, expect, it } from "vite-plus/test";

import { ServerSettings, ServerSettingsPatch } from "./settings.ts";

const decodeServerFile = Schema.decodeUnknownSync(ServerSettings);
const decodePatch = Schema.decodeUnknownSync(ServerSettingsPatch);

describe("accountOrder", () => {
  it("is empty by default, so nothing moves", () => {
    expect(decodeServerFile({}).accountOrder).toEqual([]);
  });

  it("keeps the owner's order as written", () => {
    expect(decodeServerFile({ accountOrder: ["claude_b", "claude_a"] }).accountOrder).toEqual([
      "claude_b",
      "claude_a",
    ]);
  });

  it("reads a bad file leniently: bad entries and repeats drop, a non-list reads as empty", () => {
    expect(
      decodeServerFile({ accountOrder: ["claude_a", 7, "Not An Id!", "claude_a", "claude_b"] })
        .accountOrder,
    ).toEqual(["claude_a", "claude_b"]);
    for (const value of [null, "claude_a", { claude_a: 1 }]) {
      const settings = decodeServerFile({ accountOrder: value, usagePacingGate: "advise" });
      expect(settings.accountOrder).toEqual([]);
      // The rest of the file still loads.
      expect(settings.usagePacingGate).toBe("advise");
    }
  });

  it("refuses a save with a repeat or an id that is not an instance id", () => {
    expect(decodePatch({ accountOrder: ["claude_a", "claude_b"] }).accountOrder).toEqual([
      "claude_a",
      "claude_b",
    ]);
    expect(() => decodePatch({ accountOrder: ["claude_a", "claude_a"] })).toThrow(
      /each account listed once/,
    );
    expect(() => decodePatch({ accountOrder: ["Not An Id!"] })).toThrow();
  });

  describe("a project's own order", () => {
    const project = "project:game";
    const projectOrder = (file: object) =>
      decodeServerFile({ projectSettingsOverrides: { [project]: file } }).projectSettingsOverrides[
        project
      ]?.accountOrder;

    it("is read from the project's entry, an empty list included (that project moves nothing)", () => {
      expect(projectOrder({ accountOrder: ["claude_b"] })).toEqual(["claude_b"]);
      expect(projectOrder({ accountOrder: [] })).toEqual([]);
    });

    it("left out or null reads as unset, so the project uses the server's", () => {
      expect(projectOrder({})).toBeUndefined();
      expect(projectOrder({ accountOrder: null })).toBeUndefined();
    });

    it("reads a bad entry leniently, as the server's does", () => {
      expect(projectOrder({ accountOrder: ["claude_a", 7, "claude_a"] })).toEqual(["claude_a"]);
    });

    it("a save takes a list or null (clear), and refuses a repeat", () => {
      const save = (accountOrder: unknown) =>
        decodePatch({ projectSettingsOverrides: { [project]: { accountOrder } } })
          .projectSettingsOverrides?.[project]?.accountOrder;
      expect(save(["claude_a"])).toEqual(["claude_a"]);
      expect(save(null)).toBeNull();
      expect(() => save(["claude_a", "claude_a"])).toThrow(/each account listed once/);
    });
  });
});
