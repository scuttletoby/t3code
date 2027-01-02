#!/usr/bin/env node
// oxlint-disable effecttsgo/node-builtin-import, effecttsgo/global-console -- A one-shot CI check and file generator; synchronous Node APIs keep it small.
// Fork: the fork's interface texts live beside upstream's language files, never in them:
// <app>/src/i18n/translations/fork/<area>/<language>.json, one folder per feature (README.md there).
//   check [apps/web ...]     every text in the source has every language, in upstream's files or an area
//   generate [--area <name>] in an app, also after every `vp run i18n:generate` there: new texts go to the
//     area (default: the branch's name), stale ones leave, and upstream's files are as git has them again
//   move [--area <name>] [--main <rev>]  an older branch's texts leave upstream's files for an area
import * as NodeChildProcess from "node:child_process";
import * as NodeFS from "node:fs";
import * as NodeOS from "node:os";
import * as NodePath from "node:path";
import * as NodeUtil from "node:util";

export type Texts = Record<string, unknown>;
/** Each language's texts; a language whose file is missing has no entry. */
export type Catalogs = Record<string, Texts>;

export interface AppTexts {
  readonly locales: ReadonlyArray<string>;
  readonly upstream: Catalogs;
  readonly areas: Record<string, Catalogs>;
}

const ROOT = NodePath.resolve(import.meta.dirname, "..");
/** The apps whose loaders read the fork's areas. Desktop has no fork text, so GT checks it alone. */
const FORKED_APPS = ["apps/web", "apps/mobile"];
const APPS = [...FORKED_APPS, "apps/desktop"];
const TRANSLATIONS = "src/i18n/translations";
const SEAMS = "docs/fork/seams";
const SENTINEL = "fork-i18n: every source file was read";

const sortedTexts = (texts: Texts): Texts =>
  Object.fromEntries(Object.entries(texts).sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0)));

const has = (texts: Texts | undefined, key: string) =>
  texts !== undefined && Object.hasOwn(texts, key);

/** What is wrong with the committed texts, judged by `source` (each text in the code, in English). */
export function findProblems(source: Texts, { locales, upstream, areas }: AppTexts) {
  const problems: string[] = [];
  const notes: string[] = [];
  const quote = (key: string) => `${key} ${JSON.stringify(source[key]).slice(0, 80)}`;
  const upstreamHas = (key: string) => locales.some((locale) => has(upstream[locale], key));
  const holders = (key: string) =>
    Object.keys(areas)
      .sort()
      .filter((area) => locales.some((locale) => has(areas[area]![locale], key)));

  for (const key of Object.keys(source)) {
    const inAreas = holders(key);
    if (upstreamHas(key)) {
      const missing = locales.filter((locale) => !has(upstream[locale], key));
      if (missing.length > 0) {
        problems.push(`${quote(key)}: upstream's file has no text for ${missing.join(", ")}`);
      }
      for (const area of inAreas) {
        notes.push(`fork/${area}: ${quote(key)} is upstream's now, and upstream's is shown`);
      }
      continue;
    }
    if (inAreas.length === 0) {
      problems.push(`${quote(key)}: in the source, in no language file`);
      continue;
    }
    for (const area of inAreas) {
      const missing = locales.filter((locale) => !has(areas[area]![locale], key));
      if (missing.length > 0) {
        problems.push(`fork/${area}: ${quote(key)} has no text for ${missing.join(", ")}`);
      }
    }
    // Two pull requests can each add the same text, and neither is wrong: red here would only turn
    // main red after the second merge. The last area is the one shown.
    if (inAreas.length > 1) {
      notes.push(`${quote(key)} is in ${inAreas.join(" and ")}; fork/${inAreas.at(-1)} is shown`);
    }
  }
  for (const area of Object.keys(areas).sort()) {
    const stale = new Set(
      locales.flatMap((locale) =>
        Object.keys(areas[area]![locale] ?? {}).filter((key) => !has(source, key)),
      ),
    );
    for (const key of stale) problems.push(`fork/${area}: ${key} is no longer in the source`);
  }
  return { problems, notes };
}

/** The areas as they should be: new texts in `newArea`, in English; what is stale or upstream's gone. */
export function plannedAreas(
  source: Texts,
  { locales, upstream, areas }: AppTexts,
  newArea: string,
  seeds: Catalogs = {},
): Record<string, Catalogs> {
  const planned: Record<string, Catalogs> = {};
  const names = Object.keys(areas).sort();
  for (const key of Object.keys(source)) {
    if (locales.some((locale) => has(upstream[locale], key))) continue;
    // The last one is the one the apps show.
    const area =
      names.findLast((name) => locales.some((locale) => has(areas[name]![locale], key))) ?? newArea;
    const target = (planned[area] ??= Object.fromEntries(locales.map((locale) => [locale, {}])));
    for (const locale of locales) {
      const saved = areas[area]?.[locale];
      const text = has(saved, key) ? saved : has(seeds[locale], key) ? seeds[locale] : source;
      target[locale]![key] = (locale === "en" ? source : text)![key];
    }
  }
  return planned;
}

