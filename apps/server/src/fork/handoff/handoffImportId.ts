/**
 * Fork: the handoff id a linked environment sends with `t3_thread_import`. Here it names the new
 * checkout's folder (`handoff-<id>`), its git refs (`refs/t3code/handoff/<id>/…`) and a git index
 * file, so only letters, digits, `-` and `_` pass: no `/`, `.`, `..`, space or ref syntax. Ids T3
 * makes are 32 hex digits; the contract still caps the length.
 */
import * as McpSchema from "effect/ai/McpSchema";
import * as Predicate from "effect/Predicate";
import * as Schema from "effect/Schema";

const THREAD_IMPORT_TOOL = "t3_thread_import";

const SAFE_HANDOFF_ID = /^[A-Za-z0-9][A-Za-z0-9_-]*$/;

export const HANDOFF_ID_REFUSED = `T3 refused "${THREAD_IMPORT_TOOL}": source.handoffId may hold only letters, digits, "-" and "_", starting with a letter or digit, since it names a folder and git refs here.`;

/** The JSON-RPC error a refused import gets (invalid params); its message is the plain reason. */
export class HandoffIdRefused extends Schema.Error<HandoffIdRefused>("HandoffIdRefused")({
  ...McpSchema.McpErrorBase.fields,
  _tag: Schema.tag("HandoffIdRefused"),
  code: Schema.tag(-32602),
}) {}

const field = (value: unknown, key: string): unknown =>
  Predicate.hasProperty(value, key) ? value[key] : undefined;

/**
 * True when a `tools/call` of `target` with `payload` (the call: `{ name, arguments }`) is an import
 * whose handoff id is unsafe. A missing or non-text id is left to the tool's own schema. The id is
 * read as the schema keeps it: trimmed.
 */
export function unsafeHandoffImport(target: string, payload: unknown): boolean {
  if (target !== THREAD_IMPORT_TOOL) return false;
  const id = field(field(field(payload, "arguments"), "source"), "handoffId");
  return typeof id === "string" && id.trim() !== "" && !SAFE_HANDOFF_ID.test(id.trim());
}
