/**
 * Fork (issue 3229): in Supervised, Codex asks before every tool of every tool server it loads.
 * By itself it runs a tool unasked when the tool's server says the tool only reads
 * (`readOnlyHint`), which the server decides alone. Codex takes the setting per server and only as
 * it loads a thread, so T3 names each server at the load and compares them again before each turn.
 * T3's own servers keep Codex's default: their hints are T3's.
 *
 * No imports: the proof against the real Codex runs this file as it is.
 */
type Json = null | boolean | number | string | ReadonlyArray<Json> | { readonly [key: string]: Json };
type Table = { readonly [key: string]: unknown };
export type CodexAsks = Readonly<Record<string, Json>>;

/** A row of `mcpServerStatus/list`, as far as this file reads it. */
export interface CodexLiveServer {
  readonly name: string;
  readonly pluginId?: string | null;
  readonly runtimeStatus?: string | null;
  readonly tools?: Readonly<Record<string, unknown>>;
}

const ASK = "prompt";
/** ChatGPT's apps: one server Codex adds by itself, set through `apps` and never by its name. */
const APPS_SERVER = "codex_apps";
/** T3's own servers (CodexAdapter sends them per thread). */
export const CODEX_T3_SERVERS: ReadonlySet<string> = new Set(["t3-code", "t3-code-direct"]);
/** The first Codex minor that reads every key below; an older one ignores what it does not know. */
const MIN_MINOR = 150;

const isTable = (value: unknown): value is Table =>
  typeof value === "object" && value !== null && !Array.isArray(value);
const tableOf = (value: unknown, key: string): Table => {
  const found = isTable(value) ? value[key] : undefined;
  return isTable(found) ? found : {};
};

/** `ask` for each tool named here, whatever it is set to now; `{}` when there is none. */
const askTools = (...names: ReadonlyArray<ReadonlyArray<string>>): { tools?: Json } => {
  const tools = [...new Set(names.flat())];
  return tools.length === 0
    ? {}
    : { tools: Object.fromEntries(tools.map((name) => [name, { approval_mode: ASK }])) };
};
/** The tools of a server or app its config gives a value of their own, which beats the default. */
const ownModes = (entry: unknown) =>
  Object.entries(tableOf(entry, "tools")).flatMap(([name, tool]) =>
    isTable(tool) && tool.approval_mode != null ? [name] : [],
  );

/** One app's entry: its own default, and each of its tools and accounts with a value of its own. */
const askApp = (app: unknown): Json => {
  const links = Object.keys(tableOf(app, "links"));
  return {
    default_tools_approval_mode: ASK,
    ...askTools(ownModes(app)),
    ...(links.length === 0
      ? {}
      : {
          links: Object.fromEntries(links.map((id) => [id, { default_tools_approval_mode: ASK }])),
        }),
  };
};
const askApps = (apps: Table): { [key: string]: Json } =>
  Object.fromEntries(
    Object.entries(apps).flatMap(([id, app]) =>
      id !== "_default" && isTable(app) ? [[id, askApp(app)]] : [],
    ),
  );

/** Whether Codex reads these keys; a version T3 cannot read counts as one that does not. */
export const codexReadsAsks = (
  version: { readonly major: number; readonly minor: number } | null | undefined,
) => version != null && (version.major > 0 || version.minor >= MIN_MINOR);

/** The live servers that have to ask: switched on, and not one of T3's own in the thread. */
export const codexForeignServers = (
  config: unknown,
  live: ReadonlyArray<CodexLiveServer>,
  t3Servers: ReadonlySet<string>,
) => {
  const configured = tableOf(config, "mcp_servers");
  return live.filter(
    ({ name, runtimeStatus }) =>
      runtimeStatus !== "disabled" &&
      !t3Servers.has(name) &&
      // An older Codex lists a switched-off server without its state.
      tableOf(configured, name).enabled !== false,
  );
};

/**
 * The thread config that makes every server ask: those of Codex's config (`config/read`, person and
 * project alike), ChatGPT's apps, and the plugins' in `live`, which config/read does not list. A
 * key for a server Codex has no definition of fails the thread, so nothing else is named.
 * `skip`: servers the request defines itself.
 */
