/**
 * Fork: the ways to start a program, with the gate of a protected project in front of git
 * (fork/protectedRepositories.ts): the server's, and the one of a command in a process of its own.
 */
import * as NodeServices from "@effect/platform-node/NodeServices";
import * as Effect from "effect/Effect";
import * as Latch from "effect/Latch";
import * as Layer from "effect/Layer";
import * as ChildProcessSpawner from "effect/process/ChildProcessSpawner";

import { gatedSpawner, type KnownRecord, RepositoryGate } from "./protectedRepositories.ts";

/** In front of the server's one launcher (process/ProcessLauncher.ts), wherever server.ts has it. */
export const layerServer = Layer.effect(
  ChildProcessSpawner.ChildProcessSpawner,
  Effect.gen(function* () {
    const native = yield* ChildProcessSpawner.ChildProcessSpawner;
    return gatedSpawner(native, yield* RepositoryGate);
  }),
);

const ONLY_THE_APP =
  "This computer has a protected project, so T3 reads git only from the app, for that project.";

/**
 * For commands in a process of their own that read git (`t3 thread`, `t3 project`): they cannot
 * place a project, so with a record git does not start there. The policy is read when git is wanted.
 */
export const layerCli = Layer.effect(
  ChildProcessSpawner.ChildProcessSpawner,
  Effect.gen(function* () {
    const native = yield* ChildProcessSpawner.ChildProcessSpawner;
    const services = yield* Effect.context<NodeServices.NodeServices>();
    const refusal = yield* Effect.cached(
      Effect.promise(() => import("./protectedGate.ts")).pipe(
        Effect.flatMap(({ recordIsThere }) => recordIsThere),
        Effect.provide(services),
        Effect.map((there) => (there ? ONLY_THE_APP : undefined)),
      ),
    );
    const gate: KnownRecord = { read: Latch.makeUnsafe(true), refusal: () => refusal };
    return gatedSpawner(native, gate);
  }),
).pipe(Layer.provide(NodeServices.layer));

/** The same for one piece of work. */
export const withCliGate = <A, E, R>(work: Effect.Effect<A, E, R>) =>
  Effect.provide(work, layerCli);
