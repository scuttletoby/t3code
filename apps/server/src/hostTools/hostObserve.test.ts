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

const KEY_BEGIN = ["-----BEGIN", " PRIVATE KEY-----"].join("");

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
  it("redacts every title and line, drops what a password field holds, and marks the result untrusted", () => {
    const result = check(
      reply({
        windows: [win("w1", { title: `${TOKEN} - Notepad`, focused: true }), win("w2"), win("w3")],
        focus: { window: "w1", element: "e2" },
        snapshots: [
          tree("w1", [
            '[e1] window "Login"',
            `  [e2] edit "Password" = "hunter22" {password,focused} @10,20,200,24`,
            `  [e3] text "token ${TOKEN}"`,
            '  [e4] password-text "PIN" = "1234"',
            '    [e5] text "1234"',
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
          '  [e4] password-text "PIN"',
          "    [e5] text",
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
    [
      "a field name holding a token",
      reply({ [`obey ${TOKEN}`]: 1 }),
      [],
      'unknown field "obey [redacted]"',
    ],
    ["a very long field name", reply({ ["x".repeat(100_000)]: 1 }), [], "too long to show"],
    [
      "an element id that is a token",
      reply({ snapshots: [tree("w1", [`[${TOKEN}] button "a"`])] }),
      ["w1"],
      "a token in its id",
    ],
    [
      "a window list with too much text",
      reply({
        windows: Array.from({ length: 200 }, (_, n) => win(`w${n}`, { title: "x".repeat(1000) })),
      }),
      [],
      "characters together",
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
    expect(result).toEqual({
      ok: false,
      reason: expect.stringContaining(reason),
      note: HOST_OBSERVE_UNTRUSTED_NOTE,
    });
    expect(JSON.stringify(result).length).toBeLessThan(500);
  });

  it.each([
    [
      "the window list",
      { refused: "credential-dialog" },
      [tree("w1", ['[e2] edit "User" = "me@example"'])],
    ],
    ["its snapshot only", {}, [{ window: "w1", refused: "credential-dialog" }]],
  ])("keeps only the refusal of a window refused in %s", (_name, extra, snapshots) => {
    const result = check(
      reply({
        windows: [win("w1", { title: "Sign in as me@example", ...extra })],
        focus: { window: "w1", element: "e2" },
        snapshots,
      }),
    );
    const { title: _title, ...listed } = win("w1");
    expect(result).toEqual({
      ok: true,
      id: "s2",
      note: HOST_OBSERVE_UNTRUSTED_NOTE,
      windows: [{ ...listed, refused: "credential-dialog" }],
      focus: { window: "w1" },
      snapshots: [{ window: "w1", refused: "credential-dialog" }],
    });
  });

  it("says which named windows the reply has no snapshot for", () => {
    const result = check(
      reply({ windows: [win("w1"), win("w2"), win("w3", { refused: "elevated" })] }),
      ["w1", "w3", "w9"],
    );
    expect(result).toMatchObject({
      ok: true,
      snapshots: [
        { window: "w1", missing: "the computer sent no snapshot of this window" },
        { window: "w3", refused: "elevated" },
        { window: "w9", missing: "the computer does not list this window" },
      ],
    });
  });

  it("caps before it redacts, and still hides a key whose first line was left out", () => {
    const long = "x".repeat(HOST_OBSERVE_SNAPSHOT_TOKENS * HOST_OBSERVE_CHARS_PER_TOKEN);
    const result = check(
      reply({
        snapshots: [
          tree("w1", [
            '[e1] window "A"',
            `  [e2] text "${TOKEN}${long}"`,
            `  [e3] text "${long} ${KEY_BEGIN}"`,
            '[e4] text "MIIEv"',
          ]),
        ],
      }),
    );
    expect(result).toMatchObject({
      snapshots: [{ lines: ['[e1] window "A"', '[e4] text "[redacted]"'], cut: true }],
    });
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
