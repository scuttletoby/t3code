/**
 * Fork: port of review_config.parse_review's refusals (fork-ci/actions/pr-queue), held to the shared `review_configs`
 * vectors: the problems the gate's parser names for a raw `review` block, empty when it parses. A block it refuses
 * fails every head at the gate, so T3 never arms under one.
 */
import { lensHeader, lensKey, namesALens } from "./lensComment.ts";
import { strip } from "./pyText.ts";

const VERSION = 1;
const MODES = ["shadow", "enforce"];
const WEIGHTS = ["critical", "normal", "light"] as const;
type Weight = (typeof WEIGHTS)[number];
const KEYS = [
  "version",
  "mode",
  "rules",
  "lenses",
  "min_lenses",
  "rounds",
  "findings",
  "state_line",
];
/**
 * override_authors: the change that first lists a login must also make the gate ignore that login's override comments
 * posted before the listing (older than the base commit that adds it): agents have posted overrides as the owner's
 * login, and listed, each would clear older reports and pass the round cap (review_config.py OPTIONAL says the same).
 */
/**
 * pin_only: the lenses of a change that only moves the fork CI pin; small_change: no lens for a change of at most
 * max_lines changed lines off the critical rules and protected paths. review_config.py OPTIONAL says more.
 */
const OPTIONAL = ["override_authors", "pin_only", "small_change"];
/** review_config.MAX_SMALL_LINES. */
const MAX_SMALL_LINES = 10000;
const LOGIN = /^[A-Za-z0-9](?:[A-Za-z0-9]|-(?=[A-Za-z0-9])){0,38}$/u;
const MAX_OVERRIDE_AUTHORS = 20;
const RULE_KEYS = ["name", "weight", "paths", "lenses", "except_rules"];
/** review_config.RULE_OPTIONAL: except_rules, names of rules further down whose paths this rule leaves to them. */
const RULE_OPTIONAL = ["except_rules"];
const ROUND_KEYS = ["approach_at", "max", "approach_lens"];
const MAX_LENSES = 10;
const MAX_ROUNDS = 20;
const NOT_IN_DIALECT = /[{}[\]!\\]/u;

interface Rule {
  readonly name: string;
  readonly weight: Weight;
  readonly paths: ReadonlyArray<string>;
  readonly lenses: ReadonlyArray<string>;
}

const isRecord = (v: unknown): v is Record<string, unknown> =>
  typeof v === "object" && v !== null && !Array.isArray(v);
const has = (obj: Record<string, unknown>, key: string) => Object.hasOwn(obj, key);
const show = (v: unknown) => (JSON.stringify(v) ?? String(v)).slice(0, 80);

/** config._text / review_config._text: a non-empty line without blanks around it. */
const isText = (v: unknown): v is string =>
  typeof v === "string" && strip(v) === v && v !== "" && !v.includes("\n") && !v.includes("\r");

/** review_config._int: a whole number (no bool) from lo to hi. */
const isInt = (v: unknown, lo: number, hi: number): v is number =>
  typeof v === "number" && Number.isInteger(v) && lo <= v && v <= hi;

function exactPathProblem(p: unknown): string | null {
  if (!isText(p)) return "must be a non-empty line without surrounding blanks";
  if (p.startsWith("/")) return "must be repo-relative (no leading /)";
  if (p.split("/").some((seg) => seg === "" || seg === "." || seg === "..")) {
    return "has an empty, . or .. segment";
  }
  return null;
}

function pathProblem(p: unknown): string | null {
  const why = exactPathProblem(p);
  if (why !== null || !NOT_IN_DIALECT.test(p as string)) return why;
  return "has a character the dialect does not have ({, }, [, ], !, \\)";
}

function globProblem(g: unknown): string | null {
  const why = pathProblem(g);
  if (why !== null) return why;
  if ((g as string).split("/").some((seg) => seg.includes("**") && seg !== "**")) {
    return "** must be a whole segment (write a/**/b or **/*.md, not a** or **.md)";
  }
  return null;
}

