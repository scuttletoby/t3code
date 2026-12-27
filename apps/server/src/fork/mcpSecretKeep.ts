/**
 * Fork: a `{ stored: true }` MCP secret goes only where it was stored. Refused: a moved http URL,
 * stdio command or args; any other env entry changed beside a kept stdio secret; a kept OAuth client
 * secret on an entry that pins an `issuer` or `tokenEndpoint` (the save would drop the pin).
 */
import type { McpServerTransport, McpStdioTransport } from "@t3tools/contracts/agentTools";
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

const keptVariables = (server: ServerUpdate) =>
  Object.entries((server.command === undefined ? server.headers : server.env) ?? {}).flatMap(
    ([name, value]) => (isStored(value) ? [name] : []),
  );

const keptOAuthSecret = (server: ServerUpdate) => isStored(server.oauth?.clientSecret);

const sameArgs = (a: ReadonlyArray<string>, b: ReadonlyArray<string>) =>
  a.length === b.length && a.every((arg, index) => arg === b[index]);

/**
 * The env names a kept stdio secret would see changed: one added, one removed, a plain value that
 * differs, or a plain value put where a secret was. A kept value is checked upstream, and a new
 * `secretRef` is fine only for a name that already holds a secret (the caller picks the name and
 * the `prefix`).
 */
const envChanged = (env: { readonly [name: string]: unknown }, transport: McpStdioTransport) => {
  const before = new Map(transport.env.map((variable) => [variable.name, variable]));
  const changed = Object.entries(env).flatMap(([name, value]) => {
    const was = before.get(name);
    const same = isStored(value)
      ? true
      : typeof value === "string"
        ? was?.sensitive === false && was.value === value
        : was?.sensitive === true;
    return same ? [] : [name];
  });
  return [...changed, ...[...before.keys()].filter((name) => !(name in env))];
};

/** Why the update would send a kept secret somewhere new, if it would. */
const moved = (server: ServerUpdate, transport: McpServerTransport) => {
  const kept = [
    ...keptVariables(server),
    ...(keptOAuthSecret(server) ? ["the OAuth client secret"] : []),
  ];
  const keep = `give ${kept.join(", ")} a new \`secretRef\` (or a value)`;
  if (transport.type === "http") {
    if (server.url !== undefined && server.url !== transport.url) {
      return `A stored secret stays with the URL it was stored for: ${keep} to change the URL.`;
    }
    const pin = transport.oauth?.issuer ?? transport.oauth?.tokenEndpoint;
    return keptOAuthSecret(server) && pin !== undefined
      ? `A stored OAuth client secret stays with the issuer it was stored for (${pin}), which this tool cannot keep: give the OAuth client secret a new \`secretRef\` (or a value), or edit the server in settings.`
      : undefined;
  }
  if (server.command === undefined) return undefined;
  if (server.command !== transport.command) {
    return `A stored secret stays with the command it was stored for: ${keep} to change the command.`;
  }
  if (!sameArgs(server.args ?? [], transport.args)) {
    return `A stored secret stays with the args it was stored for: ${keep} to change the args.`;
  }
  const env = envChanged(server.env ?? {}, transport);
  return env.length === 0
    ? undefined
    : `A stored secret stays with the env it was stored for (${env.join(", ")} added, removed or changed): ${keep} to change the env.`;
};

export const refuseMoved = <E>(
  server: ServerUpdate,
  transport: McpServerTransport | undefined,
  invalid: (message: string) => E,
): Effect.Effect<void, E> => {
  const keeps = keptVariables(server).length > 0 || keptOAuthSecret(server);
  const reason = transport === undefined || !keeps ? undefined : moved(server, transport);
  return reason === undefined ? Effect.void : Effect.fail(invalid(reason));
};
