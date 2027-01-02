/**
 * Fork (fork issue 2269): `fork.ownerRead` / `fork.ownerAct`, this machine's owner views over upstream's
 * WebSocket RPC. Each view's route layer registers its read and act here as it is built, with its own
 * store and lock, so an HTTP press and an RPC press share them. A view not registered is `unavailable`.
 */
import type {
  EndUpdatePauseAnswer,
  ForkOwnerActAnswer,
  ForkOwnerActInput,
  ForkOwnerReadAnswer,
  ForkOwnerReadInput,
  GuardApprovalDecideAnswer,
  GuardApprovalDecideInput,
  GuardApprovals,
  MachineDrainAnswer,
  MachineDrainStatus,
  MachineUndrainAnswer,
  NeedsYouStepDoneAnswer,
  NeedsYouSteps,
  NewestBuildRead,
  PromptIndex,
  PromptMirror,
  RoleQuestionActionAnswer,
  RoleQuestionAnswerBody,
  RoleQuestionsRead,
  ThreadId,
  UpdatePause,
  WaitingFacts,
} from "@t3tools/contracts";
import * as Context from "effect/Context";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as Option from "effect/Option";
import * as Ref from "effect/Ref";
import * as Stream from "effect/Stream";

/**
 * What a view's layer gives. A read that fails (`"failed"`), or a mirror read of a thread that is
 * not here (`null`), answers `unavailable`.
 */
export interface OwnerViewParts {
  readonly agentMemory: Effect.Effect<{
    readonly takenBytes: number;
    readonly floorBytes: number;
  } | null>;
  readonly mirror: (threadId: ThreadId) => Effect.Effect<PromptMirror | null | "failed">;
  readonly index: Effect.Effect<PromptIndex | "failed">;
  readonly steps: Effect.Effect<NeedsYouSteps>;
  readonly stepDone: (id: string) => Effect.Effect<NeedsYouStepDoneAnswer>;
  readonly roleQuestions: (threadId: ThreadId) => Effect.Effect<RoleQuestionsRead>;
  readonly roleAnswer: (
    body: RoleQuestionAnswerBody,
  ) => Effect.Effect<RoleQuestionActionAnswer["state"]>;
  readonly roleDismiss: (id: string) => Effect.Effect<RoleQuestionActionAnswer["state"]>;
  readonly guardApprovals: Effect.Effect<GuardApprovals>;
  readonly guardDecide: (
    input: GuardApprovalDecideInput,
  ) => Effect.Effect<GuardApprovalDecideAnswer>;
  readonly machineDrain: Effect.Effect<MachineDrainStatus | "failed">;
  readonly drain: Effect.Effect<MachineDrainAnswer>;
  readonly undrain: Effect.Effect<MachineUndrainAnswer>;
  readonly newestBuild: Effect.Effect<NewestBuildRead>;
  readonly waitingFacts: Effect.Effect<WaitingFacts>;
  readonly updatePause: Stream.Stream<UpdatePause | null>;
  readonly endUpdatePause: (raisedAt: string) => Effect.Effect<EndUpdatePauseAnswer>;
}

export class OwnerViews extends Context.Service<
  OwnerViews,
  {
    readonly register: (parts: Partial<OwnerViewParts>) => Effect.Effect<void>;
    readonly parts: Effect.Effect<Partial<OwnerViewParts>>;
  }
>()("t3/fork/ownerViews/ownerViewsRpc/OwnerViews") {}

/** One per server (fork/forkLayers.ts `layerRuntimeServices`), so the routes and /ws share it. */
export const layer = Layer.effect(
  OwnerViews,
  Effect.gen(function* () {
    const registered = yield* Ref.make<Partial<OwnerViewParts>>({});
    return OwnerViews.of({
      register: Effect.fn("OwnerViews.register")(function* (parts: Partial<OwnerViewParts>) {
        yield* Ref.update(registered, (before) => ({ ...before, ...parts }));
      }),
      parts: Ref.get(registered),
    });
  }),
);

/** A view layer's registration; a server (or test) without the registry skips it. */
export const register = (parts: Partial<OwnerViewParts>): Effect.Effect<void> =>
  Effect.serviceOption(OwnerViews).pipe(
    Effect.flatMap(
      Option.match({ onNone: () => Effect.void, onSome: (views) => views.register(parts) }),
    ),
  );

const partsNow: Effect.Effect<Partial<OwnerViewParts>> = Effect.serviceOption(OwnerViews).pipe(
  Effect.flatMap(
    Option.match({ onNone: () => Effect.succeed({}), onSome: (views) => views.parts }),
  ),
);

const unavailableRead = (
  why: Extract<ForkOwnerReadAnswer, { view: "unavailable" }>["why"],
): ForkOwnerReadAnswer => ({ view: "unavailable", why });

/** A read that dies is `unavailable` with why: one broken store never fails the call. */
const orUnavailable = (read: Effect.Effect<ForkOwnerReadAnswer>) =>
  read.pipe(
    Effect.catchCause((cause) =>
      Effect.logWarning("owner views: a read failed", { cause }).pipe(
        Effect.as(unavailableRead("failed")),
      ),
    ),
  );