function promptProblem(p: unknown): string | null {
  const why = pathProblem(p);
  if (why !== null) return why;
  return (p as string).includes("*") || (p as string).includes("?")
    ? "is a file path, not a glob"
    : null;
}

/** `seg` (no `**`) matches every path segment: only `*` and at most one `?`, with a `*`. */
const matchesAnySegment = (seg: string) =>
  [...seg].every((c) => c === "*" || c === "?") &&
  seg.includes("*") &&
  [...seg].filter((c) => c === "?").length <= 1;

/** The valid glob matches every repo-relative path. */
function matchesEveryPath(g: string): boolean {
  const segs = g.split("/");
  const rest = segs.filter((s) => s !== "**");
  return rest.length < segs.length && rest.length <= 1 && rest.every(matchesAnySegment);
}

type Step = readonly [label: string, next: readonly [number, number]];

/** review_config._search: a shortest label list from start to end, breadth first, or null. */
function search(
  end: readonly [number, number],
  steps: (state: readonly [number, number]) => ReadonlyArray<Step>,
): string[] | null {
  const key = (s: readonly [number, number]) => `${s[0]},${s[1]}`;
  const seen = new Map<string, { from: readonly [number, number]; label: string } | null>([
    ["0,0", null],
  ]);
  const todo: Array<readonly [number, number]> = [[0, 0]];
  for (let at = 0; at < todo.length; at++) {
    const state = todo[at]!;
    if (state[0] === end[0] && state[1] === end[1]) {
      const labels: string[] = [];
      let back = seen.get(key(state));
      while (back) {
        labels.push(back.label);
        back = seen.get(key(back.from));
      }
      return labels.reverse();
    }
    for (const [label, next] of steps(state)) {
      if (seen.has(key(next))) continue;
      seen.set(key(next), { from: state, label });
      todo.push(next);
    }
  }
  return null;
}

/** review_config._segment_witness: a segment both glob segments (no `**`) match, or null. */
function segmentWitness(a: string, b: string): string | null {
  const A = [...a];
  const B = [...b];
  const labels = search([A.length, B.length], ([i, j]) => {
    const out: Step[] = [];
    if (i < A.length && A[i] === "*") out.push(["", [i + 1, j]]);
    if (j < B.length && B[j] === "*") out.push(["", [i, j + 1]]);
    if (i < A.length && j < B.length) {
      const ca = A[i]!;
      const cb = B[j]!;
      const na = ca === "*" ? i : i + 1;
      const nb = cb === "*" ? j : j + 1;
      const wildA = ca === "*" || ca === "?";
      const wildB = cb === "*" || cb === "?";
      if (wildA || wildB || ca === cb) {
        out.push([wildA && !wildB ? cb : !wildA ? ca : "x", [na, nb]]);
      }
    }
    return out;
  });
  if (labels === null) return null;
  return labels.join("") || "x";
}

/** review_config.glob_witness: a path both valid globs match, or null. */
export function globWitness(a: string, b: string): string | null {
  const g = a.split("/");
  const h = b.split("/");
  const labels = search([g.length, h.length], ([i, j]) => {
    const out: Step[] = [];
    if (i < g.length && g[i] === "**") out.push(["", [i + 1, j]]);
    if (j < h.length && h[j] === "**") out.push(["", [i, j + 1]]);
    if (i < g.length && j < h.length) {
      const sa = g[i]!;
      const sb = h[j]!;
      const seg = segmentWitness(sa === "**" ? "*" : sa, sb === "**" ? "*" : sb);
      if (seg !== null) out.push([seg, [sa === "**" ? i : i + 1, sb === "**" ? j : j + 1]]);
    }
    return out;
  });
  if (labels === null) return null;
  return labels.filter((x) => x).join("/") || "x";
}