function readTexts(file: string): Texts {
  const text = NodeFS.readFileSync(file, "utf8");
  let texts: unknown;
  try {
    texts = JSON.parse(text);
  } catch (error) {
    const why = text.trim() === "" ? "is empty" : `is not JSON (${(error as Error).message})`;
    throw new Error(`${NodePath.relative(ROOT, file)} ${why}`, { cause: error });
  }
  if (typeof texts !== "object" || texts === null || Array.isArray(texts)) {
    throw new Error(`${NodePath.relative(ROOT, file)} is not a JSON object`);
  }
  return texts as Texts;
}

export function readApp(cwd: string): AppTexts {
  const config = readTexts(NodePath.join(cwd, "gt.config.json"));
  const locales = [config.defaultLocale as string, ...(config.locales as string[])];
  const folder = NodePath.join(cwd, TRANSLATIONS);
  const read = (from: string): Catalogs =>
    Object.fromEntries(
      locales
        .map((locale) => [locale, NodePath.join(from, `${locale}.json`)] as const)
        .filter(([, file]) => NodeFS.existsSync(file))
        .map(([locale, file]) => [locale, readTexts(file)]),
    );
  const fork = NodePath.join(folder, "fork");
  const areas = NodeFS.existsSync(fork)
    ? NodeFS.readdirSync(fork, { withFileTypes: true }).filter((entry) => entry.isDirectory())
    : [];
  return {
    locales,
    upstream: read(folder),
    areas: Object.fromEntries(
      areas.map(({ name }) => [name, read(NodePath.join(fork, name))] as const),
    ),
  };
}

/** Web loads one chunk per language: fork/<language>.ts gathers that language's file of every area. */
const webLoader = (
  locale: string,
) => `// Written by scripts/fork-i18n.ts: every area's ${locale} texts, in one chunk.
export default Object.assign(
  {},
  ...Object.values(import.meta.glob<object>("./*/${locale}.json", { eager: true, import: "default" })),
) as object;
`;

const webLoaders = (app: string, locales: ReadonlyArray<string>) =>
  app === "apps/web"
    ? locales.filter((locale) => locale !== "en").map((locale) => `${locale}.ts`)
    : [];

/** Writes each area's files; only files whose texts change, and an area with no text left goes. */
export function writeAreas(
  cwd: string,
  before: AppTexts,
  planned: Record<string, Catalogs>,
): ReadonlyArray<string> {
  const fork = NodePath.join(cwd, TRANSLATIONS, "fork");
  const written: string[] = [];
  for (const area of Object.keys(before.areas)) {
    if (planned[area] !== undefined) continue;
    for (const locale of before.locales) {
      NodeFS.rmSync(NodePath.join(fork, area, `${locale}.json`), { force: true });
    }
    // Only when nothing else is in it.
    if (NodeFS.readdirSync(NodePath.join(fork, area)).length === 0) {
      NodeFS.rmdirSync(NodePath.join(fork, area));
    }
    written.push(`${area} (removed: no text left)`);
  }
  for (const [area, catalogs] of Object.entries(planned)) {
    for (const [locale, texts] of Object.entries(catalogs)) {
      if (NodeUtil.isDeepStrictEqual(before.areas[area]?.[locale], texts)) continue;
      const file = NodePath.join(fork, area, `${locale}.json`);
      NodeFS.mkdirSync(NodePath.dirname(file), { recursive: true });
      NodeFS.writeFileSync(file, `${JSON.stringify(sortedTexts(texts), null, 2)}\n`);
      written.push(`${area}/${locale}.json`);
    }
  }
  return written;
}

const gtCli = (cwd: string, args: ReadonlyArray<string>) =>
  new Promise<{ readonly ok: boolean; readonly output: string }>((resolve, reject) => {
    const cli = NodePath.join(cwd, "node_modules/gt/bin/main.js");
    if (!NodeFS.existsSync(cli)) {
      reject(new Error("GT CLI is missing. Install this app's dependencies first."));
      return;
    }
    // Through Node because the `.bin/gt` shim is a shell script Windows cannot spawn.
    NodeChildProcess.execFile(
      process.execPath,
      [cli, "generate", ...args],
      { cwd, encoding: "utf8", maxBuffer: 64 * 1024 * 1024 },
      (error, stdout, stderr) => resolve({ ok: error === null, output: `${stdout}${stderr}` }),
    );
  });

