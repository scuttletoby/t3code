import { describe, expect, it } from "vite-plus/test";

import type { HostPlatform } from "./hostPath.ts";
import {
  BUILT_IN_SECRET_PATTERNS,
  compileSecretPattern,
  decide,
  type HostPathKeys,
  type HostReadContext,
  type HostReadPolicy,
  isSecretPath,
  matchesSecretPattern,
} from "./hostPolicy.ts";

// Keys as `resolveHostPath` makes them: `secretKey` over-folded (lower case here), `compareKey` per OS (Windows upper
// case, macOS lower case, Linux as typed).
const compareOf = (platform: HostPlatform, secretKey: string) =>
  platform === "win32" ? secretKey.toUpperCase() : secretKey;
const keys = (platform: HostPlatform, secretKey: string): HostPathKeys => ({
  secretKey,
  compareKey: compareOf(platform, secretKey),
});
const HOMES: Record<HostPlatform, string> = {
  linux: "/home/me",
  darwin: "/users/me",
  win32: "c:/users/me",
};
const ctx = (platform: HostPlatform): HostReadContext => ({
  platform,
  home: keys(platform, HOMES[platform]),
});
const NO_POLICY: HostReadPolicy = { reach: [], granted: [], extraSecretPatterns: [] };
const read = (platform: HostPlatform, secretKey: string, policy: HostReadPolicy = NO_POLICY) =>
  decide({ op: "read", path: keys(platform, secretKey) }, policy, ctx(platform));