/** review_config._keys: the value is an object; its unknown and missing keys are named. */
function keysOk(
  obj: unknown,
  keys: ReadonlyArray<string>,
  where: string,
  problems: string[],
  optional: ReadonlyArray<string> = [],
): obj is Record<string, unknown> {
  if (!isRecord(obj)) {
    problems.push(`${where} is ${show(obj)}: must be an object`);
    return false;
  }
  for (const k of Object.keys(obj)) {
    if (!keys.includes(k))
      problems.push(`${where}: unknown key ${JSON.stringify(k)} (known: ${keys.join(", ")})`);
  }
  for (const k of keys) {
    if (!has(obj, k) && !optional.includes(k)) problems.push(`${where}: ${k} is missing`);
  }
  return true;
}

function lensNameOk(name: unknown, where: string, problems: string[]): name is string {
  if (!isText(name) || !namesALens(name)) {
    problems.push(
      `${where} ${show(name)} names no lens (a placeholder, a round marker, blanks or nothing)`,
    );
    return false;
  }
  const header = lensHeader(`lens: ${name}`);
  if (header === null || lensKey(header[0]) !== lensKey(name)) {
    problems.push(
      `${where} ${show(name)} reads as ${header === null ? "nothing" : JSON.stringify(header[0])} in a lens header`,
    );
    return false;
  }
  return true;
}

function lensesOf(raw: unknown, problems: string[]): void {
  if (!isRecord(raw) || Object.keys(raw).length === 0) {
    problems.push(`lenses is ${show(raw)}: must be an object of lens name -> {"prompt": "<file>"}`);
    return;
  }
  const byKey = new Map<string, string>();
  for (const [name, entry] of Object.entries(raw)) {
    const where = `lenses[${JSON.stringify(name)}]`;
    if (!lensNameOk(name, "lens name", problems)) continue;
    const key = lensKey(name);
    if (byKey.has(key)) {
      problems.push(
        `lens names ${JSON.stringify(byKey.get(key))} and ${JSON.stringify(name)} are one lens to the gate`,
      );
      continue;
    }
    byKey.set(key, name);
    if (!keysOk(entry, ["prompt"], where, problems) || !has(entry, "prompt")) continue;
    const why = promptProblem(entry.prompt);
    if (why !== null) problems.push(`${where}.prompt ${show(entry.prompt)} ${why}`);
  }
}

function minLensesOf(raw: unknown, problems: string[]): Record<Weight, number> | null {
  if (!keysOk(raw, WEIGHTS, "min_lenses", problems)) return null;
  const bad = WEIGHTS.filter((w) => has(raw, w) && !isInt(raw[w], 0, MAX_LENSES));
  for (const w of bad)
    problems.push(`min_lenses.${w} is ${show(raw[w])}: must be a whole number 0-${MAX_LENSES}`);
  if (
    bad.length > 0 ||
    WEIGHTS.some((w) => !has(raw, w)) ||
    Object.keys(raw).some((k) => !(WEIGHTS as ReadonlyArray<string>).includes(k))
  ) {
    return null;
  }
  const mins = raw as Record<Weight, number>;
  if (!(mins.critical >= mins.normal && mins.normal >= mins.light)) {
    problems.push("min_lenses must not fall with weight: critical >= normal >= light");
  }
  return mins;
}

