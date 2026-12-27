/// <reference types="vite-plus/client" />

// Fork (issue 885, host tools): a save's `hostTools` replaces the value whole, also over a kept
// unreadable one, and a save of another setting leaves the kept text (every computer off) alone.
// A save's `hostToolsOutsideInput` changes one mark per thread, so no save drops another's mark.
import {
  HOST_TOOLS_OUTSIDE_INPUT_MAX,
  ServerSettings,
  ServerSettingsPatch,
} from "@t3tools/contracts/settings";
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

describe("hostToolsOutsideInput patch", () => {
  it("keeps the marks of two saves for different threads, and removes one by null", () => {
    const first = save(decodeServer({}), { hostToolsOutsideInput: { "thread-1": true } });
    const second = save(first, { hostToolsOutsideInput: { "thread-2": true } });
    expect(second.hostToolsOutsideInput).toEqual({ "thread-1": true, "thread-2": true });
    const third = save(second, { hostToolsOutsideInput: { "thread-1": null } });
    expect(third.hostToolsOutsideInput).toEqual({ "thread-2": true });
    expect(forkSettingsWriteProblem(second, third)).toBeUndefined();
  });

  it("keeps every mark through a save of another setting", () => {
    const current = decodeServer({ hostToolsOutsideInput: { "thread-1": true } });
    const next = save(current, { activityProbe: true });
    expect(encodeServer(next).hostToolsOutsideInput).toEqual({ "thread-1": true });
  });

  it("keeps a mark for the thread id __proto__ through saves, and removes it by null", () => {
    const marked = save(
      decodeServer({}),
      JSON.parse('{"hostToolsOutsideInput": {"__proto__": true}}'),
    );
    expect(Object.hasOwn(marked.hostToolsOutsideInput, "__proto__")).toBe(true);
    const other = save(marked, { hostToolsOutsideInput: { "thread-1": true } });
    expect(Object.keys(other.hostToolsOutsideInput).toSorted()).toEqual(["__proto__", "thread-1"]);
    const written = encodeServer(save(other, { activityProbe: true })).hostToolsOutsideInput;
    expect(Object.hasOwn(written as object, "__proto__")).toBe(true);
    // Read back from the file, it is still a mark.
    const reread = decodeServer(JSON.parse(JSON.stringify({ hostToolsOutsideInput: written })));
    expect(Object.keys(reread.hostToolsOutsideInput).toSorted()).toEqual(["__proto__", "thread-1"]);
    const removed = save(other, JSON.parse('{"hostToolsOutsideInput": {"__proto__": null}}'));
    expect(Object.keys(removed.hostToolsOutsideInput)).toEqual(["thread-1"]);
  });

  it("refuses a save past the most marks, never dropping one to make room", () => {
    const full = decodeServer({
      hostToolsOutsideInput: Object.fromEntries(
        Array.from({ length: HOST_TOOLS_OUTSIDE_INPUT_MAX }, (_, i) => [`thread-${i}`, true]),
      ),
    });
    const next = save(full, { hostToolsOutsideInput: { "thread-new": true } });
    expect(Object.keys(next.hostToolsOutsideInput)).toHaveLength(HOST_TOOLS_OUTSIDE_INPUT_MAX + 1);
    expect(forkSettingsWriteProblem(full, next)).toMatch(/hostToolsOutsideInput/);
  });
});
