/**
 * Fork: the fork's own fields on upstream tools' input. Agents see them, but their bytes are the
 * fork's: upstream's budget test measures each tool without them, and ForkAgentContextBudget.test.ts
 * counts them against forkAgentContextBudget.json.
 */
import * as Predicate from "effect/Predicate";

/** Each upstream tool's fork input fields, by tool name. */
export const FORK_INPUT_FIELDS: Readonly<Record<string, ReadonlyArray<string>>> = {
  delegate_task: ["narrowMcpProfile"],
  t3_pending_request: ["decision"],
};

/**
 * `{ inputSchema }` without the tool's fork fields, to spread over upstream's measured entry; `{}`
 * for a tool with none, so it is measured exactly as upstream measures it.
 */
export const withoutForkInputFields = (tool: {
  readonly name: string;
  readonly inputSchema: unknown;
}): { readonly inputSchema?: unknown } => {
  const fields = Object.hasOwn(FORK_INPUT_FIELDS, tool.name)
    ? FORK_INPUT_FIELDS[tool.name]
    : undefined;
  const schema = tool.inputSchema;
  if (fields === undefined || !Predicate.isObject(schema)) return {};
  const properties = schema.properties;
  if (!Predicate.isObject(properties)) return {};
  const kept = Object.fromEntries(
    Object.entries(properties).filter(([name]) => !fields.includes(name)),
  );
  const required = Array.isArray(schema.required)
    ? { required: schema.required.filter((name: unknown) => !fields.includes(String(name))) }
    : {};
  return { inputSchema: { ...schema, properties: kept, ...required } };
};
