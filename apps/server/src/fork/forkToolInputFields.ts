/**
 * Fork: the fork's own fields on upstream tools' input. Agents see them, but their bytes are the
 * fork's: upstream's budget test measures each tool without them, and ForkAgentContextBudget.test.ts
 * counts them against forkAgentContextBudget.json.
 */
import * as Predicate from "effect/Predicate";

/**
 * Each upstream tool's fork input fields, by tool name. `list[].field` is a field of each item of
 * the array `list` (create_threads' requests).
 */
export const FORK_INPUT_FIELDS: Readonly<Record<string, ReadonlyArray<string>>> = {
  create_threads: ["threads[].outsideInput"],
  delegate_task: ["narrowMcpProfile"],
  t3_environment_link: ["withdraw"],
  t3_pending_request: ["decision", "withdraw"],
  t3_thread_launch: ["outsideInput"],
  t3_thread_send_attachments: ["environmentId"],
};

type Json = { readonly [key: string]: unknown };

/** `schema` without the object fields `fields` names; nested ones in their array's items. */
const without = (schema: Json, fields: ReadonlyArray<string>): Json => {
  const properties = schema.properties;
  if (!Predicate.isObject(properties)) return schema;
  const own = fields.filter((field) => !field.includes("[]."));
  const kept = Object.fromEntries(
    Object.entries(properties)
      .filter(([name]) => !own.includes(name))
      .map(([name, property]) => {
        const inner = fields.flatMap((field) =>
          field.startsWith(`${name}[].`) ? [field.slice(name.length + 3)] : [],
        );
        if (inner.length === 0 || !Predicate.isObject(property)) return [name, property];
        const items = property.items;
        return Predicate.isObject(items)
          ? [name, { ...property, items: without(items, inner) }]
          : [name, property];
      }),
  );
  const required = Array.isArray(schema.required)
    ? { required: schema.required.filter((name: unknown) => !own.includes(String(name))) }
    : {};
  return { ...schema, properties: kept, ...required };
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
  if (!Predicate.isObject(schema.properties)) return {};
  return { inputSchema: without(schema, fields) };
};
