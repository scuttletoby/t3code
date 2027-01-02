/**
 * Fork (one place for owner asks, fork issue 2269): `fork.ownerRead` and `fork.ownerAct`, the owner
 * views of one machine over upstream's WebSocket RPC (its transport and auth), so a client reads and
 * answers every linked machine's prompt cards, owner questions, needs-you steps and guard approvals,
 * and drains it (issue 884), not only its own server. Each view's shape is the one its HTTP route answers.
 */
import * as Rpc from "effect/rpc/Rpc";
import * as Schema from "effect/Schema";

import { EnvironmentAuthorizationError } from "./auth.ts";
import { NonNegativeInt, ThreadId } from "./baseSchemas.ts";
import {
  GuardApprovalDecideAnswer,
  GuardApprovalDecideInput,
  GuardApprovals,
} from "./forkGuardApprovals.ts";
import {
  MachineDrainAnswer,
  MachineDrainStatus,
  MachineUndrainAnswer,
} from "./forkMachineDrain.ts";
import { NewestBuildRead } from "./forkNewestBuild.ts";
import { NeedsYouStepDoneAnswer, NeedsYouSteps } from "./forkNeedsYouSteps.ts";
import { PromptIndex, PromptMirror } from "./forkPromptMirror.ts";
import {
  RoleQuestionActionAnswer,
  RoleQuestionAnswerBody,
  RoleQuestionsRead,
} from "./forkRoleQuestions.ts";
import { EndUpdatePauseAnswer, UpdatePause } from "./forkUpdatePause.ts";
import { WaitingFacts } from "./forkWaitingFacts.ts";

/** The method names. Not in upstream's `WS_METHODS`: they are the fork's own. */
export const FORK_OWNER_READ_METHOD = "fork.ownerRead" as const;
export const FORK_OWNER_ACT_METHOD = "fork.ownerAct" as const;
export const FORK_UPDATE_PAUSE_METHOD = "fork.updatePause" as const;
export const FORK_END_UPDATE_PAUSE_METHOD = "fork.endUpdatePause" as const;

const NonEmptyId = Schema.String.check(Schema.isNonEmpty());

/** Which view to read. A view an older server does not know fails to decode there: not read. */
export const ForkOwnerReadInput = Schema.Union([
  Schema.Struct({ view: Schema.Literal("agentMemory") }),
  /** A thread's cards: its tasks' prompts and the prompt index's (the prompt mirror). */
  Schema.Struct({ view: Schema.Literal("mirror"), threadId: ThreadId }),
  /** Every open prompt with the thread that shows it (the "Waiting on you" rows). */
  Schema.Struct({ view: Schema.Literal("index") }),
  /** The machine's open needs-you steps. */
  Schema.Struct({ view: Schema.Literal("steps") }),
  /** A role thread's open kept questions. */
  Schema.Struct({ view: Schema.Literal("roleQuestions"), threadId: ThreadId }),
  /** Commands an agent guard refused, waiting on a person. */
  Schema.Struct({ view: Schema.Literal("guardApprovals") }),
  /** The machine's drain and whether its threads are at a safe point. */
  Schema.Struct({ view: Schema.Literal("machineDrain") }),
  /** Whether the machine still has no newer build for its system, after it answered so. */
  Schema.Struct({ view: Schema.Literal("newestBuild") }),
  /** Since when things wait here, and which owner questions to check again. */
  Schema.Struct({ view: Schema.Literal("waitingFacts") }),
]);
export type ForkOwnerReadInput = typeof ForkOwnerReadInput.Type;