// A hand-written fixture per built-in pattern: paths it must cover. Weakening or dropping a pattern turns this red.
const FIXTURES: Record<string, ReadonlyArray<readonly [HostPlatform, string]>> = {
  ".env": [["linux", "/home/me/code/app/.env"]],
  ".env.*": [["linux", "/home/me/code/app/.env.local"]],
  "*.pem": [
    ["linux", "/home/me/documents/cert.pem"],
    ["win32", "c:/users/me/desktop/server.pem"],
  ],
  "*.key": [["linux", "/srv/tls/site.key"]],
  "*.p12": [["darwin", "/users/me/downloads/cert.p12"]],
  "*.pfx": [["win32", "c:/users/me/documents/sign.pfx"]],
  "*.jks": [["linux", "/home/me/code/android/release.jks"]],
  "*.keystore": [["linux", "/home/me/code/android/debug.keystore"]],
  "*.ppk": [["win32", "c:/users/me/documents/putty.ppk"]],
  "*.kdbx": [["linux", "/home/me/documents/passwords.kdbx"]],
  "*.kdb": [["win32", "c:/users/me/documents/old.kdb"]],
  "id_rsa*": [
    ["linux", "/home/me/backup/id_rsa"],
    ["linux", "/home/me/backup/id_rsa.pub"],
  ],
  "id_dsa*": [["linux", "/home/me/backup/id_dsa"]],
  "id_ecdsa*": [["linux", "/home/me/backup/id_ecdsa"]],
  "id_ed25519*": [["darwin", "/users/me/backup/id_ed25519"]],
  ".netrc": [["linux", "/home/me/.netrc"]],
  _netrc: [["win32", "c:/users/me/_netrc"]],
  ".pgpass": [["linux", "/home/me/.pgpass"]],
  ".git-credentials": [["linux", "/home/me/.git-credentials"]],
  ".npmrc": [["linux", "/home/me/code/app/.npmrc"]],
  ".pypirc": [["linux", "/home/me/.pypirc"]],
  ".vault-token": [["linux", "/home/me/.vault-token"]],
  "wallet.dat": [["win32", "c:/users/me/appdata/roaming/bitcoin/wallet.dat"]],
  ".ssh": [
    ["linux", "/home/me/.ssh/config"],
    ["darwin", "/users/me/.ssh/known_hosts"],
    ["win32", "c:/users/me/.ssh"],
  ],
  ".gnupg": [["linux", "/home/me/.gnupg/private-keys-v1.d/abc"]],
  ".password-store": [["linux", "/home/me/.password-store/email.gpg"]],
  ".aws": [
    ["linux", "/home/me/.aws/credentials"],
    ["win32", "c:/users/me/.aws/config"],
  ],
  ".azure": [["linux", "/home/me/.azure/msal_token_cache.json"]],
  ".kube": [["linux", "/home/me/.kube/config"]],
  ".docker/config.json": [["linux", "/home/me/.docker/config.json"]],
  ".config/gcloud": [["linux", "/home/me/.config/gcloud/application_default_credentials.json"]],
  ".config/gh": [["linux", "/home/me/.config/gh/hosts.yml"]],
  ".terraform.d/credentials.tfrc.json": [["linux", "/home/me/.terraform.d/credentials.tfrc.json"]],
  ".claude/.credentials.json": [["linux", "/home/me/.claude/.credentials.json"]],
  ".codex/auth.json": [["darwin", "/users/me/.codex/auth.json"]],
  ".electrum": [["linux", "/home/me/.electrum/wallets/default_wallet"]],
  "Login Data": [["win32", "c:/users/me/appdata/local/google/chrome/user data/default/login data"]],
  "Login Data For Account": [
    ["win32", "c:/users/me/appdata/local/google/chrome/user data/default/login data for account"],
  ],
  Cookies: [["win32", "c:/users/me/appdata/local/google/chrome/user data/default/network/cookies"]],
  "Local State": [["win32", "c:/users/me/appdata/local/google/chrome/user data/local state"]],
  "logins.json": [["linux", "/home/me/.mozilla/firefox/abc.default/logins.json"]],
  "key3.db": [["linux", "/home/me/.mozilla/firefox/abc.default/key3.db"]],
  "key4.db": [["darwin", "/users/me/library/application support/firefox/profiles/abc/key4.db"]],
  "cookies.sqlite": [["linux", "/home/me/.mozilla/firefox/abc.default/cookies.sqlite"]],
  "signons.sqlite": [["linux", "/home/me/.mozilla/firefox/abc.default/signons.sqlite"]],
  "~/Library/Keychains": [["darwin", "/users/me/library/keychains/login.keychain-db"]],
  "~/Library/Cookies": [["darwin", "/users/me/library/cookies/cookies.binarycookies"]],
  "/Library/Keychains": [["darwin", "/library/keychains/system.keychain"]],
  "Microsoft/Credentials": [["win32", "c:/users/me/appdata/roaming/microsoft/credentials/abc"]],
  "Microsoft/Protect": [["win32", "c:/users/me/appdata/roaming/microsoft/protect/s-1-5-21/abc"]],
  "Microsoft/Vault": [["win32", "c:/programdata/microsoft/vault/abc/policy.vpol"]],
  ".local/share/keyrings": [["linux", "/home/me/.local/share/keyrings/login.keyring"]],
  ".local/share/kwalletd": [["linux", "/home/me/.local/share/kwalletd/kdewallet.kwl"]],
  "/etc/shadow": [["linux", "/etc/shadow"]],
  "/etc/shadow-": [["linux", "/etc/shadow-"]],
  "/etc/gshadow": [["linux", "/etc/gshadow"]],
  "/etc/gshadow-": [["linux", "/etc/gshadow-"]],
  "/etc/ssh/ssh_host_*": [
    ["linux", "/etc/ssh/ssh_host_ed25519_key"],
    ["linux", "/etc/ssh/ssh_host_rsa_key.pub"],
  ],
  "/etc/master.passwd": [["darwin", "/etc/master.passwd"]],
  "/private/etc/master.passwd": [["darwin", "/private/etc/master.passwd"]],
  "/private/var/db/dslocal/nodes/Default/users": [
    ["darwin", "/private/var/db/dslocal/nodes/default/users/me.plist"],
  ],
  "/Windows/System32/config/SAM": [["win32", "c:/windows/system32/config/sam"]],
  "/Windows/System32/config/SECURITY": [["win32", "d:/windows/system32/config/security"]],
  "/Windows/System32/config/RegBack": [["win32", "c:/windows/system32/config/regback/sam"]],
  "/Windows/repair/SAM": [["win32", "c:/windows/repair/sam"]],
};

