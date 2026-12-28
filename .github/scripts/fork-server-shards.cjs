// Fork only: cuts Test Server's files by measured seconds and prints one shard's for `vp run test:cached`.
// `--changed=<commit>`: only the files the change reaches, by imports or by a file they open by path (maybe none).
// `--readers <dir> --changed=<commit>`: only those that open one by path, for Test and Test Web (imports: vitest).
// Usage and the table: .github/fork-server-test-seconds.md (`--shard i/n`, `--plan n`, `--refresh --logs <dir> [--out <file>]`).
const { execFileSync } = require("node:child_process");
const fs = require("node:fs");
const path = require("node:path");
const url = require("node:url");

const root = path.resolve(__dirname, "../..");
const SERVER = "apps/server";
const TABLE = ".github/fork-server-test-seconds.json";
const UPSTREAM_TABLE = "apps/server/src/testUtils/shardWeights.json";
// Upstream's weight for a file its table lacks (weightedShardSequencer.ts).
const UPSTREAM_UNRECORDED = 0.6;

const median = (values) => {
  const sorted = [...values].sort((a, b) => a - b);
  const mid = Math.floor(sorted.length / 2);
  return sorted.length % 2 ? sorted[mid] : (sorted[mid - 1] + sorted[mid]) / 2;
};

// The table's `files` (keys relative to apps/server, as upstream's) and why it cannot be used, if it cannot.
function readTable(text) {
  if (text === undefined) return { why: `${TABLE} is missing` };
  let table;
  try {
    table = JSON.parse(text);
  } catch {
    return { why: `${TABLE} is not JSON` };
  }
  if (!table || table.unit !== "seconds") return { why: `${TABLE} is not in seconds` };
  const files = table.files;
  if (!files || typeof files !== "object" || Object.keys(files).length === 0)
    return { why: `${TABLE} has no files` };
  for (const [file, seconds] of Object.entries(files))
    if (typeof seconds !== "number" || !Number.isFinite(seconds) || seconds < 0)
      return { why: `${TABLE}: ${file} has no usable time` };
  return { files };
}

// Each file's weight. With a usable fork table: its time, or the table's median for a file it lacks (a new
// test). Without one: upstream's table and default, so the split is exactly upstream's.
function weigh(keys, forkText, upstreamText) {
  const fork = readTable(forkText);
  if (fork.files) {
    const fallback = median(Object.values(fork.files));
    return {
      source: "measured",
      seconds: Object.fromEntries(keys.map((key) => [key, fork.files[key] ?? fallback])),
    };
  }
  let upstream = {};
  try {
    upstream = JSON.parse(upstreamText ?? "{}") ?? {};
  } catch {}
  return {
    source: "upstream",
    why: fork.why,
    seconds: Object.fromEntries(keys.map((key) => [key, upstream[key] ?? UPSTREAM_UNRECORDED])),
  };
}

// Upstream's cut (weightedShardSequencer.ts): longest first, ties by name, each onto the lightest shard
// (the first of equals). The same on every shard whatever order the files come in.
function split(seconds, count) {
  const shards = Array.from({ length: count }, () => ({ files: [], seconds: 0 }));
  const order = Object.keys(seconds).sort(
    (a, b) => seconds[b] - seconds[a] || (a < b ? -1 : a > b ? 1 : 0),
  );
  for (const key of order) {
    const least = Math.min(...shards.map((shard) => shard.seconds));
    const lightest = shards.find((shard) => shard.seconds === least);
    lightest.seconds = least + seconds[key];
    lightest.files.push(key);
  }
  return shards;
}

// The shard's files a change reaches (null: no --changed, every file), in the shard's order.
const reached = (files, affected) =>
  affected ? files.filter((file) => affected.has(file)) : files;

const readOptional = (file) => {
  try {
    return fs.readFileSync(path.join(root, file), "utf8");
  } catch {
    return undefined;
  }
};

// The server's test files as upstream's vitest config finds them (its own discovery, shard 1/1: every file).
async function discover() {
  const lib = url.pathToFileURL(path.join(root, "scripts/lib/sharded-tests.ts")).href;
  const { shardedTestFiles } = await import(lib);
  const files = await shardedTestFiles(path.join(root, SERVER), "1/1");
  return files.map(serverPath);
}