/** Every text GT finds in the app's source, by key, in English. Writes nothing in the repository. */
async function sourceTexts(cwd: string): Promise<Texts> {
  const dir = NodeFS.mkdtempSync(NodePath.join(NodeOS.tmpdir(), "fork-i18n-"));
  try {
    const config = readTexts(NodePath.join(cwd, "gt.config.json"));
    const output = NodePath.join(dir, "en.json");
    const configFile = NodePath.join(dir, "gt.config.json");
    const asOutput = NodePath.join(NodePath.relative(cwd, dir), "[locale].json");
    NodeFS.writeFileSync(
      configFile,
      JSON.stringify({ ...config, files: { gt: { output: asOutput.replaceAll("\\", "/") } } }),
    );
    // GT keeps saved texts when it could not read a source file, and says so only in its log.
    NodeFS.writeFileSync(output, JSON.stringify({ [SENTINEL]: "" }));
    const gt = await gtCli(cwd, ["--config", configFile]);
    const texts = readTexts(output);
    if (!gt.ok || has(texts, SENTINEL)) {
      throw new Error(`GT could not read every source file\n${gt.output}`);
    }
    return texts;
  } finally {
    NodeFS.rmSync(dir, { recursive: true, force: true });
  }
}

async function checkApp(app: string): Promise<ReadonlyArray<string>> {
  const cwd = NodePath.join(ROOT, app);
  if (!FORKED_APPS.includes(app)) {
    const gt = await gtCli(cwd, ["--check"]);
    return gt.ok ? [] : [`catalog check failed\n${gt.output}`];
  }
  const texts = readApp(cwd);
  const { problems, notes } = findProblems(await sourceTexts(cwd), texts);
  for (const note of notes) console.log(`${app}: note: ${note}`);
  for (const loader of webLoaders(app, texts.locales)) {
    if (!NodeFS.existsSync(NodePath.join(cwd, TRANSLATIONS, "fork", loader))) {
      problems.push(`fork/${loader} is missing: that language would show no fork text`);
    }
  }
  const seams = NodePath.join(ROOT, SEAMS, app, TRANSLATIONS);
  if (NodeFS.existsSync(seams)) {
    problems.push(
      `${NodePath.relative(ROOT, seams)}: upstream's language files hold no fork text any more; run \`node scripts/fork-i18n.ts move\``,
    );
  }
  return problems;
}

export async function check(apps: ReadonlyArray<string>) {
  const unknown = apps.filter((app) => !APPS.includes(app));
  if (unknown.length > 0) throw new Error(`Unknown app ${unknown.join(", ")}: ${APPS.join(", ")}`);
  const checked = apps.length > 0 ? [...new Set(apps)] : APPS;
  const results = await Promise.all(
    checked.map((app) => checkApp(app).catch((error: unknown) => [(error as Error).message])),
  );
  results.forEach((problems, index) => {
    for (const problem of problems) console.error(`${checked[index]}: ${problem}`);
  });
  if (results.some((problems) => problems.length > 0)) {
    console.error("\nRun `vp run i18n:generate` in the app and translate any new texts.");
    process.exitCode = 1;
  } else {
    console.log(`i18n catalogs match the source in ${checked.join(", ")}.`);
  }
}

const git = (args: ReadonlyArray<string>, cwd = ROOT) =>
  NodeChildProcess.execFileSync("git", args, {
    cwd,
    encoding: "utf8",
    maxBuffer: 64 * 1024 * 1024,
    stdio: ["ignore", "pipe", "pipe"],
  });

/** The area for new texts: the one asked for, else the branch's last name. */
function areaName(asked: string | undefined): string {
  const branch = git(["branch", "--show-current"]).trim();
  const name = asked ?? (branch === "main" ? "" : branch.split("/").at(-1)!);
  const area = name
    .toLowerCase()
    .replaceAll(/[^a-z0-9]+/g, "-")
    .replaceAll(/^-|-$/g, "");
  if (area === "") throw new Error("Name the feature the texts belong to: --area <name>");
  return area;
}

/**
 * Takes what GT added to upstream's language files out again and returns it. They go back to git's
 * index, which a merge or an import in progress has too; a file in conflict there has none, and is
 * refused. So is a changed text of upstream's own, as that edit would be lost.
 */
export function takeAdded(root: string, cwd: string, locales: ReadonlyArray<string>): Catalogs {
  const added: Catalogs = {};
  const restore: (() => void)[] = [];
  for (const locale of locales) {
    const file = NodePath.join(cwd, TRANSLATIONS, `${locale}.json`);
    const name = NodePath.relative(root, file).replaceAll("\\", "/");
    let committed: string;
    try {
      committed = git(["show", `:${name}`], root);
    } catch {
      throw new Error(
        `${name} is in conflict or not in git: take upstream's and \`git add\` it first`,
      );
    }
    if (NodeFS.readFileSync(file, "utf8") === committed) continue;
    const upstream = JSON.parse(committed) as Texts;
    const now = readTexts(file);
    for (const [key, text] of Object.entries(now)) {
      if (!has(upstream, key)) (added[locale] ??= {})[key] = text;
      else if (!NodeUtil.isDeepStrictEqual(upstream[key], text)) {
        throw new Error(`${name} changes upstream's own text ${key}; undo that first`);
      }
    }
    restore.push(() => NodeFS.writeFileSync(file, committed));
  }
  for (const write of restore) write();
  return added;
}

