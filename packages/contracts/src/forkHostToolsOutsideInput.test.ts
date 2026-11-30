// Fork (issue 885, host tools): threads marked outside input get the read tools at most, and so do
// the threads they start (design §4.3 rule 9). A mark is never lost to a mistake in the file: a value
// written another way reads as more marks, never fewer.
import * as Schema from "effect/Schema";
import { describe, expect, it } from "vite-plus/test";

import { FORK_PERSON_ONLY_KEYS } from "./forkSettings.ts";
import {
  HOST_TOOLS_OUTSIDE_INPUT_ALL,
  hostToolsAccess,
  hostToolsOutsideInputMark,
} from "./forkHostTools.ts";
import { ServerSettings, ServerSettingsPatch } from "./settings.ts";

const decodeServer = Schema.decodeUnknownSync(ServerSettings);
const encodeServer = Schema.encodeSync(ServerSettings);
const decodePatch = Schema.decodeUnknownSync(ServerSettingsPatch);

const NOW = Date.parse("2026-11-29T12:00:00Z");
const marksOf = (value: unknown) =>
  decodeServer({ hostToolsOutsideInput: value }).hostToolsOutsideInput;
const EVERY = { [HOST_TOOLS_OUTSIDE_INPUT_ALL]: true as const };

const call = (
  outsideInput: unknown,
  tool: "read" | "write",
  threads: ReadonlyArray<string>,
  projects: ReadonlyArray<string> = ["project-a"],
  complete = true,
) =>
  hostToolsAccess(decodeServer({ hostTools: { projects } }).hostTools, {
    environmentId: "env-pc",
    projectId: "project-a",
    now: NOW,
    tool,
    lineage: { threads, complete },
    outsideInput: marksOf(outsideInput),
  });

describe("hostToolsOutsideInput settings", () => {
  it("reads an old file as no thread marked, and a good value as written", () => {
    expect(decodeServer({}).hostToolsOutsideInput).toEqual({});
    const marks = { "thread-1": true, "thread-2": true };
    const settings = decodeServer({ hostToolsOutsideInput: marks });
    expect(settings.hostToolsOutsideInput).toEqual(marks);
    expect(encodeServer(settings).hostToolsOutsideInput).toEqual(marks);
  });

  it("reads a map written another way so that no thread loses its mark", () => {
    const settings = decodeServer({
      hostToolsOutsideInput: {
        " thread-1 ": true,
        "thread-2": false,
        "thread-3": "yes",
        "thread-4": null,
        "": true,
        "  ": "x",
      },
    });
    const marked = { "thread-1": true, "thread-2": true, "thread-3": true };
    expect(settings.hostToolsOutsideInput).toEqual(marked);
    // The next save writes the marks it was read as.
    expect(encodeServer(settings).hostToolsOutsideInput).toEqual(marked);
  });

  it("reads a list of thread ids as those threads", () => {
    expect(marksOf(["thread-1", " thread-2 ", ""])).toEqual({
      "thread-1": true,
      "thread-2": true,
    });
  });

  it("reads a value that names no thread it can trust as every thread", () => {
    for (const bad of [null, "thread-1", 7, true, false, ["thread-1", 7]]) {
      expect(marksOf(bad)).toEqual(EVERY);
    }
  });

  it("keeps a mark for the thread id __proto__ through a read and the next save", () => {
    const raw = JSON.parse('{"__proto__": true, "thread-1": true}') as unknown;
    const settings = decodeServer({ hostToolsOutsideInput: raw });
    expect(Object.keys(settings.hostToolsOutsideInput).toSorted()).toEqual([
      "__proto__",
      "thread-1",
    ]);
    expect(hostToolsOutsideInputMark(settings.hostToolsOutsideInput, ["__proto__"])).toBe(
      "__proto__",
    );
    const written = encodeServer(settings).hostToolsOutsideInput as object;
    expect(Object.hasOwn(written, "__proto__")).toBe(true);
    expect(JSON.parse(JSON.stringify(written))).toEqual(raw);
    // Written another way (not `true`), it still reads as marked.
    const odd = marksOf(JSON.parse('{"__proto__": false}'));
    expect(Object.hasOwn(odd, "__proto__")).toBe(true);
  });

  it("is a person's setting only", () => {
    expect(FORK_PERSON_ONLY_KEYS).toContain("hostToolsOutsideInput");
  });
});