const serverPath = (file) => path.relative(path.join(root, SERVER), file).replaceAll("\\", "/");

// Files read by path, which vitest's --changed (imports only) misses: a fixture, a source read as text, a script a
// test starts. scanFileReads follows each import.meta.url/dirname/filename or __dirname/__filename to a read: file
// (a code file: with what it imports), text (only that file), folder (anything under it), or unknown (the reader then
// counts on every change). A reader whose target changed counts as changed: vitest picks every test importing it.
const READ_SCAN = ["apps/server", "packages"];
const CODE = /\.(?:[cm]?[jt]sx?)$/;
const ANCHOR = /import\.meta\.(?:url|dirname|filename)|__dirname|__filename/;
// A vite config reads the repository for the build; a change to a config already runs every test.
const CONFIG = /(?:^|\/)vite(?:st)?\.config\.[cm]?[jt]s$/;
// Calls that hand back the same path in another form, and calls that resolve a package (no repository file).
const SAME_PATH = new Set([
  "fileURLToPath",
  "fromFileUrl",
  "pathToFileURL",
  "toFileUrl",
  "normalize",
  "String",
]);
const PACKAGE_LOOKUP = new Set(["createRequire", "findPackageJSON"]);
// Calls that read a file as text: a code file read so depends on its text only, not on what it imports.
const READ_TEXT = new Set(["readFileSync", "readFile", "readFileString", "readTextFile"]);
const PASS_THROUGH = new Set([
  "ParenthesizedExpression",
  "TSAsExpression",
  "TSNonNullExpression",
  "TSSatisfiesExpression",
  "AwaitExpression",
  "YieldExpression",
  "ChainExpression",
  "ConditionalExpression",
  "LogicalExpression",
]);
// Reads the scan cannot follow, spelled out: the reader and the folders it reads under. A read the scan cannot follow
// and that is not here counts its reader as changed on every change.
const DECLARED_READS = {
  // `new URL(scenario.file, import.meta.url)`: each scenario's file is a literal or `${FIXTURES}/...` in SCENARIOS.
  "apps/server/scripts/dev-replay-agent.ts": [
    "apps/server/scripts/dev-replay",
    "apps/server/testkit/fixtures",
  ],
};
// More spellings than this of one path: only its common start is kept (an open text).
const MAX_TEXTS = 64;

const calleeName = (call) =>
  call.callee.type === "Identifier"
    ? call.callee.name
    : call.callee.type === "MemberExpression" && !call.callee.computed
      ? call.callee.property.name
      : undefined;

// The texts a template's parts spell: each part known (a cross product), else open after the last known text.
function templateTexts(quasis, expressions, scope, seen) {
  let texts = [{ text: quasis[0].value.cooked, open: false }];
  for (let i = 0; i < expressions.length; i++) {
    const parts = staticText(expressions[i], scope, seen);
    if (!parts) return texts.map((piece) => ({ text: piece.text, open: true }));
    const tail = quasis[i + 1].value.cooked;
    texts = texts.flatMap((piece) =>
      piece.open
        ? [piece]
        : parts.map((part) => ({
            text: piece.text + part.text + (part.open ? "" : tail),
            open: part.open,
          })),
    );
    if (texts.length > MAX_TEXTS) return [{ text: quasis[0].value.cooked, open: true }];
  }
  return texts;
}

// The strings an expression can be, as [{ text, open }] (open: more follows that the code works out), or undefined.
function staticText(node, scope, seen = new Set()) {
  if (node.type === "Literal" && typeof node.value === "string") return [{ text: node.value }];
  if (node.type === "TemplateLiteral")
    return templateTexts(node.quasis, node.expressions, scope, seen);
  if (node.type === "ConditionalExpression" || node.type === "LogicalExpression") {
    const a = staticText(node.consequent ?? node.left, scope, seen);
    const b = staticText(node.alternate ?? node.right, scope, seen);
    return a && b ? [...a, ...b] : undefined;
  }
  if (node.type === "BinaryExpression" && node.operator === "+") {
    const fake = { value: { cooked: "" } };
    return templateTexts([fake, fake, fake], [node.left, node.right], scope, seen);
  }
  if (node.type === "Identifier") return scope.identifierTexts(node, seen);
  return undefined;
}

