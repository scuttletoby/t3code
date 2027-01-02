import * as Rpc from "effect/rpc/Rpc";
import * as Schema from "effect/Schema";
import { EnvironmentAuthorizationError } from "./auth.ts";
import { EnvironmentId } from "./baseSchemas.ts";
import { ProviderDriverKind, ProviderInstanceId } from "./providerInstance.ts";

export const RemoteTaskProvider = Schema.Struct({
  instanceId: ProviderInstanceId,
  driver: ProviderDriverKind,
  displayName: Schema.optional(Schema.String),
  accentColor: Schema.optional(Schema.String),
});
export type RemoteTaskProvider = typeof RemoteTaskProvider.Type;

export const WsRemoteTaskProviders = Rpc.make("fork.remoteTaskProviders", {
  payload: Schema.Struct({ environmentId: EnvironmentId }),
  success: Schema.Struct({ providers: Schema.Array(RemoteTaskProvider) }),
  error: EnvironmentAuthorizationError,
});
