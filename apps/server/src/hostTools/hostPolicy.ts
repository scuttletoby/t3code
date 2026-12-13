// Fork only (host tools, docs/fork/host-tools.md §4.1-§4.3): `decide` for reads, pure, on `resolveHostPath` keys.
// Secrets are a hard refusal; profile config and other users' profiles need the ask. The reader re-checks the opened
// handle against the current policy. Fail closed: a malformed policy, context or path keys refuse with `kind: "policy"`
// (the settings load runs `hostReadPolicyProblem` first, for a clear error there).
import { foldName, type HostPathKeys, type HostPlatform, secretFold } from "./hostPath.ts";

/** The two keys of a path `resolveHostPath` resolved (its `ok: true` result fits). */
export type { HostPathKeys };

export type HostReadOp = "read" | "list";

export interface HostReadPolicy {
  /** Reach-map roots, each resolved with `resolveHostPath`; their `compareKey`s. */
  readonly reach: ReadonlyArray<string>;
  /** Areas the owner opened through the ask, resolved the same way; their `compareKey`s. */
  readonly granted: ReadonlyArray<string>;
  /** Secret patterns the policy adds to the built-in ones. */
  readonly extraSecretPatterns: ReadonlyArray<string>;
}

export interface HostReadContext {
  readonly platform: HostPlatform;
  /** The person's home (profile) folder, resolved with `resolveHostPath`. */
  readonly home: HostPathKeys;
  /**
   * Other folders that are the person's own profile, resolved the same way (WSL: their Windows profile under
   * `/mnt/<drive>/Users`). Its config areas still need the ask; without it every WSL Windows profile is another user's.
   */
  readonly ownProfiles?: ReadonlyArray<HostPathKeys>;
  /**
   * Every account's home the platform lists (getpwall on Linux and macOS, the ProfileList on Windows), resolved. Each
   * one that is not the person's own is another user's profile, on top of the folders found by name. A home in a system
   * folder is a service account's, not a person's, and is skipped (Linux and macOS, see `isServiceHome`).
   */
  readonly accountHomes?: ReadonlyArray<HostPathKeys>;
  /**
   * WSL: the folder Windows drives are mounted in (`wsl.conf` `[automount] root`), resolved. `/mnt` always counts too,
   * so only a different root needs passing (`/` makes `/c/...` drive C).
   */
  readonly wslDriveRoot?: HostPathKeys;
  /**
   * T3's own folders and files on this computer, resolved (its signing key, sessions, settings and this policy). Never
   * read or listed, whatever `reach` and `granted` say; `hostReadSetup` always gives them.
   */
  readonly t3Paths?: ReadonlyArray<HostPathKeys>;
}

export type HostAskArea = "profile-config" | "other-user" | "unclear-name" | "short-name";

export type HostReadDecision =
  | { readonly ok: true }
  | {
      readonly ok: false;
      readonly kind: "secret";
      readonly pattern: string;
      readonly reason: string;
    }
  | {
      readonly ok: false;
      readonly kind: "ask";
      readonly area: HostAskArea;
      readonly reason: string;
    }
  | { readonly ok: false; readonly kind: "policy"; readonly reason: string };

/**
 * The built-in sensitive set, one OS-neutral list (§4.1, §4.3 rule 2). Each entry has a hand-written fixture in
 * hostPolicy.test.ts, so weakening or dropping a pattern turns a test red. Over-matching is the safe direction.
 */