function rulesOf(
  raw: unknown,
  declared: ReadonlySet<string>,
  mins: Record<Weight, number> | null,
  problems: string[],
): Rule[] {
  if (!Array.isArray(raw) || raw.length === 0) {
    problems.push(`rules is ${show(raw)}: must be a non-empty list of rules`);
    return [];
  }
  const rules: Rule[] = [];
  const names = new Set<string>();
  let catchAll: string | null = null;
  let targets: ExceptTargets | null = null;
  raw.forEach((r: unknown, i) => {
    let where = `rules[${i}]`;
    const before = problems.length;
    if (!keysOk(r, RULE_KEYS, where, problems, RULE_OPTIONAL)) return;
    if (has(r, "name")) {
      if (!isText(r.name))
        problems.push(`${where}.name is ${show(r.name)}: must be a non-empty line`);
      else if (names.has(r.name))
        problems.push(`${where}: rule name ${JSON.stringify(r.name)} is written twice`);
      else {
        names.add(r.name);
        where = `${where} (${JSON.stringify(r.name)})`;
      }
    }
    let weight: Weight | null = (r.weight as Weight | undefined) ?? null;
    if (has(r, "weight") && !(WEIGHTS as ReadonlyArray<unknown>).includes(r.weight)) {
      problems.push(`${where}.weight is ${show(r.weight)}: must be one of ${WEIGHTS.join(", ")}`);
      weight = null;
    }
    const paths = r.paths;
    if (has(r, "paths")) {
      if (!Array.isArray(paths) || paths.length === 0) {
        problems.push(`${where}.paths is ${show(paths)}: must be a non-empty list of globs`);
      } else {
        for (const g of paths) {
          const why = globProblem(g);
          if (why !== null) problems.push(`${where}.paths: ${show(g)} ${why}`);
        }
        if (new Set(paths.map((g) => JSON.stringify(g))).size !== paths.length) {
          problems.push(`${where}.paths has a glob written twice`);
        }
        if (catchAll !== null) {
          problems.push(`${where} comes after the catch-all rule ${catchAll} and can never match`);
        } else if (
          paths.some((g) => typeof g === "string" && globProblem(g) === null && matchesEveryPath(g))
        ) {
          catchAll = where;
          if (weight === "light")
            problems.push(`${where} is the catch-all rule and must not be light`);
        }
      }
    }
    const lenses = r.lenses;
    if (has(r, "lenses")) {
      if (!Array.isArray(lenses)) {
        problems.push(`${where}.lenses is ${show(lenses)}: must be a list of lens names`);
      } else {
        const good = lenses.filter((n): n is string => lensNameOk(n, `${where}.lenses:`, problems));
        for (const n of good)
          if (!declared.has(n))
            problems.push(`${where}.lenses: ${JSON.stringify(n)} has no entry in lenses`);
        if (new Set(good).size !== good.length)
          problems.push(`${where}.lenses has a name written twice`);
        if (lenses.length === 0 && weight !== null && weight !== "light") {
          problems.push(`${where} is ${weight} with no lenses: only a light rule may have none`);
        } else if (weight !== null && mins !== null) {
          const keys = new Set(good.map(lensKey));
          const need = mins[weight];
          if (keys.size < need)
            problems.push(`${where}: ${weight} needs ${need} different lenses, found ${keys.size}`);
        }
      }
    }
    if (has(r, "except_rules")) {
      targets ??= exceptTargets(raw); // once per config, not once per rule that has the key
      exceptRulesOk(r.except_rules, i, raw, targets, where, problems);
    }
    if (problems.length === before) {
      rules.push({
        name: r.name as string,
        weight: weight!,
        paths: paths as string[],
        lenses: lenses as string[],
      });
    }
  });
  if (catchAll === null) {
    problems.push("no rule has the catch-all path '**' (or another glob that matches every path)");
  }
  if (!raw.some((r) => isRecord(r) && r.weight === "critical")) problems.push("no critical rule");
  return rules;
}

/** review_config._catch_all_index: the first raw rule with a valid glob that matches every path, or -1. */
function catchAllIndex(raw: ReadonlyArray<unknown>): number {
  return raw.findIndex(
    (r) =>
      isRecord(r) &&
      Array.isArray(r.paths) &&
      r.paths.some((g) => typeof g === "string" && globProblem(g) === null && matchesEveryPath(g)),
  );
}

type ExceptTargets = { readonly index: ReadonlyMap<string, number>; readonly every: number };

/** review_config._except_targets: each rule name's first index, and the catch-all rule's index. */
function exceptTargets(raw: ReadonlyArray<unknown>): ExceptTargets {
  const index = new Map<string, number>();
  raw.forEach((r, k) => {
    if (isRecord(r) && typeof r.name === "string" && !index.has(r.name)) index.set(r.name, k);
  });
  return { index, every: catchAllIndex(raw) };
}

/** review_config._leaves_out: a non-empty except_rules ([] is the same as left out). */
const leavesOut = (r: Record<string, unknown>): boolean =>
  has(r, "except_rules") && !(Array.isArray(r.except_rules) && r.except_rules.length === 0);

