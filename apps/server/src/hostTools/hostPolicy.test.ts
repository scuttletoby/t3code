import { describe, expect, it } from "vite-plus/test";

import { type HostPathFs, type HostPlatform, resolveHostPath } from "./hostPath.ts";
import {
  BUILT_IN_SECRET_PATTERNS,
  compileSecretPattern,
  decide,
  hostReadPolicyProblem,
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
  ".envrc": [["linux", "/home/me/code/app/.envrc"]],
  ".dev.vars": [["linux", "/home/me/code/worker/.dev.vars"]],
  "*.p8": [["darwin", "/users/me/downloads/authkey_abc123.p8"]],
  "*.ovpn": [["win32", "c:/users/me/documents/office.ovpn"]],
  "*.tfstate": [["linux", "/home/me/code/infra/terraform.tfstate"]],
  "*.tfstate.*": [["linux", "/home/me/code/infra/terraform.tfstate.1700000000.backup"]],
  "*.tfvars": [["linux", "/home/me/code/infra/prod.tfvars"]],
  "*.tfvars.json": [["linux", "/home/me/code/infra/prod.auto.tfvars.json"]],
  ".htpasswd": [["linux", "/srv/www/site/.htpasswd"]],
  "*.pem": [
    ["linux", "/home/me/documents/cert.pem"],
    ["win32", "c:/users/me/desktop/server.pem"],
  ],
  "*.key": [["linux", "/srv/tls/site.key"]],
  "*.p12": [["darwin", "/users/me/downloads/cert.p12"]],
  "*.pfx": [["win32", "c:/users/me/documents/sign.pfx"]],
  "*.jks": [["linux", "/home/me/code/android/release.jks"]],
  "*.keystore": [["linux", "/home/me/code/android/debug.keystore"]],
  "*.keytab": [["linux", "/etc/krb5.keytab"]],
  "*.keychain": [["darwin", "/volumes/backup/keys/old.keychain"]],
  "*.keychain-db": [["darwin", "/users/me/desktop/login.keychain-db"]],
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
  "pgpass.conf": [["win32", "c:/users/me/appdata/roaming/postgresql/pgpass.conf"]],
  ".git-credentials": [["linux", "/home/me/.git-credentials"]],
  ".npmrc": [["linux", "/home/me/code/app/.npmrc"]],
  ".pypirc": [["linux", "/home/me/.pypirc"]],
  ".vault-token": [["linux", "/home/me/.vault-token"]],
  ".my.cnf": [["linux", "/home/me/.my.cnf"]],
  ".mylogin.cnf": [["linux", "/home/me/.mylogin.cnf"]],
  ".yarnrc": [["linux", "/home/me/.yarnrc"]],
  ".yarnrc.yml": [["linux", "/home/me/code/app/.yarnrc.yml"]],
  "pip.conf": [["linux", "/home/me/.config/pip/pip.conf"]],
  "pip.ini": [["win32", "c:/users/me/appdata/roaming/pip/pip.ini"]],
  ".terraformrc": [["linux", "/home/me/.terraformrc"]],
  "terraform.rc": [["win32", "c:/users/me/appdata/roaming/terraform.rc"]],
  ".s3cfg": [["linux", "/home/me/.s3cfg"]],
  ".boto": [["linux", "/home/me/.boto"]],
  ".databrickscfg": [["darwin", "/users/me/.databrickscfg"]],
  "rclone.conf": [
    ["linux", "/home/me/.config/rclone/rclone.conf"],
    ["win32", "c:/users/me/appdata/roaming/rclone/rclone.conf"],
  ],
  "ngrok.yml": [["darwin", "/users/me/library/application support/ngrok/ngrok.yml"]],
  "wpa_supplicant.conf": [["linux", "/etc/wpa_supplicant/wpa_supplicant.conf"]],
  "chap-secrets": [["linux", "/etc/ppp/chap-secrets"]],
  "pap-secrets": [["linux", "/etc/ppp/pap-secrets"]],
  "unattend.xml": [
    ["win32", "c:/windows/panther/unattend.xml"],
    ["win32", "c:/windows/system32/sysprep/unattend.xml"],
  ],
  "autounattend.xml": [["win32", "d:/autounattend.xml"]],
  "sysprep.inf": [["win32", "c:/sysprep/sysprep.inf"]],
  "ntds.dit": [["win32", "c:/windows/ntds/ntds.dit"]],
  "ssh_host_*_key": [
    ["win32", "c:/programdata/ssh/ssh_host_ed25519_key"],
    ["darwin", "/private/etc/ssh/ssh_host_rsa_key"],
  ],
  "*.wallet": [["darwin", "/users/me/library/application support/exodus/exodus.wallet/seed.seco"]],
  "Electrum/wallets": [["win32", "c:/users/me/appdata/roaming/electrum/wallets/default_wallet"]],
  ".ethereum/keystore": [
    ["linux", "/home/me/.ethereum/keystore/utc--2024-01-01t00-00-00.0z--ab12"],
  ],
  "Ethereum/keystore": [["darwin", "/users/me/library/ethereum/keystore/utc--2024-01-01--ab12"]],
  ".bitcoin/wallets": [["linux", "/home/me/.bitcoin/wallets/main/db.log"]],
  "Bitcoin/wallets": [["win32", "c:/users/me/appdata/roaming/bitcoin/wallets/main/db.log"]],
  ".config/solana/id.json": [["linux", "/home/me/.config/solana/id.json"]],
  "Local Extension Settings": [
    [
      "win32",
      "c:/users/me/appdata/local/google/chrome/user data/default/local extension settings/nkbihfbeogaeaoehlefnkodbefgpgknn/000003.log",
    ],
    [
      "linux",
      "/home/me/.config/brave/default/local extension settings/bfnaelmomeimhlpmgjnjophhpkkoljpa",
    ],
  ],
  "wallet.dat": [["win32", "c:/users/me/appdata/roaming/bitcoin/wallet.dat"]],
  ".ssh": [
    ["linux", "/home/me/.ssh/config"],
    ["darwin", "/users/me/.ssh/known_hosts"],
    ["win32", "c:/users/me/.ssh"],
  ],
  ".gnupg": [["linux", "/home/me/.gnupg/private-keys-v1.d/abc"]],
  ".password-store": [["linux", "/home/me/.password-store/email.gpg"]],
  ".pki/nssdb": [["linux", "/home/me/.pki/nssdb/cert9.db"]],
  ".aws": [
    ["linux", "/home/me/.aws/credentials"],
    ["win32", "c:/users/me/.aws/config"],
  ],
  ".azure": [["linux", "/home/me/.azure/msal_token_cache.json"]],
  ".kube": [["linux", "/home/me/.kube/config"]],
  ".oci": [["linux", "/home/me/.oci/config"]],
  ".fly": [["linux", "/home/me/.fly/config.yml"]],
  ".op": [["linux", "/home/me/.op/config"]],
  ".config/op": [["linux", "/home/me/.config/op/config"]],
  "Bitwarden CLI": [
    ["linux", "/home/me/.config/bitwarden cli/data.json"],
    ["win32", "c:/users/me/appdata/roaming/bitwarden cli/data.json"],
  ],
  "Bitwarden/data.json": [["linux", "/home/me/.config/bitwarden/data.json"]],
  "containers/auth.json": [
    ["linux", "/home/me/.config/containers/auth.json"],
    ["linux", "/run/user/1000/containers/auth.json"],
  ],
  "AppData/Roaming/gcloud": [["win32", "c:/users/me/appdata/roaming/gcloud/credentials.db"]],
  "AppData/Roaming/GitHub CLI": [["win32", "c:/users/me/appdata/roaming/github cli/hosts.yml"]],
  ".config/hub": [["linux", "/home/me/.config/hub"]],
  "glab-cli/config.yml": [["linux", "/home/me/.config/glab-cli/config.yml"]],
  ".config/git/credentials": [["linux", "/home/me/.config/git/credentials"]],
  ".config/github-copilot": [
    ["linux", "/home/me/.config/github-copilot/apps.json"],
    ["darwin", "/users/me/.config/github-copilot/hosts.json"],
  ],
  "AppData/Local/github-copilot": [["win32", "c:/users/me/appdata/local/github-copilot/apps.json"]],
  ".config/configstore": [["linux", "/home/me/.config/configstore/firebase-tools.json"]],
  "sops/age/keys.txt": [["linux", "/home/me/.config/sops/age/keys.txt"]],
  "doctl/config.yaml": [["linux", "/home/me/.config/doctl/config.yaml"]],
  "hcloud/cli.toml": [["linux", "/home/me/.config/hcloud/cli.toml"]],
  ".cargo/credentials": [["linux", "/home/me/.cargo/credentials"]],
  ".cargo/credentials.toml": [["win32", "c:/users/me/.cargo/credentials.toml"]],
  ".gem/credentials": [["linux", "/home/me/.gem/credentials"]],
  ".m2/settings.xml": [["linux", "/home/me/.m2/settings.xml"]],
  ".m2/settings-security.xml": [["linux", "/home/me/.m2/settings-security.xml"]],
  ".gradle/gradle.properties": [["linux", "/home/me/.gradle/gradle.properties"]],
  "composer/auth.json": [["linux", "/home/me/.config/composer/auth.json"]],
  ".composer/auth.json": [["darwin", "/users/me/.composer/auth.json"]],
  "NuGet/NuGet.Config": [
    ["win32", "c:/users/me/appdata/roaming/nuget/nuget.config"],
    ["linux", "/home/me/.nuget/nuget/nuget.config"],
  ],
  ".docker/config.json": [["linux", "/home/me/.docker/config.json"]],
  ".config/gcloud": [["linux", "/home/me/.config/gcloud/application_default_credentials.json"]],
  ".config/gh": [["linux", "/home/me/.config/gh/hosts.yml"]],
  "credentials.tfrc.json": [
    ["linux", "/home/me/.terraform.d/credentials.tfrc.json"],
    ["win32", "c:/users/me/appdata/roaming/terraform.d/credentials.tfrc.json"],
  ],
  ".claude/.credentials.json": [["linux", "/home/me/.claude/.credentials.json"]],
  ".codex/auth.json": [["darwin", "/users/me/.codex/auth.json"]],
  ".gemini/oauth_creds.json": [["linux", "/home/me/.gemini/oauth_creds.json"]],
  "opencode/auth.json": [["linux", "/home/me/.local/share/opencode/auth.json"]],
  ".electrum": [["linux", "/home/me/.electrum/wallets/default_wallet"]],
  "Login Data": [["win32", "c:/users/me/appdata/local/google/chrome/user data/default/login data"]],
  "Login Data For Account": [
    ["win32", "c:/users/me/appdata/local/google/chrome/user data/default/login data for account"],
  ],
  "Web Data": [["win32", "c:/users/me/appdata/local/google/chrome/user data/default/web data"]],
  Cookies: [["win32", "c:/users/me/appdata/local/google/chrome/user data/default/network/cookies"]],
  "Local State": [["win32", "c:/users/me/appdata/local/google/chrome/user data/local state"]],
  "logins.json": [["linux", "/home/me/.mozilla/firefox/abc.default/logins.json"]],
  "logins-backup.json": [["linux", "/home/me/.mozilla/firefox/abc.default/logins-backup.json"]],
  "key3.db": [["linux", "/home/me/.mozilla/firefox/abc.default/key3.db"]],
  "key4.db": [["darwin", "/users/me/library/application support/firefox/profiles/abc/key4.db"]],
  "cookies.sqlite": [["linux", "/home/me/.mozilla/firefox/abc.default/cookies.sqlite"]],
  "signons.sqlite": [["linux", "/home/me/.mozilla/firefox/abc.default/signons.sqlite"]],
  "sessionstore.jsonlz4": [["linux", "/home/me/.mozilla/firefox/abc.default/sessionstore.jsonlz4"]],
  "sessionstore-backups": [
    [
      "win32",
      "c:/users/me/appdata/roaming/mozilla/firefox/profiles/abc/sessionstore-backups/recovery.jsonlz4",
    ],
  ],
  "Local Storage/leveldb": [
    ["linux", "/home/me/.config/discord/local storage/leveldb/000005.ldb"],
    [
      "win32",
      "c:/users/me/appdata/local/google/chrome/user data/default/local storage/leveldb/000003.log",
    ],
  ],
  "Library/Keychains": [
    ["darwin", "/users/me/library/keychains/login.keychain-db"],
    ["darwin", "/library/keychains/system.keychain"],
    ["darwin", "/private/var/root/library/keychains/x"],
    ["darwin", "/volumes/backup/users/me/library/keychains/metadata.plist"],
  ],
  "Library/Cookies": [["darwin", "/users/me/library/cookies/cookies.binarycookies"]],
  "Microsoft/Credentials": [["win32", "c:/users/me/appdata/roaming/microsoft/credentials/abc"]],
  "Microsoft/Crypto": [
    ["win32", "c:/users/me/appdata/roaming/microsoft/crypto/rsa/s-1-5-21/abc"],
    ["win32", "c:/programdata/microsoft/crypto/rsa/machinekeys/abc"],
  ],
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
    // macOS: the path layer gives /private/etc; the /etc row still covers it.
    ["darwin", "/private/etc/ssh/ssh_host_ed25519_key"],
  ],
  "/etc/ssl/private": [["linux", "/etc/ssl/private/ssl-cert-snakeoil.key"]],
  "/etc/wireguard": [["linux", "/etc/wireguard/wg0.conf"]],
  "/etc/NetworkManager/system-connections": [
    ["linux", "/etc/networkmanager/system-connections/home.nmconnection"],
  ],
  "/etc/master.passwd": [["darwin", "/etc/master.passwd"]],
  "/private/etc/master.passwd": [["darwin", "/private/etc/master.passwd"]],
  "/private/var/db/dslocal/nodes/Default/users": [
    ["darwin", "/private/var/db/dslocal/nodes/default/users/me.plist"],
  ],
  "/private/var/db/SystemKey": [["darwin", "/private/var/db/systemkey"]],
  "/ProgramData/ssh/ssh_host_*": [["win32", "c:/programdata/ssh/ssh_host_rsa_key.pub"]],
  "Windows/Panther": [["win32", "c:/windows/panther/unattend/unattend.xml"]],
  "Windows/System32/config/SAM": [["win32", "c:/windows/system32/config/sam"]],
  "Windows/System32/config/SAM.*": [["win32", "c:/windows/system32/config/sam.log1"]],
  "Windows/System32/config/SECURITY": [["win32", "d:/windows/system32/config/security"]],
  "Windows/System32/config/SECURITY.*": [["win32", "c:/windows/system32/config/security.log2"]],
  "Windows/System32/config/SYSTEM": [["win32", "c:/windows/system32/config/system"]],
  "Windows/System32/config/SYSTEM.*": [["win32", "c:/windows/system32/config/system.sav"]],
  "Windows/System32/config/RegBack": [["win32", "c:/windows/system32/config/regback/sam"]],
  "Windows/repair/SAM": [["win32", "c:/windows/repair/sam"]],
  "Windows/repair/SECURITY": [["win32", "c:/windows/repair/security"]],
  "Windows/repair/SYSTEM": [["win32", "c:/windows/repair/system"]],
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
    const wide = (platform: HostPlatform): HostReadPolicy => {
      const roots = platform === "win32" ? ["C:/", "D:/"] : ["/"];
      return { reach: roots, granted: roots, extraSecretPatterns: [] };
    };
    const opened = Object.values(FIXTURES)
      .flat()
      .flatMap(([platform, key]) =>
        (["read", "list"] as const)
          .map((op) => ({
            op,
            key,
            got: decide({ op, path: keys(platform, key) }, wide(platform), ctx(platform)),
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
      ["linux", "/home/me/code/infra/main.tf"],
      ["linux", "/home/me/code/app/env.ts"],
      ["linux", "/home/me/documents/keys.txt"],
      ["linux", "/home/me/code/sshd/readme.md"],
      ["linux", "/home/me/code/etc/shadow"],
      ["linux", "/etc/passwd"],
      ["linux", "/etc/ssh/sshd_config"],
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
  });
});