export const BUILT_IN_SECRET_PATTERNS: ReadonlyArray<string> = [
  // Secret files by name.
  ".env",
  ".env.*",
  ".envrc",
  ".dev.vars",
  "*.pem",
  "*.key",
  "*.p12",
  "*.pfx",
  "*.jks",
  "*.keystore",
  "*.keytab",
  "*.keychain",
  "*.keychain-db",
  "*.p8",
  "*.ovpn",
  "*.tfstate",
  "*.tfstate.*",
  "*.tfvars",
  "*.tfvars.json",
  "*.ppk",
  "*.kdbx",
  "*.kdb",
  "id_rsa*",
  "id_dsa*",
  "id_ecdsa*",
  "id_ed25519*",
  ".htpasswd",
  ".netrc",
  "_netrc",
  ".pgpass",
  "pgpass.conf",
  ".my.cnf",
  ".mylogin.cnf",
  ".git-credentials",
  ".npmrc",
  ".yarnrc",
  ".yarnrc.yml",
  ".pypirc",
  "pip.conf",
  "pip.ini",
  ".vault-token",
  ".terraformrc",
  "terraform.rc",
  ".s3cfg",
  ".boto",
  ".databrickscfg",
  "rclone.conf",
  "ngrok.yml",
  "wpa_supplicant.conf",
  "chap-secrets",
  "pap-secrets",
  "unattend.xml",
  "autounattend.xml",
  "sysprep.inf",
  "ntds.dit",
  "ssh_host_*_key",
  // Crypto wallets.
  "wallet.dat",
  "*.wallet",
  ".electrum",
  "Electrum/wallets",
  ".ethereum/keystore",
  "Ethereum/keystore",
  ".bitcoin/wallets",
  "Bitcoin/wallets",
  ".config/solana/id.json",
  // Chromium-family extension storage, every extension: wallets (MetaMask, Phantom) and password managers
  // (Bitwarden, 1Password) keep their vaults there, under ids that differ per browser store.
  "Local Extension Settings",
  // Key, credential and token folders and files of CLIs, package managers and agents.
  ".ssh",
  ".gnupg",
  ".password-store",
  ".pki/nssdb",
  ".aws",
  ".azure",
  ".oci",
  ".kube",
  ".fly",
  ".op",
  ".config/op",
  "Bitwarden CLI",
  "Bitwarden/data.json",
  ".docker/config.json",
  "containers/auth.json",
  ".config/gcloud",
  "AppData/Roaming/gcloud",
  ".config/gh",
  "AppData/Roaming/GitHub CLI",
  ".config/hub",
  "glab-cli/config.yml",
  ".config/git/credentials",
  ".config/github-copilot",
  "AppData/Local/github-copilot",
  ".config/configstore",
  "sops/age/keys.txt",
  "doctl/config.yaml",
  "hcloud/cli.toml",
  "credentials.tfrc.json",
  ".cargo/credentials",
  ".cargo/credentials.toml",
  ".gem/credentials",
  ".m2/settings.xml",
  ".m2/settings-security.xml",
  ".gradle/gradle.properties",
  "composer/auth.json",
  ".composer/auth.json",
  "NuGet/NuGet.Config",
  ".claude/.credentials.json",
  ".codex/auth.json",
  ".gemini/oauth_creds.json",
  "opencode/auth.json",
  // Browser login, card and cookie stores (Chromium family, Firefox).
  "Login Data",
  "Login Data For Account",
  "Web Data",
  "Cookies",
  "Local State",
  "logins.json",
  "logins-backup.json",
  "key3.db",
  "key4.db",
  "cookies.sqlite",
  "signons.sqlite",
  // Firefox session cookies, and Chromium and Electron page storage (Discord and Slack tokens).
  "sessionstore.jsonlz4",
  "sessionstore-backups",
  "Local Storage/leveldb",
  // OS keychains and credential managers.
  "Library/Keychains",
  "Library/Cookies",
  "Microsoft/Credentials",
  "Microsoft/Crypto",
  "Microsoft/Protect",
  "Microsoft/Vault",
  ".local/share/keyrings",
  ".local/share/kwalletd",
  // System secrets (the OS denies them already; refused here too). A leading `/` matches at every volume root
  // (`volumeRoots`: a second disk, a mounted volume, WSL drives, `Windows.old`). macOS keys are matched in both their
  // /etc and /private/etc forms (the path layer gives the /private form), so one row covers both. The Windows hive and
  // setup rows match at any depth: a copy of a Windows tree anywhere (`D:/Backup/Windows/...`) holds the same hashes.
  "/etc/shadow",
  "/etc/shadow-",
  "/etc/gshadow",
  "/etc/gshadow-",
  "/etc/ssh/ssh_host_*",
  "/etc/ssl/private",
  "/etc/wireguard",
  "/etc/NetworkManager/system-connections",
  "/etc/master.passwd",
  "/private/etc/master.passwd",
  "/private/var/db/dslocal/nodes/Default/users",
  "/private/var/db/SystemKey",
  "/ProgramData/ssh/ssh_host_*",
  "Windows/Panther",
  "Windows/System32/config/SAM",
  "Windows/System32/config/SAM.*",
  "Windows/System32/config/SECURITY",
  "Windows/System32/config/SECURITY.*",
  "Windows/System32/config/SYSTEM",
  "Windows/System32/config/SYSTEM.*",
  "Windows/System32/config/RegBack",
  "Windows/repair/SAM",
  "Windows/repair/SECURITY",
  "Windows/repair/SYSTEM",
];

type Anchor = "root" | "home" | "any";
const STAR = Symbol("*");
const ONE = Symbol("?");
/** One name of a pattern: code points (folded literals) and the two wildcards. */
type Glob = ReadonlyArray<string | typeof STAR | typeof ONE>;
interface Segment {
  /** A name with no wildcard, compared whole; `null` when it has one. */
  readonly literal: string | null;
  readonly glob: Glob;
}
interface CompiledPattern {
  readonly source: string;
  readonly anchor: Anchor;
  /** `null` is `**`. */
  readonly segments: ReadonlyArray<Segment | null>;
}

const badName = (n: string) => n === "" || n === "." || n === ".." || n === "~";

/**
 * One pattern, or why not. `/` separates; `*` any run inside a name, `?` one character, `**` any names. A leading `/`
 * anchors at every volume root, `~/` at the home, else any depth. Literals fold with `secretFold` (they match the
 * over-folded `secretKey`); a name that is no name once folded (`／`, `．．`, only invisible) or a drive is refused.
 */
