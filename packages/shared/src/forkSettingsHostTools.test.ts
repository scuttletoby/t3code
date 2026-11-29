/// <reference types="vite-plus/client" />

// Fork (issue 885, host tools): a save's `hostTools` replaces the value whole, also over a kept
// unreadable one, and a save of another setting leaves the kept text (every computer off) alone.
import { ServerSettings, ServerSettingsPatch } from "@t3tools/contracts";
import * as Schema from "effect/Schema";
import { describe, expect, it } from "vite-plus/test";

import { forkSettingsWriteProblem } from "./forkSettingsPatch.ts";
import { applyServerSettingsPatch } from "./serverSettings.ts";

const decodeServer = Schema.decodeUnknownSync(ServerSettings);
const encodeServer = Schema.encodeSync(ServerSettings);
const decodePatch = Schema.decodeUnknownSync(ServerSettingsPatch);
const save = (current: ServerSettings, json: unknown): ServerSettings =>
  applyServerSettingsPatch(current, decodePatch(json));

const bad = { computers: { "env-pc": "paused" }, projects: ["project-a"] };

describe("hostTools patch", () => {
  it("replaces the stored value whole", () => {
    const first = save(decodeServer({}), {
      hostTools: { computers: { "env-pc": "off" }, projects: ["project-a"] },
    });
    const second = save(first, { hostTools: { computers: {}, projects: ["project-b"] } });
    expect(second.hostTools).toEqual({ computers: {}, projects: ["project-b"] });
    expect(forkSettingsWriteProblem(first, second)).toBeUndefined();
  });

  it("keeps a kept unreadable value through a save of another setting", () => {
    const current = decodeServer({ hostTools: bad });
    const next = save(current, { activityProbe: true });
    expect(next.hostTools).toMatchObject({ unreadable: bad, computers: {}, projects: [] });
    expect(encodeServer(next).hostTools).toEqual(bad);
  });

  it("keeps two computer keys that trim to one id as written, every computer off", () => {
    const colliding = { computers: { "env-pc": "off", "env-pc ": "on" }, projects: ["project-a"] };
    const next = save(decodeServer({ hostTools: colliding }), { activityProbe: true });
    expect(next.hostTools).toMatchObject({ unreadable: colliding, computers: {}, projects: [] });
    expect(encodeServer(next).hostTools).toEqual(colliding);
  });

  it("replaces a kept unreadable value with a saved one", () => {
    const current = decodeServer({ hostTools: bad });
    const next = save(current, { hostTools: { computers: {}, projects: ["project-a"] } });
    expect(next.hostTools).toEqual({ computers: {}, projects: ["project-a"] });
    expect(encodeServer(next).hostTools).toEqual({ computers: {}, projects: ["project-a"] });
    expect(forkSettingsWriteProblem(current, next)).toBeUndefined();
  });
});
