/**
 * Fork: upstream stores built on the SqlClient fork code is handed. A plain `Effect.provide(layer)`
 * inside another layer's build reuses that build's memoized copy of `layer`, built on another
 * SqlClient; `local` builds it here, on `sql`.
 */
import * as NodeCrypto from "@effect/platform-node/NodeCrypto";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import * as SqlClient from "effect/sql/SqlClient";

import * as ProjectionStore from "../orchestration-v2/ProjectionStore.ts";

/** `service` from `layer`, built on `sql` alone, never a copy memoized on another SqlClient. */
export const serviceOnSql = <S, ROut, E>(
  service: Effect.Effect<S, never, ROut>,
  layer: Layer.Layer<ROut, E, SqlClient.SqlClient>,
  sql: SqlClient.SqlClient,
): Effect.Effect<S, E> =>
  service.pipe(
    Effect.provide(layer, { local: true }),
    Effect.provideService(SqlClient.SqlClient, sql),
  );

/** Upstream's thread store on `sql` (its layer needs a Digest, so the store gets its own). */
export const projectionStoreOn = (sql: SqlClient.SqlClient) =>
  serviceOnSql(
    ProjectionStore.ProjectionStoreV2,
    ProjectionStore.layer.pipe(Layer.provide(NodeCrypto.layerDigest)),
    sql,
  );
