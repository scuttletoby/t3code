/**
 * Fork (issue 3229): "Only the project" for Codex. Its own sandbox refuses changes outside where it
 * can start; elsewhere Codex gets T3's Supervised values, under which every command and change asks.
 */
import type {
  ProviderAdapterRuntimePolicy,
  ProviderAdapterSessionRuntime,
} from "@t3tools/provider-core/server/ProviderAdapter";
import * as HostProcess from "@t3tools/shared/HostProcess";
import type * as CodexClient from "effect-codex-app-server/client";
import * as Effect from "effect/Effect";
import * as Exit from "effect/Exit";

import { canSandboxCommands, type ProviderFolderLimit, toolFolders } from "./folderLimit.ts";

/** What a command may change. Later also what it may read: the one place for Codex's sandbox values. */
const sandboxPolicy = (limit: ProviderFolderLimit) => ({
  type: "workspaceWrite" as const,
  networkAccess: true,
  excludeSlashTmp: true,
  excludeTmpdirEnvVar: true,
  // Codex keeps a root's Git folder closed unless it is named, and then no commit works.
  writableRoots: [
    ...limit.roots,
    ...limit.git,
    ...(limit.scratch === undefined ? [] : [limit.scratch]),
  ],
});

/**
 * The policy Codex gets. Never Full access or Auto: there T3 answers yes for a tool server, and a
 * reviewing model may let a command out of the sandbox.
 */
export const limitedCodexPolicy = (
  policy: ProviderAdapterRuntimePolicy,
  sandboxWorks: boolean,
): ProviderAdapterRuntimePolicy => {
  const limit = policy.folderLimit;
  if (limit === undefined) return policy;
  const { approvalPolicy: _approval, sandboxPolicy: _sandbox, ...rest } = policy;
  if (!sandboxWorks || limit.mode === "approval-required")
    return { ...rest, runtimeMode: "approval-required" };
  return {
    ...rest,
    runtimeMode: "auto-accept-edits",
    approvalPolicy: {
      granular: {
        mcp_elicitations: true,
        request_permissions: false,
        rules: false,
        sandbox_approval: false,
        skill_approval: false,
      },
    },
    sandboxPolicy: sandboxPolicy(limit),
    environment: { ...policy.environment, ...toolFolders(limit, true) },
  };
};

/** In the person's Full access, T3's own tools need no answer: they check the limit themselves. */
export const t3ToolRunsUnasked = (turn: {
  readonly input: { readonly runtimePolicy: ProviderAdapterRuntimePolicy };
}) => turn.input.runtimePolicy.folderLimit?.mode === "full-access";

/** One harmless command in the sandbox: it must write inside and fail outside. Anything else: ask. */
const sandboxHolds = Effect.fn("codexFolderLimit.sandboxHolds")(function* (
  client: CodexClient.CodexAppServerClient["Service"],
  limit: ProviderFolderLimit,
) {
  const scratch = limit.scratch;
  if (scratch === undefined || !canSandboxCommands(yield* HostProcess.Platform)) return false;
  const test = '(: > "$1/sandbox-test") && ! (: > "$1/../sandbox-test") 2>/dev/null';
  const result = yield* client
    .request("command/exec", {
      command: ["/bin/sh", "-c", test, "sh", scratch],
      cwd: scratch,
      sandboxPolicy: { ...sandboxPolicy(limit), writableRoots: [scratch] },
      timeoutMs: 10_000,
    })
    .pipe(Effect.timeout("15 seconds"), Effect.exit);
  const holds = Exit.isSuccess(result) && result.value.exitCode === 0;
  if (!holds)
    yield* Effect.logWarning("Codex's sandbox does not work here; its commands ask.", {
      result: Exit.isSuccess(result) ? result.value : result.cause,
    });
  return holds;
});

const WITH_POLICY = [
  "ensureThread",
  "resumeThread",
  "startTurn",
  "resumeTurn",
  "forkThread",
] as const;

/** Limits every policy the session is given; tests the sandbox once per app-server. */
export const limitCodexSession = <Runtime extends ProviderAdapterSessionRuntime, E>(
  runtime: Runtime,
  client: CodexClient.CodexAppServerClient["Service"],
  /** Codex answers no request before this. */
  initialized: Effect.Effect<void, E>,
) => {
  let holds: boolean | undefined;
  const limited = Effect.fnUntraced(function* <
    Input extends { readonly runtimePolicy?: ProviderAdapterRuntimePolicy },
  >(input: Input) {
    const policy = input.runtimePolicy;
    if (policy?.folderLimit === undefined) return input;
    // A start that fails here fails again in the call itself, which says why.
    holds ??= yield* initialized.pipe(
      Effect.andThen(sandboxHolds(client, policy.folderLimit)),
      Effect.orElseSucceed(() => false),
    );
    return { ...input, runtimePolicy: limitedCodexPolicy(policy, holds) };
  });
  const overrides = Object.fromEntries(
    WITH_POLICY.flatMap((name) => {
      const method = runtime[name] as
        | ((input: {
            readonly runtimePolicy?: ProviderAdapterRuntimePolicy;
          }) => Effect.Effect<unknown>)
        | undefined;
      if (method === undefined) return [];
      return [[name, (input: object) => Effect.flatMap(limited(input), method)]];
    }),
  );
  // Not a spread: `providerSession` is a getter.
  Object.defineProperties(runtime, Object.getOwnPropertyDescriptors(overrides));
};