export function compileSecretPattern(
  source: string,
): CompiledPattern | { readonly reason: string } {
  if (typeof source !== "string") return { reason: "a pattern is not text" };
  if (source.length === 0 || source.length > 1024)
    return { reason: "a pattern is empty or too long" };
  const shown = JSON.stringify(source);
  if (source.includes("\0") || source.includes("\\")) {
    return { reason: `pattern ${shown}: use "/" as the only separator, no NUL` };
  }
  if (/^[A-Za-z]:/.test(source)) {
    return {
      reason: `pattern ${shown}: no drive letter; a leading "/" matches the root of every drive`,
    };
  }
  const anchor: Anchor = source.startsWith("/") ? "root" : source.startsWith("~/") ? "home" : "any";
  const body = anchor === "root" ? source.slice(1) : anchor === "home" ? source.slice(2) : source;
  const names = body.split("/");
  if (names.some(badName)) {
    return { reason: `pattern ${shown}: an empty, ".", ".." or "~" name` };
  }
  if (names.every((n) => n === "**")) return { reason: `pattern ${shown} names nothing` };
  const segments: Array<Segment | null> = [];
  for (const name of names) {
    if (name === "**") {
      segments.push(null);
      continue;
    }
    const glob: Glob = name
      .split(/([*?])/)
      .flatMap((token): Glob =>
        token === "*" ? [STAR] : token === "?" ? [ONE] : [...secretFold(token)],
      );
    const shape = glob.map((t) => (t === STAR ? "*" : t === ONE ? "?" : t)).join("");
    if (badName(shape) || shape.includes("/") || shape.includes("\\")) {
      return {
        reason: `pattern ${shown}: the name ${JSON.stringify(name)} is not a name once folded`,
      };
    }
    const literal = glob.every((t) => typeof t === "string") ? glob.join("") : null;
    segments.push({ literal, glob });
  }
  return { source, anchor, segments };
}

/**
 * Whether one name (its code points) matches a glob. Greedy with one remembered `*`, so at most names × glob steps
 * however many `*` the pattern has (a regex for `*a*a*a*a*b` backtracks polynomially in the stars).
 */
function globMatch(glob: Glob, name: ReadonlyArray<string>): boolean {
  let g = 0;
  let n = 0;
  let star = -1;
  let mark = 0;
  while (n < name.length) {
    const token = glob[g];
    if (token === ONE || (token !== undefined && token !== STAR && token === name[n])) {
      g += 1;
      n += 1;
    } else if (token === STAR) {
      star = g;
      g += 1;
      mark = n;
    } else if (star >= 0) {
      g = star + 1;
      mark += 1;
      n = mark;
    } else {
      return false;
    }
  }
  while (glob[g] === STAR) g += 1;
  return g === glob.length;
}

/** A key's volume root (`/`, or a Windows drive such as `c:/`) and its names. */
function splitKey(key: string): { readonly root: string; readonly names: ReadonlyArray<string> } {
  const drive = /^[^/]*:\//.exec(key);
  const root = drive ? drive[0] : "/";
  const rest = key.slice(root.length);
  return { root, names: rest === "" ? [] : rest.split("/") };
}

/**
 * Whether a key is absolute and well formed for the platform: `/...` (Windows `X:/...`), `/` as the only separator on
 * Windows, no empty, `.` or `..` names, no NUL. An empty or relative root would cover every path (`isUnder(k, "")`).
 */
function isAbsoluteKey(key: unknown, platform: HostPlatform): key is string {
  if (typeof key !== "string" || key.includes("\0")) return false;
  const root =
    platform === "win32" ? /^[A-Za-z]:\//.exec(key)?.[0] : key.startsWith("/") ? "/" : undefined;
  if (root === undefined) return false;
  const rest = key.slice(root.length);
  if (rest === "") return true;
  if (platform === "win32" && rest.includes("\\")) return false;
  return rest.split("/").every((n) => n !== "" && n !== "." && n !== "..");
}

/**
 * Why a pair of keys did not come from `resolveHostPath`, or `null`: `compareKey` absolute and well formed,
 * `secretKey` on the matching root (Windows: lower-case drive) with every name already folded. A `secretKey` name may
 * be empty or hold `\` (a name of invisible characters, a full-width `＼`); `askArea` treats those as unclear.
 */
function keysProblem(keys: unknown, platform: HostPlatform): string | null {
  if (typeof keys !== "object" || keys === null) return "it has no keys";
  const { compareKey, secretKey } = keys as HostPathKeys;
  if (!isAbsoluteKey(compareKey, platform)) return "its compareKey is not an absolute path";
  if (typeof secretKey !== "string" || secretKey.includes("\0")) return "its secretKey is not text";
  const root =
    platform === "win32"
      ? /^[a-z]:\//.exec(secretKey)?.[0]
      : secretKey.startsWith("/")
        ? "/"
        : undefined;
  if (root === undefined) return "its secretKey is not an absolute path";
  if (root.toLowerCase() !== splitKey(compareKey).root.toLowerCase())
    return "its keys name other volumes";
  const rest = secretKey.slice(root.length);
  if (rest !== "" && !rest.split("/").every((n) => secretFold(n) === n)) {
    return "its secretKey is not folded";
  }
  return null;
}

