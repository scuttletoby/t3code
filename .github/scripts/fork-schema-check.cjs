// Refuses fork changes to the database schema: T3 has no down-migrations, so a fork migration
// strands installs that return to upstream. Refused: schema code, anything that changes what its
// imports resolve to, and branches holding commits already on the base. Guard file edits (CHECK_FILES,
// .gitattributes) pass, listed for the merge gate's review. Usage: fork-schema-check.cjs <base> <head>.

const { execFileSync } = require("node:child_process");
const path = require("node:path");

// Files that define or apply the schema. Guard their imports whole except for proven fixed strings (see literalExports).
const SCHEMA_ROOTS = [
  /^apps\/server\/src\/persistence\/Migrations(\/|\.ts$)/,
  /^apps\/server\/src\/persistence\/databaseMigrationHead\.ts$/,
  /^apps\/server\/src\/persistence\/initializeV2Database\.ts$/,
  /^apps\/server\/src\/persistence\/reconcileV2PreviewMigration\.ts$/,
];

// The check's own files. A PR's copy of them never judges that PR (fork-checks.yml runs main's copy,
// on pull_request_target), so an edit of them passes here, listed as a guard file. The merge gate's
// "gate" rule (.github/fork-pr-queue.json) then requires its lenses, so no edit weakens the check
// unread. That rule's paths must list every file here (the test pins it).
const CHECK_FILES = [
  ".github/scripts/fork-schema-check.cjs",
  ".github/scripts/fork-schema-check.test.cjs",
  ".github/workflows/fork-checks.yml",
  ".github/scripts/fork-upstream-files-check.cjs",
  ".github/scripts/fork-upstream-files-check.test.cjs",
  ".github/fork-upstream-files-approvals.json",
];
const GITATTRIBUTES = /(^|\/)\.gitattributes$/;

// Schema statements in shipped source (tests may build their own tables). Between the keywords
// may stand line breaks, SQL comments and string joins ("CREATE " + "TABLE"). An interpolation
// where the object kind belongs (`CREATE ${kind}`) counts too, but only with upper-case keywords,
// so UI text such as `Create ${label}` stays free.
const GAP = String.raw`(?:\s|["'\x60+]|/\*[\s\S]*?\*/|--[^\n]*\n)+`;
const HOLE = String.raw`\$\{[^}]*\}`;
const SCHEMA_STATEMENTS = [
  new RegExp(
    String.raw`\b(?:CREATE${GAP}(?:UNIQUE${GAP})?(?:TABLE|INDEX|VIEW|TRIGGER|VIRTUAL${GAP}TABLE)|ALTER${GAP}TABLE|DROP${GAP}(?:TABLE|INDEX|VIEW|TRIGGER))\b`,
    "i",
  ),
  new RegExp(String.raw`\b(?:CREATE${GAP}(?:UNIQUE${GAP})?|ALTER${GAP}|DROP${GAP})${HOLE}`),
];
/** The first schema statement in `text`, or undefined. */
const schemaStatement = (text) =>
  text === undefined
    ? undefined
    : SCHEMA_STATEMENTS.map((pattern) => text.match(pattern)?.[0]).find(Boolean);