// A path value after joining a text onto it ("url": as new URL does, from the base file's folder).
function joinText(value, piece, how) {
  if (value.kind === "unknown" || value.kind === "folder") return value;
  const base = how === "url" && value.kind === "file" ? path.dirname(value.path) : value.path;
  const text = piece.open ? piece.text.slice(0, piece.text.lastIndexOf("/") + 1) : piece.text;
  const joined = how === "resolve" ? path.resolve(base, text) : path.join(base, text);
  if (piece.open) return { kind: "folder", path: joined };
  return /(?:^|\/)\.{0,2}$/.test(text)
    ? { kind: "dir", path: joined }
    : { kind: "file", path: joined };
}

const folderOf = (value) =>
  value.kind === "file" || value.kind === "dir"
    ? { kind: "dir", path: path.dirname(value.path) }
    : value;

function walkAst(program) {
  const parents = new Map();
  const nodes = [];
  const visit = (node, parent) => {
    if (!node || typeof node.type !== "string") return;
    parents.set(node, parent);
    nodes.push(node);
    for (const child of Object.values(node)) {
      if (Array.isArray(child)) for (const item of child) visit(item, node);
      else if (child && typeof child === "object") visit(child, node);
    }
  };
  visit(program, null);
  return { parents, nodes };
}

