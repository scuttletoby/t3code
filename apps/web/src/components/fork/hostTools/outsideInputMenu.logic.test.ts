// Fork (host tools, fork issue 885): the thread menu's "Outside input" item, from the settings and
// the thread's lineage among the client's shells, as the server's check reads it.
import { HOST_TOOLS_OUTSIDE_INPUT_MAX, ServerSettings } from "@t3tools/contracts/settings";
import * as Schema from "effect/Schema";
import { describe, expect, it } from "vite-plus/test";

import {
  type OutsideInputShell,
  outsideInputMenuItems,
  outsideInputMenuState,
} from "./outsideInputMenu.logic";

const shell = (id: string, parent: string | null = null, root = parent ?? id) =>
  ({
    id,
    title: `Thread ${id}`,
    lineage: {
      parentThreadId: parent,
      relationshipToParent: parent && "subagent",
      rootThreadId: root,
    },
  }) as unknown as OutsideInputShell;

// child -> parent -> root; "lost" -> "gone" (archived or deleted: not loaded here) -> ... -> "top".
const SHELLS = [
  shell("root"),
  shell("parent", "root"),
  shell("child", "parent", "root"),
  shell("lost", "gone", "top"),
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
    ["no mark", {}, "child", true, false, "Click to mark: host tools only read"],
    ["its own mark", { child: true }, "child", true, true, "Marked. Click to remove the mark"],
    ["a thread above", { root: true }, "child", false, true, 'Marked by "Thread root"'],
    [
      "its own mark and one above",
      { child: true, root: true },
      "child",
      true,
      true,
      "Click to remove; still marked above",
    ],
    ['"*"', { "*": true }, "child", false, true, 'Every thread is marked ("*")'],
    [
      'its own mark and "*"',
      { child: true, "*": true },
      "child",
      true,
      true,
      'Click to remove; "*" still marks it',
    ],
    [
      "an archived or deleted parent",
      { gone: true },
      "lost",
      false,
      true,
      "Marked by a thread above, not loaded",
    ],
    [
      "the top thread above an archived or deleted parent",
      { top: true },
      "lost",
      false,
      true,
      "Marked by a thread above, not loaded",
    ],
    [
      "an archived or deleted parent with no known mark",
      { root: true },
      "lost",
      true,
      false,
      "May be marked above. Click to mark",
    ],
  ])("%s", (_name, marks, threadId, clickable, checked, detail) => {
    const entry = item(marks, threadId)!;
    expect(entry).toMatchObject({ label: "Outside input", checked, detail });
    expect(entry.disabled ?? false).toBe(!clickable);
    // The web menu never shrinks the detail: a longer one squeezes the label away.
    expect(detail.length).toBeLessThanOrEqual(36);
    expect(item(marks, threadId, false)).toMatchObject({ checked, disabled: true });
  });

  it("cuts a long thread title, so the label stays visible", () => {
    const long = [{ ...shell("top"), title: "A very long thread title ".repeat(9) }];
    const state = outsideInputMenuState(
      settingsWith({ top: true }),
      "kid",
      [...long, shell("kid", "top")],
      true,
    );
    expect(outsideInputMenuItems(state)[0]!.detail).toBe('Marked by "A very long …"');
  });

  it("refuses a new mark past the 500 marks, and still removes one", () => {
    const full = Object.fromEntries(
      Array.from({ length: HOST_TOOLS_OUTSIDE_INPUT_MAX }, (_, index) => [`t${index}`, true]),
    );
    expect(item(full, "child")).toMatchObject({ disabled: true, checked: false });
    expect(item(full, "child")!.detail).toBe("500 marks taken: remove old ones");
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
});
