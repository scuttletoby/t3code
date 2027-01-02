import * as NodeServices from "@effect/platform-node/NodeServices";
import { assert, it, vi } from "@effect/vitest";
import { ORCHESTRATION_PROTOCOL_VERSION } from "@t3tools/contracts";
import * as Effect from "effect/Effect";
import { Command } from "effect/cli";

import { sshHelperCommand } from "../cli/sshHelper.ts";

it.effect("tells an app which protocol this build speaks, and nothing else", () =>
  Effect.gen(function* () {
    const write = vi.spyOn(process.stdout, "write").mockReturnValue(true);
    const printed = yield* Command.runWith(sshHelperCommand, { version: "0.0.0" })([
      "orchestration-protocol",
    ]).pipe(
      Effect.map(() => write.mock.calls.map(([text]) => text)),
      Effect.ensuring(Effect.sync(() => write.mockRestore())),
    );
    assert.deepEqual(printed, [String(ORCHESTRATION_PROTOCOL_VERSION)]);
  }).pipe(Effect.provide(NodeServices.layer)),
);