/** The handler upstream's ws.ts calls for `fork.ownerRead`. */
export const read = (input: ForkOwnerReadInput): Effect.Effect<ForkOwnerReadAnswer> =>
  Effect.flatMap(partsNow, (parts) => {
    switch (input.view) {
      case "agentMemory":
        return parts.agentMemory === undefined
          ? Effect.succeed(unavailableRead("not_run"))
          : orUnavailable(
              Effect.map(parts.agentMemory, (sample): ForkOwnerReadAnswer =>
                sample === null ? unavailableRead("failed") : { view: "agentMemory", ...sample },
              ),
            );
      case "mirror":
        return parts.mirror === undefined
          ? Effect.succeed(unavailableRead("not_run"))
          : orUnavailable(
              parts
                .mirror(input.threadId)
                .pipe(
                  Effect.map((mirror): ForkOwnerReadAnswer =>
                    mirror === "failed"
                      ? unavailableRead("failed")
                      : mirror === null
                        ? unavailableRead("thread_not_here")
                        : { view: "mirror", mirror },
                  ),
                ),
            );
      case "index":
        return parts.index === undefined
          ? Effect.succeed(unavailableRead("not_run"))
          : orUnavailable(
              Effect.map(parts.index, (index): ForkOwnerReadAnswer =>
                index === "failed" ? unavailableRead("failed") : { view: "index", index },
              ),
            );
      case "steps":
        return parts.steps === undefined
          ? Effect.succeed(unavailableRead("not_run"))
          : orUnavailable(Effect.map(parts.steps, (steps) => ({ view: "steps", steps })));
      case "roleQuestions":
        return parts.roleQuestions === undefined
          ? Effect.succeed(unavailableRead("not_run"))
          : orUnavailable(
              Effect.map(parts.roleQuestions(input.threadId), (questions) => ({
                view: "roleQuestions",
                questions,
              })),
            );
      case "guardApprovals":
        return parts.guardApprovals === undefined
          ? Effect.succeed(unavailableRead("not_run"))
          : orUnavailable(
              Effect.map(parts.guardApprovals, (approvals) => ({
                view: "guardApprovals",
                approvals,
              })),
            );
      case "machineDrain":
        return parts.machineDrain === undefined
          ? Effect.succeed(unavailableRead("not_run"))
          : orUnavailable(
              Effect.map(parts.machineDrain, (status): ForkOwnerReadAnswer =>
                status === "failed" ? unavailableRead("failed") : { view: "machineDrain", status },
              ),
            );
      case "newestBuild":
        return parts.newestBuild === undefined
          ? Effect.succeed(unavailableRead("not_run"))
          : orUnavailable(Effect.map(parts.newestBuild, (read) => ({ view: "newestBuild", read })));
      case "waitingFacts":
        return parts.waitingFacts === undefined
          ? Effect.succeed(unavailableRead("not_run"))
          : orUnavailable(
              Effect.map(parts.waitingFacts, (facts) => ({ view: "waitingFacts", facts })),
            );
    }
  });

const unavailableAct: ForkOwnerActAnswer = { act: "unavailable", why: "not_run" };

/** The handler upstream's ws.ts calls for `fork.ownerAct`. */
export const act = (input: ForkOwnerActInput): Effect.Effect<ForkOwnerActAnswer> =>
  Effect.flatMap(partsNow, (parts): Effect.Effect<ForkOwnerActAnswer> => {
    switch (input.act) {
      case "stepDone":
        return parts.stepDone === undefined
          ? Effect.succeed(unavailableAct)
          : Effect.map(parts.stepDone(input.id), (answer) => ({ act: "stepDone", answer }));
      case "roleAnswer":
        return parts.roleAnswer === undefined
          ? Effect.succeed(unavailableAct)
          : Effect.map(parts.roleAnswer({ id: input.id, answers: input.answers }), (state) => ({
              act: "roleAnswer",
              answer: { state },
            }));
      case "roleDismiss":
        return parts.roleDismiss === undefined
          ? Effect.succeed(unavailableAct)
          : Effect.map(parts.roleDismiss(input.id), (state) => ({
              act: "roleDismiss",
              answer: { state },
            }));
      case "guardDecide":
        return parts.guardDecide === undefined
          ? Effect.succeed(unavailableAct)
          : Effect.map(
              parts.guardDecide({
                id: input.id,
                decision: input.decision,
                commandSha256: input.commandSha256,
                cwd: input.cwd,
              }),
              (answer) => ({ act: "guardDecide", answer }),
            );
      case "drain":
        return parts.drain === undefined
          ? Effect.succeed(unavailableAct)
          : Effect.map(parts.drain, (answer) => ({ act: "drain", answer }));
      case "undrain":
        return parts.undrain === undefined
          ? Effect.succeed(unavailableAct)
          : Effect.map(parts.undrain, (answer) => ({ act: "undrain", answer }));
    }
  });

/** The handler upstream's ws.ts calls for `fork.updatePause`. */
export const watchUpdatePause: Stream.Stream<UpdatePause | null> = Stream.unwrap(
  Effect.map(partsNow, (parts) => parts.updatePause ?? Stream.succeed(null)),
);

/** The handler upstream's ws.ts calls for `fork.endUpdatePause`. */
export const endUpdatePause = (input: {
  readonly raisedAt: string;
}): Effect.Effect<EndUpdatePauseAnswer> =>
  Effect.flatMap(
    partsNow,
    (parts): Effect.Effect<EndUpdatePauseAnswer> =>
      parts.endUpdatePause?.(input.raisedAt) ?? Effect.succeed({ state: "none" }),
  );
