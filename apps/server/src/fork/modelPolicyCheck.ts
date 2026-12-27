/**
 * Fork: model policy checks on MCP routes. Only these checks need the calling thread.
 */
import type { ModelSelection } from "@t3tools/contracts/modelSelection";
import type { ServerProvider } from "@t3tools/contracts/server";
import type * as Tool from "effect/ai/Tool";
import * as Effect from "effect/Effect";
import * as Option from "effect/Option";

import * as McpInvocationContext from "../mcp/McpInvocationContext.ts";
import { loadCaller } from "../mcp/threadAccess.ts";
import type { ProjectToolkit } from "../mcp/toolkits/project/tools.ts";
import type { ThreadToolkit } from "../mcp/toolkits/thread/tools.ts";
import * as ProviderRegistry from "../provider/ProviderRegistry.ts";
import { makePickCheck, pickOfRemote, pickOfSelection } from "./modelPolicyPick.ts";

export {
  answerPick,
  makePickCheck,
  type PickCheckOptions,
  pickCheckOn,
  pickOfRemote,
  pickOfRemoteTarget,
  pickOfSelection,
  type PolicyAnswer,
  type PolicyRoute,
  routeCheckedCall,
  selectionHasEffortControl,
  type ServerPick,
} from "./modelPolicyPick.ts";

/**
 * The registry's providers, or none in a host built without it (a pick then has no driver, so
 * every row naming its model must allow it).
 */
export const currentProviders = Effect.serviceOption(ProviderRegistry.ProviderRegistry).pipe(
  Effect.flatMap(
    Option.match({
      onNone: () => Effect.succeed([] as ReadonlyArray<ServerProvider>),
      onSome: (registry) => registry.getProviders,
    }),
  ),
);

/**
 * A call an agent on a linked machine sent here: upstream's forwarder names the calling thread
 * (`T3-Sender-Thread`) only for a thread's call, read only from a linked client. The sender checked
 * it against its own policy ({@link checkForwarded}); this machine checks it against its own too.
 */
const fromLinkedAgent = Effect.map(
  Effect.serviceOption(McpInvocationContext.McpInvocationContext),
  Option.exists(
    (scope) => scope.client?.linked === true && scope.client.senderThread !== undefined,
  ),
);

/**
 * `t3_thread_launch` once its model is known: an agent's launch (a calling thread here, or one on a
 * linked machine that sent it) is checked; the owner's client is not. A replay is checked again only
 * when it names a model: the handler passes the effective selection, which keeps the already
 * accepted model and options on a replay. Advice goes to the log.
 */
export const checkLaunch = Effect.fn("ModelPolicyCheck.checkLaunch")(function* (
  caller: { readonly id: unknown } | undefined,
  modelSelection: ModelSelection,
  input: { readonly modelSelection?: ModelSelection | undefined },
  replaying: boolean,
) {
  if (replaying && input.modelSelection === undefined) return;
  if (caller === undefined && !(yield* fromLinkedAgent)) return;
  const check = yield* makePickCheck;
  yield* check(
    "t3_thread_launch",
    Effect.map(currentProviders, (providers) =>
      pickOfSelection(providers, modelSelection, input.modelSelection !== undefined),
    ),
  );
});

/**
 * `t3_thread_configure` with a model: an agent's change of a thread's model (a calling thread here,
 * or one on a linked machine that sent it) is checked like a launch (the thread's next run uses it).
 * The owner's client is not.
 */
export const checkConfigure = Effect.fn("ModelPolicyCheck.checkConfigure")(function* (
  modelSelection: ModelSelection,
) {
  const { caller } = yield* loadCaller();
  if (caller === undefined && !(yield* fromLinkedAgent)) return;
  const check = yield* makePickCheck;
  yield* check(
    "t3_thread_configure",
    Effect.map(currentProviders, (providers) => pickOfSelection(providers, modelSelection, true)),
  );
});

/**
 * The tools `checkForwarded` matches by name, typed against upstream's toolkits: a rename there
 * fails the typecheck here instead of dropping the check without a word.
 */
const LAUNCH_TOOL = "t3_thread_launch" satisfies keyof (typeof ProjectToolkit)["tools"];
const CONFIGURE_TOOL = "t3_thread_configure" satisfies keyof (typeof ThreadToolkit)["tools"];
const MODEL_SELECTION = "modelSelection" satisfies keyof Tool.Parameters<
  (typeof ProjectToolkit)["tools"][typeof LAUNCH_TOOL]
> &
  keyof Tool.Parameters<(typeof ThreadToolkit)["tools"][typeof CONFIGURE_TOOL]>;

/**
 * An agent's `t3_thread_launch` or `t3_thread_configure` sent to a linked machine, checked against
 * this machine's policy before it is sent (the machine there checks its own). The driver there is not known ({@link
 * pickOfRemote}); a launch naming no model is refused in enforce; a configure without one only reads.
 */
export const checkForwarded = Effect.fn("ModelPolicyCheck.checkForwarded")(function* (
  tool: string,
  params: object,
) {
  if (tool !== LAUNCH_TOOL && tool !== CONFIGURE_TOOL) return;
  const selection = (params as { readonly [MODEL_SELECTION]?: ModelSelection | undefined })[
    MODEL_SELECTION
  ];
  if (tool === CONFIGURE_TOOL && selection === undefined) return;
  const { caller } = yield* loadCaller();
  if (caller === undefined) return;
  const check = yield* makePickCheck;
  yield* check(
    tool,
    Effect.map(currentProviders, (providers) => pickOfRemote(providers, selection)),
  );
});
