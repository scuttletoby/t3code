// Fork (host tools, fork issue 885): the thread menu's "Outside input" item, from the settings and
// the thread's lineage among the client's shells, as the server's check reads it.
import { HOST_TOOLS_OUTSIDE_INPUT_MAX, ServerSettings } from "@t3tools/contracts";
import * as Schema from "effect/Schema";
import { describe, expect, it } from "vite-plus/test";

import {
  type OutsideInputShell,
  outsideInputMenuItems,
  outsideInputMenuPatch,
  outsideInputMenuState,
} from "./outsideInputMenu.logic";

const shell = (id: string, parent: string | null = null) =>
  ({
    id,
    title: `Thread ${id}`,
    lineage: { parentThreadId: parent, relationshipToParent: parent && "subagent" },
  }) as unknown as OutsideInputShell;

// child -> parent -> root; "lost" has a parent this client has not loaded.
const SHELLS = [
  shell("root"),
  shell("parent", "root"),
  shell("child", "parent"),
  shell("lost", "gone"),
];
const fromFile = Schema.decodeUnknownSync(ServerSettings);
const settingsWith = (marks: unknown, projects: ReadonlyArray<string> = ["project-1"]) =>
  fromFile({
    hostTools: { computers: {}, projects },
    hostToolsOutsideInput: marks,
  });
const item = (marks: unknown, threadId: string, canWrite = true) =>
  outsideInputMenuItems(outsideInputMenuState(settingsWith(marks), threadId, SHELLS, canWrite))[0];

describe("the thread menu's Outside input item", () => {
  it.each([
    ["no mark: a click marks it", {}, "child", true, false, false, /Click to mark it\.$/],
    [
      "its own mark: a click removes it",
      { child: true },
      "child",
      true,
      true,
      false,
      /^Marked\. .*Click to remove its mark\.$/,
    ],
    [
      "marked through a thread above: only there",
      { root: true },
      "child",
      true,
      true,
      true,
      /^Marked through "Thread root", a thread above it: remove the mark there\./,
    ],
    [
      "its own mark and one above: removing it leaves it marked",
      { child: true, root: true },
      "child",
      true,
      true,
      false,
      /It stays marked: Marked through "Thread root"/,
    ],
    [
      '"*": every thread, this one too',
      { "*": true },
      "child",
      true,
      true,
      true,
      /^Every thread is marked \("\*" in settings\.json\)/,
    ],
    [
      "a parent not loaded here while marks exist: still markable",
      { root: true },
      "lost",
      true,
      false,
      false,
      /Click to mark it\. A thread above it is not loaded here/,
    ],
    [
      "a client that may not change settings: shown only",
      { child: true },
      "child",
      false,
      true,
      true,
      /^Marked\. For a thread that mostly reads outside text .*read\.$/,
    ],
  ])("%s", (_name, marks, threadId, canWrite, checked, disabled, detail) => {
    const entry = item(marks, threadId, canWrite)!;
    expect(entry).toMatchObject({
      id: "host-tools:outside-input",
      label: "Outside input",
      checked,
    });
    expect(entry.disabled ?? false).toBe(disabled);
    expect(entry.detail).toMatch(detail);
  });

  it("refuses a new mark past the 500 marks, and still removes one", () => {
    const full = Object.fromEntries(
      Array.from({ length: HOST_TOOLS_OUTSIDE_INPUT_MAX }, (_, index) => [`t${index}`, true]),
    );
    expect(item(full, "child")).toMatchObject({ disabled: true, checked: false });
    expect(item(full, "child")!.detail).toBe(
      "500 threads are marked already: remove old marks in settings.json first.",
    );
    expect(item(full, "t1")!.disabled).toBeUndefined();
  });

  it("is left out while no project may use host tools and no thread is marked", () => {
    const state = (marks: unknown) =>
      outsideInputMenuState(settingsWith(marks, []), "child", SHELLS, true);
    expect(state({})).toBeUndefined();
    expect(outsideInputMenuItems(undefined)).toEqual([]);
    // A mark kept for later still shows, so it can be removed.
    expect(state({ other: true })).toMatchObject({ marked: false, through: null });
  });

  it("saves the thread's own mark only, as it is at the click", () => {
    expect(outsideInputMenuPatch({}, "child")).toEqual({ hostToolsOutsideInput: { child: true } });
    expect(outsideInputMenuPatch({ child: true, root: true }, "child")).toEqual({
      hostToolsOutsideInput: { child: null },
    });
    // Marked only through "*": a click adds its own mark, never removes "*".
    expect(outsideInputMenuPatch({ "*": true }, "child")).toEqual({
      hostToolsOutsideInput: { child: true },
    });
  });
});
