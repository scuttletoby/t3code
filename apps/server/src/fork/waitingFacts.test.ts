import * as NodeServices from "@effect/platform-node/NodeServices";
import { assert, it } from "@effect/vitest";
import type { ServerProvider } from "@t3tools/contracts";
import * as Effect from "effect/Effect";
import * as FileSystem from "effect/FileSystem";
import * as Path from "effect/Path";

import { readQuestionChecks, type WaitingSince, waitingSince } from "./waitingFacts.ts";

const provider = (status: ServerProvider["auth"]["status"]) => [
  { instanceId: "claude" as ServerProvider["instanceId"], auth: { status } },
];

it("a sign-out's start is kept over restarts, and left out when nobody saw it begin", () => {
  const see = (
    before: WaitingSince | null,
    status: ServerProvider["auth"]["status"],
    now: number,
    version = "1.0.0",
  ) => waitingSince(before, version, provider(status), now);

  // Signed out already when this is first read: no time to show.
  const unseen = see(null, "unauthenticated", 1_000);
  assert.deepStrictEqual(unseen.providers, { claude: { signedOut: true, since: null } });

  const signedIn = see(unseen, "authenticated", 2_000);
  const signedOut = see(signedIn, "unauthenticated", 3_000);
  assert.strictEqual(signedOut.providers.claude?.since, 3_000);
  // Read again, a check that failed, and a restart change nothing (so nothing is written).
  assert.strictEqual(see(signedOut, "unauthenticated", 4_000), signedOut);
  assert.strictEqual(see(signedOut, "unknown", 5_000), signedOut);

  const updated = see(signedOut, "unauthenticated", 6_000, "1.1.0");
  assert.deepStrictEqual(updated.build, { version: "1.1.0", since: 6_000 });
  assert.strictEqual(updated.providers.claude?.since, 3_000);
});

it.effect("the daily check's files: none yet is nothing flagged, a broken one is unreadable", () =>
  Effect.gen(function* () {
    const fs = yield* FileSystem.FileSystem;
    const path = yield* Path.Path;
    const root = yield* fs.makeTempDirectoryScoped();
    const folder = path.join(root, "question-checks");
    assert.deepStrictEqual(yield* readQuestionChecks(folder), { state: "read", questions: [] });

    yield* fs.makeDirectory(folder);
    yield* fs.writeFileString(
      path.join(folder, "example__app.json"),
      JSON.stringify({
        version: 1,
        repository: "example/app",
        checkedAt: 5,
        questions: [{ number: 3, reason: "issue-closed", issue: 8 }],
      }),
    );
    assert.deepStrictEqual(yield* readQuestionChecks(folder), {
      state: "read",
      questions: [
        { repository: "example/app", number: 3, reason: "issue-closed", issue: 8, checkedAt: 5 },
      ],
    });

    yield* fs.writeFileString(path.join(folder, "example__site.json"), "{");
    assert.deepStrictEqual(yield* readQuestionChecks(folder), { state: "unreadable" });
  }).pipe(Effect.scoped, Effect.provide(NodeServices.layer)),
);