describe("hostPolicy decide: the sensitive set", () => {
  it("every built-in pattern has a fixture, and covers each of its fixture paths on its own", () => {
    expect(Object.keys(FIXTURES).toSorted()).toEqual([...BUILT_IN_SECRET_PATTERNS].toSorted());
    const missed = Object.entries(FIXTURES).flatMap(([pattern, paths]) =>
      paths
        .filter(
          ([platform, key]) => !matchesSecretPattern(pattern, keys(platform, key), ctx(platform)),
        )
        .map(([platform, key]) => `${pattern} on ${platform}: ${key}`),
    );
    expect(missed).toEqual([]);
  });

  it("refuses every fixture path as a secret, for a read and a listing, whatever the reach map and grants say", () => {
    const wide: HostReadPolicy = {
      reach: ["/", "C:/", "D:/"],
      granted: ["/", "C:/", "D:/"],
      extraSecretPatterns: [],
    };
    const opened = Object.values(FIXTURES)
      .flat()
      .flatMap(([platform, key]) =>
        (["read", "list"] as const)
          .map((op) => ({
            op,
            key,
            got: decide({ op, path: keys(platform, key) }, wide, ctx(platform)),
          }))
          .filter(({ got }) => got.ok || got.kind !== "secret"),
      );
    expect(opened).toEqual([]);
  });

  it("covers a path inside a secret folder but not the folders above it", () => {
    expect(read("linux", "/home/me/.ssh/keys/old/backup.txt")).toMatchObject({
      ok: false,
      kind: "secret",
      pattern: ".ssh",
    });
    expect(read("linux", "/home/me/code/app/.aws/x")).toMatchObject({
      ok: false,
      kind: "secret",
      pattern: ".aws",
    });
    expect(read("linux", "/home/me/code/app")).toEqual({ ok: true });
  });

  it("near misses stay readable: anchors hold, and a name only matches whole", () => {
    const readable: ReadonlyArray<readonly [HostPlatform, string]> = [
      ["linux", "/home/me/code/app/.envrc"],
      ["linux", "/home/me/code/app/env.ts"],
      ["linux", "/home/me/documents/keys.txt"],
      ["linux", "/home/me/code/sshd/readme.md"],
      ["linux", "/home/me/code/etc/shadow"],
      ["linux", "/etc/passwd"],
      ["linux", "/etc/ssh/sshd_config"],
      ["darwin", "/users/me/projects/library/keychains/notes.md"],
      ["win32", "c:/users/me/documents/microsoft/notes.txt"],
      ["win32", "c:/windows/system32/config/systemprofile.txt"],
    ];
    expect(readable.map(([platform, key]) => [key, read(platform, key)])).toEqual(
      readable.map(([, key]) => [key, { ok: true }]),
    );
  });

  it("folds a pattern's literal parts as secretKey is folded, never its glob syntax", () => {
    // Full-width and ẞ (sharp s) fold to the same key as their plain forms; `*` still means any run of characters.
    expect(
      matchesSecretPattern("ＫＥＹＳ/*.ẞ", keys("linux", "/srv/keys/a.ss"), ctx("linux")),
    ).toBe(true);
    expect(matchesSecretPattern("a?c", keys("linux", "/srv/abc"), ctx("linux"))).toBe(true);
    expect(matchesSecretPattern("a?c", keys("linux", "/srv/abbc"), ctx("linux"))).toBe(false);
    expect(matchesSecretPattern("a.c", keys("linux", "/srv/abc"), ctx("linux"))).toBe(false);
    expect(
      matchesSecretPattern("~/**/secret", keys("linux", "/home/me/secret"), ctx("linux")),
    ).toBe(true);
    expect(matchesSecretPattern("~/**/secret", keys("linux", "/srv/secret"), ctx("linux"))).toBe(
      false,
    );
  });

  it("matches a home-anchored pattern only when the path is on the home's volume", () => {
    expect(
      matchesSecretPattern("~/vault", keys("win32", "c:/users/me/vault/a"), ctx("win32")),
    ).toBe(true);
    expect(
      matchesSecretPattern("~/vault", keys("win32", "d:/users/me/vault/a"), ctx("win32")),
    ).toBe(false);
    // As deep as the home, but not under it: the anchor is the home itself, not its depth.
    expect(matchesSecretPattern("~/vault", keys("linux", "/srv/other/vault"), ctx("linux"))).toBe(
      false,
    );
    expect(read("darwin", "/volumes/disk/library/keychains/x")).toEqual({ ok: true });
  });
});

describe("hostPolicy decide: the policy's own patterns", () => {
  it("adds a pattern, and an added pattern cannot take a built-in away", () => {
    const policy: HostReadPolicy = { ...NO_POLICY, extraSecretPatterns: ["*.tfstate"] };
    expect(read("linux", "/home/me/code/infra/prod.tfstate", policy)).toMatchObject({
      ok: false,
      kind: "secret",
      pattern: "*.tfstate",
    });
    expect(read("linux", "/home/me/code/app/.env", policy)).toMatchObject({
      kind: "secret",
      pattern: ".env",
    });
  });

  it("a bad added pattern refuses every read and counts every path as secret (fail closed)", () => {
    for (const bad of ["", "a\\b", "a//b", "../x", "x/~/y", "**", "a\0b"]) {
      const policy: HostReadPolicy = { ...NO_POLICY, extraSecretPatterns: [bad] };
      expect(read("linux", "/home/me/documents/plain.txt", policy)).toMatchObject({
        ok: false,
        kind: "policy",
      });
      expect(
        isSecretPath(keys("linux", "/home/me/documents/plain.txt"), policy, ctx("linux")),
      ).toBe(true);
      expect("reason" in compileSecretPattern(bad)).toBe(true);
    }
  });

  it("isSecretPath agrees with decide for the reader's listings", () => {
    expect(isSecretPath(keys("linux", "/home/me/code/app/.env"), NO_POLICY, ctx("linux"))).toBe(
      true,
    );
    expect(isSecretPath(keys("linux", "/home/me/code/app/main.ts"), NO_POLICY, ctx("linux"))).toBe(
      false,
    );
  });

  it("a path with thousands of names is still decided, and its deepest name still counts", () => {
    const deep = `/home/me/code/${Array.from({ length: 4000 }, () => "a").join("/")}`;
    const policy: HostReadPolicy = {
      ...NO_POLICY,
      extraSecretPatterns: ["**/a/**/c", "a/a/a/a/c"],
    };
    expect(read("linux", `${deep}/b.txt`, policy)).toEqual({ ok: true });
    expect(read("linux", `${deep}/c`, policy)).toMatchObject({
      kind: "secret",
      pattern: "**/a/**/c",
    });
  });
});

