// Fork only (host tools, docs/fork/host-tools.md §4.1-§4.3): stage 1.2, the policy core's `decide` for reads. Pure: it
// takes the keys `resolveHostPath` made. Secrets are a hard refusal, the profile's config areas and other users'
// profiles need the owner's ask, the rest is readable. Writes, runs, protected areas and the ask itself come later; the
// reader (1.4) hides secret entries of a listing with `isSecretPath` and re-checks the opened handle.
import { type HostPlatform, secretFold } from "./hostPath.ts";

/** The two keys of a path `resolveHostPath` resolved (its `ok: true` result fits). */
export interface HostPathKeys {
  readonly compareKey: string;
  readonly secretKey: string;
}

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
}

export type HostAskArea = "profile-config" | "other-user";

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
 * hostPolicy.test.ts, so weakening or dropping a pattern turns a test red.
 */
export const BUILT_IN_SECRET_PATTERNS: ReadonlyArray<string> = [
  // Secret files by name.
  ".env",
  ".env.*",
  "*.pem",
  "*.key",
  "*.p12",
  "*.pfx",
  "*.jks",
  "*.keystore",
  "*.ppk",
  "*.kdbx",
  "*.kdb",
  "id_rsa*",
  "id_dsa*",
  "id_ecdsa*",
  "id_ed25519*",
  ".netrc",
  "_netrc",
  ".pgpass",
  ".git-credentials",
  ".npmrc",
  ".pypirc",
  ".vault-token",
  "wallet.dat",
  // Key, credential and token folders of CLIs and agents.
  ".ssh",
  ".gnupg",
  ".password-store",
  ".aws",
  ".azure",
  ".kube",
  ".docker/config.json",
  ".config/gcloud",
  ".config/gh",
  ".terraform.d/credentials.tfrc.json",
  ".claude/.credentials.json",
  ".codex/auth.json",
  ".electrum",
  // Browser login and cookie stores (Chromium family, Firefox).
  "Login Data",
  "Login Data For Account",
  "Cookies",
  "Local State",
  "logins.json",
  "key3.db",
  "key4.db",
  "cookies.sqlite",
  "signons.sqlite",
  // OS keychains and credential managers.
  "~/Library/Keychains",
  "~/Library/Cookies",
  "/Library/Keychains",
  "Microsoft/Credentials",
  "Microsoft/Protect",
  "Microsoft/Vault",
  ".local/share/keyrings",
  ".local/share/kwalletd",
  // System secrets (the OS denies them already; refused here too).
  "/etc/shadow",
  "/etc/shadow-",
  "/etc/gshadow",
  "/etc/gshadow-",
  "/etc/ssh/ssh_host_*",
  "/etc/master.passwd",
  "/private/etc/master.passwd",
  "/private/var/db/dslocal/nodes/Default/users",
  "/Windows/System32/config/SAM",
  "/Windows/System32/config/SECURITY",
  "/Windows/System32/config/RegBack",
  "/Windows/repair/SAM",
];

type Anchor = "root" | "home" | "any";
interface CompiledPattern {
  readonly source: string;
  readonly anchor: Anchor;
  /** `null` is `**`. */
  readonly segments: ReadonlyArray<RegExp | null>;
}

const escapeRegExp = (text: string) => text.replace(/[\\^$.*+?()[\]{}|]/g, "\\$&");

/**
 * One pattern, or why it is not one. `/` is the only separator; `*` is any run of characters inside one name, `?` one
 * character, `**` any number of names. A leading `/` anchors at a volume root (any drive on Windows), `~/` at the
 * home, anything else matches at any depth. Literals are folded with `secretFold`, never the glob syntax, since secret
 * checks match `secretKey` (over-folded, so they only over-match) and reach and grants match `compareKey` (exact).
 */
export function compileSecretPattern(
  source: string,
): CompiledPattern | { readonly reason: string } {
  if (source.length === 0 || source.length > 1024)
    return { reason: "a pattern is empty or too long" };
  if (source.includes("\0") || source.includes("\\")) {
    return { reason: `pattern ${JSON.stringify(source)}: use "/" as the only separator, no NUL` };
  }
  const anchor: Anchor = source.startsWith("/") ? "root" : source.startsWith("~/") ? "home" : "any";
  const body = anchor === "root" ? source.slice(1) : anchor === "home" ? source.slice(2) : source;
  const names = body.split("/");
  if (names.some((n) => n === "" || n === "." || n === ".." || n === "~")) {
    return { reason: `pattern ${JSON.stringify(source)}: an empty, ".", ".." or "~" name` };
  }
  if (names.every((n) => n === "**"))
    return { reason: `pattern ${JSON.stringify(source)} names nothing` };
  const segments = names.map((name) => {
    if (name === "**") return null;
    const regex = name
      .split(/([*?])/)
      .map((token) =>
        token === "*" ? ".*" : token === "?" ? "." : escapeRegExp(secretFold(token)),
      )
      .join("");
    return new RegExp(`^${regex}$`, "su");
  });
  return { source, anchor, segments };
}

/** A key's volume root (`/`, or a Windows drive such as `c:/`) and its names. */
function splitKey(key: string): { readonly root: string; readonly names: ReadonlyArray<string> } {
  const drive = /^[^/]*:\//.exec(key);
  const root = drive ? drive[0] : "/";
  const rest = key.slice(root.length);
  return { root, names: rest === "" ? [] : rest.split("/") };
}

