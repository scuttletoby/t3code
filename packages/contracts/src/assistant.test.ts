// Fork (assistant): the `assistant` settings block. Off in an old or bad file; a save is strict.
import * as Schema from "effect/Schema";
import { describe, expect, it } from "vite-plus/test";

import { assistantHomeIsElsewhere } from "./assistant.ts";
import { FORK_PERSON_ONLY_KEYS } from "./forkSettings.ts";
import { ServerSettings, ServerSettingsPatch } from "./settings.ts";

const decodeServer = Schema.decodeUnknownSync(ServerSettings);
const decodePatch = Schema.decodeUnknownSync(ServerSettingsPatch);

describe("assistant settings", () => {
  it("defaults to off for a missing or empty block, and reads bad values as off; keeps the other settings", () => {
    for (const assistant of [undefined, {}]) {
      const settings = decodeServer({ assistant, enableAgentBrowserAccess: false });
      expect(settings.assistant).toEqual({ enabled: false });
      expect(settings.enableAgentBrowserAccess).toBe(false);
    }
    for (const assistant of [null, { enabled: false }, { enabled: "yes" }, [true], true]) {
      const settings = decodeServer({ assistant, enableAgentBrowserAccess: false });
      expect(settings.assistant).toEqual({ enabled: false });
      expect(settings.enableAgentBrowserAccess).toBe(false);
    }
    expect(decodeServer({ assistant: { enabled: true } }).assistant).toEqual({ enabled: true });
  });

  it("takes a good save, refuses a bad one, and is person-only", () => {
    expect(decodePatch({ assistant: { enabled: true } }).assistant).toEqual({ enabled: true });
    expect(() => decodePatch({ assistant: { enabled: "yes" } })).toThrow();
    expect(FORK_PERSON_ONLY_KEYS).toContain("assistant");
  });

  it("reads the home leniently (blank or bad: none named) and saves it strictly (fork issue 1598)", () => {
    expect(decodeServer({ assistant: { enabled: true, home: " env-a " } }).assistant).toEqual({
      enabled: true,
      home: "env-a",
    });
    for (const home of [null, "", 7]) {
      expect(decodeServer({ assistant: { enabled: true, home } }).assistant).toEqual({
        enabled: true,
      });
    }
    expect(decodePatch({ assistant: { home: "env-a" } }).assistant).toEqual({ home: "env-a" });
    expect(decodePatch({ assistant: { home: null } }).assistant).toEqual({ home: null });
    expect(() => decodePatch({ assistant: { home: "  " } })).toThrow();
    expect(assistantHomeIsElsewhere({ home: "env-a" }, "env-b")).toBe(true);
    for (const home of [undefined, null, "env-b"]) {
      expect(assistantHomeIsElsewhere({ home }, "env-b")).toBe(false);
    }
  });
});