async function generate(cwd: string, asked: string | undefined) {
  const app = NodePath.relative(ROOT, cwd).replaceAll("\\", "/");
  if (!FORKED_APPS.includes(app)) {
    throw new Error(`Run it in ${FORKED_APPS.join(" or ")}, not in ${app || "the root"}`);
  }
  const source = await sourceTexts(cwd);
  const seeds = takeAdded(ROOT, cwd, readApp(cwd).locales);
  const texts = readApp(cwd);
  const isNew = Object.keys(source).some(
    (key) =>
      !Object.values({ ...texts.areas, upstream: texts.upstream }).some((catalogs) =>
        texts.locales.some((locale) => has(catalogs[locale], key)),
      ),
  );
  const written = [
    ...writeAreas(cwd, texts, plannedAreas(source, texts, isNew ? areaName(asked) : "", seeds)),
  ];
  for (const loader of webLoaders(app, texts.locales)) {
    const file = NodePath.join(cwd, TRANSLATIONS, "fork", loader);
    if (NodeFS.existsSync(file)) continue;
    NodeFS.writeFileSync(file, webLoader(loader.slice(0, -".ts".length)));
    written.push(loader);
  }
  console.log(
    written.length === 0
      ? `${app}: the fork's texts are up to date.`
      : `${app}: wrote in ${TRANSLATIONS}/fork:\n  ${written.join("\n  ")}`,
  );
}

const readAt = (rev: string, file: string): Texts => {
  try {
    return JSON.parse(git(["show", `${rev}:${file}`])) as Texts;
  } catch {
    return {}; // No such file there.
  }
};

/**
 * A branch from before the areas: what its last commit (not the working tree, so a merge may be half
 * done and a second run gives the same) has in upstream's language files and `main` nowhere goes to
 * `area`; upstream's files and the seam list become main's again.
 */
function move(asked: string | undefined, main: string) {
  const area = areaName(asked);
  const base = git(["merge-base", "HEAD", main]).trim();
  for (const app of FORKED_APPS) {
    const cwd = NodePath.join(ROOT, app);
    const folder = `${app}/${TRANSLATIONS}`;
    git([
      "checkout",
      main,
      "--",
      ...git(["ls-tree", "--name-only", main, `${folder}/`])
        .split("\n")
        .filter((file) => file.endsWith(".json")),
    ]);
    git(["rm", "-r", "-q", "-f", "--ignore-unmatch", "--", `${SEAMS}/${folder}`]);
    NodeFS.rmSync(NodePath.join(ROOT, SEAMS, folder), { recursive: true, force: true });
    const texts = readApp(cwd);
    const areas: Record<string, Catalogs> = structuredClone(texts.areas);
    const moved = new Set<string>();
    for (const locale of texts.locales) {
      const file = `${folder}/${locale}.json`;
      const old = readAt(base, file);
      for (const [key, text] of Object.entries(readAt("HEAD", file))) {
        if (NodeUtil.isDeepStrictEqual(old[key], text)) continue;
        const holder = Object.keys(areas).find((name) => has(areas[name]![locale], key));
        if (holder === undefined && has(texts.upstream[locale], key)) continue;
        ((areas[holder ?? area] ??= {})[locale] ??= {})[key] = text;
        moved.add(key);
      }
    }
    const written = writeAreas(cwd, texts, areas);
    console.log(
      `${app}: ${moved.size} texts moved${written.length > 0 ? ` to ${written.join(", ")}` : ""}`,
    );
  }
  console.log(
    "Resolve any other conflict, then run `vp run i18n:generate` in apps/web and apps/mobile and commit.",
  );
}

async function main() {
  const { positionals, values } = NodeUtil.parseArgs({
    allowPositionals: true,
    options: { area: { type: "string" }, main: { type: "string", default: "origin/main" } },
  });
  const [mode, ...rest] = positionals;
  if (mode === "check") await check(rest);
  else if (mode === "generate") await generate(process.cwd(), values.area);
  else if (mode === "move") move(values.area, values.main);
  else throw new Error("Usage: fork-i18n.ts check [app ...] | generate [--area <name>] | move");
}

if (import.meta.main) {
  main().catch((error: unknown) => {
    console.error((error as Error).message);
    process.exitCode = 1;
  });
}
