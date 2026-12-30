import * as Rpc from "effect/rpc/Rpc";
import * as Schema from "effect/Schema";
import { EnvironmentAuthorizationError } from "./auth.ts";
import { ProviderInstanceId } from "./providerInstance.ts";

export const LOCAL_MODEL_INSTANCE = ProviderInstanceId.make("pi_t3_local");
export const LocalModelMode = Schema.Literals(["room", "full"]);
export type LocalModelMode = typeof LocalModelMode.Type;

export const LocalModelWish = Schema.Literals(["Coding", "Writing and questions"]);
export type LocalModelWish = typeof LocalModelWish.Type;

export const LocalModelReport = Schema.Struct({
  summary: Schema.String,
  choices: Schema.Array(
    Schema.Struct({
      id: Schema.String,
      name: Schema.String,
      abilities: Schema.optionalKey(Schema.Array(LocalModelWish)),
      reason: Schema.String,
      fits: Schema.Boolean,
      suggested: Schema.Boolean,
      downloadGB: Schema.Number,
    }),
  ),
});
export type LocalModelReport = typeof LocalModelReport.Type;
export const WsLocalModelRpc = Rpc.make("fork.localModel", {
  payload: Schema.Struct({
    action: Schema.Literals(["inspect", "stop"]),
    mode: LocalModelMode,
    wish: Schema.optionalKey(LocalModelWish),
  }),
  success: LocalModelReport,
  error: EnvironmentAuthorizationError,
});
