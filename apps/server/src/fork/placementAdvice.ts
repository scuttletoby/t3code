/**
 * Fork (placement P6, `advise`): where a `delegate_task` worktree child would run, as text for the
 * reply; it places nothing. Only a worktree child gets it: the seat is given `isolation` (P7), and
 * a shared child stays in this checkout. `packages/shared` has no `./forkPlacement` export, so the
 * engine is imported by relative path.
 */
import {
  type EnvironmentId,
  OrchestratorMcpCapabilitiesInput,
  OrchestratorMcpCapabilitiesResult,
  OrchestratorMcpFailure,
  type ProviderDriverKind,
  type RuntimeMode,
  type ServerSettings,
} from "@t3tools/contracts";
import { resolveProjectSettings } from "@t3tools/shared/projectSettings";
import * as Clock from "effect/Clock";
import * as DateTime from "effect/DateTime";
import * as Duration from "effect/Duration";
import * as Effect from "effect/Effect";
import * as Option from "effect/Option";
import * as Schema from "effect/Schema";
import * as Tool from "effect/ai/Tool";

import {
  choosePlacement,
  type MachineVerdict,
  type PlacementMachine,
  type PlacementResult,
  type PlacementWorkspace,
} from "../../../../packages/shared/src/forkPlacement.ts";
import * as McpInvocationContext from "../mcp/McpInvocationContext.ts";
import { ProjectToolkit } from "../mcp/toolkits/project/tools.ts";
import * as PeerForwarding from "../peer/PeerForwarding.ts";
import * as PeerLinks from "../peer/PeerLinks.ts";
import * as ProjectService from "../project/ProjectService.ts";
import * as RepositoryIdentityResolver from "../project/RepositoryIdentityResolver.ts";
import * as EnvironmentFacts from "./environmentFacts.ts";
import { readPlacementForThisOs } from "./placementRead.ts";

/**
 * How long a linked machine's facts read and its workspace lookups may take. A facts read there
 * takes up to `EnvironmentFacts.USAGE_READ_TIMEOUT` (the slot gate's status read), so the window
 * is that and two seconds for the link: a machine that is only slow still answers in it.
 */
export const LINKED_READ_TIMEOUT = Duration.sum(
  EnvironmentFacts.USAGE_READ_TIMEOUT,
  Duration.seconds(2),
);
/**
 * Each local lookup the linked reads wait on (the link store, this project's repository key): past
 * it that lookup reads as empty, so the advice still comes, with less in it.
 */
export const LOCAL_READ_TIMEOUT = Duration.seconds(2);
/**
 * The whole advice. Every read has its own bound and drops only its own part: the link list and
 * the key side by side, then each link, then its window, beside this machine's read (at most
 * `USAGE_READ_TIMEOUT`). This is the last resort, a second past those bounds, past which the reply
 * says so and the task goes on.
 */
export const ADVICE_TIMEOUT = Duration.sum(
  LINKED_READ_TIMEOUT,
  Duration.sum(Duration.times(LOCAL_READ_TIMEOUT, 2), Duration.seconds(1)),
);
/** At most this many pages of a linked machine's project list (100 each) are read. */
const PROJECT_PAGES_MAX = 10;

export const NOTE_PREFIX = "Placement (advise; nothing was moved):";
export const NOTE_FAILED = `${NOTE_PREFIX} the advice could not be worked out.`;
export const NOTE_TIMED_OUT = `${NOTE_PREFIX} the advice took longer than ${Duration.format(ADVICE_TIMEOUT)}, so none is given.`;
export const NOTE_NO_CALLER =
  "This call has no MCP caller, so no linked machine was asked; only this machine was checked.";
export const NOTE_LINKS_OFF =
  "Linked environments is off here, so no linked machine was asked; only this machine was checked.";
export const NOTE_LINKS_MISSING =
  "This server has no link services, so no linked machine was asked; only this machine was checked.";
/** Enforce, for a call it did not place: one that names its machine (this one). */
export const NOTE_ENFORCE_NAMED =
  "placement.mode is enforce, but this call names its machine, so it was not placed:";

/**
 * Enforce's own note for a call it kept on this machine (`placementEnforce.ts`), handed to the
 * advice that upstream's local path then asks for, on the same call's MCP scope: that advice
 * says it, in place of ranking the machines again. Taken once.
 */
