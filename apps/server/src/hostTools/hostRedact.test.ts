import { describe, expect, it } from "vite-plus/test";

import { redactTokenShapes, tokenRedactor } from "./hostRedact.ts";

// Built at run time, so no secret scanner reads a key in this file.
const join = (...parts: ReadonlyArray<string>) => parts.join("");
const pem = (kind: string) => join("-----", kind, " RSA PRIVATE", " KEY-----");

describe("redactTokenShapes", () => {
  it.each([
    [join("gh", "p_abcdefghij0123456789"), "[redacted]"],
    [join("key sk", "-ant-api03-abcdefghijk"), "key [redacted]"],
    [join("ey", "JhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.c2lnbmF0dXJl"), "[redacted]"],
    [join("Authorization: Bearer ", "abcdefghijklmnop1234"), "Authorization: Bearer [redacted]"],
    ["Authorization: Basic Ym90OnB3MTIzNDU2 ok", "Authorization: Basic [redacted] ok"],
    [join("https://me:", "hunter2@git.example/repo"), "https://[redacted]git.example/repo"],
    [`${pem("BEGIN")}\nMIIEv\n${pem("END")}\nok`, "[redacted]\nok"],
    [`${pem("BEGIN")}\nMIIEv`, "[redacted]"],
    [join("https://me:", "p@ss/w0rd@git.example/repo"), "https://[redacted]git.example/repo"],
    [join("id_sk", "_test_abcdefghij0123"), "id_[redacted]"],
    [join("session-ey", "JhbGciOiJ9.eyJzdWIiOiIxIn0.c2lnbmF0dXJl"), "session-[redacted]"],
    ["http://localhost:5173/@vite/client", "http://localhost:5173/@vite/client"],
    ["Save as report.txt - Notepad", "Save as report.txt - Notepad"],
  ])("redacts %j", (text, redacted) => {
    expect(redactTokenShapes(text)).toBe(redacted);
  });

  it("keeps a private key redacted through the texts it is spread over", () => {
    const clean = tokenRedactor();
    const texts = ["notes", pem("BEGIN"), "MIIEv", `${pem("END")} ok`, "done"];
    expect(texts.map(clean)).toEqual([
      "notes",
      "[redacted]",
      "[redacted]",
      "[redacted] ok",
      "done",
    ]);
  });

  // Quadratic work on any of these takes minutes, past the project's test timeout; linear work takes milliseconds.
  it.each(["a.", "eyJ-", "://a:b/"])(
    "redacts a million characters of %j in linear time",
    (unit) => {
      const text = unit.repeat(1_000_000 / unit.length);
      expect(redactTokenShapes(text)).toBe(text);
    },
  );
});