/** Whether `key` is `root` or inside it (whole names only). */
function isUnder(key: string, root: string): boolean {
  if (key === root) return true;
  return key.startsWith(root.endsWith("/") ? root : `${root}/`);
}

/** Whether `names` starts with `head` (names already folded alike). */
const startsWith = (names: ReadonlyArray<string>, head: ReadonlyArray<string>) =>
  head.length <= names.length && head.every((h, i) => names[i] === h);

// SQLite and editor companions of a file hold the same data while it is open or after a save (`Cookies-journal`,
// `cookies.sqlite-wal`, `key4.db.bak`, Emacs `id_rsa.~1~`), so a name also counts with one or more of these endings
// taken off.
const SIDECAR =
  /(?:-wal|-shm|-journal|-backup|\.bak|\.backup|\.old|\.orig|\.tmp|\.save|\.sw[nop]|\.~\d+~|~)$/;
/**
 * A name and its forms without companion endings, each as code points. Also Emacs autosave `#name#`, and Vim's swap
 * `.name.swp` of a name without a leading dot (`.id_ed25519.swp` is `id_ed25519`'s).
 */
function nameForms(name: string): ReadonlyArray<ReadonlyArray<string>> {
  const forms = [[...name]];
  const add = (form: string) => {
    if (form !== "") forms.push([...form]);
  };
  let rest = name;
  if (rest.length > 2 && rest.startsWith("#") && rest.endsWith("#")) {
    rest = rest.slice(1, -1);
    add(rest);
  }
  for (let i = 0; i < 4 && SIDECAR.test(rest); i++) {
    const swap = /\.sw[nop]$/.test(rest);
    rest = rest.replace(SIDECAR, "");
    add(rest);
    if (swap && rest.startsWith(".")) add(rest.slice(1));
  }
  return forms;
}

/**
 * Whether the pattern matches the path or any folder above it: some run of the path's names, starting where the
 * anchor says, matches the pattern's names. One pass over the names, so a long path stays cheap.
 */
function matches(
  pattern: CompiledPattern,
  names: ReadonlyArray<string>,
  forms: ReadonlyArray<ReadonlyArray<ReadonlyArray<string>>>,
  homeNames: ReadonlyArray<string> | null,
) {
  let at: boolean[] = names.map(() => false).concat(false);
  if (pattern.anchor === "any") at = at.map((_, i) => i < names.length);
  else if (pattern.anchor === "root") at[0] = true;
  else {
    if (homeNames === null || !startsWith(names, homeNames)) return false;
    at[homeNames.length] = true;
  }
  for (const segment of pattern.segments) {
    const next = at.map(() => false);
    if (segment === null) {
      const first = at.indexOf(true);
      if (first < 0) return false;
      for (let i = first; i < next.length; i++) next[i] = true;
    } else {
      let any = false;
      for (let i = 0; i < names.length; i++) {
        if (!at[i]) continue;
        const hit = forms[i]!.some((form) =>
          segment.literal !== null
            ? form.join("") === segment.literal
            : globMatch(segment.glob, form),
        );
        if (hit) {
          next[i + 1] = true;
          any = true;
        }
      }
      if (!any) return false;
    }
    at = next;
  }
  return at.includes(true);
}

type Compiled =
  | { readonly ok: true; readonly patterns: ReadonlyArray<CompiledPattern> }
  | { readonly ok: false; readonly reason: string };

const BUILT_IN = BUILT_IN_SECRET_PATTERNS.map((source) => {
  const compiled = compileSecretPattern(source);
  if ("reason" in compiled) throw new Error(`hostPolicy: built-in ${compiled.reason}`);
  return compiled;
});

// Compiled once per pattern list. The entry keeps a copy of the sources and is used only while the list still holds
// them, so a list changed in place is compiled anew (never an old, wider answer).
const compiledCache = new WeakMap<object, { sources: string[]; compiled: Compiled }>();

function compilePatterns(extra: unknown): Compiled {
  if (!Array.isArray(extra)) {
    return { ok: false, reason: "the policy has no list of secret patterns" };
  }
  const cached = compiledCache.get(extra);
  if (
    cached !== undefined &&
    cached.sources.length === extra.length &&
    cached.sources.every((source, i) => source === extra[i])
  ) {
    return cached.compiled;
  }
  const sources: unknown[] = Array.from(extra);
  const patterns = [...BUILT_IN];
  let compiled: Compiled | undefined;
  for (const source of sources) {
    const one = compileSecretPattern(source as string);
    if ("reason" in one) {
      compiled = { ok: false, reason: one.reason };
      break;
    }
    patterns.push(one);
  }
  compiled ??= { ok: true, patterns };
  if (sources.every((s) => typeof s === "string")) {
    compiledCache.set(extra, { sources: sources as string[], compiled });
  }
  return compiled;
}

const isDrive = (name: string | undefined) => name !== undefined && /^[a-z]$/.test(name);

