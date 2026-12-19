import type {
  ChatGptHandoffState,
  ProviderAuthState,
  ProviderInstallState,
  ServerProvider,
} from "@t3tools/contracts";

export function readCodexSetupMode(config: unknown): "managed" | "existing" {
  return config !== null &&
    typeof config === "object" &&
    "setupMode" in config &&
    config.setupMode === "managed"
    ? "managed"
    : "existing";
}

const RUNNING_INSTALL_PHASES = new Set(["downloading", "extracting", "verifying"]);

/**
 * Whether the `started` install left a usable runtime; `undefined` until settled.
 * The subscription can still carry the previous operation's state when start
 * returns, so only a state with the same operation id settles a running install.
 */
export function settleProviderInstall(
  started: ProviderInstallState,
  current: ProviderInstallState | null,
): boolean | undefined {
  const state = RUNNING_INSTALL_PHASES.has(started.phase)
    ? current?.operationId === started.operationId
      ? current
      : null
    : started;
  if (state === null || RUNNING_INSTALL_PHASES.has(state.phase)) return undefined;
  return state.phase !== "failed" && state.phase !== "cancelled" && state.installedVersion !== null;
}

/**
 * The authorization page for a sign-in flow: a URL once the flow waits on the
 * browser, `null` once it ends without one, `undefined` while it is still
 * starting. A `flowId` limits this to one flow, because auth state is shared
 * per instance and another client can start a flow of its own.
 */
export function settleAuthorizationPage(
  state: ProviderAuthState | null,
  flowId: string | null,
): string | null | undefined {
  if (state === null || state.flowId === null) return undefined;
  if (flowId !== null && state.flowId !== flowId) return undefined;
  if (state.phase === "succeeded" || state.phase === "failed" || state.phase === "cancelled")
    return null;
  if (state.phase !== "waiting") return undefined;
  const url =
    state.interaction?.type === "browser" ? state.interaction.url : state.authorizationUrl;
  return url ?? undefined;
}

export function settleHandoffAuthorizationPage(
  state: ChatGptHandoffState | null,
): string | null | undefined {
  if (state === null) return undefined;
  return state.phase === "finished" ? null : settleAuthorizationPage(state.state, null);
}

/** Fork: one spelling per folder, so `~/.codex/` and `/home/me/.codex` compare as one sign-in home. */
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
 * Fork: the auth.json folder of an enabled, non-managed Codex provider: its shadow home, else its
 * home. Managed (ChatGPT) accounts keep their sign-in in T3, not in auth.json.
 */
export function codexSignInHome(
  provider: Pick<ServerProvider, "driver" | "enabled" | "runtimePaths">,
  setupMode: "managed" | "existing",
): string | null {
  if (provider.driver !== "codex" || !provider.enabled || setupMode === "managed") return null;
  return provider.runtimePaths?.shadowHomePath ?? provider.runtimePaths?.homePath ?? null;
}

/**
 * Fork: the other providers that sign in to the same auth.json as `home`. A sign-in there replaces
 * the account for all of them (home-server 12-17: a Plus sign-in replaced the bigger plan).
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
