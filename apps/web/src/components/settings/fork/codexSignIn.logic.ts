/**
 * Fork: enabled Codex providers that sign in to one auth.json switch accounts together, so
 * settings warn about it (CodexSharedSignInNotice.tsx).
 */
import type { ServerProvider } from "@t3tools/contracts/server";

/** One spelling per folder, so `~/.codex/` and `/home/me/.codex` compare as one sign-in home. */
function sameCodexHome(left: string, right: string): boolean {
  const clean = (value: string) => {
    const trimmed = value.trim().replace(/[\\/]+$/, "");
    return /^[a-z]:[\\/]/i.test(trimmed) ? trimmed.toLowerCase().replaceAll("\\", "/") : trimmed;
  };
  const a = clean(left);
  const b = clean(right);
  if (!a || !b) return false;
  if (a === b) return true;
  // The web cannot read the server's home folder; a typed `~/x` matches `<a home folder>/x`.
  const [typed, resolved] = a.startsWith("~/")
    ? [a, b]
    : b.startsWith("~/")
      ? [b, a]
      : [null, null];
  if (typed === null || resolved === null) return false;
  const rest = typed.slice(1);
  return (
    resolved.endsWith(rest) &&
    /^(\/home\/[^/]+|\/Users\/[^/]+|\/root|[a-z]:\/users\/[^/]+)$/i.test(
      resolved.slice(0, -rest.length),
    )
  );
}

export interface CodexSignInHome {
  readonly instanceId: string;
  readonly name: string;
  /** The folder whose auth.json this instance signs in to; null when it has none of its own to share. */
  readonly home: string | null;
}

/**
 * The auth.json folder of an enabled, non-managed Codex provider: its shadow home, else its home.
 * Managed (ChatGPT) accounts keep their sign-in in T3, not in auth.json.
 */
export function codexSignInHome(
  provider: Pick<ServerProvider, "driver" | "enabled" | "runtimePaths">,
  setupMode: "managed" | "existing",
): string | null {
  if (provider.driver !== "codex" || !provider.enabled || setupMode === "managed") return null;
  return provider.runtimePaths?.shadowHomePath ?? provider.runtimePaths?.homePath ?? null;
}

/**
 * The other providers that sign in to the same auth.json as `home`. A sign-in there replaces the
 * account for all of them (a Plus sign-in once replaced a bigger plan this way).
 */
export function codexSignInSharedWith(
  home: string | null,
  instanceId: string | null,
  others: ReadonlyArray<CodexSignInHome>,
): ReadonlyArray<string> {
  if (!home) return [];
  return others
    .filter(
      (other) =>
        other.instanceId !== instanceId && other.home !== null && sameCodexHome(home, other.home),
    )
    .map((other) => other.name);
}

/** The home a Codex draft in the add dialog would sign in to: its shadow home, else its home. */
export function codexDraftSignInHome(
  driver: string,
  draft: Record<string, unknown>,
): string | null {
  if (driver !== "codex") return null;
  return (
    [draft.shadowHomePath, draft.homePath]
      .map((value) => (typeof value === "string" ? value.trim() : ""))
      .find((value) => value.length > 0) ?? null
  );
}