const handedNotes = new WeakMap<McpInvocationContext.McpInvocationScope, string>();
export const handNote = (scope: McpInvocationContext.McpInvocationScope, note: string) =>
  Effect.sync(() => {
    handedNotes.set(scope, note);
  });
const takeNote = (scope: McpInvocationContext.McpInvocationScope) =>
  Effect.sync(() => {
    const note = handedNotes.get(scope);
    handedNotes.delete(scope);
    return note;
  });

/** `t3_environment_read` there; its answer is decoded by `factsFromAnswer`, not by this schema. */
const FactsReadTool = Tool.make("t3_environment_read", {
  success: Schema.Unknown,
  failure: OrchestratorMcpFailure,
  failureMode: "return",
});

/** `orchestrator_capabilities` there, as `peer/RemoteDelegation.ts` describes it. */
const CapabilitiesTool = Tool.make("orchestrator_capabilities", {
  parameters: OrchestratorMcpCapabilitiesInput,
  success: OrchestratorMcpCapabilitiesResult,
  failure: OrchestratorMcpFailure,
  failureMode: "return",
});

export interface AdviceInput {
  readonly settings: ServerSettings;
  readonly projectId: Parameters<typeof resolveProjectSettings>[1];
  /** The child's runtime mode, `inherit` resolved. */
  readonly runtimeMode: RuntimeMode;
  /** The driver and model the task runs on here (H7 there: the same driver and model). */
  readonly driverKind: ProviderDriverKind | undefined;
  readonly model: string;
}

/** A machine's name in the text: a link's label, or "this machine". */
type Names = ReadonlyMap<string, string>;

const nameOf = (names: Names, environmentId: string) => names.get(environmentId) ?? environmentId;

/** Added to a machine's H1 when its facts read ran out of time rather than failing. */
export const NOTE_SLOW = `Its facts read took longer than ${Duration.format(LINKED_READ_TIMEOUT)}: it is slow or cannot be reached.`;

const verdictText = (names: Names, verdict: MachineVerdict, slow: ReadonlySet<string>) =>
  `${nameOf(names, verdict.environmentId)}: ${
    verdict.failures.length > 0
      ? verdict.failures
          .map(
            (failure) =>
              `${failure.rule} ${failure.reason}${
                failure.rule === "H1" && slow.has(verdict.environmentId) ? ` ${NOTE_SLOW}` : ""
              }`,
          )
          .join(" ")
      : (verdict.unranked ?? "fits")
  }`;

/** The verdicts as one sentence list, ending in a single full stop (the reasons end in one). */
export const verdictsText = (
  names: Names,
  verdicts: ReadonlyArray<MachineVerdict>,
  slow: ReadonlySet<string>,
) => `${verdicts.map((v) => verdictText(names, v, slow).replace(/\.$/u, "")).join("; ")}.`;

/**
 * The reply's text for an engine result, or none for `off`. Pure, so the wording is tested alone.
 * Machines are named by `names`, never by the raw ids in the engine's sentences. `asked` says which
 * machines were asked when not all could be; `slow` lists those whose facts read ran out of time.
 */
export const adviceText = (
  result: PlacementResult,
  names: Names,
  asked?: string,
  slow: ReadonlySet<string> = new Set(),
): string | undefined => {
  if (result.kind === "off") return undefined;
  const mode = result.mode === "enforce" ? `${NOTE_ENFORCE_NAMED} ` : "";
  const scope = asked === undefined ? "" : ` ${asked}`;
  if (result.kind === "none") {
    // The engine's reason names machines by id; with verdicts it is rebuilt from them by name.
    const reason =
      result.verdicts.length > 0
        ? `No machine fits. ${verdictsText(names, result.verdicts, slow)}`
        : result.reason;
    return `${NOTE_PREFIX} ${mode}no machine fits a worktree child, so placing would refuse it. ${reason}${scope}`;
  }
  const best = result.verdicts.find((verdict) => verdict.environmentId === result.environmentId);
  const where = best?.here === true ? "here" : `on ${nameOf(names, result.environmentId)}`;
  const others = result.verdicts.filter(
    (verdict) => verdict.environmentId !== result.environmentId,
  );
  const order =
    result.order.length > 1
      ? ` Order: ${result.order.map((id) => nameOf(names, id)).join(", ")}.`
      : "";
  const left = others.filter((verdict) => verdict.rank === null);
  const leftOut = left.length > 0 ? ` Left out: ${verdictsText(names, left, slow)}` : "";
  // The engine's `why` starts with the picked machine's id.
  const why = result.why.startsWith(`${result.environmentId} `)
    ? `${nameOf(names, result.environmentId)}${result.why.slice(result.environmentId.length)}`
    : result.why;
  return `${NOTE_PREFIX} ${mode}a worktree child would run ${where}. ${why}${order}${leftOut}${scope}`;
};