describe("hostToolsOutsideInput save", () => {
  it("takes marks and removals per thread", () => {
    const patch = { "thread-1": true, "thread-2": null, [HOST_TOOLS_OUTSIDE_INPUT_ALL]: true };
    expect(decodePatch({ hostToolsOutsideInput: patch }).hostToolsOutsideInput).toEqual(patch);
  });

  it("refuses anything but true or null, a blank or untrimmed id, and a list", () => {
    for (const bad of [
      { "thread-1": false },
      { "thread-1": "yes" },
      { "thread-1": 1 },
      { "": true },
      { " thread-1": true },
      ["thread-1"],
      null,
    ]) {
      expect(() => decodePatch({ hostToolsOutsideInput: bad })).toThrow();
    }
  });
});

describe("hostToolsOutsideInputMark", () => {
  it("names the first marked thread of the lineage, the calling thread first", () => {
    const marks = { parent: true as const, root: true as const };
    expect(hostToolsOutsideInputMark(marks, ["child", "parent", "root"])).toBe("parent");
    expect(hostToolsOutsideInputMark(marks, ["root"])).toBe("root");
    expect(hostToolsOutsideInputMark(marks, ["child", "other"])).toBeUndefined();
    expect(hostToolsOutsideInputMark(marks, [])).toBeUndefined();
  });

  it("names every thread when the all key is set", () => {
    expect(hostToolsOutsideInputMark(EVERY, ["child"])).toBe(HOST_TOOLS_OUTSIDE_INPUT_ALL);
    expect(hostToolsOutsideInputMark(EVERY, [])).toBe(HOST_TOOLS_OUTSIDE_INPUT_ALL);
  });

  it("does not read an inherited key as a mark", () => {
    expect(hostToolsOutsideInputMark({}, ["constructor", "toString", "__proto__"])).toBeUndefined();
  });
});

describe("hostToolsAccess with outside input", () => {
  it("lets a marked thread read", () => {
    expect(call({ "thread-1": true }, "read", ["thread-1"])).toEqual({ ok: true });
    expect(call(EVERY, "read", ["thread-1"])).toEqual({ ok: true });
  });

  it("refuses a marked thread's write tool and names the thread", () => {
    expect(call({ "thread-1": true }, "write", ["thread-1"])).toEqual({
      ok: false,
      kind: "outsideInput",
      reason: "thread thread-1 is marked outside input, so its host tools may only read",
      thread: "thread-1",
    });
  });

  it("refuses a write from a thread a marked thread started", () => {
    expect(call({ parent: true }, "write", ["child", "parent"])).toEqual({
      ok: false,
      kind: "outsideInput",
      reason:
        "thread parent is marked outside input and this call comes from a thread it started (child), so host tools may only read",
      thread: "parent",
    });
  });

  it("lets an unmarked thread write", () => {
    expect(call({ other: true }, "write", ["thread-1", "parent"])).toEqual({ ok: true });
    expect(call(undefined, "write", ["thread-1"])).toEqual({ ok: true });
  });

  it("refuses every write while every thread is marked", () => {
    expect(call(EVERY, "write", ["thread-1"])).toMatchObject({
      ok: false,
      kind: "outsideInput",
      thread: HOST_TOOLS_OUTSIDE_INPUT_ALL,
    });
    expect(call(null, "write", ["thread-1"])).toMatchObject({ ok: false, kind: "outsideInput" });
  });

  it("refuses a write from no thread, and lets a read from no thread pass", () => {
    const answer = call({}, "write", []);
    expect(answer).toMatchObject({ ok: false, kind: "outsideInput" });
    expect(answer.ok === false && answer.thread).toBeUndefined();
    expect(call({}, "read", [])).toEqual({ ok: true });
  });

  it("refuses a write when a thread up the lineage cannot be read", () => {
    // A mark above it cannot be checked.
    const answer = call({ other: true }, "write", ["child", "gone-parent"], ["project-a"], false);
    expect(answer).toEqual({
      ok: false,
      kind: "outsideInput",
      reason:
        "thread gone-parent, above the calling thread, cannot be read, so its outside input mark cannot be checked; host tools may only read",
      thread: "gone-parent",
    });
    expect(call({ other: true }, "read", ["child", "gone-parent"], ["project-a"], false)).toEqual({
      ok: true,
    });
    // A mark found below the cut names that thread.
    expect(call({ child: true }, "write", ["child", "gone"], ["project-a"], false)).toMatchObject({
      thread: "child",
    });
  });

  it("with no thread marked at all, an unreadable thread above refuses nothing", () => {
    expect(call({}, "write", ["child", "gone-parent"], ["project-a"], false)).toEqual({ ok: true });
    // Every thread marked: still refused.
    expect(call({ "*": true }, "write", ["child", "gone"], ["project-a"], false)).toMatchObject({
      ok: false,
      thread: "*",
    });
  });

  it("asks the project first", () => {
    expect(call({ "thread-1": true }, "write", ["thread-1"], [])).toMatchObject({
      ok: false,
      kind: "project",
    });
  });
});