/** The OS whose layout a volume has; `any` when it cannot be told (a mounted disk), so every OS's rules apply. */
type VolumeStyle = HostPlatform | "any";
interface VolumeRoot {
  /** How many of the key's names come before the volume's root. */
  readonly at: number;
  readonly style: VolumeStyle;
}
const ANY_STYLE: ReadonlyArray<HostPlatform> = ["win32", "darwin", "linux"];
const stylesOf = (style: VolumeStyle) => (style === "any" ? ANY_STYLE : [style]);
const WINDOWS_COPY = /^(?:windows\.old(?:\.\d+)?|\$windows\.~bt|\$windows\.~ws)$/;

/**
 * Every volume root a path is on: its own, Linux `/media/[<user>/]<x>`, `/run/media/[<user>/]<x>`, `/mnt/<x>[/<y>]`
 * (WSL `/mnt/<drive>` and `<wslDriveRoot>/<drive>` are Windows), macOS `/Volumes/<x>`, and a Windows copy right under
 * one (`Windows.old`, `$WINDOWS.~BT`, `$WINDOWS.~WS`). A mounted volume's OS is unknown (`any`): every OS's secrets and
 * profile folders apply there, so an unknown layout asks or refuses, never reads ok. Each candidate only over-matches.
 */
function volumeRoots(names: ReadonlyArray<string>, context: HostReadContext): VolumeRoot[] {
  const { platform } = context;
  const roots: VolumeRoot[] = [{ at: 0, style: platform }];
  const add = (at: number, style: VolumeStyle) => {
    if (at <= names.length) roots.push({ at, style });
  };
  const [top, second] = names;
  if (platform === "linux") {
    if (top === "media") [2, 3].forEach((at) => add(at, "any"));
    if (top === "run" && second === "media") [3, 4].forEach((at) => add(at, "any"));
    if (top === "mnt" && isDrive(second)) add(2, "win32");
    else if (top === "mnt") [2, 3].forEach((at) => add(at, "any"));
    if (context.wslDriveRoot !== undefined) {
      const wsl = splitKey(context.wslDriveRoot.secretKey).names;
      if (startsWith(names, wsl) && isDrive(names[wsl.length])) add(wsl.length + 1, "win32");
    }
  }
  if (platform === "darwin" && top === "volumes") add(2, "any");
  // Copies right under the roots found so far, not under another copy (a bounded number of roots).
  const found = roots.length;
  for (let i = 0; i < found; i++) {
    const { at } = roots[i]!;
    if (WINDOWS_COPY.test(names[at] ?? "")) add(at + 1, "win32");
  }
  return roots;
}

const PRIVATE_TOP = /^(etc|var|tmp)$/;
/**
 * The forms of one volume's names that root-anchored secret patterns are matched against: the names, and the other
 * macOS form (`/etc`, `/var` and `/tmp` are `/private/etc`, `/private/var` and `/private/tmp`; the path layer gives
 * the `/private` form and a pattern may name either). On a volume of unknown OS the macOS forms count too.
 */
function rootForms(names: ReadonlyArray<string>, style: VolumeStyle) {
  const forms = [names];
  if (style !== "darwin" && style !== "any") return forms;
  if (names[0] === "private" && PRIVATE_TOP.test(names[1] ?? "")) forms.push(names.slice(1));
  else if (PRIVATE_TOP.test(names[0] ?? "")) forms.push(["private", ...names]);
  return forms;
}

/** A `secretKey`'s names for secret matching (Windows: a `\` a fold made splits too, which only over-matches). */
function secretNames(key: string, platform: HostPlatform) {
  const { root, names } = splitKey(key);
  return { root, names: platform === "win32" ? names.flatMap((n) => n.split("\\")) : names };
}

/** What a refusal names for a path in `t3Paths`: no pattern covers those folders, their place does. */
const T3_FOLDER = "T3's own folder";

/** The first secret pattern (built-in, then the policy's) that covers the path, T3's own folders first, or `null`. */
function secretMatch(
  path: HostPathKeys,
  patterns: ReadonlyArray<CompiledPattern>,
  context: HostReadContext,
): string | null {
  // Either key: `secretKey` also takes the folder's look-alike spellings, which only over-matches.
  const inT3 = (context.t3Paths ?? []).some(
    (t3) => isUnder(path.compareKey, t3.compareKey) || isUnder(path.secretKey, t3.secretKey),
  );
  if (inT3) return T3_FOLDER;
  const { root, names } = secretNames(path.secretKey, context.platform);
  const homeSplit = splitKey(context.home.secretKey);
  const homeNames = homeSplit.root === root ? homeSplit.names : null;
  // The whole key against every pattern (a `~/` one only here), then each volume's forms against the patterns.
  const whole = patterns.find((p) => matches(p, names, names.map(nameForms), homeNames));
  if (whole !== undefined) return whole.source;
  for (const { at, style } of volumeRoots(names, context)) {
    const volumeForms = rootForms(names.slice(at), style);
    for (const form of at === 0 ? volumeForms.slice(1) : volumeForms) {
      const forms = form.map(nameForms);
      const hit = patterns.find((p) => matches(p, form, forms, null));
      if (hit !== undefined) return hit.source;
    }
  }
  return null;
}