const SHIPPED_SOURCE = /^(apps|packages)\/.+\.(ts|tsx|mts|cts|js|mjs|cjs|sql)$/;
const TEST_SOURCE = /(\.test\.|\.spec\.|\.testkit\.|\/testkit\/|\/__tests__\/|\/test\/)/;
const SOURCE_EXTENSIONS = ["", ".ts", ".tsx", ".mts", ".js", "/index.ts", "/index.tsx"];
// Files whose imports the closure follows; other files it reaches (JSON, SQL) are guarded whole.
const SCRIPT_SOURCE = /\.(ts|tsx|mts|cts|js|jsx|mjs|cjs)$/;
const MANIFEST = /(^|\/)package\.json$/;
const WORKSPACE_FILE = "pnpm-workspace.yaml";
// These run on code whose comments are removed and whose string contents are blanked (see lex), so
// prose such as `require (in order)` in a comment or a string is not taken for an import; the
// specifier itself is then read back from the same offsets of the text with its strings intact.
const IMPORT_SPECIFIER = /\b(?:from|import|require)\s*\(?\s*["']([^"'\n]+)["']/dg;
// An import whose target is computed (`import(name)`, a template, `import.meta.glob`): not followed.
const COMPUTED_IMPORT = /\b(?:import|require)\s*\(\s*(?!["'\s])|\bimport\.meta\.glob\b/g;
// What loads a file the walk beneath a fixed string cannot name: a computed import (also one whose
// string goes on: `import("./a" + b)`), or a loader made or passed on as a value.
const UNREADABLE_LOAD = new RegExp(
  String.raw`${COMPUTED_IMPORT.source}|\b(?:import|require)\s*\(\s*(["'])\s*\1(?!\s*[),])|` +
    String.raw`\bcreateRequire\s*\(|\bimport\.meta\.resolve\b|(?<![\w$.])require\b(?!\s*[("':])`,
  "g",
);
// `import { A, type B as C } from "x"` and `export { A } from "x"`: the names a static clause takes.
// Group 1 is a `type` keyword that makes the whole statement type-only (`type ,` is a name). The
// clause never runs into another statement's `import`/`export` (code without semicolons).
const IMPORT_CLAUSE =
  /\b(?:import|export)\s+(type\s+(?![\s,]))?((?:(?!\b(?:import|export)\b)[\w$*{}\s,])*?)\s*from\s*["']([^"'\n]+)["']/dg;
const REEXPORT =
  /\bexport\s+(?:type\s+)?(\*(?:\s+as\s+([\w$]+))?|\{[^}]*\})\s*from\s*["']([^"'\n]+)["']/dg;
// `name` or `@scope/name`, and the subpath after it.
const PACKAGE_IMPORT = /^((?:@[^/@]+\/)?[^/@.#][^/]*)(?:\/(.+))?$/;
const DEPENDENCY_FIELDS = [
  "dependencies",
  "devDependencies",
  "peerDependencies",
  "optionalDependencies",
];

const isTest = (file) => TEST_SOURCE.test(file);
const isShippedSource = (file) => SHIPPED_SOURCE.test(file) && !isTest(file);

// The light lane can skip unrelated changes. Include every script file (the walk beneath a fixed
// string can reach any), migrations even with a non-source extension, package resolution inputs,
// and the check itself (release runs the merged copy).
function isSchemaInput(file) {
  return (
    isShippedSource(file) ||
    SCRIPT_SOURCE.test(file) ||
    SCHEMA_ROOTS.some((pattern) => pattern.test(file)) ||
    MANIFEST.test(file) ||
    file === WORKSPACE_FILE ||
    file.startsWith("patches/") ||
    file === ".github/scripts/fork-schema-check.cjs"
  );
}

/**
 * Files the schema roots import, transitively, plus what maps those imports (`mappings`, `imported`,
 * `holders`). Barrels on the way to a declaring file are guarded (an edit could re-point a name),
 * but their other re-exports are not followed. Nothing is skipped silently: an in-repo import with
 * no file goes in `unresolved`; only packages outside the workspace go in `outside`.
 */
function traceSchema(tree) {
  const queue = tree.files.filter(
    (file) => SCHEMA_ROOTS.some((pattern) => pattern.test(file)) && !isTest(file),
  );
  const closure = new Set(queue);
  const literals = new Map();
  const unresolved = new Map();
  const mappings = new Map();
  const workspace = workspacePackages(tree);
  const ctx = {
    tree,
    ...workspace,
    outside: new Set(),
    imported: new Set(),
    find: (file) => [resolveFile(tree, file)].filter(Boolean),
    map: (file, key) => mappings.set(file, (mappings.get(file) ?? new Set()).add(key)),
    unresolved: (from, specifier, why) =>
      unresolved.set(`${from}\0${specifier}`, `${from}: imports "${specifier}", but ${why}.`),
  };
  const walked = new Set(queue);
  while (queue.length > 0) {
    const file = queue.pop();
    if (!SCRIPT_SOURCE.test(file)) continue;
    const source = lexed(tree.read(file));
    if (source.open) {
      unresolved.set(
        `${file}\0`,
        `${file}: a comment, string or template in it does not end, so its imports cannot be read.`,
      );
    }
    const { names, typeOnly, namedImports } = importedNames(source);
    const computed = [...source.code.matchAll(COMPUTED_IMPORT)];
    for (const match of computed) {
      ctx.unresolved(
        file,
        `${match[0].trim()}...`,
        "its target is computed, so it cannot be followed",
      );
    }
    for (const match of source.code.matchAll(IMPORT_SPECIFIER)) {
      // A type-only import or export is erased at compile time, so it cannot change the schema.
      const offset = match.indices[1][0];
      if (typeOnly.has(offset)) continue;
      const specifier = source.group(match, 1);
      const reached = resolveImport(ctx, file, specifier, names.get(specifier));
      // Only a direct, unambiguous named import qualifies. A second edge (including a
      // side-effect import of the very same specifier) still queues the file normally.
      if (
        namedImports.has(offset) &&
        !computed.length &&
        reached.files.length === 1 &&
        !reached.barrels.length &&
        SCRIPT_SOURCE.test(reached.files[0])
      ) {
        const [target] = reached.files;
        const fixed = literalExports(tree.read(target));
        const values = [...names.get(specifier)].map((name) => [name, fixed.get(name)]);
        if (values.every(([, value]) => value !== undefined)) {
          for (const [name, value] of values) {
            literals.set(JSON.stringify([file, specifier, name]), { target, name, value });
          }
          continue;
        }
      }
      // A test-path file that schema code imports ships with it, so it is guarded too.
      for (const target of reached.barrels) closure.add(target);
      for (const target of reached.files) {
        if (!walked.has(target)) {
          closure.add(target);
          walked.add(target);
          queue.push(target);
        }
      }
    }
  }
  const why =
    "the check cannot resolve it to a file in this repository, so it cannot tell which files " +
    "the schema depends on. Fix the import (or teach the check this import shape)";
  // The package holding a file is its deepest workspace member directory.
  const holders = new Set(tree.has("package.json") ? ["package.json"] : []);
  for (const file of [...closure, ...Array.from(literals.values(), (entry) => entry.target)]) {
    const holder = workspace.members
      .filter((member) => member.dir !== "" && file.startsWith(`${member.dir}/`))
      .sort((a, b) => b.dir.length - a.dir.length)[0];
    if (holder) holders.add(holder.file);
  }
  return {
    closure,
    literals,
    beneath: traceBeneath(tree, workspace, literals, walked),
    unresolved: [...unresolved.values()].map((reason) => reason.replace(/\.$/, `: ${why}.`)),
    outside: ctx.outside,
    imported: ctx.imported,
    mappings,
    holders,
  };
}

/**
 * What loads beneath the modules the schema takes only a fixed string from. An edit there cannot
 * change that string, so these files stay free, but none may bring a schema statement: they are
 * walked to be scanned (see compareTrees). So this walk follows more than the closure's does: whole
 * barrels, every file a path could mean, packages linked from a folder, and imports that only the raw
 * text shows (in case lex misread the file). `files`: what it reached, with the patches of imported
 * packages. `unread`: what it could not follow, each with a key that stays the same while the import
 * does. `local` and `remote`: the package imports that resolve in this repository, and outside it.
 */
function traceBeneath(tree, workspace, literals, walked) {
  const files = new Set();
  const unread = new Map();
  const local = new Set();
  const remote = new Set();
  const quiet = {
    tree,
    ...workspace,
    map() {},
    unresolved() {},
    outside: new Set(),
    imported: new Set(),
  };
  quiet.find = (file) => possibleFiles(tree, file);
  const queue = [...new Set(Array.from(literals.values(), (entry) => entry.target))];
  const seen = new Set(queue);
  const specsOf = new Map();
  while (queue.length > 0) {
    const file = queue.pop();
    // The closure follows a walked file's imports itself, and guards what they reach.
    if (walked.has(file) || !SCRIPT_SOURCE.test(file)) continue;
    const text = tree.read(file);
    const source = lexed(text);
    const cannot = (key, what, why) => {
      let nth = 1;
      while (unread.has(`${file}\0${key}\0${nth}`)) nth += 1;
      unread.set(`${file}\0${key}\0${nth}`, `${file}: ${what}, but ${why}`);
    };
    if (source.open)
      cannot("open", "the schema loads it", "a comment, string or template in it does not end");
    for (const match of source.code.matchAll(UNREADABLE_LOAD)) {
      const end = text.indexOf("\n", match.index);
      const line = text.slice(match.index, end < 0 ? text.length : end).trim();
      cannot(
        line,
        `loads \`${line.slice(0, 80)}\``,
        "which file that is cannot be read from the code",
      );
    }
    const { typeOnly } = importedNames(source);
    const imports = new Map();
    for (const code of [source.code, text]) {
      for (const match of code.matchAll(IMPORT_SPECIFIER)) {
        const [offset] = match.indices[1];
        // Only an import the code shows must resolve: the raw text also holds comments.
        if (!typeOnly.has(offset) && !imports.has(offset))
          imports.set(offset, { specifier: source.group(match, 1), sure: code !== text });
      }
    }
    for (const { specifier, sure } of imports.values()) {
      const problems = [];
      const ctx = { ...quiet, unresolved: (_from, _specifier, why) => problems.push(why) };
      const reached = resolveImport(ctx, file, specifier).files;
      const [, name, subpath] = specifier.match(PACKAGE_IMPORT) ?? [];
      if (name) {
        const chain = manifestsAbove(tree, file);
        const key = `${chain.join("\0")}\0\0${name}`;
        if (!specsOf.has(key)) specsOf.set(key, dependencySpecs(tree, new Set([name]), chain));
        const { specs, patches } = specsOf.get(key);
        for (const patch of patches) files.add(patch);
        const linked = linkedFiles(quiet, specs, subpath);
        reached.push(...linked.files);
        problems.push(...linked.problems);
        if (reached.length > 0) local.add(`${file}\0${name}`);
        if (linked.remote || (reached.length === 0 && problems.length === 0))
          remote.add(`${file}\0${name}`);
      }
      if (sure)
        for (const why of problems) cannot(`${specifier}\0${why}`, `imports "${specifier}"`, why);
      for (const target of reached) {
        if (tree.links?.has(target)) {
          cannot(`link ${target}`, `imports "${specifier}"`, `${target} is a symbolic link`);
          continue;
        }
        if (seen.has(target)) continue;
        seen.add(target);
        files.add(target);
        queue.push(target);
      }
    }
  }
  return { files, unread, local, remote };
}

/** The package.json files of a file's folder and every folder above it, nearest first. */
function manifestsAbove(tree, file) {
  const found = [];
  for (let dir = path.posix.dirname(file); ; dir = path.posix.dirname(dir)) {
    const manifest = path.posix.join(dir, "package.json");
    if (tree.has(manifest)) found.push(manifest);
    if (dir === ".") return found;
  }
}

/** Every file a path in an import could mean, whichever tool resolves it. */
function possibleFiles(tree, file) {
  const typed = file.replace(/\.([mc]?)js(x?)$/, ".$1ts$2");
  const names = [file, typed, file.replace(/\.js$/, ".tsx")];
  for (const ending of ["ts", "tsx", "mts", "cts", "js", "jsx", "mjs", "cjs"]) {
    names.push(`${file}.${ending}`, `${file}/index.${ending}`);
  }
  if (tree.has(`${file}/package.json`)) {
    for (const target of packageTargets(readManifest(tree, `${file}/package.json`))) {
      names.push(...(target === "./index" ? [] : [path.posix.join(file, target)]));
    }
  }
  return [...new Set(names)].filter((name) => tree.has(name));
}

function readManifest(tree, file) {
  try {
    return JSON.parse(tree.read(file)) ?? {};
  } catch {
    return {};
  }
}

/**
 * The files that dependency specs pointing into this repository give an import: a folder
 * (`link:../x`, `file:`, `portal:`, `workspace:../x`) or a workspace package under another name
 * (`workspace:other@*`). `remote`: a spec points outside it.
 */
function linkedFiles(ctx, specs, subpath) {
  const result = { files: [], problems: [], remote: false };
  for (const { file, where, value } of specs.values()) {
    const folder =
      value.match(/^(?:link|file|portal):(.*)$/) ?? value.match(/^workspace:(\.\.?\/.*)$/);
    const alias = value.match(/^(?:workspace|npm):((?:@[^/@]+\/)?[^/@]+)@/)?.[1];
    const dirs = folder
      ? [path.posix.join(path.posix.dirname(file), folder[1])]
      : (ctx.packages.get(alias) ?? []).map((pkg) => pkg.dir);
    const found = dirs.flatMap((dir) =>
      packageTargets(readManifest(ctx.tree, path.posix.join(dir, "package.json")), subpath).flatMap(
        (target) => ctx.find(path.posix.join(dir, target)),
      ),
    );
    result.files.push(...found);
    if (found.length > 0) continue;
    if (folder || dirs.length > 0) {
      result.problems.push(`${file} gives it as "${value}", where no file matches it`);
    } else if (
      !/^workspace:/.test(value) &&
      !/^(peerDependencies|patchedDependencies)/.test(where)
    ) {
      result.remote = true;
    }
  }
  return result;
}

/**
 * The text with comments and the contents of strings, templates and regular expressions blanked
 * (`code`), at the same offsets as the text. `open` says the text ends inside a block comment or a
 * template; `unclear`, that a string or a slash in it can be read in two ways, so `code` may be
 * wrong. `group(match, n)` reads a match's group `n` (found in `code`, `d` flag) from the text,
 * where strings are intact.
 */
function lex(text) {
  const code = text.split("");
  const blank = (array, from, to) => {
    for (let k = from; k < Math.min(to, text.length); k += 1) {
      if (array[k] !== "\n") array[k] = " ";
    }
  };
  const templates = []; // the brace depth at each open `${`
  let depth = 0;
  let prev = ""; // the last code token: a punctuation character or a word
  let before = ""; // the token before it
  const token = (next) => ([before, prev] = [prev, next]);
  const heads = []; // the word before each open `(`
  let open = false;
  let unclear = false;
  let i = 0;
  // From just after a backtick, or the `}` that closes an interpolation, to the next `${` or `.
  const template = () => {
    const start = i;
    while (i < text.length) {
      if (text[i] === "\\") i += 2;
      else if (text[i] === "`") {
        blank(code, start, i);
        i += 1;
        token(")");
        return;
      } else if (text[i] === "$" && text[i + 1] === "{") {
        blank(code, start, i);
        i += 2;
        templates.push(depth);
        depth += 1;
        token("{");
        return;
      } else i += 1;
    }
    blank(code, start, text.length);
    open = true;
  };
  while (i < text.length) {
    const c = text[i];
    if (c === "/" && text[i + 1] === "/") {
      const end = text.indexOf("\n", i);
      const stop = end < 0 ? text.length : end;
      blank(code, i, stop);
      i = stop;
    } else if (c === "/" && text[i + 1] === "*") {
      const end = text.indexOf("*/", i + 2);
      if (end < 0) open = true;
      const stop = end < 0 ? text.length : end + 2;
      blank(code, i, stop);
      i = stop;
    } else if (c === "'" || c === '"' || (c === "/" && REGEX_AFTER.has(prev))) {
      // A string or a regular expression literal: both end at the line's end at the latest.
      let j = i + 1;
      let inClass = false;
      if (c === "/" && unclearSlash(before, prev)) unclear = true;
      while (j < text.length && text[j] !== "\n") {
        if (text[j] === "\\") {
          j += 1;
          if (/[\r\n]/.test(text[j] ?? "\n")) unclear = true;
        } else if (c === "/" && text[j] === "[") inClass = true;
        else if (c === "/" && text[j] === "]") inClass = false;
        else if (text[j] === c && !inClass) break;
        j += 1;
      }
      if (text[j] !== c) unclear = true;
      blank(code, i + 1, j);
      i = j + 1;
      token(")");
    } else if (c === "`") {
      i += 1;
      template();
    } else if (c === "}" && templates.at(-1) === depth - 1) {
      templates.pop();
      depth -= 1;
      i += 1;
      template();
    } else if (/[\w$]/.test(c)) {
      const word = text.slice(i).match(/^[\w$]+/)[0];
      token(word);
      i += word.length;
    } else {
      if (c === "{") depth += 1;
      if (c === "}") depth -= 1;
      if (c === "/" && unclearSlash(before, prev)) unclear = true;
      if (c === "(") heads.push(prev);
      // After `if (x)` a `/` starts a regular expression, after `f(x)` it divides.
      if (c === ")" && STATEMENT_HEADS.has(heads.pop())) token("head)");
      else if (!/\s/.test(c)) token(c);
      i += 1;
    }
  }
  if (templates.length > 0) open = true;
  return {
    code: code.join(""),
    open,
    unclear,
    group: (match, n) => match.indices[n] && text.slice(...match.indices[n]),
  };
}
// After these tokens a `/` starts a regular expression, not a division.
const REGEX_AFTER = new Set([
  ..."(,=:[!&|?{};+-*%<>~^",
  "",
  "return",
  "typeof",
  "case",
  "in",
  "of",
  "new",
  "delete",
  "void",
  "throw",
  "yield",
  "await",
  "else",
  "do",
]);
// The words whose `(...)` a statement follows, so a `/` after it starts a regular expression.
const STATEMENT_HEADS = new Set(["if", "while", "for", "await", "with"]);
/**
 * Whether a `/` after these two tokens could be a division as well as a regular expression (or a
 * JSX end tag): telling them apart needs a parser, so the callers that must be sure refuse the file.
 */
const unclearSlash = (before, prev) =>
  ["head)", "}", "<"].includes(prev) ||
  (prev === ">" && before !== "=") ||
  (prev === "!" && !REGEX_AFTER.has(before)) ||
  ((prev === "+" || prev === "-") && before === prev) ||
  (before === "." && REGEX_AFTER.has(prev));
const lexCache = new Map();
function lexed(text) {
  if (!lexCache.has(text)) lexCache.set(text, lex(text));
  return lexCache.get(text);
}

/** The files the schema roots import, transitively (see traceSchema). */
const schemaClosure = (tree) => traceSchema(tree).closure;

/**
 * The workspace's member directories as written in pnpm-workspace.yaml `packages:`, or else the
 * root package.json `workspaces`; undefined when neither says (then every package.json counts).
 * @returns {{ source?: string; patterns?: string[] }}
 */
function workspacePatterns(tree) {
  if (tree.has(WORKSPACE_FILE)) {
    const lines = tree.read(WORKSPACE_FILE).split("\n");
    const start = lines.findIndex((line) => /^packages\s*:/.test(line));
    if (start < 0) return { source: WORKSPACE_FILE };
    const inline = lines[start].match(/^packages\s*:\s*\[(.*)\]/);
    const items = inline
      ? inline[1].split(",")
      : lines
          .slice(start + 1)
          .filter((line, index, rest) => rest.slice(0, index + 1).every((l) => /^(\s|#|$)/.test(l)))
          .map((line) => line.match(/^\s+-\s*(.*)$/)?.[1])
          .filter((item) => item !== undefined);
    return {
      source: WORKSPACE_FILE,
      patterns: items
        .map((item) =>
          item
            .replace(/\s+#.*$/, "")
            .trim()
            .replace(/^["']|["']$/g, ""),
        )
        .filter(Boolean),
    };
  }
  try {
    const { workspaces } = JSON.parse(tree.read("package.json"));
    const patterns = Array.isArray(workspaces) ? workspaces : workspaces?.packages;
    if (Array.isArray(patterns)) return { source: "package.json", patterns };
  } catch {
    // No root manifest, or not JSON: no workspace list, so every package.json counts.
  }
  return {};
}

/**
 * Workspace packages by name. A name may have several directories (all are consulted). Manifests
 * that are not JSON are listed in `broken`: such a package's name is unknown, so an import that
 * matches no package is then not trusted to be from outside the repository.
 */
function workspacePackages(tree) {
  const { patterns } = workspacePatterns(tree);
  const glob = (pattern) =>
    new RegExp(
      `^${pattern
        .replace(/^\.\//, "")
        .replace(/\/$/, "")
        .replace(/[.+^${}()|[\]\\]/g, "\\$&")
        .replace(
          /\*\*\/|\*\*|\*/g,
          (star) => ({ "**/": "(?:.*/)?", "**": ".*" })[star] ?? "[^/]*",
        )}$`,
    );
  const include = patterns?.filter((pattern) => !pattern.startsWith("!")).map(glob);
  const exclude = patterns
    ?.filter((pattern) => pattern.startsWith("!"))
    .map((p) => glob(p.slice(1)));
  const member = (dir) =>
    include
      ? dir === "" || (include.some((re) => re.test(dir)) && !exclude.some((re) => re.test(dir)))
      : !/(^|\/)node_modules(\/|$)/.test(dir);
  const packages = new Map();
  const broken = [];
  const members = [];
  for (const file of tree.files) {
    if (!MANIFEST.test(file)) continue;
    const dir = file === "package.json" ? "" : path.posix.dirname(file);
    if (!member(dir)) continue;
    members.push({ dir, file });
    let manifest;
    try {
      manifest = JSON.parse(tree.read(file));
    } catch {
      broken.push(file);
      continue;
    }
    if (typeof manifest?.name !== "string") continue;
    const list = packages.get(manifest.name) ?? [];
    list.push({ dir, file, manifest });
    packages.set(manifest.name, list);
  }
  return { packages, broken, members };
}

/**
 * The fixed strings `text` exports, by name, in their original spelling (so nothing is evaluated).
 * This decides which files leave the guarded set, so a file the lexer may misread has none. Only
 * code counts: lex leaves the delimiters and every interpolation visible, and the statement must
 * end after the literal, which rules out calls, joins and continued expressions.
 */
function literalExports(text) {
  const source = lexed(text);
  const found = new Map();
  // Escaped identifiers and line endings the lexer does not treat as newlines are unclear too.
  if (source.open || source.unclear || source.code.includes("\\")) return found;
  if (/[\u2028\u2029]|\r(?!\n)/.test(text)) return found;
  const fixed = /\bexport\s+const\s+([\w$]+)\s*=\s*((["'\x60])\s*\3)(?:\s+as\s+const)?\s*(?:;|$)/dg;
  for (const match of source.code.matchAll(fixed)) {
    const name = match[1];
    // Fail closed on nested declarations and even a possible second binding (including
    // destructuring, an alias, a parameter or a shadow in a different scope).
    const prefix = source.code.slice(0, match.index);
    if ((prefix.match(/{/g)?.length ?? 0) !== (prefix.match(/}/g)?.length ?? 0)) continue;
    const word = name.replace(/\$/g, "\\$");
    if (source.code.match(new RegExp(`(?<![\\w$])${word}(?![\\w$])`, "g"))?.length !== 1) continue;
    found.set(name, source.group(match, 2));
  }
  return found;
}

/**
 * Names static clauses take per specifier (`*`: namespace or unreadable; none: takes all), and in
 * `typeOnly` the specifier offsets of type-only statements, which the closure does not follow.
 * @param {ReturnType<typeof lex>} source
 * @returns {{ names: Map<string, Set<string>>, typeOnly: Set<number>, namedImports: Set<number> }}
 */
function importedNames(source) {
  const names = new Map();
  const typeOnly = new Set();
  const namedImports = new Set();
  for (const match of source.code.matchAll(IMPORT_CLAUSE)) {
    const [, typeKeyword, clause] = match;
    const specifier = source.group(match, 3);
    const braces = clause.match(/\{([^}]*)\}/);
    const outside = clause
      .replace(/\{[^}]*\}/, "")
      .replace(/,/g, " ")
      .trim();
    // `import type from "x"` takes the default export, bound to the name `type`.
    const defaultNamedType = typeKeyword !== undefined && clause.trim() === "";
    const parts = (braces ? braces[1].split(",") : [])
      .map((part) => part.trim().split(/\s+/))
      .filter((tokens) => tokens[0] !== "");
    // `type A` and `type A as B` are type-only; `type as B` is the value `type`, renamed.
    const valueParts = parts.filter(
      (tokens) =>
        tokens[0] !== "type" || tokens.length === 1 || (tokens.length === 3 && tokens[1] === "as"),
    );
    if (typeKeyword !== undefined && !defaultNamedType) {
      typeOnly.add(match.indices[3][0]);
      continue;
    }
    const set = names.get(specifier) ?? new Set();
    names.set(specifier, set);
    // A default or namespace import adds `default` or `*` to the names, which no fixed string has.
    if (match[0].startsWith("import")) namedImports.add(match.indices[3][0]);
    if (defaultNamedType) set.add("default");
    else if (/\*/.test(outside)) set.add("*");
    else if (outside) set.add("default");
    for (const tokens of valueParts) set.add(tokens[0]);
    // No value name (`{}`, `{ type A }`): verbatimModuleSyntax keeps `import {} from "x"`, which
    // runs x, so it is followed as a side-effect import is.
    if (!outside && !defaultNamedType && valueParts.length === 0) set.add("*");
  }
  return { names, typeOnly, namedImports };
}

/**
 * The files an import reaches. For a package root: the files declaring `names` (`files`, whose own
 * imports matter) and the barrels re-exporting them (`barrels`, guarded only).
 */
function resolveImport(ctx, from, specifier, names) {
  const none = { files: [], barrels: [] };
  if (/^\.\.?(\/|$)/.test(specifier)) {
    const files = ctx.find(path.posix.join(path.posix.dirname(from), specifier));
    if (files.length > 0) return { files, barrels: [] };
    ctx.unresolved(from, specifier, "no file in the repository matches it");
    return none;
  }
  if (/^[a-z][\w+.-]*:/i.test(specifier)) {
    // `node:fs` and other scheme imports come from the runtime, not from this repository.
    ctx.outside.add(specifier);
    return none;
  }
  // `#name` (package.json "imports") is not traced, so it is reported like any unresolved import.
  const parts = specifier.match(PACKAGE_IMPORT);
  if (!parts) {
    ctx.unresolved(from, specifier, "it is neither a relative import nor a package name");
    return none;
  }
  const [, name, subpath] = parts;
  ctx.imported.add(name);
  const candidates = ctx.packages.get(name);
  if (!candidates) {
    if (ctx.broken.length > 0) {
      ctx.unresolved(
        from,
        specifier,
        `${ctx.broken.join(", ")} is not JSON, so its name is unknown`,
      );
    } else {
      ctx.outside.add(name);
    }
    return none;
  }
  const entries = [];
  for (const pkg of candidates) {
    ctx.map(pkg.file, subpath ? `./${subpath}` : ".");
    for (const target of packageTargets(pkg.manifest, subpath)) {
      for (const file of ctx.find(path.posix.join(pkg.dir, target))) {
        if (!entries.includes(file)) entries.push(file);
      }
    }
  }
  if (entries.length === 0) {
    ctx.unresolved(
      from,
      specifier,
      `${name} is a package of this repository (${candidates.map((pkg) => pkg.file).join(", ")}) ` +
        "and none of the entry points it lists for that import is a file here",
    );
    return none;
  }
  if (subpath || !names || names.has("*") || names.has("default"))
    return { files: entries, barrels: [] };
  const files = new Set();
  const barrels = new Set();
  for (const entry of entries) {
    const found = new Set();
    // A name no file is seen to declare fails closed: that entry file is walked whole.
    const traced = [...names].every((each) =>
      declaringFiles(ctx, entry, each, found, barrels, new Map()),
    );
    for (const file of traced ? found : [entry]) files.add(file);
  }
  return { files: [...files], barrels: [...barrels] };
}

/**
 * Every path a package.json can map `name[/subpath]` to, under any export condition, nested or in
 * fallback arrays: the check does not guess which condition a tool picks, so it guards them all.
 */
function packageTargets(manifest, subpath) {
  const key = subpath ? `./${subpath}` : ".";
  const { exports } = manifest;
  if (exports === undefined || exports === null) {
    if (subpath) return [key];
    return [
      manifest.main,
      manifest.module,
      manifest.types,
      manifest.typings,
      manifest.browser,
      "./index",
    ].filter((target) => typeof target === "string");
  }
  const targets = [];
  const leaves = (value, star) => {
    if (typeof value === "string")
      targets.push(star === undefined ? value : value.replaceAll("*", star));
    else if (Array.isArray(value)) for (const each of value) leaves(each, star);
    else if (value && typeof value === "object")
      for (const each of Object.values(value)) leaves(each, star);
  };
  for (const [, value, star] of exportEntries(exports, key)) leaves(value, star);
  return targets;
}

/**
 * The `exports` entries that can answer `key`: the exact key, or else every `*` pattern that
 * matches it, as [pattern, value, what the star stands for].
 */
function exportEntries(exports, key) {
  const map =
    typeof exports === "object" &&
    !Array.isArray(exports) &&
    Object.keys(exports).some((each) => each.startsWith("."))
      ? exports
      : { ".": exports };
  if (Object.hasOwn(map, key)) return [[key, map[key], undefined]];
  const entries = [];
  for (const [pattern, value] of Object.entries(map)) {
    const star = pattern.indexOf("*");
    if (star < 0) continue;
    const [prefix, suffix] = [pattern.slice(0, star), pattern.slice(star + 1)];
    if (key.length >= pattern.length - 1 && key.startsWith(prefix) && key.endsWith(suffix)) {
      entries.push([pattern, value, key.slice(prefix.length, key.length - suffix.length)]);
    }
  }
  return entries;
}

/**
 * What a package.json says about the import `key` (`.` or `./sub`). Other export entries do not
 * count, so adding a module to the package stays free. An absent or non-JSON file gives a value of
 * its own, so it never compares equal to a real mapping.
 */
function manifestMapping(text, key) {
  if (text === undefined) return "(absent)";
  let manifest;
  try {
    manifest = JSON.parse(text);
  } catch {
    return `(not JSON) ${text}`;
  }
  if (!manifest || typeof manifest !== "object") return `(not an object) ${text}`;
  const { exports } = manifest;
  const fields = ["name", "type", "main", "module", "types", "typings", "browser", "imports"];
  return JSON.stringify({
    ...Object.fromEntries(fields.map((field) => [field, manifest[field]])),
    exports:
      exports === undefined || exports === null
        ? exports
        : {
            map:
              typeof exports === "object" &&
              !Array.isArray(exports) &&
              Object.keys(exports).some((each) => each.startsWith(".")),
            entries: exportEntries(exports, key).map(([pattern, value]) => [pattern, value]),
          },
  });
}

/** The package name an override, resolution, catalog or patch key is about (`a>b@^1` -> `b`). */
function keyNames(key, names) {
  const last = key.split(">").pop().trim();
  const bare = last.replace(/(.)@[^/]*$/, "$1");
  return [...names].filter((name) => bare === name || bare.endsWith(`/${name}`));
}

/**
 * Top-level YAML map entries as { path, value } (`catalog:` / `  effect: 4.1.2` gives
 * { path: ["catalog", "effect"], value: "4.1.2" }); enough for pnpm-workspace.yaml, whose
 * catalogs and overrides are plain maps. List items and other lines are skipped.
 */
function yamlEntries(text) {
  const entries = [];
  const stack = [];
  for (const line of text.split("\n")) {
    if (/^\s*(#|-|$)/.test(line)) continue;
    const match = line.match(
      /^(\s*)(?:"([^"]*)"|'([^']*)'|([^\s#'"][^:#]*?))\s*:(?:\s+(.*?))?\s*$/,
    );
    if (!match) continue;
    const indent = match[1].length;
    const key = match[2] ?? match[3] ?? match[4];
    const value = (match[5] ?? "").replace(/\s+#.*$/, "").replace(/^(["'])(.*)\1$/, "$2");
    while (stack.length > 0 && stack.at(-1).indent >= indent) stack.pop();
    entries.push({ path: [...stack.map((each) => each.key), key], value });
    stack.push({ indent, key });
  }
  return entries;
}

/**
 * The specs that decide what the imported `names` resolve to (the `holders`' dependency fields, root
 * overrides and resolutions, pnpm-workspace.yaml catalogs and overrides). Specs of other names are
 * not read, so other dependency bumps stay free. `patches` of those names are guarded like schema.
 */
function dependencySpecs(tree, names, holders) {
  const specs = new Map();
  const patches = [];
  const add = (file, where, name, value) => {
    const text = typeof value === "string" ? value : JSON.stringify(value);
    specs.set(`${file}\0${where}\0${name}`, { file, where, name, value: text });
  };
  const keyed = (file, where, map, isPatch) => {
    if (map === undefined) return;
    if (!map || typeof map !== "object") return add(file, where, "*", map);
    for (const [key, value] of Object.entries(map)) {
      for (const name of keyNames(key, names)) {
        add(file, `${where} ${JSON.stringify(key)}`, name, value);
        if (isPatch && typeof value === "string") patches.push(path.posix.normalize(value));
      }
    }
  };
  for (const file of holders) {
    if (!tree.has(file)) continue;
    let manifest;
    try {
      manifest = JSON.parse(tree.read(file));
    } catch {
      add(file, "(not JSON)", "*", tree.read(file));
      continue;
    }
    for (const field of DEPENDENCY_FIELDS) {
      const deps = manifest?.[field];
      if (deps === undefined) continue;
      if (!deps || typeof deps !== "object") {
        add(file, field, "*", deps);
        continue;
      }
      for (const name of names) {
        if (Object.hasOwn(deps, name)) add(file, field, name, deps[name]);
      }
    }
    if (file === "package.json") {
      keyed(file, "pnpm.overrides", manifest?.pnpm?.overrides);
      keyed(file, "pnpm.patchedDependencies", manifest?.pnpm?.patchedDependencies, true);
      keyed(file, "resolutions", manifest?.resolutions);
    }
  }
  if (tree.has(WORKSPACE_FILE)) {
    const sections = ["catalog", "catalogs", "overrides", "patchedDependencies"];
    for (const { path: keys, value } of yamlEntries(tree.read(WORKSPACE_FILE))) {
      const [section] = keys;
      if (!sections.includes(section)) continue;
      // A section written inline (`catalog: { ... }`) is compared whole.
      if (keys.length === 1) {
        if (value) add(WORKSPACE_FILE, section, "*", value);
        continue;
      }
      if (section === "catalogs" && keys.length === 2) {
        if (value) add(WORKSPACE_FILE, `catalogs.${keys[1]}`, "*", value);
        continue;
      }
      const key = section === "catalogs" ? keys[2] : keys[1];
      if (keys.length > (section === "catalogs" ? 3 : 2)) continue;
      const where = section === "catalogs" ? `catalogs.${keys[1]}` : section;
      for (const name of keyNames(key, names)) {
        add(WORKSPACE_FILE, `${where} ${JSON.stringify(key)}`, name, value);
        if (section === "patchedDependencies") patches.push(path.posix.normalize(value));
      }
    }
  }
  return { specs, patches };
}

/**
 * Follows `export * from` and `export { name } from` until a file declares `name`. Adds declaring
 * files to `found` and the re-exporting files on the way to `barrels`.
 * @returns {boolean} whether `name` was traced to a declaring file from `file`
 */
function declaringFiles(ctx, file, name, found, barrels, seen) {
  const key = `${file}\0${name}`;
  if (seen.has(key)) return seen.get(key);
  seen.set(key, false);
  const source = lexed(ctx.tree.read(file));
  const text = source.code;
  if (declaresName(text, name)) {
    found.add(file);
    seen.set(key, true);
    return true;
  }
  let traced = false;
  for (const match of text.matchAll(REEXPORT)) {
    const [, clause, namespace] = match;
    const specifier = source.group(match, 3);
    const targets = resolveImport(ctx, file, specifier, new Set(["*"])).files;
    if (clause.startsWith("*") && !namespace) {
      for (const target of targets) {
        if (declaringFiles(ctx, target, name, found, barrels, seen)) traced = true;
      }
      continue;
    }
    const exported = namespace
      ? namespace === name && "*"
      : clause
          .slice(1, -1)
          .split(",")
          .map((part) =>
            part
              .trim()
              .replace(/^type\s+/, "")
              .split(/\s+as\s+/),
          )
          .find((pair) => (pair[1] ?? pair[0]).trim() === name)?.[0]
          .trim();
    if (!exported) continue;
    for (const target of targets) {
      if (exported === "*") found.add(target);
      if (exported === "*" || declaringFiles(ctx, target, exported, found, barrels, seen)) {
        traced = true;
      }
    }
  }
  if (traced) barrels.add(file);
  seen.set(key, traced);
  return traced;
}

/**
 * Whether `text` declares and exports `name` itself: a declaration (`export async function`,
 * `export const { name } = ...` and the like), a local `export { [type] x as name }`, or for
 * `default` an `export default`.
 */
function declaresName(text, name) {
  const word = name.replace(/\$/g, "\\$");
  const bound = String.raw`(?<![\w$])${word}(?![\w$])`;
  const declaration = String.raw`\bexport\s+(?:declare\s+)?(?:abstract\s+)?(?:async\s+)?(?:const|let|var|function\s*\*?|class|type|interface|enum|namespace|module)\s*${bound}`;
  if (new RegExp(declaration).test(text)) return true;
  if (name === "default" && /\bexport\s+default\b/.test(text)) return true;
  if (destructuresName(text, word)) return true;
  return [...text.matchAll(/\bexport\s+(?:type\s+)?\{([^}]*)\}(?!\s*from)/g)].some((match) =>
    match[1].split(",").some(
      (part) =>
        part
          .trim()
          .replace(/^type\s+/, "")
          .split(/\s+as\s+/)
          .pop()
          .trim() === name,
    ),
  );
}

/**
 * Whether an `export const { ... } = ` or `export const [ ... ] = ` pattern binds `word`. A binding
 * stands after `{`, `[`, `,`, `:` or `...` and is not a key: in `{ S: renamed }` only `renamed` is
 * bound.
 */
function destructuresName(text, word) {
  const binding = new RegExp(String.raw`(?:^|[{[,:]|\.\.\.)\s*${word}(?![\w$])(?!\s*:)`);
  for (const match of text.matchAll(/\bexport\s+(?:const|let|var)\s*(?=[{[])/g)) {
    let depth = 0;
    let end = match.index + match[0].length;
    for (; end < text.length; end += 1) {
      if (text[end] === "{" || text[end] === "[") depth += 1;
      else if ((text[end] === "}" || text[end] === "]") && --depth === 0) break;
    }
    if (binding.test(text.slice(match.index + match[0].length + 1, end))) return true;
  }
  return false;
}

function resolveFile(tree, file) {
  const candidates = SOURCE_EXTENSIONS.map((extension) => file + extension);
  if (file.endsWith(".js")) candidates.unshift(file.replace(/\.js$/, ".ts"));
  return candidates.find((candidate) => tree.has(candidate));
}

const isGuardFile = (file) => CHECK_FILES.includes(file) || GITATTRIBUTES.test(file);

/**
 * The guard files the branch really changes: not main's copy, and not main's older copy that commits
 * already on main left (those only need the rebase findSchemaChanges asks for).
 */
function guardFileChanges(changes, { staleCommits = 0 } = {}) {
  return changes
    .filter((change) => isGuardFile(change.path) && !change.sameAsBase)
    .filter((change) => !(staleCommits > 0 && change.fromOldMain))
    .map((change) => change.path);
}

/**
 * One reason per refused file. `changes`: one entry per path changed since the merge-base, with its
 * `before`/`after` texts (undefined when absent), `sameAsBase` (equals the base's copy) and
 * `fromOldMain` (a commit already on main left it). `staleCommits`: commits the base holds rebased.
 * `beneath`: files to search for statements wherever they are (see traceBeneath).
 * A guard file's own edit is not refused (guardFileChanges lists it).
 */
function findSchemaChanges(changes, { closure, beneath = new Set(), staleCommits = 0 }) {
  const reasons = [];
  if (staleCommits > 0) {
    reasons.push(
      `${staleCommits} commit(s) of this branch are already on main (it is based on an old main, ` +
        "or it copies main's commits), so rebase it onto main.",
    );
  }
  for (const change of changes) {
    const file = change.path;
    if (isGuardFile(file)) {
      // Main's own older copy, carried by commits already on main: only the rebase is needed.
      if (!change.sameAsBase && staleCommits > 0 && change.fromOldMain) {
        reasons.push(
          `${file}: differs from main's copy, because this branch needs a rebase onto main.`,
        );
      }
      continue;
    }
    if (SCHEMA_ROOTS.some((pattern) => pattern.test(file)) || closure.has(file)) {
      reasons.push(`${file}: changes the database schema, its migrations or code they import`);
      continue;
    }
    if (!isShippedSource(file) && !beneath.has(file)) continue;
    const statement = [change.after, change.before].map(schemaStatement).find(Boolean);
    if (statement) {
      reasons.push(
        `${file}: holds a schema statement (${statement.replace(/[^\w${}]+/g, " ")}), so any change ` +
          "to it may change the schema",
      );
    }
  }
  return reasons;
}

/**
 * Parses `git diff --raw -z --no-abbrev` output into { path, oldBlob, newBlob } entries. A side
 * that is absent or a submodule (no blob) is undefined; the path is still listed.
 */
function parseRawDiff(raw) {
  const fields = raw.split("\0");
  const entries = [];
  if (fields.at(-1) === "") fields.pop();
  if (fields.length % 2 !== 0) throw new Error("cannot parse git diff --raw output (odd fields)");
  for (let index = 0; index < fields.length; index += 2) {
    const header = fields[index];
    if (!/^:\d+ \d+ [0-9a-f]+ [0-9a-f]+ [A-Z]\d*$/.test(header)) {
      throw new Error(`cannot parse git diff --raw record: ${JSON.stringify(header)}`);
    }
    const [oldMode, newMode, oldSha, newSha, status] = header.slice(1).split(" ");
    if (/^[RC]/.test(status)) throw new Error(`unexpected rename in diff: ${header}`);
    const blob = (mode, sha) => (/^10|^12/.test(mode) && !/^0+$/.test(sha) ? sha : undefined);
    entries.push({
      path: fields[index + 1],
      oldBlob: blob(oldMode, oldSha),
      newBlob: blob(newMode, newSha),
    });
  }
  return entries;
}

function git(args) {
  return execFileSync("git", ["-c", "core.quotePath=false", ...args], {
    encoding: "utf8",
    maxBuffer: 512 * 1024 * 1024,
  });
}

/**
 * The remotes a partial clone (--filter=blob:none) lazily fetches missing blobs from, or none.
 */
function promisorRemotes() {
  let config = "";
  try {
    config = git(["config", "--get-regexp", "^remote\\..*\\.promisor$"]);
  } catch {
    return []; // exit 1: no such key, so not a partial clone
  }
  return config
    .split("\n")
    .map((line) => line.match(/^remote\.(.+)\.promisor (.*)$/))
    .filter((match) => match && match[2] === "true")
    .map((match) => match[1]);
}

/** Every object id this repository has, read without fetching anything. */
function localObjects() {
  return new Set(
    git(["cat-file", "--batch-all-objects", "--batch-check=%(objectname)"]).split("\n"),
  );
}

/**
 * Partial clone: fetch the changed blobs not here yet in one batch (as git_fetch_blobs does). A
 * blob made here or fetched from upstream is on no promisor, which refuses the whole batch for it.
 * Each try may take a minute; failing every try fails the check (fail closed).
 */
function prefetchBlobs(entries) {
  const [remote] = promisorRemotes();
  if (!remote) return;
  const here = localObjects();
  const blobs = [...new Set(entries.flatMap((entry) => [entry.oldBlob, entry.newBlob]))].filter(
    (blob) => blob && !here.has(blob),
  );
  if (blobs.length === 0) return;
  const args = [
    "-c",
    "fetch.negotiationAlgorithm=noop",
    "-c",
    "http.lowSpeedLimit=1000",
    "-c",
    "http.lowSpeedTime=60",
    "fetch",
    "-q",
    "--no-tags",
    "--no-write-fetch-head",
    "--recurse-submodules=no",
    "--filter=blob:none",
    "--stdin",
    remote,
  ];
  const waits = [0, 5000, 15000];
  for (const [index, wait] of waits.entries()) {
    if (wait > 0) Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, wait);
    try {
      execFileSync("git", args, {
        input: `${blobs.join("\n")}\n`,
        stdio: ["pipe", "inherit", "pipe"],
        timeout: 60_000,
      });
      return;
    } catch (error) {
      const why = String(error.stderr ?? error.message)
        .trim()
        .split("\n")
        .at(-1);
      console.error(
        `::warning::fetching the ${blobs.length} changed files' blobs from ${remote} failed (try ` +
          `${index + 1} of ${waits.length}): ${why}`,
      );
    }
  }
  throw new Error(`could not fetch the changed files' blobs from ${remote}`);
}

/** The files of a commit (any import may name any file); texts are read only when the walk asks. */
function readTree(rev) {
  const blobs = new Map();
  const links = new Set();
  for (const record of git(["ls-tree", "-r", "-z", "--full-tree", rev]).split("\0")) {
    const match = record.match(/^(\d+) blob ([0-9a-f]+)\t(.+)$/s);
    if (!match) continue;
    blobs.set(match[3], match[2]);
    if (match[1] === "120000") links.add(match[3]);
  }
  return {
    links,
    files: [...blobs.keys()],
    has: (file) => blobs.has(file),
    read: (file) => (blobs.has(file) ? readBlob(blobs.get(file)) : ""),
  };
}

const blobCache = new Map();
function readBlob(sha) {
  if (!blobCache.has(sha)) blobCache.set(sha, git(["cat-file", "blob", sha]));
  return blobCache.get(sha);
}

/** The blob id of `file` in `rev`, or undefined when absent. */
function blobAt(rev, file) {
  const record = git(["ls-tree", "-z", "--full-tree", rev, "--", file]).split("\0")[0];
  const match = record.match(/^\d+ \w+ ([0-9a-f]+)\t(.+)$/s);
  return match && match[2] === file ? match[1] : undefined;
}

/**
 * The branch's commits (merge-base..head) that the base already holds as copies (rebased or
 * cherry-picked), matched by author, author time and subject: both keep all three. Needs no file
 * contents. Returns the branch-side commit ids.
 */
function staleCommits(mergeBase, base, head) {
  const ids = (range) =>
    git(["log", "--no-merges", "--format=%H%x00%an%x00%ae%x00%at%x00%s", range])
      .split("\n")
      .filter(Boolean)
      .map((line) => ({
        sha: line.slice(0, line.indexOf("\0")),
        id: line.slice(line.indexOf("\0")),
      }));
  const onBase = new Set(ids(`${mergeBase}..${base}`).map((commit) => commit.id));
  return ids(`${mergeBase}..${head}`)
    .filter((commit) => onBase.has(commit.id))
    .map((commit) => commit.sha);
}

/** Judges what the branch changes in how schema code is found: merge-base tree against head tree. */
function compareTrees(before, after) {
  const trees = [before, after];
  const traces = trees.map(traceSchema);
  const union = (pick) => new Set(traces.flatMap((trace) => [...pick(trace)]));
  const closure = union((trace) => trace.closure);
  const reasons = [];
  const literals = [];
  const checkedModules = new Set();
  for (const key of union((trace) => trace.literals.keys())) {
    const [old, now] = traces.map((trace) => trace.literals.get(key));
    const { target, name } = old ?? now;
    const show = (entry) =>
      entry ? JSON.stringify(entry.value) : "(missing or not a fixed string)";
    const label = target + " exports " + name;
    if (!old || !now || old.target !== now.target || old.value !== now.value) {
      reasons.push(
        label +
          ": schema import changed from " +
          show(old) +
          " to " +
          (now && now.target !== target ? now.target + " " : "") +
          show(now),
      );
      continue;
    }
    literals.push(label + " = " + show(old));
    if (closure.has(target) || checkedModules.has(target)) continue;
    checkedModules.add(target);
    // Even a named import runs the whole module, so the whole file must stay as it is.
    if (before.read(target) !== after.read(target)) {
      reasons.push(label + ": changes code that may run when the schema loads this module");
    }
  }
  const [under, now] = traces.map((trace) => trace.beneath);
  for (const [key, reason] of now.unread) {
    if (!under.unread.has(key))
      reasons.push(`${reason}, so it cannot be searched for schema statements.`);
  }
  for (const key of under.local) {
    if (under.remote.has(key) || !now.remote.has(key)) continue;
    const [file, name] = key.split("\0");
    reasons.push(
      `${file}: imports "${name}", which was code of this repository and now comes from outside ` +
        "it, so it cannot be searched for schema statements.",
    );
  }
  // An unchanged file can still start or stop loading with the schema. findSchemaChanges judges
  // the files the branch edits.
  const beneath = new Set([...under.files, ...now.files].filter((file) => !/\.json$/.test(file)));
  for (const file of beneath) {
    const [was, is] = traces.map(
      (trace) => trace.closure.has(file) || trace.beneath.files.has(file),
    );
    if (was === is || !before.has(file) || !after.has(file)) continue;
    const text = after.read(file);
    const statement = before.read(file) === text && schemaStatement(text);
    if (statement) {
      reasons.push(
        `${file}: holds a schema statement (${statement.replace(/[^\w${}]+/g, " ")}) and ` +
          `${is ? "now loads" : "no longer loads"} with the schema`,
      );
    }
  }
  // An import the merge-base already could not follow is not the branch's doing: listed, not
  // refused. Only the ones the branch brings (a changed or newly guarded file, or a target it
  // moved or broke) are refused.
  const onBase = new Set(traces[0].unresolved);
  const known = traces[1].unresolved.filter((reason) => onBase.has(reason));
  reasons.push(...traces[1].unresolved.filter((reason) => !onBase.has(reason)));
  // Which directories are workspace packages decides what a package import resolves to.
  const [listBefore, listAfter] = trees.map(workspacePatterns);
  if (JSON.stringify(listBefore) !== JSON.stringify(listAfter)) {
    reasons.push(
      `${listAfter.source ?? listBefore.source}: changes which directories are workspace ` +
        "packages, which can re-point a package the schema code imports",
    );
  }
  // The package.json fields that map a schema import to files.
  const mappings = new Map();
  for (const trace of traces) {
    for (const [file, keys] of trace.mappings) {
      mappings.set(file, new Set([...(mappings.get(file) ?? []), ...keys]));
    }
  }
  for (const [file, keys] of [...mappings].sort()) {
    const read = (tree) => (tree.has(file) ? tree.read(file) : undefined);
    const changed = [...keys]
      .sort()
      .filter((key) => manifestMapping(read(before), key) !== manifestMapping(read(after), key));
    if (changed.length > 0) {
      reasons.push(
        `${file}: changes how it maps ${changed.map((key) => `"${key}"`).join(", ")}, which the ` +
          "schema code imports (the fields for other entries stay free)",
      );
    }
  }
  // The dependency specs of the names schema code imports.
  const names = union((trace) => trace.imported);
  const holders = union((trace) => trace.holders);
  const [specsBefore, specsAfter] = trees.map((tree) => dependencySpecs(tree, names, holders));
  for (const key of new Set([...specsBefore.specs.keys(), ...specsAfter.specs.keys()])) {
    const [old, now] = [specsBefore.specs.get(key), specsAfter.specs.get(key)];
    if (old?.value === now?.value) continue;
    const { file, where, name } = old ?? now;
    const show = (spec) => (spec ? JSON.stringify(spec.value) : "(none)");
    reasons.push(
      `${file}: changes what "${name}" resolves to (${where}: ${show(old)} -> ${show(now)}), ` +
        "which the schema code imports",
    );
  }
  for (const patch of [...specsBefore.patches, ...specsAfter.patches]) closure.add(patch);
  return {
    closure,
    beneath,
    reasons,
    literals,
    known,
    outside: [...union((trace) => trace.outside)].sort(),
  };
}

function main(argv) {
  const [base, head] = argv;
  if (!base || !head) {
    console.error("Usage: fork-schema-check.cjs <base> <head>");
    return 2;
  }
  const mergeBase = git(["merge-base", base, head]).trim();
  const entries = parseRawDiff(
    git(["diff", "--raw", "-z", "--no-abbrev", "--no-renames", "--no-ext-diff", mergeBase, head]),
  );
  prefetchBlobs(entries);
  const judged = compareTrees(readTree(mergeBase), readTree(head));
  const { closure, beneath, outside } = judged;
  // Only the files searched for statements are read.
  const searched = (file) => isShippedSource(file) || beneath.has(file);
  const text = (entry, sha) => (sha && searched(entry.path) ? readBlob(sha) : undefined);
  const stale = staleCommits(mergeBase, base, head);
  // A guarded file's copy that one of those commits left: main's older copy, not a branch edit.
  const fromOldMain = (entry) => stale.some((sha) => blobAt(sha, entry.path) === entry.newBlob);
  const changes = entries.map((entry) => ({
    path: entry.path,
    before: text(entry, entry.oldBlob),
    after: text(entry, entry.newBlob),
    sameAsBase: isGuardFile(entry.path) ? blobAt(base, entry.path) === entry.newBlob : undefined,
    fromOldMain: isGuardFile(entry.path) && stale.length > 0 ? fromOldMain(entry) : undefined,
  }));
  const reasons = [...judged.reasons];
  reasons.push(...findSchemaChanges(changes, { closure, beneath, staleCommits: stale.length }));
  const guardFiles = guardFileChanges(changes, { staleCommits: stale.length });
  console.log(
    `Schema code: ${closure.size} guarded files. Imports from outside this repository (their ` +
      `dependency specs are guarded, their code is not): ${outside.join(", ") || "none"}.`,
  );
  for (const literal of judged.literals) console.log("Schema literal: " + literal);
  if (judged.known.length > 0) {
    console.log(
      "Imports of the schema code the check cannot follow, already on the merge-base (not this " +
        "branch's doing; the check needs teaching, the branch needs no change):",
    );
    for (const reason of judged.known) console.log(`- ${reason}`);
  }
  if (guardFiles.length > 0) {
    console.log(
      "Guard files changed: the merge gate requires their critical review (the gate rule of " +
        ".github/fork-pr-queue.json). This check ran main's copy, never this branch's:",
    );
    for (const file of guardFiles) console.log(`- ${file}`);
  }
  if (reasons.length === 0) {
    console.log(`No database schema changes (${changes.length} changed files checked).`);
    return 0;
  }
  console.error("Fork changes must not change the database schema (no down-migrations exist):");
  for (const reason of reasons) console.error(`- ${reason}`);
  return 1;
}

module.exports = {
  compareTrees,
  findSchemaChanges,
  guardFileChanges,
  isSchemaInput,
  lex,
  parseRawDiff,
  schemaClosure,
  traceSchema,
  CHECK_FILES,
  schemaStatement,
};

if (require.main === module) {
  process.exitCode = main(process.argv.slice(2));
}