/**
 * review_config._except_rules: a list of rule names, each once, each of a rule after rule i that is not the catch-all
 * rule and leaves out no rules of its own. [] leaves nothing out, exactly as if left out; anything else is refused.
 */
function exceptRulesOk(
  names: unknown,
  i: number,
  raw: ReadonlyArray<unknown>,
  { index, every }: ExceptTargets,
  where: string,
  problems: string[],
): void {
  if (!Array.isArray(names)) {
    problems.push(
      `${where}.except_rules is ${show(names)}: must be a list of rule names ([] = none)`,
    );
    return;
  }
  const seen = new Set<string>();
  for (const n of names) {
    if (!isText(n)) {
      problems.push(`${where}.except_rules: ${show(n)} must be a rule name`);
      continue;
    }
    const k = index.get(n);
    const at = `${where}.except_rules: ${JSON.stringify(n)}`;
    if (k === undefined) problems.push(`${at} is no rule in rules`);
    else if (k === i) problems.push(`${at} is this rule itself`);
    else if (k < i)
      problems.push(
        `${at} comes before this rule, so it takes its paths first and leaves this rule nothing to leave out: name only rules further down`,
      );
    else if (k === every)
      problems.push(`${at} is the catch-all rule: this rule would match no path`);
    else if (leavesOut(raw[k] as Record<string, unknown>))
      problems.push(
        `${at} has except_rules of its own: name the rules it leaves paths to instead (one level)`,
      );
    else if (seen.has(n)) problems.push(`${at} is written twice`);
    seen.add(n);
  }
}

/** review_config._rounds: approach_at a round 1-20, or null for no approach lens (approach_lens then optional). */
function roundsOk(raw: unknown, declared: ReadonlySet<string>, problems: string[]): void {
  const never = isRecord(raw) && has(raw, "approach_at") && raw.approach_at === null;
  if (!keysOk(raw, ROUND_KEYS, "rounds", problems, never ? ["approach_lens"] : [])) return;
  let ok = true;
  for (const k of ["approach_at", "max"]) {
    if (has(raw, k) && !(k === "approach_at" && never) && !isInt(raw[k], 1, MAX_ROUNDS)) {
      problems.push(
        `rounds.${k} is ${show(raw[k])}: must be a whole number 1-${MAX_ROUNDS}` +
          (k === "approach_at" ? ", or null for no approach lens" : ""),
      );
      ok = false;
    }
  }
  if (
    ok &&
    !never &&
    has(raw, "approach_at") &&
    has(raw, "max") &&
    (raw.max as number) < (raw.approach_at as number)
  ) {
    problems.push(
      `rounds.max ${show(raw.max)} is below rounds.approach_at ${show(raw.approach_at)}`,
    );
  }
  if (has(raw, "approach_lens")) {
    const name = raw.approach_lens;
    if (lensNameOk(name, "rounds.approach_lens", problems) && !declared.has(name)) {
      problems.push(`rounds.approach_lens ${JSON.stringify(name)} has no entry in lenses`);
    }
  }
}

function overrideAuthorsOk(raw: unknown, problems: string[]): void {
  if (!Array.isArray(raw)) {
    problems.push(
      `override_authors is ${show(raw)}: must be a list of GitHub logins ([] = no override is a person's)`,
    );
    return;
  }
  if (raw.length > MAX_OVERRIDE_AUTHORS) {
    problems.push(`override_authors has ${raw.length} logins: at most ${MAX_OVERRIDE_AUTHORS}`);
  }
  const seen = new Set<string>();
  for (const x of raw) {
    if (typeof x !== "string" || !LOGIN.test(x))
      problems.push(`override_authors: ${show(x)} is not a GitHub login`);
    else if (seen.has(x.toLowerCase()))
      problems.push(`override_authors: ${JSON.stringify(x)} is listed twice`);
    else seen.add(x.toLowerCase());
  }
}

/** review_config.MAX_PIN_LINKS: globs in pin_only.links. */
const MAX_PIN_LINKS = 20;