/**
 * Whether one pattern covers the path; for tests and tooling (the fixture test checks each built-in on its own with
 * this), never a reader's check, which is `isSecretPath`. A malformed pattern or key counts as covering (fail closed).
 */
export function matchesSecretPattern(
  source: string,
  path: HostPathKeys,
  context: HostReadContext,
): boolean {
  const compiled = compileSecretPattern(source);
  if ("reason" in compiled || contextProblem(context) !== null) return true;
  if (keysProblem(path, context.platform) !== null) return true;
  return secretMatch(path, [compiled], context) !== null;
}

/**
 * Why the context cannot be used, or `null` (fail closed: an empty home would make every path the person's own). Every
 * folder in it is checked, a missing home or a hole or `undefined` in a list included (never a TypeError later).
 */
function contextProblem(context: HostReadContext): string | null {
  if (typeof context !== "object" || context === null) return "there is no context";
  const { platform } = context;
  if (platform !== "win32" && platform !== "darwin" && platform !== "linux") {
    return "the platform is unknown";
  }
  const { home, ownProfiles = [], accountHomes = [], wslDriveRoot, t3Paths = [] } = context;
  const lists: unknown[] = [
    [home],
    ownProfiles,
    accountHomes,
    t3Paths,
    wslDriveRoot === undefined ? [] : [wslDriveRoot],
  ];
  if (!lists.every((list) => Array.isArray(list))) return "a profile list is not a list";
  for (const list of lists as unknown[][]) {
    for (let i = 0; i < list.length; i++) {
      if (keysProblem(list[i], platform) !== null) {
        return "a profile folder's keys are not from resolveHostPath";
      }
    }
  }
  return null;
}

/**
 * Why a read policy cannot be used, or `null`: the check the settings load runs (a clear error there), and `decide`
 * again on every call (fail closed). Every list must be there; roots absolute, well formed `compareKey`s for this
 * platform (`""`, `C:` or a relative root is refused, never read as covering everything); every pattern compiles.
 */
export function hostReadPolicyProblem(policy: unknown, platform: HostPlatform): string | null {
  if (typeof policy !== "object" || policy === null) return "there is no policy";
  const fields = policy as Record<string, unknown>;
  for (const field of ["reach", "granted"] as const) {
    const roots = fields[field];
    if (!Array.isArray(roots)) return `the policy has no ${field} list`;
    for (let i = 0; i < roots.length; i++) {
      const root: unknown = roots[i];
      if (!isAbsoluteKey(root, platform)) {
        return `the ${field} root ${JSON.stringify(root) ?? String(root)} is not an absolute path on this computer`;
      }
    }
  }
  const compiled = compilePatterns(fields.extraSecretPatterns);
  return compiled.ok ? null : `its secret patterns: ${compiled.reason}`;
}

/**
 * For the reader's folder listings (1.4): whether one path is in the sensitive set. A policy with a bad or missing
 * pattern list, an unusable context or keys not from `resolveHostPath` count as secret (fail closed).
 */
export function isSecretPath(
  path: HostPathKeys,
  policy: Pick<HostReadPolicy, "extraSecretPatterns">,
  context: HostReadContext,
): boolean {
  const compiled = compilePatterns(
    typeof policy === "object" && policy !== null ? policy.extraSecretPatterns : undefined,
  );
  if (!compiled.ok || contextProblem(context) !== null) return true;
  if (keysProblem(path, context.platform) !== null) return true;
  return secretMatch(path, compiled.patterns, context) !== null;
}

// Shared profile folders that are no person's own, as the OS names them. Matched on `compareKey` (exact): an exemption
// must never over-match (`Ｐｕｂｌｉｃ` and `ſhared` fold onto them in `secretKey`, but are other folders).
const SHARED_PROFILES: Record<HostPlatform, ReadonlyArray<string>> = {
  win32: ["Public", "Default", "Default User", "All Users"],
  darwin: ["Shared"],
  linux: [],
};
// Folders whose every child is a profile (folded names after the volume root). Windows: on any drive.
const PROFILE_PARENTS: Record<HostPlatform, ReadonlyArray<ReadonlyArray<string>>> = {
  win32: [["users"]],
  darwin: [["users"]],
  // `/var/home` is the real home on Fedora Atomic and Silverblue (`/home` links to it).
  linux: [["home"], ["var", "home"]],
};
// Folders that are one other account's whole profile.
const SINGLE_PROFILES: Record<HostPlatform, ReadonlyArray<ReadonlyArray<string>>> = {
  win32: [
    ["windows", "system32", "config", "systemprofile"],
    ["windows", "serviceprofiles"],
  ],
  darwin: [
    ["private", "var", "root"],
    ["var", "root"],
  ],
  linux: [["root"]],
};

/**
 * Whether the `compareKey` name is one of the shared profile folders of the volume's OS (any OS's on a volume of
 * unknown OS); exact, in ASCII case where the volume ignores it.
 */