// The paths one file (repository-relative) reads: [{ kind: "file"|"folder"|"unknown", target, line }], target
// repository-relative ("" is the whole repository; an unknown's target is the file itself). parse: oxc's parseSync.
function scanFileReads(file, text, parse) {
  if (!ANCHOR.test(text) || CONFIG.test(file)) return [];
  const parsed = parse(file, text);
  if (parsed.errors?.length) return [{ kind: "unknown", target: file, line: 1 }];
  const { parents, nodes } = walkAst(parsed.program);
  const self = path.join(root, file);
  const lineOf = (node) => text.slice(0, node.start).split("\n").length;
  const declarations = (name) =>
    nodes.filter(
      (n) => n.type === "VariableDeclarator" && n.id.type === "Identifier" && n.id.name === name,
    );
  const references = (name) =>
    nodes.filter((n) => {
      if (n.type !== "Identifier" || n.name !== name) return false;
      const up = parents.get(n);
      if (up?.type === "MemberExpression" && up.property === n && !up.computed) return false;
      if (up?.type === "Property" && up.key === n && !up.computed && !up.shorthand) return false;
      if (up?.type === "VariableDeclarator" && up.id === n) return false;
      if (/Function/.test(up?.type) && (up.id === n || up.params.includes(n))) return false;
      return true;
    });
  const scope = {
    // A name's strings: a const with a known value, or a parameter every call in this file fills with one.
    identifierTexts(id, seen) {
      const declaration = declarations(id.name).find((n) => n.init);
      if (declaration) {
        if (seen.has(declaration)) return undefined;
        return staticText(declaration.init, scope, new Set(seen).add(declaration));
      }
      for (let up = parents.get(id); up; up = parents.get(up)) {
        if (!/Function/.test(up.type)) continue;
        const at = up.params.findIndex((p) => p.type === "Identifier" && p.name === id.name);
        if (at === -1) continue;
        if (seen.has(up.params[at])) return undefined;
        const inner = new Set(seen).add(up.params[at]);
        const holder = parents.get(up);
        const name =
          up.id?.name ??
          (holder?.type === "VariableDeclarator" && holder.id.type === "Identifier"
            ? holder.id.name
            : undefined);
        const calls = nodes.filter(
          (n) =>
            n.type === "CallExpression" && n.callee.type === "Identifier" && n.callee.name === name,
        );
        if (!name || calls.length === 0) return undefined;
        const texts = calls.map(
          (call) => call.arguments[at] && staticText(call.arguments[at], scope, inner),
        );
        return texts.every(Boolean) ? texts.flat() : undefined;
      }
      return undefined;
    },
  };
  const reads = [];
  const emit = (values, node, asText = false) => {
    for (const value of values) {
      if (value.kind === "file" && value.path === self) continue; // the file itself: its importers have it
      const target =
        value.kind === "unknown" ? file : path.relative(root, value.path).replaceAll("\\", "/");
      if (target.startsWith("../")) continue; // outside the repository: no change of ours reaches it
      reads.push({
        kind:
          value.kind === "dir" ? "folder" : value.kind === "file" && asText ? "text" : value.kind,
        target,
        line: lineOf(node),
      });
    }
  };
  const textsOrUnknown = (texts, values, how) =>
    texts
      ? values.flatMap((value) => texts.map((piece) => joinText(value, piece, how)))
      : values.map((value) => (value.kind === "unknown" ? value : { kind: "unknown" }));
  const follow = (node, values, depth) => {
    const up = parents.get(node);
    if (!up || depth > 40) return emit(values, node);
    if (PASS_THROUGH.has(up.type) && up.test !== node) return follow(up, values, depth + 1);
    if (up.type === "MemberExpression" && up.object === node && !up.computed) {
      if (up.property.name === "href" || up.property.name === "pathname")
        return follow(up, values, depth + 1);
      return emit(values, node); // `.endsWith(...)` and the like: looked at, and opened only as the value
    }
    if (
      up.type === "NewExpression" &&
      up.callee.type === "Identifier" &&
      up.callee.name === "URL"
    ) {
      if (up.arguments[0] === node) return follow(up, values, depth + 1);
      const texts = up.arguments[0] && staticText(up.arguments[0], scope);
      return follow(up, textsOrUnknown(texts, values, "url"), depth + 1);
    }
    if (up.type === "CallExpression" && up.callee !== node) {
      const name = calleeName(up);
      const first = up.arguments[0] === node;
      if (PACKAGE_LOOKUP.has(name)) return;
      if (READ_TEXT.has(name) && first) return emit(values, node, true);
      if (SAME_PATH.has(name) && first) return follow(up, values, depth + 1);
      if (name === "dirname" && first) return follow(up, values.map(folderOf), depth + 1);
      if (name === "join" || name === "resolve") {
        let next = values;
        for (const arg of up.arguments.slice(up.arguments.indexOf(node) + 1)) {
          const texts = staticText(arg, scope);
          // A part the code works out: anything under what is known so far.
          if (!texts) {
            next = next.map((v) => (v.kind === "unknown" ? v : { kind: "folder", path: v.path }));
            break;
          }
          next = textsOrUnknown(texts, next, name);
        }
        return follow(up, next, depth + 1);
      }
      return emit(values, node);
    }
    if (
      up.type === "TemplateLiteral" &&
      up.expressions[0] === node &&
      up.quasis[0].value.cooked === ""
    ) {
      const texts = templateTexts(up.quasis.slice(1), up.expressions.slice(1), scope, new Set());
      return follow(up, textsOrUnknown(texts, values, "join"), depth + 1);
    }
    if (up.type === "BinaryExpression" && up.operator === "+" && up.left === node) {
      const texts = staticText(up.right, scope);
      return follow(up, textsOrUnknown(texts, values, "join"), depth + 1);
    }
    if (up.type === "VariableDeclarator" && up.init === node && up.id.type === "Identifier") {
      for (const ref of references(up.id.name)) follow(ref, values, depth + 1);
      return;
    }
    return emit(values, node);
  };
  for (const node of nodes) {
    let value;
    if (node.type === "MemberExpression" && node.object.type === "MetaProperty") {
      const name = node.property.name;
      if (name === "url" || name === "filename") value = { kind: "file", path: self };
      else if (name === "dirname") value = { kind: "dir", path: path.dirname(self) };
    } else if (node.type === "Identifier" && /^__(?:dirname|filename)$/.test(node.name)) {
      // A file that defines its own __dirname is followed from that definition.
      if (declarations(node.name).length > 0 || !references(node.name).includes(node)) continue;
      value =
        node.name === "__dirname"
          ? { kind: "dir", path: path.dirname(self) }
          : { kind: "file", path: self };
    }
    if (value) follow(node, [value], 0);
  }
  return reads;
}

