/** Fork: `accountThreadRules`, the owner's per-thread rule for the account order. */
import * as Schema from "effect/Schema";
import { describe, expect, it } from "vite-plus/test";

import { accountThreadRuleOf } from "./forkAccountThreadRules.ts";
import { ServerSettings, ServerSettingsPatch } from "./settings.ts";

const decodeServerFile = Schema.decodeUnknownSync(ServerSettings);
const encodeServerFile = Schema.encodeSync(ServerSettings);
const decodePatch = Schema.decodeUnknownSync(ServerSettingsPatch);

describe("accountThreadRules in the settings file", () => {
  it("is empty by default, so every thread follows the order", () => {
    const settings = decodeServerFile({});
    expect(settings.accountThreadRules).toEqual({});
    expect(accountThreadRuleOf(settings.accountThreadRules, "thread-1")).toBe("follow");
  });

  it("keeps each thread's rule and writes it back as read", () => {
    const saved = { accountThreadRules: { a: "pin", b: "pause", c: "follow" } };
    const settings = decodeServerFile(saved);
    expect(settings.accountThreadRules).toEqual(saved.accountThreadRules);
    expect(encodeServerFile(settings)).toMatchObject(saved);
    expect(accountThreadRuleOf(settings.accountThreadRules, "a")).toBe("pin");
    expect(accountThreadRuleOf(settings.accountThreadRules, "b")).toBe("pause");
    expect(accountThreadRuleOf(settings.accountThreadRules, "other")).toBe("follow");
  });

  it("reads a rule it does not know as pin, so the thread is never moved by a typo", () => {
    const settings = decodeServerFile({
      accountThreadRules: { a: "pinned", b: 7, c: { rule: "follow" }, d: null, e: "pause" },
    });
    // `null` is no rule (the thread follows); every other bad value keeps the thread where it is.
    expect(settings.accountThreadRules).toEqual({ a: "pin", b: "pin", c: "pin", e: "pause" });
  });

  it("reads a value that is not a map as no rules, and the rest of the file still loads", () => {
    const settings = decodeServerFile({ accountThreadRules: ["pin"], accountOrder: ["claude_a"] });
    expect(settings.accountThreadRules).toEqual({});
    expect(settings.accountOrder).toEqual(["claude_a"]);
  });

  it("does not read a name inherited from Object as a rule", () => {
    expect(accountThreadRuleOf({}, "toString")).toBe("follow");
    expect(accountThreadRuleOf(undefined, "a")).toBe("follow");
  });
});

describe("a save of accountThreadRules", () => {
  it("takes a rule or null per thread", () => {
    expect(decodePatch({ accountThreadRules: { a: "pin", b: null } }).accountThreadRules).toEqual({
      a: "pin",
      b: null,
    });
  });

  it("refuses a value that is not a rule, or a blank thread id", () => {
    expect(() => decodePatch({ accountThreadRules: { a: "pinned" } })).toThrow();
    expect(() => decodePatch({ accountThreadRules: { " a": "pin" } })).toThrow();
    expect(() => decodePatch({ accountThreadRules: { "": "pin" } })).toThrow();
  });
});
