import { describe, expect, it } from "vite-plus/test";

import { redactTokenShapes } from "./hostRedact.ts";

// Built at run time, so no secret scanner reads a key in this file.
const join = (...parts: ReadonlyArray<string>) => parts.join("");
const pem = (kind: string) => join("-----", kind, " RSA PRIVATE", " KEY-----");

describe("redactTokenShapes", () => {
  it.each([
    [join("gh", "p_abcdefghij0123456789"), "[redacted]"],
    [join("key sk", "-ant-api03-abcdefghijk"), "key [redacted]"],
    [join("ey", "JhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.c2lnbmF0dXJl"), "[redacted]"],
    [join("Authorization: Bearer ", "abcdefghijklmnop1234"), "Authorization: Bearer [redacted]"],
    [join("https://me:", "hunter2@git.example/repo"), "https://[redacted]git.example/repo"],
    [`${pem("BEGIN")}\nMIIEv\n${pem("END")}\nok`, "[redacted]\nok"],
    [`${pem("BEGIN")}\nMIIEv`, "[redacted]"],
    ["Save as report.txt - Notepad", "Save as report.txt - Notepad"],
  ])("redacts %j", (text, redacted) => {
    expect(redactTokenShapes(text)).toBe(redacted);
  });
});
