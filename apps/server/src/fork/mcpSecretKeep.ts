/**
 * Fork: a `{ stored: true }` MCP secret goes only where it was stored. An update that moves the
 * http URL, or the stdio command or args, of its entry is refused; a new `secretRef` or a plain
 * value is fine.
 */
import type { McpServerTransport } from "@t3tools/contracts";
import * as Effect from "effect/Effect";

/** The parts of a `t3_mcp_server_update` server this check reads. */
interface ServerUpdate {
  readonly command?: string;
  readonly args?: ReadonlyArray<string>;
  readonly env?: { readonly [name: string]: unknown };
  readonly url?: string;
  readonly headers?: { readonly [name: string]: unknown };
  readonly oauth?: { readonly clientSecret?: unknown };
}

const isStored = (value: unknown) =>
  typeof value === "object" && value !== null && "stored" in value;

const keptSecrets = (server: ServerUpdate) => [
  ...Object.entries((server.command === undefined ? server.headers : server.env) ?? {}).flatMap(
    ([name, value]) => (isStored(value) ? [name] : []),
  ),
  ...(isStored(server.oauth?.clientSecret) ? ["the OAuth client secret"] : []),
];

const sameArgs = (a: ReadonlyArray<string>, b: ReadonlyArray<string>) =>
  a.length === b.length && a.every((arg, index) => arg === b[index]);

/** What the update moves away from the entry's transport, if a kept secret would follow it. */
const moved = (server: ServerUpdate, transport: McpServerTransport) => {
  if (transport.type === "http") {
    return server.url !== undefined && server.url !== transport.url ? "URL" : undefined;
  }
  if (server.command === undefined) return undefined;
  if (server.command !== transport.command) return "command";
  return sameArgs(server.args ?? [], transport.args) ? undefined : "args";
};

export const refuseMoved = <E>(
  server: ServerUpdate,
  transport: McpServerTransport | undefined,
  invalid: (message: string) => E,
): Effect.Effect<void, E> => {
  const kept = keptSecrets(server);
  const change =
    transport === undefined || kept.length === 0 ? undefined : moved(server, transport);
  return change === undefined
    ? Effect.void
    : Effect.fail(
        invalid(
          `A stored secret stays with the ${change} it was stored for: give ${kept.join(", ")} a new \`secretRef\` (or a value) to change the ${change}.`,
        ),
      );
};