/** review_config.runs_in_ci, as _pin_links calls it on a glob: the glob can only match files CI runs
 * (under .github/workflows/, or an action manifest), its segments written out, compared without case. */
function onlyRunsInCi(g: string): boolean {
  const segs = g.toLowerCase().split("/");
  return (
    (segs.length > 2 && segs[0] === ".github" && segs[1] === "workflows") ||
    segs[segs.length - 1] === "action.yml" ||
    segs[segs.length - 1] === "action.yaml"
  );
}

/** review_config._pin_links: a list of globs, each once, none that matches every path, at most MAX_PIN_LINKS. */
function pinLinksOk(raw: unknown, problems: string[]): void {
  if (!Array.isArray(raw)) {
    problems.push(`pin_only.links is ${show(raw)}: must be a list of globs ([] = no link file)`);
    return;
  }
  if (raw.length > MAX_PIN_LINKS)
    problems.push(`pin_only.links has ${raw.length} globs: at most ${MAX_PIN_LINKS}`);
  for (const g of raw) {
    const why = globProblem(g);
    if (why !== null) problems.push(`pin_only.links: ${show(g)} ${why}`);
    else if (matchesEveryPath(g as string))
      problems.push(`pin_only.links: ${show(g)} matches every path`);
    else if (onlyRunsInCi(g as string))
      problems.push(
        `pin_only.links: ${show(g)} names only files CI runs, which are never link files`,
      );
  }
  if (new Set(raw.map((g) => JSON.stringify(g))).size !== raw.length)
    problems.push("pin_only.links has a glob written twice");
}

/** review_config._pin_replaces: a list of rule names, each once, each in `rules`, none the catch-all rule. */
function pinReplacesOk(
  raw: unknown,
  rawRules: unknown,
  rules: ReadonlyArray<Rule>,
  problems: string[],
): void {
  if (!Array.isArray(raw)) {
    problems.push(`pin_only.replaces is ${show(raw)}: must be a list of rule names ([] = no rule)`);
    return;
  }
  const written = new Set<unknown>(
    (Array.isArray(rawRules) ? rawRules : []).map((r: unknown) => (isRecord(r) ? r.name : null)),
  );
  const every = new Set(rules.filter((r) => r.paths.every(matchesEveryPath)).map((r) => r.name));
  const seen = new Set<string>();
  for (const n of raw) {
    if (!isText(n)) problems.push(`pin_only.replaces: ${show(n)} must be a rule name`);
    else if (!written.has(n))
      problems.push(`pin_only.replaces: ${JSON.stringify(n)} is no rule in rules`);
    else if (every.has(n))
      problems.push(
        `pin_only.replaces: ${JSON.stringify(n)} is the catch-all rule, which already gives way`,
      );
    else if (seen.has(n)) problems.push(`pin_only.replaces: ${JSON.stringify(n)} is written twice`);
    else seen.add(n);
  }
}

/** review_config._small_change: max_lines, a whole number 1-MAX_SMALL_LINES. */
function smallChangeOk(raw: unknown, problems: string[]): void {
  if (!keysOk(raw, ["max_lines"], "small_change", problems)) return;
  if (has(raw, "max_lines") && !isInt(raw.max_lines, 1, MAX_SMALL_LINES))
    problems.push(
      `small_change.max_lines is ${show(raw.max_lines)}: must be a whole number 1-${MAX_SMALL_LINES}`,
    );
}

/**
 * review_config._pin_only: at least one lens, each declared, each lens once as the gate reads names; links and replaces
 * optional.
 */
