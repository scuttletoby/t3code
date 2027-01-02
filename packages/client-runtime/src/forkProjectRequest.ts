import type { WS_METHODS } from "@t3tools/contracts";
import * as Effect from "effect/Effect";

import { withPiLimitText } from "./forkPiFolderLabels.ts";
import { type EnvironmentRpcInput, request } from "./rpc/client.ts";

/** A project change, with the refusal over unreadable Pi folder limits in the person's language. */
export const projectRequest = (
  tag: typeof WS_METHODS.projectsMutate,
  input: EnvironmentRpcInput<typeof WS_METHODS.projectsMutate>,
) => request(tag, input).pipe(Effect.mapError(withPiLimitText));
