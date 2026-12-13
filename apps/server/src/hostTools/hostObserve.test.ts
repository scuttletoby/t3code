import { describe, expect, it } from "vite-plus/test";

import {
  checkHostObserveReply,
  HOST_OBSERVE_CHARS_PER_TOKEN,
  HOST_OBSERVE_MAX_REPLY_CHARS,
  HOST_OBSERVE_SNAPSHOT_TOKENS,
  HOST_OBSERVE_UNTRUSTED_NOTE,
} from "./hostObserve.ts";

// Built at run time, so no secret scanner reads a key in this file.
const TOKEN = ["gh", "p_", "abcdefghij0123456789"].join("");

const win = (id: string, extra: Record<string, unknown> = {}) => ({
  id,
  app: "Notepad",
  process: "notepad.exe",
  title: `${id}.txt - Notepad`,
  bounds: [0, 0, 800, 600],
  monitor: 0,
  minimised: false,
  focused: false,
  ...extra,
});
const tree = (
  window: string,
  lines: ReadonlyArray<string>,
  extra: Record<string, unknown> = {},
) => ({
  window,
  source: "tree",
  sparse: false,
  lines,
  cut: false,
  ...extra,
});
const reply = (extra: Record<string, unknown> = {}) => ({
  id: "s2",
  windows: [win("w1"), win("w2")],
  focus: null,
  snapshots: [],
  ...extra,
});
const check = (value: unknown, windows: ReadonlyArray<string> = ["w1"], since?: string) =>
  checkHostObserveReply(typeof value === "string" ? value : JSON.stringify(value), {
    windows,
    ...(since === undefined ? {} : { since }),
  });

describe("checkHostObserveReply", () => {
  it("redacts every title and line, drops a password value, and marks the result untrusted", () => {
    const result = check(
      reply({
        windows: [win("w1", { title: `${TOKEN} - Notepad`, focused: true }), win("w2"), win("w3")],
        focus: { window: "w1", element: "e2" },
        snapshots: [
          tree("w1", [
            '[e1] window "Login"',
            `  [e2] edit "Password" = "hunter22" {password,focused} @10,20,200,24`,
            `  [e3] text "token ${TOKEN}"`,
            "  … 12 more",
          ]),
          {
            window: "w2",
            source: "tree",
            since: "s1",
            added: [`[e9] text = "${TOKEN}"`],
            removed: [],
            changed: ['[e4] button "Save" {disabled}'],
          },
        ],
      }),
      ["w1", "w2"],
      "s1",
    );
    expect(result).toEqual({
      ok: true,
      id: "s2",
      note: HOST_OBSERVE_UNTRUSTED_NOTE,
      windows: [
        { ...win("w1", { title: "[redacted] - Notepad", focused: true }) },
        win("w2"),
        win("w3"),
      ],
      focus: { window: "w1", element: "e2" },
      snapshots: [
        tree("w1", [
          '[e1] window "Login"',
          '  [e2] edit "Password" {password,focused} @10,20,200,24',
          '  [e3] text "token [redacted]"',
          "  … 12 more",
        ]),
        {
          window: "w2",
          source: "tree",
          since: "s1",
          added: ['[e9] text = "[redacted]"'],
          removed: [],
          changed: ['[e4] button "Save" {disabled}'],
          cut: false,
        },
      ],
    });
  });

  it.each([
    ["not JSON", "{", [], "not JSON"],
    ["over the size limit", " ".repeat(HOST_OBSERVE_MAX_REPLY_CHARS + 1), [], "over"],
    ["an unknown field", reply({ run: "calc.exe" }), [], 'unknown field "run"'],
    [
      "a window field naming a path",
      reply({ windows: [win("w1", { path: "C:/x" })] }),
      [],
      '"path"',
    ],
    ["a window listed twice", reply({ windows: [win("w1"), win("w1")] }), [], "listed twice"],
    ["focus on an unlisted window", reply({ focus: { window: "w9" } }), [], "not listed"],
    [
      "a tree the request did not name",
      reply({ snapshots: [tree("w2", [])] }),
      ["w1"],
      "did not name",
    ],
    [
      "two snapshots of one window",
      reply({ snapshots: [tree("w1", []), tree("w1", [])] }),
      ["w1"],
      "two",
    ],
    [
      "a line that is no element",
      reply({ snapshots: [tree("w1", ["Save it"])] }),
      ["w1"],
      "line 1",
    ],
    [
      "a line with trailing text",
      reply({ snapshots: [tree("w1", ['[e1] button "a" b'])] }),
      ["w1"],
      "line 1",
    ],
    [
      "a diff the request did not ask for",
      reply({
        snapshots: [
          { window: "w1", source: "tree", since: "s0", added: [], removed: [], changed: [] },
        ],
      }),
      ["w1"],
      "did not name",
    ],
  ])("refuses %s", (_name, value, windows, reason) => {
    const result = check(value, windows);
    expect(result.ok).toBe(false);
    expect(result.ok ? "" : result.reason).toContain(reason);
  });

  it("keeps only the refusal of a sensitive window, whatever content comes with it", () => {
    const result = check(
      reply({
        windows: [win("w1", { refused: "credential-dialog", title: "Sign in as me@example" })],
        focus: { window: "w1", element: "e2" },
        snapshots: [tree("w1", ['[e2] edit "User" = "me"'])],
      }),
    );
    const { title: _title, ...listed } = win("w1");
    expect(result).toMatchObject({
      ok: true,
      windows: [{ ...listed, refused: "credential-dialog" }],
      focus: { window: "w1" },
      snapshots: [{ window: "w1", refused: "credential-dialog" }],
    });
    expect(JSON.stringify(result)).not.toContain("me@example");
    expect(JSON.stringify(result)).not.toContain("e2");
  });

  it("fits a tree under the cap deepest lines first, and empties a diff over it", () => {
    const pad = "x".repeat(HOST_OBSERVE_SNAPSHOT_TOKENS * HOST_OBSERVE_CHARS_PER_TOKEN);
    const lines = [
      '[e1] window "A"',
      '  [e3] button "B"',
      `  [e2] text "${pad}"`,
      '    [e4] text "C"',
    ];
    const full = check(reply({ snapshots: [tree("w1", lines)] }));
    expect(full).toMatchObject({
      snapshots: [{ lines: ['[e1] window "A"', '  [e3] button "B"'], cut: true }],
    });
    const diff = check(
      reply({
        snapshots: [
          { window: "w1", source: "tree", since: "s1", added: lines, removed: [], changed: [] },
        ],
      }),
      ["w1"],
      "s1",
    );
    expect(diff).toMatchObject({ snapshots: [{ added: [], removed: [], changed: [], cut: true }] });
  });
});