function pinOnlyOk(
  raw: unknown,
  declared: ReadonlySet<string>,
  rawRules: unknown,
  rules: ReadonlyArray<Rule>,
  problems: string[],
): void {
  const optional = ["links", "replaces"];
  if (!keysOk(raw, ["lenses", ...optional], "pin_only", problems, optional)) return;
  if (has(raw, "links")) pinLinksOk(raw.links, problems);
  if (has(raw, "replaces")) pinReplacesOk(raw.replaces, rawRules, rules, problems);
  const names = raw.lenses;
  if (has(raw, "lenses") && (!Array.isArray(names) || names.length === 0)) {
    problems.push(`pin_only.lenses is ${show(names)}: must be a non-empty list of lens names`);
    return;
  }
  const good = (Array.isArray(names) ? names : []).filter((n): n is string =>
    lensNameOk(n, "pin_only.lenses:", problems),
  );
  for (const n of good)
    if (!declared.has(n))
      problems.push(`pin_only.lenses: ${JSON.stringify(n)} has no entry in lenses`);
  if (new Set(good.map(lensKey)).size !== good.length)
    problems.push("pin_only.lenses names one lens twice");
}

/** review_config._shadowed: a rule above another that takes paths the lower one names with fewer lenses. */
function shadowed(rules: ReadonlyArray<Rule>): string[] {
  const out: string[] = [];
  const every = rules.find((r) => r.paths.some(matchesEveryPath));
  rules.forEach((low, k) => {
    const globs = low.paths.filter((g) => !(low === every && matchesEveryPath(g)));
    for (const up of rules.slice(0, k)) {
      if (WEIGHTS.indexOf(up.weight) < WEIGHTS.indexOf(low.weight)) continue;
      const same = up.weight === low.weight;
      const missing = same ? low.lenses.filter((n) => !up.lenses.includes(n)) : [];
      if (same && missing.length === 0) continue;
      const meet = up.paths.some((ga) => globs.some((gb) => globWitness(ga, gb) !== null));
      if (!meet) continue;
      out.push(
        same
          ? `rule ${JSON.stringify(up.name)} comes before the rule ${JSON.stringify(low.name)} of the same weight without its lenses ${missing.join(", ")}`
          : `rule ${JSON.stringify(up.name)} (${up.weight}) comes before the heavier rule ${JSON.stringify(low.name)} (${low.weight})`,
      );
    }
  });
  return out;
}

/**
 * review_config.parse_review: every problem the gate's parser names for a raw `review` block, empty when it parses.
 * A lens name or prompt the rules cannot read as Python does throws PyTextError, as the gate would.
 */
export function reviewBlockProblems(obj: unknown): string[] {
  if (!isRecord(obj)) return [`review is ${show(obj)}: must be an object`];
  if (has(obj, "version") && !isInt(obj.version, VERSION, VERSION)) {
    return [
      `review: version ${show(obj.version)} is not ${VERSION}, the only version this release reads`,
    ];
  }
  const problems: string[] = [];
  for (const k of Object.keys(obj)) {
    if (!KEYS.includes(k) && !OPTIONAL.includes(k))
      problems.push(`unknown key ${JSON.stringify(k)}`);
  }
  for (const k of KEYS) if (!has(obj, k)) problems.push(`${k} is missing`);
  if (has(obj, "mode") && !MODES.includes(obj.mode as string)) {
    problems.push(`mode is ${show(obj.mode)}: must be one of ${MODES.join(", ")}`);
  }
  for (const k of ["findings", "state_line"]) {
    if (has(obj, k) && typeof obj[k] !== "boolean")
      problems.push(`${k} is ${show(obj[k])}: must be true or false`);
  }
  if (has(obj, "lenses")) lensesOf(obj.lenses, problems);
  const declared = new Set(isRecord(obj.lenses) ? Object.keys(obj.lenses) : []);
  const mins = has(obj, "min_lenses") ? minLensesOf(obj.min_lenses, problems) : null;
  const rules = has(obj, "rules") ? rulesOf(obj.rules, declared, mins, problems) : [];
  if (has(obj, "rounds")) roundsOk(obj.rounds, declared, problems);
  overrideAuthorsOk(has(obj, "override_authors") ? obj.override_authors : [], problems);
  if (has(obj, "pin_only")) pinOnlyOk(obj.pin_only, declared, obj.rules, rules, problems);
  if (has(obj, "small_change")) smallChangeOk(obj.small_change, problems);
  if (obj.mode !== "shadow") problems.push(...shadowed(rules));
  return problems;
}