// The code files git lists under the folders.
const codeFiles = (folders) =>
  execFileSync("git", ["ls-files", "-z", "--", ...folders], {
    cwd: root,
    encoding: "utf8",
    maxBuffer: 64 * 1024 * 1024,
  })
    .split("\0")
    .filter((file) => CODE.test(file));

// Every read of the code files under the folders, as [{ reader, kind, target, line }].
function scanReads(parse, folders = READ_SCAN) {
  const reads = [];
  for (const file of codeFiles(folders)) {
    const text = readOptional(file);
    if (text === undefined) continue;
    for (const read of scanFileReads(file, text, parse)) {
      const declared = read.kind === "unknown" ? DECLARED_READS[file] : undefined;
      if (declared)
        for (const target of declared)
          reads.push({ reader: file, kind: "folder", target, line: read.line });
      else reads.push({ reader: file, ...read });
    }
  }
  return reads;
}

const under = (target, file) => target === "" || file === target || file.startsWith(`${target}/`);

const TEST_FILE = /\.(?:test|spec)\.[cm]?[jt]sx?$/;
// Test code by the repository's own naming (workAdmission.startPaths.test.ts): tests, testkits, test helpers.
const TEST_SIDE =
  /\.(?:test|spec)\.[cm]?[jt]sx?$|\.testkit\.|(?:^|\/)(?:testkit|testing|testUtils|testFixtures)\//;

// The readers a change reaches. counted (as changed: every importer runs): an unknown read, a change at or under a
// target, or for test code a code target whose imports reach a change (reachedCode, vitest's graph) or that is counted.
// direct: production code whose code target is reached only through its imports (DocumentText.ts starts bin.ts, the
// whole server): only tests importing it themselves run, else each server change would run every test importing it.
function changedReaders(reads, changed, reachedCode = new Set()) {
  const counted = new Set();
  const direct = new Set();
  if (changed.length === 0) return { counted, direct };
  for (let size = -1; size !== counted.size;) {
    size = counted.size;
    for (const read of reads) {
      if (read.kind === "unknown" || changed.some((file) => under(read.target, file)))
        counted.add(read.reader);
      else if (read.kind === "file" && (reachedCode.has(read.target) || counted.has(read.target)))
        (TEST_SIDE.test(read.reader) ? counted : direct).add(read.reader);
    }
  }
  for (const reader of counted) direct.delete(reader);
  return { counted, direct };
}

