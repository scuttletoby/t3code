/**
 * Fork (dynamic slots D8): the free/v1 answer reader (fork-kit/common/FREE.md) in TypeScript, for the slot
 * gate's ask of the host kit (`KitFacts.ts`). It judges an answer as `free_contract.judge` does
 * (fork-kit/common/free_contract.py), and passes the same cases (packages/shared/src/capacity/free-fixtures.json).
 */

const FREE_EXIT = 0;
const BUSY_EXIT = 75;
/** The most a free script may print on stdout. */
export const FREE_MAX_BYTES = 4096;
/** Facts further than this from the reader's clock (either way) are not available. */
const FREE_MAX_AGE_MS = 60_000;
const VERSION = 1;

export type FreeVerdict =
  | { readonly verdict: "free"; readonly facts: Readonly<Record<string, unknown>> }
  | {
      readonly verdict: "busy";
      readonly reason: string;
      readonly facts: Readonly<Record<string, unknown>>;
    }
  | { readonly verdict: "unavailable"; readonly reason: string };

const isNumber = (value: unknown): value is number =>
  typeof value === "number" && Number.isFinite(value);

/** An ISO 8601 date and time with a zone (`Z` or an offset), as Python's `fromisoformat` reads it. */
const ISO_WITH_ZONE =
  /^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:[.,]\d{1,9})?)?(?:Z|[+-]\d{2}(?::?\d{2})?)$/u;

const parseAt = (at: unknown): number | null => {
  if (typeof at !== "string" || !ISO_WITH_ZONE.test(at)) return null;
  const ms = Date.parse(at.replace(" ", "T").replace(",", "."));
  return Number.isNaN(ms) ? null : ms;
};

/** A JSON integer as written (no fraction, no exponent). */
const INTEGER_SOURCE = /^-?\d+$/u;

const no = (reason: string): FreeVerdict => ({ verdict: "unavailable", reason });

/**
 * One answer: `code` is the exit code (`null`: no answer in time), `stdout` what it printed,
 * `nowMs` the reader's clock. `needMb`: a free answer whose `memory.freeMb` is below it is busy.
 * Only `free` is free; busy and unavailable both count as not free.
 */
export function judgeFree(
  code: number | null,
  stdout: string,
  nowMs: number,
  needMb?: number,
): FreeVerdict {
  if (new TextEncoder().encode(stdout).length > FREE_MAX_BYTES) {
    return no(`more than ${FREE_MAX_BYTES} bytes on stdout`);
  }
  if (code === null) return no("no answer in time");
  if (code !== FREE_EXIT && code !== BUSY_EXIT) return no(`exit ${code}`);
  let parsed: unknown;
  // The source text of each object's "v": JSON.parse reads `1.0` and `1e0` as 1, which the Python
  // reader (an int only) refuses, so the version is judged on how it was written.
  const versionSources = new WeakMap<object, string>();
  try {
    // JSON.parse refuses NaN and Infinity, as the Python reader does.
    parsed = JSON.parse(
      stdout,
      function (this: object, key: string, value: unknown, context?: { source?: string }) {
        if (key === "v" && context?.source !== undefined) versionSources.set(this, context.source);
        return value;
      },
    );
  } catch {
    return no("stdout is not JSON");
  }
  if (typeof parsed !== "object" || parsed === null || Array.isArray(parsed)) {
    return no("stdout is not a JSON object");
  }
  const facts = parsed as Record<string, unknown>;
  const { v, free, reason } = facts;
  const versionSource = versionSources.get(facts);
  if (
    typeof v !== "number" ||
    !Number.isInteger(v) ||
    (versionSource !== undefined && !INTEGER_SOURCE.test(versionSource)) ||
    v < 1
  ) {
    return no('no version "v"');
  }
  if (v > VERSION) return no(`version ${v}, this reader knows ${VERSION}`);
  if (typeof free !== "boolean" || free !== (code === FREE_EXIT)) {
    return no(`"free" is ${JSON.stringify(free) ?? "missing"} but the exit code is ${code}`);
  }
  if (!free && !(typeof reason === "string" && reason.trim() !== "")) {
    return no('busy without a "reason"');
  }
  const at = parseAt(facts.at);
  if (at === null) return no('no time "at" (ISO 8601 with a zone)');
  if (Math.abs(nowMs - at) > FREE_MAX_AGE_MS) {
    return no(`"at" is ${String(facts.at)}, more than ${FREE_MAX_AGE_MS / 1000} seconds from now`);
  }
  if (!free) {
    return {
      verdict: "busy",
      reason: (reason as string).trim().split(/\s+/u).join(" ").slice(0, 200),
      facts,
    };
  }
  const memory = facts.memory;
  const freeMb =
    typeof memory === "object" && memory !== null && !Array.isArray(memory)
      ? (memory as Record<string, unknown>).freeMb
      : undefined;
  if (needMb !== undefined && isNumber(freeMb) && freeMb < needMb) {
    return { verdict: "busy", reason: `${freeMb} MB free, ${needMb} MB needed`, facts };
  }
  return { verdict: "free", facts };
}