/**
 * Builds the advice inside the delegation checks. The link and project services are read if the
 * server has them (the MCP server's layer does, `server.ts`); without them only this machine is
 * checked, and the text says so.
 */
export const make = Effect.fnUntraced(function* () {
  const links = yield* Effect.serviceOption(PeerLinks.PeerLinks);
  const forwarding = yield* Effect.serviceOption(PeerForwarding.PeerForwarding);
  const projects = yield* Effect.serviceOption(ProjectService.ProjectService);
  const identities = yield* Effect.serviceOption(
    RepositoryIdentityResolver.RepositoryIdentityResolver,
  );

  /** This project's repository key, as `RemoteDelegation.resolveRemoteProject` matches it. */
  const repositoryKey = Effect.fn("PlacementAdvice.repositoryKey")(function* (
    projectId: AdviceInput["projectId"],
  ) {
    if (projectId === null || Option.isNone(projects) || Option.isNone(identities)) {
      return undefined;
    }
    const project = yield* projects.value.getById(projectId).pipe(
      Effect.map(Option.getOrUndefined),
      Effect.orElseSucceed(() => undefined),
    );
    if (project === undefined) return undefined;
    // Git not answering reads as no key, as a slow read does: each linked machine is then refused.
    const identity = yield* identities.value
      .resolve(project.workspaceRoot)
      .pipe(Effect.orElseSucceed(() => null));
    return identity?.canonicalKey;
  });

  /** The key within {@link LOCAL_READ_TIMEOUT}, or none: then H7 refuses each linked machine. */
  const repositoryKeyNow = (projectId: AdviceInput["projectId"]) =>
    repositoryKey(projectId).pipe(
      Effect.timeoutOption(LOCAL_READ_TIMEOUT),
      Effect.map(Option.getOrUndefined),
    );

  /** H7 there: checkouts of this repository, and the driver and model, or `null` (not checked). */
  const workspaceThere = Effect.fn("PlacementAdvice.workspaceThere")(function* (
    forward: PeerForwarding.PeerForwarding["Service"],
    scope: McpInvocationContext.McpInvocationScope,
    environmentId: EnvironmentId,
    key: string | undefined,
    input: AdviceInput,
  ): Effect.fn.Return<PlacementWorkspace | null, OrchestratorMcpFailure> {
    if (key === undefined || input.driverKind === undefined) return null;
    let matchingCheckouts = 0;
    let cursor: number | null = 0;
    for (let page = 0; cursor !== null; page++) {
      if (page === PROJECT_PAGES_MAX) return null;
      const listed: Tool.Success<typeof ProjectToolkit.tools.t3_project_list> = yield* forward.call(
        scope,
        ProjectToolkit.tools.t3_project_list,
        environmentId,
        {
          cursor,
          limit: 100,
        },
      );
      matchingCheckouts += listed.projects.filter(
        (project) => project.repositoryIdentity?.canonicalKey === key,
      ).length;
      cursor = listed.nextCursor;
    }
    const { providers } = yield* forward.call(scope, CapabilitiesTool, environmentId, {
      search: input.model,
    });
    const able = providers.filter(
      (provider) => provider.driverKind === input.driverKind && provider.canRunChildTask,
    );
    const model = input.model.toLowerCase();
    return {
      matchingCheckouts,
      providerPresent: able.length > 0,
      modelPresent: able.some((provider) =>
        provider.models.some((candidate) => candidate.id.toLowerCase() === model),
      ),
    };
  });

  /** One linked machine: its stored link, then its facts and workspace, each in its own window. */
  const linkedMachine = Effect.fn("PlacementAdvice.linkedMachine")(function* (
    linkService: PeerLinks.PeerLinks["Service"],
    forward: PeerForwarding.PeerForwarding["Service"],
    scope: McpInvocationContext.McpInvocationScope,
    environmentId: EnvironmentId,
    key: string | undefined,
    input: AdviceInput,
    onlyFullAccess: boolean,
  ) {
    const weights = (yield* readPlacementForThisOs(input.settings)).weights;
    const weight = weights[environmentId];
    const stored = yield* linkService
      .get(environmentId)
      .pipe(
        Effect.timeoutOption(LOCAL_READ_TIMEOUT),
        Effect.map(Option.flatten),
        Effect.orElseSucceed(Option.none),
      );
    const base = {
      environmentId,
      here: false,
      ...(weight === undefined ? {} : { weight }),
    } as const;
    if (Option.isNone(stored)) {
      if (onlyFullAccess) return undefined;
      const machine = { ...base, link: null, facts: null, workspace: null };
      return { machine: machine satisfies PlacementMachine, slow: false };
    }
    // Enforce: only a full-access link counts (the owner's rule), so no other is read.
    if (onlyFullAccess && stored.value.access !== "full-access") return undefined;
    let slow = false;
    const window = <A, E>(effect: Effect.Effect<A, E>, onTimeout?: () => void) =>
      effect.pipe(
        Effect.timeoutOption(LINKED_READ_TIMEOUT),
        Effect.map(
          Option.match({
            onNone: () => {
              onTimeout?.();
              return undefined;
            },
            onSome: (value): A | undefined => value,
          }),
        ),
        Effect.catchCause(() => Effect.undefined),
      );
    const [answer, workspace] = yield* Effect.all(
      [
        window(
          forward.call(scope, FactsReadTool, environmentId, {}).pipe(
            Effect.zipWith(Clock.currentTimeMillis, (value, receivedAt) => ({
              value,
              receivedAt,
            })),
          ),
          () => {
            slow = true;
          },
        ),
        window(workspaceThere(forward, scope, environmentId, key, input)),
      ],
      { concurrency: 2 },
    );
    const answered = answer !== undefined;
    const machine = {
      ...base,
      link: {
        reachable: answered,
        expiresAt: DateTime.toEpochMillis(stored.value.expiresAt),
        access: stored.value.access,
        // A forwarded call needs the beta on here (checked before) and there (refused otherwise).
        betaHere: true,
        betaThere: answered,
      },
      facts: answered ? EnvironmentFacts.factsFromAnswer(answer.value, answer.receivedAt) : null,
      workspace: workspace ?? null,
    } satisfies PlacementMachine;
    return { machine, slow };
  });

  /**
   * Every machine's verdict and the engine's pick, from this machine's reads and each linked
   * machine's. Enforce passes `onlyFullAccess` (a link of narrower access is not asked) and the
   * machines that refused it (`exclude`); a full machine's spill ranks in any mode (`mode`). Its
   * reads bound themselves; the caller bounds the whole.
   */
  const rank = Effect.fn("PlacementAdvice.rank")(function* (
    input: AdviceInput,
    options: {
      readonly onlyFullAccess?: boolean;
      readonly exclude?: ReadonlySet<string>;
      readonly mode?: "enforce";
    } = {},
  ) {
    const placement = yield* readPlacementForThisOs(input.settings);
    const scope = yield* Effect.serviceOption(McpInvocationContext.McpInvocationContext);
    const hereId = Option.isSome(scope) ? scope.value.environmentId : "this-machine";
    const names = new Map<string, string>([[hereId, `this machine (${hereId})`]]);
    const hereWeight = Option.isSome(scope)
      ? placement.weights[scope.value.environmentId]
      : undefined;
    /** This machine, read beside the linked machines (its read bounds itself, up to ~6 s). */
    const hereMachine = Effect.gen(function* () {
      const local = yield* EnvironmentFacts.read;
      return {
        environmentId: hereId,
        here: true,
        link: null,
        facts: { ...local, receivedAt: yield* Clock.currentTimeMillis },
        // The task's own checkout, and the target the lookup resolved here.
        workspace: { matchingCheckouts: 1, providerPresent: true, modelPresent: true },
        ...(hereWeight === undefined ? {} : { weight: hereWeight }),
      } satisfies PlacementMachine;
    });
    let asked: string | undefined;
    let linkedRead: Effect.Effect<
      ReadonlyArray<{ readonly machine: PlacementMachine; readonly slow: boolean } | undefined>
    > = Effect.succeed([]);
    if (Option.isNone(scope)) asked = NOTE_NO_CALLER;
    else if (Option.isNone(links) || Option.isNone(forwarding)) asked = NOTE_LINKS_MISSING;
    else if (scope.value.linkedEnvironments === false || links.value.disabled !== undefined) {
      asked = NOTE_LINKS_OFF;
    } else {
      const linkService = links.value;
      const forward = forwarding.value;
      const callScope = scope.value;
      const [stored, key] = yield* Effect.all(
        [
          linkService.names.pipe(
            Effect.timeoutOption(LOCAL_READ_TIMEOUT),
            Effect.map(Option.getOrElse(() => [])),
            Effect.orElseSucceed(() => []),
          ),
          repositoryKeyNow(input.projectId),
        ],
        { concurrency: 2 },
      );
      for (const link of stored)
        names.set(link.environmentId, `${link.label} (${link.environmentId})`);
      linkedRead = Effect.forEach(
        stored.filter((link) => options.exclude?.has(link.environmentId) !== true),
        (link) =>
          linkedMachine(
            linkService,
            forward,
            callScope,
            link.environmentId,
            key,
            input,
            options.onlyFullAccess === true,
          ),
        { concurrency: "unbounded" },
      );
    }
    const [here, linkedReads] = yield* Effect.all([hereMachine, linkedRead], {
      concurrency: 2,
    });
    const read = linkedReads.filter((entry) => entry !== undefined);
    const linked = read.map((entry) => entry.machine);
    const slow = new Set(
      read.filter((entry) => entry.slow).map((entry) => entry.machine.environmentId),
    );
    const result = choosePlacement({
      mode: options.mode ?? placement.mode,
      task: {
        runtimeMode: input.runtimeMode,
        needs: resolveProjectSettings(input.settings, input.projectId).settings.placementNeeds,
        never: placement.never,
        // A placed child runs as an ordinary thread there, so none asks here as a placed one.
        fromPlacedChild: false,
      },
      machines: [here, ...linked],
      now: yield* Clock.currentTimeMillis,
    });
    yield* Effect.logInfo("placement advice").pipe(
      Effect.annotateLogs({
        result: result.kind,
        ...(result.kind === "picked" ? { pick: result.environmentId, order: result.order } : {}),
        ...(result.kind === "none" ? { reason: result.reason } : {}),
        ...(result.kind === "off" ? {} : { verdicts: result.verdicts }),
        ...(asked === undefined ? {} : { asked }),
        ...(slow.size === 0 ? {} : { slow: [...slow] }),
      }),
    );
    return { result, names, asked, slow } as const;
  });

  /**
   * The text for the reply, or none while placement is off. Never fails: a failure or a defect
   * reads as {@link NOTE_FAILED}, a slow read as {@link NOTE_TIMED_OUT}, both logged. Under
   * enforce, the note enforce handed over for this call comes first (it kept the task here).
   */
  const advise = Effect.fn("PlacementAdvice.advise")(
    function* (input: AdviceInput): Effect.fn.Return<string | undefined> {
      const placement = yield* readPlacementForThisOs(input.settings);
      if (placement.mode === "off") return undefined;
      const scope = yield* Effect.serviceOption(McpInvocationContext.McpInvocationContext);
      if (placement.mode === "enforce" && Option.isSome(scope)) {
        const handed = yield* takeNote(scope.value);
        if (handed !== undefined) return handed;
        // Enforce with no linked computers at all stays quiet and adds no note.
        const anyLinked = Option.isSome(links)
          ? (yield* links.value.list.pipe(Effect.orElseSucceed(() => []))).length > 0
          : false;
        if (!anyLinked) return undefined;
      }
      const { result, names, asked, slow } = yield* rank(input);
      return adviceText(result, names, asked, slow);
    },
    Effect.timeoutOption(ADVICE_TIMEOUT),
    Effect.flatMap(
      Option.match({
        onNone: () =>
          Effect.logWarning("placement advice timed out").pipe(Effect.as(NOTE_TIMED_OUT)),
        onSome: Effect.succeed,
      }),
    ),
    Effect.catchCause((cause) =>
      Effect.logWarning("placement advice failed", cause).pipe(Effect.as(NOTE_FAILED)),
    ),
  );

  return { advise, rank };
});
