/**
 * Fork: reads a linked environment's tool answer as it was written, and says where one that cannot
 * be read failed. Used by peer/PeerMcpClient.ts.
 */
import { type EnvironmentId, OrchestratorMcpFailure } from "@t3tools/contracts";
import * as Effect from "effect/Effect";
import * as Schema from "effect/Schema";
import * as SchemaIssue from "effect/SchemaIssue";

/** The T3 Code versions of this environment and the one that answered. */
interface Versions {
  readonly here: { readonly serverVersion: string };
  readonly there: { readonly serverVersion: string };
}

/**
 * The codec the peer's toolkit encodes a tool's result with. The plain schema differs from it: an
 * optional field set to `undefined` is sent as `null`, which only this codec reads back.
 */
export const asSent = <S extends Schema.Decoder<unknown>>(success: S): S =>
  Schema.toCodecJson(success) as unknown as S;

const schemaIssues = SchemaIssue.makeFormatterStandardSchemaV1();

/** Logs the paths only, never an issue's message: that can quote the value. */
export const logUnreadable =
  (
    { environmentId, tool }: { readonly environmentId: EnvironmentId; readonly tool: string },
    { here, there }: Versions,
  ) =>
  (error: Schema.SchemaError) =>
    Effect.logWarning("peer-mcp.answer-unreadable", {
      environmentId,
      tool,
      serverVersion: here.serverVersion,
      peerServerVersion: there.serverVersion,
      paths: [
        ...new Set(
          schemaIssues(error.issue).issues.map(({ path }) => (path ?? []).map(String).join(".")),
        ),
      ],
    });

/** Updating helps only when the versions differ, and the call may have run either way. */
export const unreadable =
  ({ here, there }: Versions) =>
  (refused: OrchestratorMcpFailure) =>
    new OrchestratorMcpFailure({
      code: refused.code,
      message: `${
        here.serverVersion === there.serverVersion
          ? `The linked environment answered, but this environment could not read the answer. Both run T3 Code ${here.serverVersion}, so updating will not help; the server log here names the field.`
          : refused.message
      } The call may still have run there. Do not repeat a send or launch unless reading there shows it did not arrive.`,
    });