function isShared(name: string | undefined, platform: HostPlatform, style: VolumeStyle) {
  if (name === undefined) return false;
  return stylesOf(style).some((os) =>
    SHARED_PROFILES[os].some((s) =>
      os === "linux"
        ? name === s
        : [s, s.toLowerCase(), s.toUpperCase(), foldName(s, platform)].includes(name),
    ),
  );
}

/**
 * The depths (name counts) of every other-user profile the path is in, found by its `secretKey` names (over-matches,
 * which only asks more) with the shared folders exempt by `compareKey` (exact).
 */
function otherProfileDepths(
  sNames: ReadonlyArray<string>,
  cNames: ReadonlyArray<string>,
  root: string,
  context: HostReadContext,
  own: ReadonlyArray<HostPathKeys>,
): number[] {
  const { platform } = context;
  const depths: number[] = [];
  const parent = (head: ReadonlyArray<string>, offset: number, style: VolumeStyle) => {
    const at = offset + head.length;
    if (sNames.length > at && startsWith(sNames.slice(offset), head)) {
      if (!isShared(cNames[at], platform, style)) depths.push(at + 1);
    }
  };
  const single = (head: ReadonlyArray<string>, offset: number) => {
    if (startsWith(sNames.slice(offset), head)) depths.push(offset + head.length);
  };
  // The profile folders of each volume the path is on, by that volume's OS (every OS's when it is unknown).
  for (const { at, style } of volumeRoots(sNames, context)) {
    for (const os of stylesOf(style)) {
      for (const head of PROFILE_PARENTS[os]) parent(head, at, style);
      for (const head of SINGLE_PROFILES[os]) single(head, at);
    }
  }
  // The home's own parent folder holds the other profiles too (`D:/Profiles/<x>`, `/export/home/<x>`), unless the
  // home sits right at a volume root.
  const home = splitKey(context.home.secretKey);
  if (home.root === root && home.names.length >= 2) {
    parent(home.names.slice(0, -1), 0, platform);
  }
  // Listed account homes, except a service account's and one that holds a profile of the person's own (an account
  // whose home is `/` or `/home`; matched on `compareKey`, exact).
  for (const account of context.accountHomes ?? []) {
    const a = splitKey(account.secretKey);
    if (a.root !== root || a.names.length === 0) continue;
    if (platform !== "win32" && isServiceHome(a.names)) continue;
    if (own.some((o) => isUnder(o.compareKey, account.compareKey))) continue;
    single(a.names, 0);
  }
  return depths;
}

const SYSTEM_TOPS = new Set(
  "usr bin sbin lib lib32 lib64 libx32 etc dev proc sys run boot nonexistent library system".split(
    " ",
  ),
);
/**
 * Linux and macOS: whether a listed account home (folded names) is a service account's, not a person's: one in a
 * system folder (`/usr/sbin`, `/bin`, `/var/www`, `/var/spool/lpd`, `/var/empty`, `/nonexistent`, `/dev/null`,
 * `/Library/...`), so reading `/usr/sbin/sshd` does not ask. `/var/home/<x>` (Fedora Atomic homes) and root's
 * `/var/root` stay accounts; any other home (`/srv/x`, `/opt/x`) does too.
 */
function isServiceHome(names: ReadonlyArray<string>): boolean {
  const [top, second, third] = names;
  if (top === "var") return second !== "home" && second !== "root";
  if (top === "private") return !(second === "var" && (third === "root" || third === "home"));
  return SYSTEM_TOPS.has(top ?? "");
}

// Names directly in a profile that hold its config and app data (besides every dot name). Windows: the profile's
// registry hive (`NTUSER.DAT` and its logs and backups). Linux `snap/<app>` is each snap's own home.
const PROFILE_CONFIG: Record<HostPlatform, (name: string) => boolean> = {
  win32: (n) => n === "appdata" || n.startsWith("ntuser."),
  darwin: (n) => n === "library",
  linux: (n) => n === "snap",
};

/**
 * The ask-list area a path is in (§4.2 rows "profile config and app-data", "other users' data"), or `null`. The
 * person's own profiles are found by `compareKey` (exact: `/home/Me`, `C:/Users/weiß` or `/Users/ｍｅ` is not
 * `/home/me`, `C:/Users/weiss` or `/Users/me`); a path whose keys do not line up name for name (a fold made or removed
 * a separator, or emptied a name) is unclear and needs the ask.
 */