describe("hostPolicy decide: what needs the ask", () => {
  it("the profile's config and app-data areas need the ask on each OS", () => {
    const asked: ReadonlyArray<readonly [HostPlatform, string]> = [
      ["linux", "/home/me/.config/someapp/settings.json"],
      ["linux", "/home/me/.bashrc"],
      ["darwin", "/users/me/library/preferences/com.example.plist"],
      ["win32", "c:/users/me/appdata/local/someapp/state.json"],
    ];
    expect(asked.map(([platform, key]) => read(platform, key))).toEqual(
      asked.map(() => expect.objectContaining({ ok: false, kind: "ask", area: "profile-config" })),
    );
  });

  it("other users' profiles need the ask; shared profile folders and the users folder itself do not", () => {
    expect(read("linux", "/home/other/notes.txt")).toMatchObject({
      kind: "ask",
      area: "other-user",
    });
    expect(read("linux", "/root/notes.txt")).toMatchObject({ kind: "ask", area: "other-user" });
    expect(read("darwin", "/users/other/documents/a.txt")).toMatchObject({
      kind: "ask",
      area: "other-user",
    });
    expect(read("win32", "d:/users/other/a.txt")).toMatchObject({
      kind: "ask",
      area: "other-user",
    });
    expect(read("linux", "/home/me2/a.txt")).toMatchObject({ kind: "ask", area: "other-user" });
    expect(read("darwin", "/users/shared/a.txt")).toEqual({ ok: true });
    expect(read("win32", "c:/users/public/documents/a.txt")).toEqual({ ok: true });
    expect(read("linux", "/home")).toEqual({ ok: true });
  });

  it("a reach-map root or an answer the owner gave opens an ask area, matched on compareKey", () => {
    const winPolicy: HostReadPolicy = {
      ...NO_POLICY,
      reach: ["C:/USERS/ME/APPDATA/LOCAL/SOMEAPP"],
    };
    expect(read("win32", "c:/users/me/appdata/local/someapp/state.json", winPolicy)).toEqual({
      ok: true,
    });
    expect(read("win32", "c:/users/me/appdata/local/someapp2/state.json", winPolicy)).toMatchObject(
      {
        kind: "ask",
      },
    );
    const granted: HostReadPolicy = { ...NO_POLICY, granted: ["/home/other/shared-notes"] };
    expect(read("linux", "/home/other/shared-notes/a.md", granted)).toEqual({ ok: true });
    // compareKey is exact: a grant in another case does not cover a Linux path (under-match refuses, which is safe).
    const otherCase: HostReadPolicy = { ...NO_POLICY, granted: ["/home/other/Shared-Notes"] };
    expect(read("linux", "/home/other/shared-notes/a.md", otherCase)).toMatchObject({
      kind: "ask",
    });
  });

  it("ordinary data and system paths are readable", () => {
    const readable: ReadonlyArray<readonly [HostPlatform, string]> = [
      ["linux", "/home/me/documents/report.md"],
      ["linux", "/home/me/notes.txt"],
      ["linux", "/home/me"],
      ["linux", "/usr/share/doc/readme"],
      ["darwin", "/applications/example.app/contents/info.plist"],
      ["win32", "c:/program files/example/readme.txt"],
      ["win32", "c:/users/me/documents/a.txt"],
    ];
    expect(readable.map(([platform, key]) => read(platform, key))).toEqual(
      readable.map(() => ({ ok: true })),
    );
  });

  it("refusal reasons say what to do, in plain text", () => {
    const secret = read("linux", "/home/me/.ssh/id_rsa");
    const ask = read("linux", "/home/me/.config/x");
    expect(secret.ok || secret.reason).toContain("no answer can open it");
    expect(ask.ok || ask.reason).toContain("through the ask");
  });
});