export const ForkOwnerReadAnswer = Schema.Union([
  Schema.Struct({
    view: Schema.Literal("agentMemory"),
    takenBytes: NonNegativeInt,
    floorBytes: NonNegativeInt,
  }),
  Schema.Struct({ view: Schema.Literal("mirror"), mirror: PromptMirror }),
  Schema.Struct({ view: Schema.Literal("index"), index: PromptIndex }),
  Schema.Struct({ view: Schema.Literal("steps"), steps: NeedsYouSteps }),
  Schema.Struct({ view: Schema.Literal("roleQuestions"), questions: RoleQuestionsRead }),
  Schema.Struct({ view: Schema.Literal("guardApprovals"), approvals: GuardApprovals }),
  Schema.Struct({ view: Schema.Literal("machineDrain"), status: MachineDrainStatus }),
  Schema.Struct({ view: Schema.Literal("newestBuild"), read: NewestBuildRead }),
  Schema.Struct({ view: Schema.Literal("waitingFacts"), facts: WaitingFacts }),
  /**
   * The server cannot answer it: the part does not run there (`not_run`), the thread is not there
   * (`thread_not_here`), or the read failed now (`failed`). Never shown as "nothing waits".
   */
  Schema.Struct({
    view: Schema.Literal("unavailable"),
    why: Schema.Literals(["not_run", "thread_not_here", "failed"]),
  }),
]);
export type ForkOwnerReadAnswer = typeof ForkOwnerReadAnswer.Type;

/** A person's press on a card. */
export const ForkOwnerActInput = Schema.Union([
  /** Done on a needs-you step. */
  Schema.Struct({ act: Schema.Literal("stepDone"), id: NonEmptyId }),
  /** An answer to a role thread's kept questions. */
  Schema.Struct({ act: Schema.Literal("roleAnswer"), ...RoleQuestionAnswerBody.fields }),
  /** Dismiss of a role thread's kept questions. */
  Schema.Struct({ act: Schema.Literal("roleDismiss"), id: NonEmptyId }),
  /** Approve or Decline of a command an agent guard refused. */
  Schema.Struct({ act: Schema.Literal("guardDecide"), ...GuardApprovalDecideInput.fields }),
  /** The owner's Drain: no new work starts on the machine until an undrain. */
  Schema.Struct({ act: Schema.Literal("drain") }),
  /** The owner's Undrain: ends any drain, a sleep's too. */
  Schema.Struct({ act: Schema.Literal("undrain") }),
]);
export type ForkOwnerActInput = typeof ForkOwnerActInput.Type;

export const ForkOwnerActAnswer = Schema.Union([
  Schema.Struct({ act: Schema.Literal("stepDone"), answer: NeedsYouStepDoneAnswer }),
  Schema.Struct({
    act: Schema.Literals(["roleAnswer", "roleDismiss"]),
    answer: RoleQuestionActionAnswer,
  }),
  Schema.Struct({ act: Schema.Literal("guardDecide"), answer: GuardApprovalDecideAnswer }),
  Schema.Struct({ act: Schema.Literal("drain"), answer: MachineDrainAnswer }),
  Schema.Struct({ act: Schema.Literal("undrain"), answer: MachineUndrainAnswer }),
  /** The part does not run on that server: nothing was done. */
  Schema.Struct({ act: Schema.Literal("unavailable"), why: Schema.Literal("not_run") }),
]);
export type ForkOwnerActAnswer = typeof ForkOwnerActAnswer.Type;

export const WsForkOwnerReadRpc = Rpc.make(FORK_OWNER_READ_METHOD, {
  payload: ForkOwnerReadInput,
  success: ForkOwnerReadAnswer,
  error: EnvironmentAuthorizationError,
});

export const WsForkOwnerActRpc = Rpc.make(FORK_OWNER_ACT_METHOD, {
  payload: ForkOwnerActInput,
  success: ForkOwnerActAnswer,
  error: EnvironmentAuthorizationError,
});

/** The machine's update pause now, then each change; `null` while none is up. */
export const WsForkUpdatePauseRpc = Rpc.make(FORK_UPDATE_PAUSE_METHOD, {
  payload: Schema.Struct({}),
  success: Schema.NullOr(UpdatePause),
  error: EnvironmentAuthorizationError,
  stream: true,
});

/** Not one of `fork.ownerAct`'s: it needs the right to update the machine, not only to run agents. */
export const WsForkEndUpdatePauseRpc = Rpc.make(FORK_END_UPDATE_PAUSE_METHOD, {
  payload: Schema.Struct({ raisedAt: Schema.String }),
  success: EndUpdatePauseAnswer,
  error: EnvironmentAuthorizationError,
});