// The test files whose own imports name one of the files (apps/mobile's imports have no extension).
function importersOf(tests, files, readText = readOptional) {
  const SPECIFIER = /(?:\bfrom\s*|\bimport\s*\(\s*|\bimport\s+)["'](\.{1,2}\/[^"']+)["']/g;
  return tests.filter((test) =>
    [...(readText(test) ?? "").matchAll(SPECIFIER)].some((match) => {
      const named = path.join(path.dirname(test), match[1]).replace(/\.js$/, ".ts");
      return ["", ".ts", ".tsx"].some((ending) => files.has(named + ending));
    }),
  );
}

// The test files under `dir` that open a changed file by path (a whole folder, a source as text), themselves or in a
// file they import; not those the change names, which vitest's --changed runs.
function readerTests(dir, changed, parse) {
  const { counted } = changedReaders(scanReads(parse, [dir]), changed);
  const tests = codeFiles([dir]).filter((file) => TEST_FILE.test(file));
  const found = new Set([
    ...tests.filter((file) => counted.has(file)),
    ...importersOf(tests, counted),
  ]);
  for (const file of changed) found.delete(file);
  return [...found].sort();
}

// The repository files changed since a commit (as vitest's own --changed: since the merge base, plus staged and
// unstaged), both sides of a rename: a test that reads the old path must run too.
function gitChanged(since) {
  const diff = (...range) =>
    execFileSync("git", ["diff", "--name-only", "--no-renames", "-z", ...range], {
      cwd: root,
      encoding: "utf8",
      maxBuffer: 64 * 1024 * 1024,
    })
      .split("\0")
      .filter(Boolean);
  return [...new Set([...diff(`${since}...HEAD`), ...diff("HEAD")])];
}

// The server's test files a change can reach, as `vitest --changed=<commit>` picks them in the Test jobs (by imports,
// every file when a package.json or a vite config changed), plus every test that imports a file counted as changed
// because it reads a changed file by path. `changed` (repository paths) stands in for the diff since a commit.
async function changedFiles(since, changed = gitChanged(since)) {
  if (changed.length === 0) return { files: new Set(), readers: new Set() };
  const { parseSync } = await import("vite-plus");
  const reads = scanReads(parseSync);
  const { createVitest } = await import("vite-plus/test/node");
  const context = await createVitest("test", { root: path.join(root, SERVER), watch: false });
  try {
    const sources = context.specifications;
    const project = context.getRootProject();
    const absolute = (file) => path.join(root, file);
    const affected = (files, specs) => {
      context.config.related = files.map(absolute);
      return sources.filterTestsBySource(specs);
    };
    const codeTargets = [
      ...new Set(
        reads
          .filter((read) => read.kind === "file" && CODE.test(read.target))
          .map((read) => read.target)
          .filter((target) => fs.existsSync(absolute(target))),
      ),
    ];
    const targetSpecs = codeTargets.map((target) => project.createSpecification(absolute(target)));
    const reached = new Set(
      (await affected(changed, targetSpecs)).map((spec) =>
        path.relative(root, spec.moduleId).replaceAll("\\", "/"),
      ),
    );
    const { counted, direct } = changedReaders(reads, changed, reached);
    const all = await sources.globTestSpecifications();
    const tests = await affected([...changed, ...counted], all);
    const files = new Set(tests.map((spec) => serverPath(spec.moduleId)));
    const allFiles = all.map((spec) => path.relative(root, spec.moduleId).replaceAll("\\", "/"));
    for (const test of importersOf(allFiles, direct)) files.add(serverPath(absolute(test)));
    return { files, readers: new Set([...counted, ...direct]) };
  } finally {
    await context.close();
  }
}

// Refresh: test:cached runs each file in its own vitest process, which prints ` ✓ <file> (N tests) <ms>ms` and then
// `   Duration  <t>s (...)`: the file's whole cost (start, import, tests). Four run at once, so a file line
// whose Duration another file line comes before is ambiguous and skipped.
const STAMP = /^\d{4}-\d\d-\d\dT[\d:.]+Z /;
const FILE_LINE = /^ [✓✔↓×✗❯] (\S+\.(?:test|spec)\.[cm]?[jt]sx?) \(/u;
const DURATION_LINE = /^ {3}Duration {2}([\d.]+)(ms|s)\b/;

function parseLog(text) {
  const seconds = {};
  let open = null;
  for (const raw of text.split("\n")) {
    const line = raw.replace(STAMP, "").replace(/\r$/, "");
    const file = FILE_LINE.exec(line);
    if (file) {
      open = open === null ? file[1] : undefined;
      continue;
    }
    const duration = DURATION_LINE.exec(line);
    if (duration) {
      if (open) seconds[open] = Number(duration[1]) / (duration[2] === "ms" ? 1000 : 1);
      open = null;
    }
  }
  return seconds;
}

// Each file's median over the jobs' logs, rounded to 0.1 s, sorted.
function buildTable(logs, runs) {
  const times = {};
  for (const text of logs)
    for (const [file, seconds] of Object.entries(parseLog(text)))
      (times[file] ??= []).push(seconds);
  const files = {};
  for (const file of Object.keys(times).sort())
    files[file] = Math.round(median(times[file]) * 10) / 10;
  return {
    "//": "Test Server's per-file seconds (vitest's Duration per file), the median over the runs; written by .github/scripts/fork-server-shards.cjs --refresh. See .github/fork-server-test-seconds.md.",
    unit: "seconds",
    runs: [...runs].map(String).sort(),
    files,
  };
}

function savedLogs(dir) {
  const names = fs
    .readdirSync(dir)
    .filter((name) => name.endsWith(".log"))
    .sort();
  return {
    runs: [...new Set(names.map((name) => name.split("-")[0]))],
    logs: names.map((name) => fs.readFileSync(path.join(dir, name), "utf8")),
  };
}

// As `vp fmt` writes it (runs on one line while it fits in 100 columns), so a refresh leaves no format diff.
function tableText(table) {
  const text = JSON.stringify(table, null, 2);
  const inline = `  "runs": [${table.runs.map((run) => JSON.stringify(run)).join(", ")}],`;
  return `${inline.length <= 100 ? text.replace(/ {2}"runs": \[[^\]]*\],/, inline) : text}\n`;
}

const stripColour = (text) => text.replace(/\x1b\[[0-9;]*m/g, "");

async function main(argv) {
  const arg = (name) => {
    const at = argv.indexOf(name);
    return at === -1 ? undefined : argv[at + 1];
  };
  if (argv.includes("--refresh")) {
    // Saved first (.github/fork-server-test-seconds.md): fork scripts reach gh only through fork-gh-guard.sh.
    if (!arg("--logs")) throw new Error("--refresh needs --logs <dir> of saved Test Server logs");
    const { runs, logs } = savedLogs(arg("--logs"));
    const table = buildTable(logs.map(stripColour), runs);
    if (Object.keys(table.files).length === 0) throw new Error("no file times in the logs");
    const out = path.resolve(root, arg("--out") ?? TABLE);
    fs.writeFileSync(out, tableText(table));
    console.log(
      `${path.relative(root, out)}: ${Object.keys(table.files).length} files from runs ${table.runs.join(", ")}`,
    );
    return;
  }
  const since = argv.find((word) => word.startsWith("--changed="))?.slice("--changed=".length);
  if (since === "") throw new Error("--changed= needs a commit");
  if (argv.includes("--readers")) {
    const dir = arg("--readers");
    if (!dir || !since || !fs.existsSync(path.join(root, dir, "package.json")))
      throw new Error("usage: --readers <package folder> --changed=<commit>");
    const { parseSync } = await import("vite-plus");
    const tests = readerTests(dir, gitChanged(since), parseSync);
    console.error(
      `fork-server-shards: ${tests.length} test files of ${dir} read a file changed since ${since} by path`,
    );
    for (const file of tests) console.log(path.posix.relative(dir, file));
    return;
  }
  const shardArg = arg("--shard");
  const planArg = arg("--plan");
  const match = /^(\d+)\/(\d+)$/.exec(shardArg ?? `1/${planArg ?? ""}`);
  const index = Number(match?.[1]);
  const count = Number(match?.[2]);
  if (!match || index < 1 || index > count)
    throw new Error("usage: --shard i/n | --plan n | --refresh");
  const weights = weigh(await discover(), readOptional(TABLE), readOptional(UPSTREAM_TABLE));
  if (weights.why)
    console.error(`::warning::fork-server-shards: ${weights.why}; upstream's weights instead`);
  const shards = split(weights.seconds, count);
  if (planArg) {
    shards.forEach((shard, i) =>
      console.log(
        `Test Server ${i + 1}: ${shard.files.length} files, ~${Math.round(shard.seconds)} s (${weights.source})`,
      ),
    );
    return;
  }
  const mine = shards[index - 1].files;
  // An empty list would make test:cached run every server test.
  if (mine.length === 0) throw new Error(`shard ${index}/${count} has no test files`);
  const change = since === undefined ? undefined : await changedFiles(since);
  const run = reached(mine, change?.files ?? null);
  if (change) {
    const readers = [...change.readers].sort();
    console.error(
      `fork-server-shards: the change since ${since} reaches ${run.length} of ${mine.length} files` +
        (readers.length
          ? `; it counts as changed ${readers.length} files that read it by path: ${readers.join(", ")}`
          : ""),
    );
  }
  for (const key of run) console.log(`${SERVER}/${key}`);
}

if (require.main === module)
  main(process.argv.slice(2)).catch((error) => {
    console.error(`fork-server-shards: ${error.message}`);
    process.exit(1);
  });

module.exports = {
  scanFileReads,
  scanReads,
  changedReaders,
  importersOf,
  readerTests,
  changedFiles,
  readTable,
  weigh,
  split,
  reached,
  parseLog,
  buildTable,
  tableText,
  median,
  UPSTREAM_UNRECORDED,
};