export const codexAsks = (
  config: unknown,
  skip: ReadonlySet<string>,
  live: ReadonlyArray<CodexLiveServer> = [],
): CodexAsks => {
  const servers = Object.entries(tableOf(config, "mcp_servers")).filter(
    // Codex splits a key on every dot, and runs no server with one in its name.
    ([name, server]) => !skip.has(name) && !name.includes(".") && isTable(server),
  );
  const plugins: Record<string, { mcp_servers?: Record<string, Json>; apps?: Json }> = {};
  for (const [id, plugin] of Object.entries(tableOf(config, "plugins"))) {
    const apps = askApps(tableOf(plugin, "apps"));
    if (Object.keys(apps).length > 0) plugins[id] = { apps };
  }
  for (const { name, pluginId, tools } of live) {
    if (pluginId == null) continue;
    const set = tableOf(tableOf(tableOf(config, "plugins"), pluginId), "mcp_servers")[name];
    (plugins[pluginId] ??= {}).mcp_servers = {
      ...plugins[pluginId]?.mcp_servers,
      // A plugin can bring a looser value for one tool, so each tool it shows is named.
      [name]: {
        default_tools_approval_mode: ASK,
        ...askTools(Object.keys(tools ?? {}), ownModes(set)),
      },
    };
  }
  return {
    ...Object.fromEntries(
      servers.flatMap(([name, server]) => [
        [`mcp_servers.${name}.default_tools_approval_mode`, ASK],
        ...Object.entries(askTools(ownModes(server))).map(([key, tools]) => [
          `mcp_servers.${name}.${key}`,
          tools,
        ]),
      ]),
    ),
    apps: { _default: { default_tools_approval_mode: ASK }, ...askApps(tableOf(config, "apps")) },
    ...(Object.keys(plugins).length === 0 ? {} : { plugins: plugins as Json }),
  };
};

/** The servers a thread's config defines as a whole: the ones T3 itself adds. */
const definedServers = (sent: Table) =>
  Object.entries(sent).flatMap(([key, entry]) => {
    const name = /^mcp_servers\.([^.]+)$/.exec(key)?.[1];
    return name !== undefined && isTable(entry) ? [name] : [];
  });

/** What to put over the servers T3 sends with a thread, so that they and all others ask. */
export const codexAsksOver = (
  servers: CodexAsks,
  config: unknown,
  live: ReadonlyArray<CodexLiveServer> = [],
): CodexAsks => {
  const defined = definedServers(servers);
  return {
    ...Object.fromEntries(
      defined
        .filter((name) => !CODEX_T3_SERVERS.has(name))
        .map((name) => [
          `mcp_servers.${name}`,
          {
            ...(servers[`mcp_servers.${name}`] as Record<string, Json>),
            default_tools_approval_mode: ASK,
            // Codex joins this entry with one of the same name in its own config.
            ...askTools(ownModes(tableOf(config, "mcp_servers")[name])),
          },
        ]),
    ),
    ...codexAsks(config, new Set(defined), live),
  };
};

/** The live servers no key reaches: not in the config, no plugin's, and not ChatGPT's apps. */
export const codexUnreachedServers = (
  config: unknown,
  skip: ReadonlySet<string>,
  foreign: ReadonlyArray<CodexLiveServer>,
) => {
  const configured = tableOf(config, "mcp_servers");
  return foreign.flatMap(({ name, pluginId }) =>
    name === APPS_SERVER || pluginId != null || skip.has(name) || isTable(configured[name])
      ? []
      : [name],
  );
};

/** The asks in a config T3 sent, if it had them: only {@link codexAsks} writes this key. */
export const codexAsksIn = (sent: CodexAsks): CodexAsks | undefined =>
  sent.apps === undefined ? undefined : sent;

/** Whether a thread loaded with `loaded` already asks for everything `wanted` names. */
export const codexAsksCover = (loaded: Json | undefined, wanted: Json): boolean =>
  isTable(wanted)
    ? isTable(loaded) &&
      Object.entries(wanted).every(([key, value]) =>
        codexAsksCover((loaded as Record<string, Json>)[key], value as Json),
      )
    : loaded === wanted;