/** Whether `key` is `root` or inside it (whole names only). */
function isUnder(key: string, root: string): boolean {
  if (key === root) return true;
  return key.startsWith(root.endsWith("/") ? root : `${root}/`);
}

/**
 * Whether the pattern matches the path or any folder above it: some run of the path's names, starting where the
 * anchor says, matches the pattern's names. One pass over the names, so a long path stays cheap.
 */
function matches(
  pattern: CompiledPattern,
  names: ReadonlyArray<string>,
  homeNames: ReadonlyArray<string> | null,
) {
  let at: boolean[] = names.map(() => false).concat(false);
  if (pattern.anchor === "any") at = at.map((_, i) => i < names.length);
  else if (pattern.anchor === "root") at[0] = true;
  else {
    if (homeNames === null || homeNames.length > names.length) return false;
    if (!homeNames.every((h, i) => names[i] === h)) return false;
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
        if (at[i] && segment.test(names[i]!)) {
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

function compilePatterns(extra: ReadonlyArray<string>): Compiled {
  const patterns = [...BUILT_IN];
  for (const source of extra) {
    const compiled = compileSecretPattern(source);
    if ("reason" in compiled) return { ok: false, reason: compiled.reason };
    patterns.push(compiled);
  }
  return { ok: true, patterns };
}

/** The first secret pattern (built-in, then the policy's) that covers the path, or `null`. */
function secretMatch(
  path: HostPathKeys,
  patterns: ReadonlyArray<CompiledPattern>,
  home: HostPathKeys,
): string | null {
  const { root, names } = splitKey(path.secretKey);
  const homeSplit = splitKey(home.secretKey);
  const homeNames = homeSplit.root === root ? homeSplit.names : null;
  return patterns.find((p) => matches(p, names, homeNames))?.source ?? null;
}

/** Whether one pattern covers the path (the fixture test checks each built-in on its own with this). */
export function matchesSecretPattern(
  source: string,
  path: HostPathKeys,
  context: HostReadContext,
): boolean {
  const compiled = compileSecretPattern(source);
  if ("reason" in compiled) return false;
  return secretMatch(path, [compiled], context.home) !== null;
}

/**
 * For the reader's folder listings (1.4): whether one path is in the sensitive set. A policy with a bad pattern counts
 * every path as secret (fail closed).
 */
export function isSecretPath(
  path: HostPathKeys,
  policy: Pick<HostReadPolicy, "extraSecretPatterns">,
  context: HostReadContext,
): boolean {
  const compiled = compilePatterns(policy.extraSecretPatterns);
  return !compiled.ok || secretMatch(path, compiled.patterns, context.home) !== null;
}

const PROFILE_CONFIG: Record<HostPlatform, ReadonlyArray<string>> = {
  win32: ["appdata"],
  darwin: ["library"],
  linux: [],
};
// Shared profile folders that are no person's own.
const SHARED_PROFILES: Record<HostPlatform, ReadonlyArray<string>> = {
  win32: ["public", "default", "default user", "all users"],
  darwin: ["shared"],
  linux: [],
};

/** The ask-list area a path is in (§4.2 rows "profile config and app-data", "other users' data"), or `null`. */
function askArea(path: HostPathKeys, context: HostReadContext): HostAskArea | null {
  const { platform, home } = context;
  const key = path.secretKey;
  if (isUnder(key, home.secretKey)) {
    const below = splitKey(key).names.slice(splitKey(home.secretKey).names.length);
    const first = below[0];
    if (first === undefined) return null;
    return first.startsWith(".") || PROFILE_CONFIG[platform].includes(first)
      ? "profile-config"
      : null;
  }
  const names = splitKey(key).names;
  const usersRoot = platform === "linux" ? "home" : "users";
  if (
    names.length >= 2 &&
    names[0] === usersRoot &&
    !SHARED_PROFILES[platform].includes(names[1]!)
  ) {
    return "other-user";
  }
  if (platform === "linux" && names[0] === "root") return "other-user";
  return null;
}

const AREA_TEXT: Record<HostAskArea, string> = {
  "profile-config": "your profile's config and app-data areas",
  "other-user": "another user's profile",
};

/**
 * Stage 1's decision for one file read or folder listing. `path` and `context.home` must come from `resolveHostPath`
 * (their keys); the policy's roots too. Refusal reasons are plain text for the agent.
 */
export function decide(
  request: { readonly op: HostReadOp; readonly path: HostPathKeys },
  policy: HostReadPolicy,
  context: HostReadContext,
): HostReadDecision {
  const compiled = compilePatterns(policy.extraSecretPatterns);
  if (!compiled.ok) {
    return {
      ok: false,
      kind: "policy",
      reason: `Host tools refuse every read until the policy's secret patterns are fixed: ${compiled.reason}.`,
    };
  }
  const what = request.op === "list" ? "list" : "read";
  const pattern = secretMatch(request.path, compiled.patterns, context.home);
  if (pattern !== null) {
    return {
      ok: false,
      kind: "secret",
      pattern,
      reason: `Host tools never ${what} secrets: this path matches the secret pattern ${JSON.stringify(pattern)}, and no answer can open it.`,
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