function askArea(path: HostPathKeys, context: HostReadContext): HostAskArea | null {
  const s = splitKey(path.secretKey);
  const c = splitKey(path.compareKey);
  const clean =
    s.names.length === c.names.length &&
    s.names.every((n) => n !== "" && n !== "." && n !== ".." && !n.includes("\\"));
  if (!clean) return "unclear-name";
  const own = [context.home, ...(context.ownProfiles ?? [])];
  const mine = own
    .filter((profile) => isUnder(path.compareKey, profile.compareKey))
    .map((profile) => splitKey(profile.compareKey).names.length)
    .reduce<number | null>(
      (deepest, depth) => (deepest === null || depth > deepest ? depth : deepest),
      null,
    );
  // Another user's profile wins over an own profile above it (a home at `/` or at `/mnt/c/users`).
  const others = otherProfileDepths(s.names, c.names, s.root, context, own);
  if (others.some((depth) => mine === null || depth > mine)) return "other-user";
  if (mine === null) return null;
  const first = s.names[mine];
  if (first === undefined) return null;
  // The config names of the OS of the volume the own profile is on (the deepest root above it).
  const volume = volumeRoots(s.names, context)
    .filter((r) => r.at <= mine)
    .reduce((deepest, r) => (r.at > deepest.at ? r : deepest));
  const config = stylesOf(volume.style).some((os) => PROFILE_CONFIG[os](first));
  return first.startsWith(".") || config ? "profile-config" : null;
}

/**
 * On a Windows drive (Windows, WSL): how many names reach the last one with a short (8.3) form (`AWS~1`, any `~` and a
 * digit), or 0. Windows resolves a short name on lookup, so `AWS~1/CREDEN~1` may be `.aws/credentials`; the path layer
 * expands short names on Windows only. Matched on `secretKey` (`～１` folds to `~1`).
 */
function shortNameDepth(path: HostPathKeys, context: HostReadContext): number {
  const { names } = splitKey(path.secretKey);
  const windows = volumeRoots(names, context).filter((r) => r.style === "win32");
  if (windows.length === 0) return 0;
  const from = Math.min(...windows.map((r) => r.at));
  for (let i = names.length - 1; i >= from; i--) if (/~\d/.test(names[i]!)) return i + 1;
  return 0;
}

const AREA_TEXT: Record<HostAskArea, string> = {
  "profile-config": "your profile's config and app-data areas",
  "other-user": "another user's profile",
  "unclear-name":
    "a path with a name that does not compare cleanly (an invisible, look-alike or separator-like character)",
  "short-name":
    "a path with a Windows short name (an 8.3 form such as AWS~1, which can stand for a secret's long name)",
};

const policyRefusal = (reason: string): HostReadDecision => ({
  ok: false,
  kind: "policy",
  reason: `Host tools refuse every read until the policy is fixed: ${reason}.`,
});

/**
 * Stage 1's decision for one file read or folder listing. `path` and the context's folders must come from
 * `resolveHostPath` (their keys); the policy's roots too. Refusal reasons are plain text for the agent.
 */
export function decide(
  request: { readonly op: HostReadOp; readonly path: HostPathKeys },
  policy: HostReadPolicy,
  context: HostReadContext,
): HostReadDecision {
  // Reads only: a write, delete or unknown op from a caller written before stage 3 is refused, never read as a read.
  const op: unknown = request?.op;
  if (op !== "read" && op !== "list") {
    return {
      ok: false,
      kind: "policy",
      reason: `Host tools decide only reads and listings here, not ${JSON.stringify(op) ?? String(op)}.`,
    };
  }
  const contextIssue = contextProblem(context);
  if (contextIssue !== null) return policyRefusal(contextIssue);
  const policyIssue = hostReadPolicyProblem(policy, context.platform);
  if (policyIssue !== null) return policyRefusal(policyIssue);
  const pathIssue = keysProblem(request?.path, context.platform);
  if (pathIssue !== null) {
    return {
      ok: false,
      kind: "policy",
      reason: `Host tools refuse this path: ${pathIssue} (keys must come from resolveHostPath).`,
    };
  }
  const compiled = compilePatterns(policy.extraSecretPatterns);
  if (!compiled.ok) return policyRefusal(compiled.reason);
  const what = op === "list" ? "list" : "read";
  const pattern = secretMatch(request.path, compiled.patterns, context);
  if (pattern !== null) {
    return {
      ok: false,
      kind: "secret",
      pattern,
      reason: `Host tools never ${what} secrets: this path matches the secret pattern ${JSON.stringify(pattern)}, and no answer can open it.`,
    };
  }
  // A short name asks before any other area, and only a grant that names the short-name folders itself opens it (the
  // reach map and a grant above them were given for long names).
  const short = shortNameDepth(request.path, context);
  if (short > 0) {
    const named = policy.granted.some(
      (root) => isUnder(request.path.compareKey, root) && splitKey(root).names.length >= short,
    );
    if (named) return { ok: true };
    return {
      ok: false,
      kind: "ask",
      area: "short-name",
      reason: `This path is ${AREA_TEXT["short-name"]}; host tools ${what} it only after the owner allows this path itself through the ask.`,
    };
  }
  const area = askArea(request.path, context);
  if (area === null) return { ok: true };
  const covered = [...policy.reach, ...policy.granted].some((root) =>
    isUnder(request.path.compareKey, root),
  );
  if (covered) return { ok: true };
  return {
    ok: false,
    kind: "ask",
    area,
    reason: `This path is in ${AREA_TEXT[area]}, which is outside the reach map; host tools ${what} it only after the owner allows it through the ask.`,
  };
}
