import { describe, expect, it } from "vite-plus/test";

import { lensRepoOf, noLensRepoMessage, sweptRepoOf } from "./lensRepo.ts";

describe("lensRepoOf: the lens tools' one lookup", () => {
  it.each([
    [
      "no setting: the remote, as before",
      "owner/repo",
      undefined,
      { kind: "remote", repo: "owner/repo" },
    ],
    ["no setting and no remote: none", null, null, { kind: "none" }],
    [
      "no remote: the repo the project names",
      null,
      "code-owner/code",
      { kind: "setting", repo: "code-owner/code" },
    ],
    [
      "the same repo in another case: the remote",
      "owner/repo",
      "Owner/Repo",
      { kind: "remote", repo: "owner/repo" },
    ],
    [
      "another repo than the remote: neither",
      "other/x",
      "code-owner/code",
      { kind: "disagree", setting: "code-owner/code", remote: "other/x" },
    ],
    [
      "a bad value: none, even with a remote",
      "owner/repo",
      "owner/repo.git",
      { kind: "bad", setting: "owner/repo.git" },
    ],
    ["a bad value and no remote: none", null, "", { kind: "bad", setting: "" }],
  ] as const)("%s", (_name, remote, setting, expected) => {
    expect(lensRepoOf(remote, setting)).toEqual(expected);
  });
});

describe("sweptRepoOf: the repo the armed sweep files a project under", () => {
  it("is the remote's, else the repo the project names, never a bad value", () => {
    expect(sweptRepoOf("owner/repo", undefined)).toBe("owner/repo");
    expect(sweptRepoOf("owner/repo", "code-owner/code")).toBe("owner/repo");
    expect(sweptRepoOf(null, "code-owner/code")).toBe("code-owner/code");
    expect(sweptRepoOf(null, "https://github.com/code-owner/code")).toBeNull();
    expect(sweptRepoOf(null, undefined)).toBeNull();
  });
});

describe("noLensRepoMessage", () => {
  it("names the project's own key, and both repos when they differ", () => {
    const found = lensRepoOf("other/x", "code-owner/code");
    if (found.kind !== "disagree") throw new Error(found.kind);
    const text = noLensRepoMessage("lens_arm", "read", { found, projectId: "p-1" });
    expect(text).toContain("projectSettingsOverrides.p-1.reviewRulesRepo");
    expect(text).toContain("code-owner/code");
    expect(text).toContain("other/x");
    expect(noLensRepoMessage("lens_start", "read")).toContain(
      'projectSettingsOverrides.<project id>.reviewRulesRepo = "owner/name"',
    );
  });
});