describe("hostPolicy decide: the policy's own patterns", () => {
  it("adds a pattern, and an added pattern cannot take a built-in away", () => {
    const policy: HostReadPolicy = { ...NO_POLICY, extraSecretPatterns: ["*.vaultdump"] };
    expect(read("linux", "/home/me/code/infra/prod.vaultdump", policy)).toMatchObject({
      ok: false,
      kind: "secret",
      pattern: "*.vaultdump",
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

// Opus lens probes: each test here fails on the policy before this round.
describe("hostPolicy decide: lens probes, round 1", () => {
  const grant = (platform: HostPlatform, ...secretKeys: string[]): HostReadPolicy => ({
    ...NO_POLICY,
    granted: secretKeys.map((k) => compareOf(platform, k)),
  });

  it("the stores the lens named stay secrets inside a granted folder", () => {
    const cases: ReadonlyArray<readonly [HostPlatform, string, string]> = [
      ["linux", "/home/me/.config/git/credentials", "/home/me/.config"],
      ["win32", "c:/users/me/appdata/roaming/github cli/hosts.yml", "c:/users/me/appdata"],
      ["win32", "c:/users/me/appdata/roaming/gcloud/access_tokens.db", "c:/users/me/appdata"],
      ["linux", "/home/me/.cargo/credentials.toml", "/home/me"],
      ["linux", "/home/me/.gemini/oauth_creds.json", "/home/me"],
      ["linux", "/home/me/.config/containers/auth.json", "/home/me/.config"],
      ["linux", "/home/me/.config/rclone/rclone.conf", "/home/me/.config"],
      ["linux", "/home/me/.config/github-copilot/apps.json", "/home/me/.config"],
      ["linux", "/home/me/.config/github-copilot/hosts.json", "/home/me/.config"],
      ["linux", "/home/me/.ethereum/keystore/utc--2024--ab12", "/home/me"],
      ["linux", "/home/me/.gem/credentials", "/home/me"],
      ["linux", "/home/me/.m2/settings-security.xml", "/home/me"],
      ["linux", "/home/me/code/app/.yarnrc.yml", "/home/me"],
      ["linux", "/home/me/.terraformrc", "/home/me"],
      ["linux", "/home/me/.config/hub", "/home/me"],
      ["linux", "/home/me/.config/op/config", "/home/me"],
      ["linux", "/home/me/.s3cfg", "/home/me"],
      ["linux", "/home/me/.boto", "/home/me"],
      ["linux", "/home/me/.my.cnf", "/home/me"],
      ["linux", "/home/me/.oci/config", "/home/me"],
      ["linux", "/home/me/.databrickscfg", "/home/me"],
      ["linux", "/home/me/.fly/config.yml", "/home/me"],
      ["linux", "/home/me/.config/configstore/firebase-tools.json", "/home/me"],
      ["linux", "/home/me/.config/sops/age/keys.txt", "/home/me"],
      ["linux", "/etc/krb5.keytab", "/etc"],
      ["linux", "/home/me/.mozilla/firefox/abc.default/logins-backup.json", "/home/me"],
    ];
    const opened = cases
      .map(([platform, key, root]) => [key, read(platform, key, grant(platform, root))] as const)
      .filter(([, got]) => got.ok || got.kind !== "secret")
      .map(([key]) => key);
    expect(opened).toEqual([]);
  });

  it("system secrets hold on macOS (/etc is /private/etc) and Windows (host keys, unattend files, hives)", async () => {
    // Through the path layer, as the reader will call it: macOS gives the /private form.
    const files = new Set(["/private/etc/ssh/ssh_host_ed25519_key", "/private/etc/master.passwd"]);
    const dirs = new Set(["/private", "/private/etc", "/private/etc/ssh"]);
    const fs: HostPathFs = {
      kind: async (p) => (files.has(p) ? "file" : dirs.has(p) || p === "/" ? "dir" : "missing"),
      readLink: async () => "",
      longName: async () => undefined,
      realPath: async (p) => p,
    };
    for (const typed of [
      "/etc/ssh/ssh_host_ed25519_key",
      "/private/etc/ssh/ssh_host_ed25519_key",
    ]) {
      const resolved = await resolveHostPath(typed, { platform: "darwin", fs });
      if (!resolved.ok) throw new Error(resolved.reason);
      expect(resolved.secretKey).toBe("/private/etc/ssh/ssh_host_ed25519_key");
      expect(
        decide({ op: "read", path: resolved }, grant("darwin", "/"), ctx("darwin")),
      ).toMatchObject({
        kind: "secret",
      });
    }
    // A key in the /etc form (as a caller might pass it) is matched too, and so is every OS's host key by name.
    expect(read("darwin", "/etc/ssh/ssh_host_ed25519_key", grant("darwin", "/"))).toMatchObject({
      kind: "secret",
    });
    const windows = [
      "c:/programdata/ssh/ssh_host_ed25519_key",
      "c:/windows/panther/unattend.xml",
      "c:/windows/panther/unattend/unattend.xml",
      "c:/windows/system32/sysprep/unattend.xml",
      "c:/windows/system32/config/system",
      "c:/windows/system32/config/sam.log1",
    ];
    expect(windows.filter((key) => read("win32", key, grant("win32", "c:/")).ok)).toEqual([]);
  });

  it("other users' profiles are found wherever the platform keeps them", () => {
    const at = (platform: HostPlatform, home: string, extra: Partial<HostReadContext> = {}) => ({
      ...ctx(platform),
      home: keys(platform, home),
      ...extra,
    });
    const ask = (platform: HostPlatform, key: string, context: HostReadContext) =>
      decide({ op: "read", path: keys(platform, key) }, NO_POLICY, context);
    // Fedora Atomic / Silverblue: homes are /var/home/<x>.
    expect(ask("linux", "/var/home/other/notes.txt", at("linux", "/var/home/me"))).toMatchObject({
      kind: "ask",
      area: "other-user",
    });
    expect(ask("linux", "/var/home/me/notes.txt", at("linux", "/var/home/me"))).toEqual({
      ok: true,
    });
    // WSL: another Windows profile, and the person's own AppData, both need the ask.
    expect(
      ask("linux", "/mnt/c/users/other/documents/a.txt", at("linux", "/home/me")),
    ).toMatchObject({
      area: "other-user",
    });
    const wsl = at("linux", "/home/me", { ownProfiles: [keys("linux", "/mnt/c/users/me")] });
    expect(ask("linux", "/mnt/c/users/me/appdata/roaming/x.json", wsl)).toMatchObject({
      area: "profile-config",
    });
    expect(ask("linux", "/mnt/c/users/me/documents/a.txt", wsl)).toEqual({ ok: true });
    expect(ask("linux", "/mnt/c/users/public/a.txt", wsl)).toEqual({ ok: true });
    // A Windows profiles folder moved off Users: siblings of the home are other users.
    expect(ask("win32", "d:/profiles/other/a.txt", at("win32", "d:/profiles/me"))).toMatchObject({
      area: "other-user",
    });
    // macOS root's home, in both forms.
    expect(read("darwin", "/private/var/root/notes.txt")).toMatchObject({ area: "other-user" });
    expect(read("darwin", "/var/root/notes.txt")).toMatchObject({ area: "other-user" });
    // Windows service account profiles.
    expect(read("win32", "c:/windows/system32/config/systemprofile/appdata/x")).toMatchObject({
      area: "other-user",
    });
    // An account home the platform lists; one that holds the person's own home is not another user's.
    const listed = at("linux", "/home/me", {
      accountHomes: [keys("linux", "/srv/backup"), keys("linux", "/"), keys("linux", "/home")],
    });
    expect(ask("linux", "/srv/backup/notes.txt", listed)).toMatchObject({ area: "other-user" });
    expect(ask("linux", "/usr/share/doc/readme", listed)).toEqual({ ok: true });
    // ~/snap/<app> is each snap's own home: config like the home's dot folders.
    expect(read("linux", "/home/me/snap/firefox/common/x")).toMatchObject({
      area: "profile-config",
    });
  });

  it("an empty, relative or malformed root or profile refuses every read (fail closed)", () => {
    for (const bad of ["", "home/me", "./x", "/home//me", "/home/../etc", "C:/x"]) {
      for (const field of ["reach", "granted"] as const) {
        const policy: HostReadPolicy = { ...NO_POLICY, [field]: [bad] };
        expect(read("linux", "/home/other/.bash_history", policy)).toMatchObject({
          kind: "policy",
        });
        expect(read("linux", "/home/me/documents/plain.txt", policy)).toMatchObject({
          kind: "policy",
        });
      }
    }
    expect(read("win32", "c:/users/other/a.txt", { ...NO_POLICY, reach: ["/"] })).toMatchObject({
      kind: "policy",
    });
    const emptyHome: HostReadContext = { platform: "linux", home: keys("linux", "") };
    expect(
      decide({ op: "read", path: keys("linux", "/home/other/a.txt") }, NO_POLICY, emptyHome),
    ).toMatchObject({ kind: "policy" });
    expect(isSecretPath(keys("linux", "/home/me/a.txt"), NO_POLICY, emptyHome)).toBe(true);
    const badList = { ...ctx("linux"), accountHomes: [keys("linux", "relative")] };
    expect(
      decide({ op: "read", path: keys("linux", "/srv/a.txt") }, NO_POLICY, badList),
    ).toMatchObject({ kind: "policy" });
  });

  it("an old or malformed policy object refuses instead of throwing", () => {
    const shapes: unknown[] = [
      { reach: [], granted: [] },
      { reach: [], granted: [], extraSecretPatterns: "*.x" },
      { reach: [], granted: [], extraSecretPatterns: [42] },
      { granted: [], extraSecretPatterns: [] },
      { reach: [], extraSecretPatterns: [] },
      { reach: [null], granted: [], extraSecretPatterns: [] },
      null,
    ];
    for (const shape of shapes) {
      const policy = shape as HostReadPolicy;
      expect(read("linux", "/home/me/documents/plain.txt", policy)).toMatchObject({
        ok: false,
        kind: "policy",
      });
    }
    const old = { reach: [], granted: [] } as unknown as HostReadPolicy;
    expect(isSecretPath(keys("linux", "/home/me/a.txt"), old, ctx("linux"))).toBe(true);
  });

  // No clock reading (runner load would make it flaky): a regex matcher never finishes these names (minutes for the
  // five stars on 2000 characters), the greedy one takes names x pattern steps, so the test simply completes.
  it("an added pattern with many stars stays fast (no backtracking blow-up)", () => {
    const name = "a".repeat(200);
    const policy: HostReadPolicy = {
      ...NO_POLICY,
      extraSecretPatterns: ["*a*a*a*a*b", "*a*a*a*a*a*a*a*a*b"],
    };
    for (let i = 0; i < 50; i++)
      expect(read("linux", `/srv/${name}`, policy)).toEqual({ ok: true });
    expect(read("linux", `/srv/${"a".repeat(2000)}`, policy)).toEqual({ ok: true });
    expect(read("linux", `/srv/${name}b`, policy)).toMatchObject({ pattern: "*a*a*a*a*b" });
    expect(matchesSecretPattern("a*b*c", keys("linux", "/srv/axxbyyc"), ctx("linux"))).toBe(true);
    expect(matchesSecretPattern("a*b*c", keys("linux", "/srv/axxbyy"), ctx("linux"))).toBe(false);
    expect(matchesSecretPattern("*?", keys("linux", "/srv/x"), ctx("linux"))).toBe(true);
  });

  it("compiles a policy's patterns once, and anew when the list changes in place", () => {
    const patterns = ["*.vaultdump"];
    let iterated = 0;
    const plain = patterns[Symbol.iterator].bind(patterns);
    Object.defineProperty(patterns, Symbol.iterator, {
      value: () => {
        iterated += 1;
        return plain();
      },
    });
    const policy: HostReadPolicy = { ...NO_POLICY, extraSecretPatterns: patterns };
    for (let i = 0; i < 1000; i++) {
      isSecretPath(keys("linux", `/home/me/code/file${i}.txt`), policy, ctx("linux"));
      read("linux", `/home/me/code/file${i}.txt`, policy);
    }
    expect(iterated).toBeLessThanOrEqual(1);
    // Same call twice, same answer; a list changed in place is not answered from the old compile.
    expect(read("linux", "/home/me/code/a.vaultdump", policy)).toMatchObject({ kind: "secret" });
    expect(read("linux", "/home/me/code/a.vaultdump", policy)).toMatchObject({ kind: "secret" });
    patterns.push("a\\b");
    expect(read("linux", "/home/me/code/plain.txt", policy)).toMatchObject({ kind: "policy" });
  });

  it("shell histories stay an ask area, not a secret (owner choice)", () => {
    expect(read("linux", "/home/me/.bash_history")).toMatchObject({
      kind: "ask",
      area: "profile-config",
    });
    expect(read("linux", "/home/me/.bash_history", grant("linux", "/home/me"))).toEqual({
      ok: true,
    });
  });
});

// Security lens probes: each test here fails on the policy before this round.
describe("hostPolicy decide: Neon lens probes, round 1", () => {
  const at = (
    platform: HostPlatform,
    home: HostPathKeys,
    extra: Partial<HostReadContext> = {},
  ): HostReadContext => ({ platform, home, ...extra });
  const ask = (path: HostPathKeys, context: HostReadContext, policy: HostReadPolicy = NO_POLICY) =>
    decide({ op: "read", path }, policy, context);

  it("own-home and shared-folder exemptions compare exactly; a look-alike is someone else's or unclear", () => {
    const linuxHome = { secretKey: "/home/me", compareKey: "/home/me" };
    // Another account whose name only differs in case or width (Linux names are case-sensitive).
    expect(
      ask(
        { secretKey: "/home/me/notes.txt", compareKey: "/home/Me/notes.txt" },
        at("linux", linuxHome),
      ),
    ).toMatchObject({ kind: "ask", area: "other-user" });
    expect(
      ask(
        { secretKey: "/home/me/a.txt", compareKey: "/home/\uFF4D\uFF45/a.txt" },
        at("linux", linuxHome),
      ),
    ).toMatchObject({ kind: "ask", area: "other-user" });
    // Windows: weiß is not weiss (NTFS keeps ß apart from ss).
    const weiss = { secretKey: "c:/users/weiss", compareKey: "C:/USERS/WEISS" };
    expect(
      ask(
        { secretKey: "c:/users/weiss/a.txt", compareKey: "C:/USERS/WEIß/A.TXT" },
        at("win32", weiss),
      ),
    ).toMatchObject({ kind: "ask", area: "other-user" });
    expect(
      ask(
        { secretKey: "c:/users/weiss/a.txt", compareKey: "C:/USERS/WEISS/A.TXT" },
        at("win32", weiss),
      ),
    ).toEqual({ ok: true });
    // Full-width Ｐｕｂｌｉｃ and ſhared fold onto the shared folders in secretKey, but are other profiles.
    const winMe = keys("win32", "c:/users/me");
    expect(
      ask(
        { secretKey: "c:/users/public/a.txt", compareKey: "C:/USERS/ＰＵＢＬＩＣ/A.TXT" },
        at("win32", winMe),
      ),
    ).toMatchObject({ area: "other-user" });
    expect(ask(keys("win32", "c:/users/public/a.txt"), at("win32", winMe))).toEqual({ ok: true });
    const macMe = keys("darwin", "/users/me");
    expect(
      ask(
        { secretKey: "/users/shared/a.txt", compareKey: "/users/ſhared/a.txt" },
        at("darwin", macMe),
      ),
    ).toMatchObject({ area: "other-user" });
    expect(ask(keys("darwin", "/users/shared/a.txt"), at("darwin", macMe))).toEqual({ ok: true });
    // A full-width solidus inside a name folds into a separator: unclear, so the ask, never ok.
    expect(
      ask(
        { secretKey: "/home/me/a/b.txt", compareKey: "/home/me/a\uFF0Fb.txt" },
        at("linux", linuxHome),
      ),
    ).toMatchObject({ kind: "ask", area: "unclear-name" });
    expect(
      ask({ secretKey: "/srv//x", compareKey: "/srv/\u200B/x" }, at("linux", linuxHome)),
    ).toMatchObject({ kind: "ask", area: "unclear-name" });
    // The reach map still opens an unclear name the owner put in it (it never opens a secret).
    expect(
      ask({ secretKey: "/srv//x", compareKey: "/srv/\u200B/x" }, at("linux", linuxHome), {
        ...NO_POLICY,
        reach: ["/srv"],
      }),
    ).toEqual({ ok: true });
  });

  it("matches a store's SQLite and backup companions, and keychains anywhere", () => {
    const paths: ReadonlyArray<readonly [HostPlatform, string]> = [
      ["linux", "/home/me/.mozilla/firefox/abc.default/cookies.sqlite-wal"],
      ["linux", "/home/me/.mozilla/firefox/abc.default/cookies.sqlite-shm"],
      ["linux", "/home/me/.mozilla/firefox/abc.default/key4.db-wal"],
      ["linux", "/home/me/.mozilla/firefox/abc.default/logins.json.bak"],
      ["linux", "/home/me/.config/google-chrome/default/cookies-journal"],
      ["win32", "c:/users/me/appdata/local/google/chrome/user data/default/login data-journal"],
      ["win32", "c:/users/me/appdata/local/google/chrome/user data/default/web data-journal"],
      ["linux", "/home/me/backup/id_rsa~"],
      ["linux", "/home/me/code/app/.env.swp"],
      ["darwin", "/volumes/backup/users/me/library/keychains/login.keychain-db"],
      ["darwin", "/users/me/desktop/old.keychain-db"],
      ["darwin", "/users/other/library/keychains/login.keychain-db"],
      ["darwin", "/private/var/root/library/keychains/x"],
      ["linux", "/etc/wireguard/wg0.conf"],
      ["win32", "c:/users/me/appdata/roaming/terraform.d/credentials.tfrc.json"],
      ["win32", "c:/users/me/appdata/roaming/postgresql/pgpass.conf"],
      // WSL: a Windows volume's system secrets through /mnt/<drive>.
      ["linux", "/mnt/c/windows/system32/config/sam"],
      ["linux", "/mnt/c/programdata/ssh/ssh_host_rsa_key"],
    ];
    const everything = (platform: HostPlatform): HostReadPolicy => {
      const roots = platform === "win32" ? ["C:/"] : ["/"];
      return { reach: roots, granted: roots, extraSecretPatterns: [] };
    };
    const opened = paths
      .filter(([platform, key]) => {
        const got = read(platform, key, everything(platform));
        return got.ok || got.kind !== "secret";
      })
      .map(([, key]) => key);
    expect(opened).toEqual([]);
    // A companion ending alone does not make a secret.
    expect(read("linux", "/home/me/code/notes.txt.bak")).toEqual({ ok: true });
  });

  it("malformed roots, keys and added patterns refuse at load with a clear error, never open or throw", () => {
    expect(hostReadPolicyProblem({ ...NO_POLICY, reach: ["C:"] }, "win32")).toMatch(
      /not an absolute path/,
    );
    expect(read("win32", "c:/users/other/a.txt", { ...NO_POLICY, reach: ["C:"] })).toMatchObject({
      kind: "policy",
    });
    expect(hostReadPolicyProblem({ ...NO_POLICY, reach: ["C:/"] }, "win32")).toBeNull();
    expect(hostReadPolicyProblem({ ...NO_POLICY, granted: [""] }, "linux")).toMatch(
      /granted root ""/,
    );
    expect(hostReadPolicyProblem({ reach: [] }, "linux")).toMatch(/granted/);
    expect(hostReadPolicyProblem(undefined, "linux")).toMatch(/no policy/);
    for (const bad of ["C:/secrets", "\u200B", "\uFF0E\uFF0E/x", "a\uFF0Fb", "~", "x/~/y"]) {
      expect(
        hostReadPolicyProblem({ ...NO_POLICY, extraSecretPatterns: [bad] }, "win32"),
      ).not.toBeNull();
      expect(
        read("win32", "c:/users/me/documents/a.txt", { ...NO_POLICY, extraSecretPatterns: [bad] }),
      ).toMatchObject({ kind: "policy" });
    }
    expect(
      hostReadPolicyProblem(
        { ...NO_POLICY, extraSecretPatterns: [123] as unknown as string[] },
        "linux",
      ),
    ).toMatch(/not text/);
    expect(() =>
      read("linux", "/srv/a", { ...NO_POLICY, extraSecretPatterns: [123] as unknown as string[] }),
    ).not.toThrow();
    // Request keys not from resolveHostPath: refused, never matched loosely.
    for (const path of [
      { secretKey: "c:/USERS/me/.ssh/id_rsa", compareKey: "C:/USERS/ME/.SSH/ID_RSA" },
      { secretKey: "C:/users/me/a.txt", compareKey: "C:/USERS/ME/A.TXT" },
      { secretKey: "c:/users/me/a.txt", compareKey: "D:/USERS/ME/A.TXT" },
      { secretKey: "c:/users/me/a.txt", compareKey: "C:\\USERS\\ME\\A.TXT" },
      { compareKey: "C:/USERS/ME/A.TXT" } as unknown as HostPathKeys,
    ]) {
      expect(ask(path, ctx("win32"), { ...NO_POLICY, reach: ["C:/"] })).toMatchObject({
        kind: "policy",
      });
      expect(isSecretPath(path, NO_POLICY, ctx("win32"))).toBe(true);
    }
    // A malformed pattern counts as covering in the tooling helper too (fail closed).
    expect(matchesSecretPattern("a\uFF0Fb", keys("linux", "/srv/readme.md"), ctx("linux"))).toBe(
      true,
    );
    expect(matchesSecretPattern("", keys("linux", "/srv/readme.md"), ctx("linux"))).toBe(true);
  });

  it("profile roots come from the platform: a home at / still has other users, accounts and WSL profiles", () => {
    const root = at("linux", keys("linux", "/"));
    expect(ask(keys("linux", "/home/other/notes.txt"), root)).toMatchObject({ area: "other-user" });
    expect(ask(keys("linux", "/srv/data.txt"), root)).toEqual({ ok: true });
    const listed = at("linux", keys("linux", "/home/me"), {
      accountHomes: [keys("linux", "/opt/svc"), keys("linux", "/"), keys("linux", "/home/me")],
    });
    expect(ask(keys("linux", "/opt/svc/data"), listed)).toMatchObject({ area: "other-user" });
    // An account whose home holds the person's (a home of /) does not make the whole disk someone else's.
    expect(ask(keys("linux", "/srv/data.txt"), listed)).toEqual({ ok: true });
    expect(ask(keys("linux", "/home/me/notes.txt"), listed)).toEqual({ ok: true });
    // WSL with the person's Windows profile listed: another Windows profile is still other-user.
    const wsl = at("linux", keys("linux", "/home/me"), {
      ownProfiles: [keys("linux", "/mnt/c/users/me")],
    });
    expect(ask(keys("linux", "/mnt/c/users/other/a.txt"), wsl)).toMatchObject({
      area: "other-user",
    });
    expect(ask(keys("linux", "/mnt/d/users/other/a.txt"), wsl)).toMatchObject({
      area: "other-user",
    });
    expect(ask(keys("linux", "/mnt/c/windows/system32/config/systemprofile/a"), wsl)).toMatchObject(
      {
        area: "other-user",
      },
    );
  });

  it("the registry hive and snap homes are profile config", () => {
    for (const key of ["c:/users/me/ntuser.dat", "c:/users/me/ntuser.dat.log1"]) {
      expect(read("win32", key)).toMatchObject({ kind: "ask", area: "profile-config" });
    }
    const wsl = at("linux", keys("linux", "/home/me"), {
      ownProfiles: [keys("linux", "/mnt/c/users/me")],
    });
    expect(ask(keys("linux", "/mnt/c/users/me/ntuser.dat"), wsl)).toMatchObject({
      area: "profile-config",
    });
    expect(read("linux", "/home/me/snap/firefox/common/x")).toMatchObject({
      area: "profile-config",
    });
  });
});

// Round-2 lens probes (state and security lenses at 1203193e): each test here fails on the policy before this round.
// Every decision is asked twice and must come back the same (decide is pure; the compile cache never changes it).
describe("hostPolicy decide: lens probes, round 2", () => {
  const decideTwice = (
    request: Parameters<typeof decide>[0],
    policy: HostReadPolicy,
    context: HostReadContext,
  ) => {
    const first = decide(request, policy, context);
    expect(decide(request, policy, context)).toEqual(first);
    return first;
  };
  const at = (platform: HostPlatform, home: string, extra: Partial<HostReadContext> = {}) => ({
    ...ctx(platform),
    home: keys(platform, home),
    ...extra,
  });
  const probe = (
    platform: HostPlatform,
    key: string,
    context: HostReadContext = ctx(platform),
    policy: HostReadPolicy = NO_POLICY,
  ) => decideTwice({ op: "read", path: keys(platform, key) }, policy, context);
  const everything = (platform: HostPlatform): HostReadPolicy => {
    const roots = platform === "win32" ? ["C:/", "D:/"] : ["/"];
    return { reach: roots, granted: roots, extraSecretPatterns: [] };
  };
  const wslAtRoot = (extra: Partial<HostReadContext> = {}) =>
    at("linux", "/home/me", { wslDriveRoot: keys("linux", "/"), ...extra });

  it("system secrets and other users' profiles hold at every volume root: mounted disks, Windows copies, WSL drives", () => {
    const secrets: ReadonlyArray<readonly [HostPlatform, string, HostReadContext?]> = [
      // A dual-boot Windows partition or a Linux disk auto-mounted by udisks, or mounted by hand.
      ["linux", "/media/me/os/windows/system32/config/sam"],
      ["linux", "/run/media/me/os/windows/system32/config/system"],
      ["linux", "/media/me/win/programdata/ssh/ssh_host_rsa_key.pub"],
      ["linux", "/media/me/disk/etc/shadow"],
      ["linux", "/media/usb0/etc/shadow"],
      ["linux", "/mnt/data/etc/shadow"],
      ["linux", "/mnt/disks/sda1/etc/gshadow"],
      ["linux", "/mnt/c/windows.old/windows/system32/config/sam"],
      // A macOS external or backup volume.
      ["darwin", "/volumes/backup/private/etc/master.passwd"],
      ["darwin", "/volumes/backup/etc/ssh/ssh_host_rsa_key.pub"],
      ["darwin", "/volumes/backup/private/etc/ssh/ssh_host_rsa_key.pub"],
      ["darwin", "/volumes/backup/private/var/db/dslocal/nodes/default/users/bob.plist"],
      // Copies of a Windows tree: an upgrade's old system, setup folders, a backup, hive backups.
      ["win32", "c:/windows.old/windows/system32/config/sam"],
      ["win32", "c:/windows.old.000/windows/system32/config/security"],
      ["win32", "c:/$windows.~bt/windows/system32/config/sam"],
      ["win32", "c:/$windows.~ws/windows/system32/config/system"],
      ["win32", "d:/backup/windows/system32/config/security"],
      ["win32", "c:/windows.old/windows/system32/config/regback/sam"],
      ["win32", "c:/windows/system32/config/sam.bak"],
      ["win32", "c:/windows/system32/config/system.old"],
      ["win32", "c:/windows.old/programdata/ssh/ssh_host_rsa_key.pub"],
      // WSL with `[automount] root = /`: drives are /c, /d.
      ["linux", "/c/programdata/ssh/ssh_host_rsa_key.pub", wslAtRoot()],
      ["linux", "/d/windows/system32/config/sam", wslAtRoot()],
    ];
    const opened = secrets
      .map(
        ([platform, key, context]) =>
          [key, probe(platform, key, context, everything(platform))] as const,
      )
      .filter(([, got]) => got.ok || got.kind !== "secret")
      .map(([key]) => key);
    expect(opened).toEqual([]);

    const others: ReadonlyArray<readonly [HostPlatform, string, HostReadContext?]> = [
      ["linux", "/media/me/os/users/bob/documents/tax.pdf"],
      ["linux", "/run/media/me/os/home/bob/notes.txt"],
      ["linux", "/mnt/data/users/bob/a.txt"],
      ["linux", "/mnt/c/windows.old/users/other/a.txt"],
      ["darwin", "/volumes/backup/users/bob/documents/tax.pdf"],
      ["win32", "c:/windows.old/users/other/documents/a.txt"],
      ["linux", "/c/users/other/documents/a.txt", wslAtRoot()],
    ];
    expect(others.map(([platform, key, context]) => probe(platform, key, context))).toEqual(
      others.map(() => expect.objectContaining({ ok: false, kind: "ask", area: "other-user" })),
    );
    // The person's own Windows profile under the configured drive root keeps its config ask.
    const ownAtRoot = wslAtRoot({ ownProfiles: [keys("linux", "/c/users/me")] });
    expect(probe("linux", "/c/users/me/appdata/roaming/x.json", ownAtRoot)).toMatchObject({
      area: "profile-config",
    });

    const readable: ReadonlyArray<readonly [HostPlatform, string, HostReadContext?]> = [
      ["linux", "/media/me/os/documents/a.txt"],
      ["linux", "/mnt/data/projects/a.txt"],
      ["darwin", "/volumes/backup/users/shared/a.txt"],
      ["win32", "c:/windows.old/users/public/a.txt"],
      ["linux", "/home/me/code/etc/shadow"],
      ["linux", "/c/users/me/documents/a.txt", ownAtRoot],
      // An old context without wslDriveRoot: only /mnt holds drives, so a native /c is an ordinary folder.
      ["linux", "/c/users/other/documents/a.txt"],
    ];
    expect(readable.map(([platform, key, context]) => probe(platform, key, context))).toEqual(
      readable.map(() => ({ ok: true })),
    );
  });

  it("a Windows short (8.3) name on a Windows or WSL drive asks, and only a grant naming it opens it", () => {
    const wsl = at("linux", "/home/me", { ownProfiles: [keys("linux", "/mnt/c/users/me")] });
    // Each path, and the profile folder above its short names.
    const shortPaths: ReadonlyArray<readonly [HostPlatform, string, string, HostReadContext?]> = [
      ["linux", "/mnt/c/users/me/aws~1/creden~1", "/mnt/c/users/me", wsl],
      [
        "linux",
        "/mnt/c/users/me/appdat~1/local/google/chrome/userda~1/default/logind~1",
        "/mnt/c/users/me",
        wsl,
      ],
      ["linux", "/c/users/me/aws~1/creden~1", "/c/users/me", wslAtRoot()],
      ["win32", "c:/users/me/aws~1/creden~1", "c:/users/me"],
    ];
    for (const [platform, key, profile, context] of shortPaths) {
      const got = probe(platform, key, context);
      expect(got).toMatchObject({ ok: false, kind: "ask", area: "short-name" });
      expect(got.ok || got.reason).toContain("short name");
      // Neither the reach map nor a grant above the short name opens it.
      const above = compareOf(platform, profile);
      expect(
        probe(platform, key, context, { ...NO_POLICY, reach: [above], granted: [above] }),
      ).toMatchObject({ kind: "ask", area: "short-name" });
    }
    // A grant that names the short-name folder opens below it, but not a further short name.
    const named: HostReadPolicy = { ...NO_POLICY, granted: ["/mnt/c/users/me/progra~1"] };
    expect(probe("linux", "/mnt/c/users/me/progra~1/notes.txt", wsl, named)).toEqual({ ok: true });
    expect(probe("linux", "/mnt/c/users/me/progra~1/x/creden~1", wsl, named)).toMatchObject({
      area: "short-name",
    });
    // The long forms stay secrets, and a secret wins over the short-name ask.
    expect(probe("linux", "/mnt/c/users/me/.aws/credentials", wsl)).toMatchObject({
      kind: "secret",
    });
    expect(probe("linux", "/mnt/c/users/me/.ssh/id_rs~1", wsl)).toMatchObject({ kind: "secret" });
    // Off Windows drives a ~ and a digit is just a name.
    expect(probe("linux", "/home/me/code/a~1.txt")).toEqual({ ok: true });
    expect(probe("linux", "/srv/backup~2/a")).toEqual({ ok: true });
  });

  it("the secret files, browser and app token stores and editor backups the lenses named are secrets", () => {
    const paths: ReadonlyArray<readonly [HostPlatform, string]> = [
      ["linux", "/home/me/code/app/.envrc"],
      ["linux", "/home/me/code/worker/.dev.vars"],
      ["linux", "/home/me/code/infra/terraform.tfstate"],
      ["linux", "/home/me/code/infra/terraform.tfstate.backup"],
      ["linux", "/home/me/code/infra/prod.tfvars"],
      ["linux", "/home/me/vpn/client.ovpn"],
      ["linux", "/home/me/keys/authkey_abc123.p8"],
      ["linux", "/home/me/site/.htpasswd"],
      ["linux", "/home/me/.mozilla/firefox/abc.default/sessionstore.jsonlz4"],
      ["linux", "/home/me/.mozilla/firefox/abc.default/sessionstore-backups/recovery.jsonlz4"],
      ["linux", "/home/me/.config/discord/local storage/leveldb/000005.ldb"],
      ["linux", "/home/me/.config/slack/local storage/leveldb/000003.log"],
      ["linux", "/home/me/.config/google-chrome/default/local storage/leveldb/000003.log"],
      // Wallet and password manager extensions (Phantom, Bitwarden, 1Password).
      [
        "win32",
        "c:/users/me/appdata/local/google/chrome/user data/default/local extension settings/bfnaelmomeimhlpmgjnjophhpkkoljpa/000003.log",
      ],
      [
        "linux",
        "/home/me/.config/google-chrome/default/local extension settings/nngceckbapebfimnlniiiahkandclblb",
      ],
      [
        "linux",
        "/home/me/.config/google-chrome/default/local extension settings/aeblfdkhhhdcdjpifhhbdiojplfjncoa",
      ],
      // Editor backups of a secret: Vim swap of a name without a dot, Emacs autosave and numbered backup, the rest.
      ["linux", "/home/me/proj/.id_ed25519.swp"],
      ["linux", "/home/me/proj/.rclone.conf.swp"],
      ["linux", "/home/me/proj/.wallet.dat.swo"],
      ["linux", "/home/me/proj/#.netrc#"],
      ["linux", "/home/me/proj/#id_rsa#"],
      ["linux", "/home/me/backup/id_rsa.~1~"],
      ["linux", "/home/me/proj/.env.orig"],
      ["linux", "/home/me/proj/prod.tfvars.bak"],
      ["linux", "/home/me/proj/terraform.tfstate~"],
    ];
    const opened = paths
      .map(
        ([platform, key]) =>
          [key, probe(platform, key, ctx(platform), everything(platform))] as const,
      )
      .filter(([, got]) => got.ok || got.kind !== "secret")
      .map(([key]) => key);
    expect(opened).toEqual([]);
    // Near misses: Terraform code, an ordinary file's swap or autosave.
    for (const key of [
      "/home/me/code/infra/main.tf",
      "/home/me/proj/.notes.txt.swp",
      "/home/me/proj/#notes.md#",
    ]) {
      expect(probe("linux", key)).toEqual({ ok: true });
    }
  });

  it("a context with no home or a bad profile entry refuses as policy, never a TypeError", () => {
    const home = keys("linux", "/home/me");
    const bad: unknown[] = [
      { platform: "linux" },
      { platform: "linux", home: undefined },
      { platform: "linux", home: "" },
      { platform: "linux", home, ownProfiles: [undefined] },
      { platform: "linux", home, ownProfiles: [""] },
      { platform: "linux", home, ownProfiles: [5] },
      { platform: "linux", home, ownProfiles: new Array(1) },
      { platform: "linux", home, accountHomes: [undefined] },
      { platform: "linux", home, accountHomes: [""] },
      { platform: "linux", home, accountHomes: [{}] },
      { platform: "linux", home, accountHomes: new Array(2) },
      { platform: "linux", home, wslDriveRoot: "" },
      { platform: "linux", home, wslDriveRoot: keys("linux", "mnt") },
      { platform: "linux", home, wslDriveRoot: null },
    ];
    for (const shape of bad) {
      const context = shape as HostReadContext;
      for (const key of ["/home/me/documents/a.txt", "/home/other/a.txt"]) {
        const path = keys("linux", key);
        expect(() => decide({ op: "read", path }, NO_POLICY, context)).not.toThrow();
        expect(decideTwice({ op: "read", path }, NO_POLICY, context)).toMatchObject({
          ok: false,
          kind: "policy",
        });
        expect(isSecretPath(path, NO_POLICY, context)).toBe(true);
        expect(matchesSecretPattern(".env", path, context)).toBe(true);
      }
    }
  });

  it("decides reads and listings only: any other op refuses as policy", () => {
    const path = keys("linux", "/home/me/code/a.txt");
    for (const op of ["write", "delete", undefined, null, "READ", ""]) {
      const request = { op, path } as unknown as Parameters<typeof decide>[0];
      expect(decideTwice(request, everything("linux"), ctx("linux"))).toMatchObject({
        ok: false,
        kind: "policy",
      });
    }
    expect(
      decide(undefined as unknown as Parameters<typeof decide>[0], NO_POLICY, ctx("linux")),
    ).toMatchObject({ kind: "policy" });
    expect(decideTwice({ op: "read", path }, NO_POLICY, ctx("linux"))).toEqual({ ok: true });
    expect(decideTwice({ op: "list", path }, NO_POLICY, ctx("linux"))).toEqual({ ok: true });
  });

  it("service accounts' homes in system folders are not other users' profiles; people's homes still are", () => {
    const linux = at("linux", "/home/me", {
      accountHomes: [
        "/usr/sbin",
        "/bin",
        "/var/www",
        "/var/spool/lpd",
        "/var/lib/postgresql",
        "/nonexistent",
        "/dev/null",
        "/var/home/bob",
        "/srv/backup",
        "/opt/svc",
      ].map((home) => keys("linux", home)),
    });
    for (const key of [
      "/usr/sbin/sshd",
      "/bin/ls",
      "/var/www/html/index.html",
      "/var/spool/lpd/queue",
      "/var/lib/postgresql/readme",
    ]) {
      expect(probe("linux", key, linux)).toEqual({ ok: true });
    }
    for (const key of ["/var/home/bob/a.txt", "/srv/backup/a.txt", "/opt/svc/a.txt"]) {
      expect(probe("linux", key, linux)).toMatchObject({ kind: "ask", area: "other-user" });
    }
    const mac = at("darwin", "/users/me", {
      accountHomes: ["/private/var/empty", "/library/teamsserver", "/private/var/root"].map((h) =>
        keys("darwin", h),
      ),
    });
    expect(probe("darwin", "/private/var/empty/x", mac)).toEqual({ ok: true });
    expect(probe("darwin", "/library/teamsserver/x", mac)).toEqual({ ok: true });
    expect(probe("darwin", "/private/var/root/x", mac)).toMatchObject({ area: "other-user" });
  });
});
