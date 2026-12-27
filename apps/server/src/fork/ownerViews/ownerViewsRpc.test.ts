// `fork.ownerRead` / `fork.ownerAct` when a part is missing or broken: a server without the part or
// the registry answers `not_run` and does nothing, a read that fails or dies answers `failed`, a
// thread not on this server `thread_not_here`; never an empty list.
import { describe, expect, it } from "@effect/vitest";
import type { ThreadId } from "@t3tools/contracts/baseSchemas";
import * as Effect from "effect/Effect";

import * as OwnerViews from "./ownerViewsRpc.ts";

const THREAD = "thread:a" as ThreadId;

describe("owner views RPC (fork issue 2269)", () => {
  it.effect("no registry, or a part not registered: not_run, and a press does nothing", () =>
    Effect.gen(function* () {
      // An older layer set (or a test) without the registry.
      expect(yield* OwnerViews.read({ view: "steps" })).toEqual({
        view: "unavailable",
        why: "not_run",
      });
      let pressed = 0;
      yield* Effect.provide(
        Effect.gen(function* () {
          // Only guard approvals run here (a machine without the needs-you part).
          yield* OwnerViews.register({
            guardApprovals: Effect.succeed({ state: "read", approvals: [], more: 0, skipped: [] }),
            guardDecide: () =>
              Effect.sync(() => (pressed += 1)).pipe(Effect.as({ state: "unknown" as const })),
          });
          expect(yield* OwnerViews.read({ view: "roleQuestions", threadId: THREAD })).toEqual({
            view: "unavailable",
            why: "not_run",
          });
          expect(yield* OwnerViews.act({ act: "stepDone", id: "s1" })).toEqual({
            act: "unavailable",
            why: "not_run",
          });
          expect((yield* OwnerViews.read({ view: "guardApprovals" })).view).toBe("guardApprovals");
        }),
        OwnerViews.layer,
      );
      expect(pressed).toBe(0);
    }),
  );

  it.effect("a read that fails or dies is failed, a thread not here is thread_not_here", () =>
    Effect.gen(function* () {
      yield* OwnerViews.register({
        index: Effect.succeed("failed"),
        steps: Effect.die("store gone"),
        mirror: () => Effect.succeed(null),
      });
      const failed = { view: "unavailable", why: "failed" };
      expect(yield* OwnerViews.read({ view: "index" })).toEqual(failed);
      expect(yield* OwnerViews.read({ view: "steps" })).toEqual(failed);
      expect(yield* OwnerViews.read({ view: "mirror", threadId: THREAD })).toEqual({
        view: "unavailable",
        why: "thread_not_here",
      });
    }).pipe(Effect.provide(OwnerViews.layer)),
  );
});
