const assert = require("node:assert/strict");
const { execFileSync, spawnSync } = require("node:child_process");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const test = require("node:test");
const {
  CHECK_FILES,
  compareTrees,
  findSchemaChanges,
  guardFileChanges,
  isSchemaInput,
  parseRawDiff,
  schemaClosure,
  traceSchema,
} = require("./fork-schema-check.cjs");

const SCRIPT = path.join(__dirname, "fork-schema-check.cjs");
const WORKFLOW = path.join(__dirname, "..", "workflows", "fork-checks.yml");
const MIGRATIONS = "apps/server/src/persistence/Migrations";
const SEARCH_INDEX = "apps/server/src/orchestration-v2/messageSearchIndex.ts";

const TRIGGER_FILE = [
  'import * as SqlClient from "effect/sql/SqlClient";',
  "export const createMessageSearchTriggers = (sql) => sql`",
  "  CREATE TRIGGER message_search_update",
  "  AFTER UPDATE ON messages",
  "  WHEN (old.streaming = 0 OR new.streaming = 0)",
  "  BEGIN SELECT 1; END",
  "`;",
  "",
].join("\n");

const treeOf = (files) => ({
  files: Object.keys(files),
  has: (file) => Object.hasOwn(files, file),
  read: (file) => files[file] ?? "",
});
const changed = (file, before, after) => ({ path: file, before, after });
const noClosure = { closure: new Set() };

test("refuses any change to a migration or the schema setup", () => {
  const reasons = findSchemaChanges(
    [
      changed(`${MIGRATIONS}/082_New.ts`, undefined, "export default 1;"),
      changed("apps/server/src/persistence/Migrations.ts", "a", "b"),
      changed("apps/server/src/persistence/databaseMigrationHead.ts", "a", "b"),
      changed(`${MIGRATIONS}/001_A.ts`, "export default 1;", undefined),
    ],
    noClosure,
  );
  assert.equal(reasons.length, 4);
});

test("refuses a schema statement split over lines, before or after the change", () => {
  const added = "export const x = sql`\n  CREATE\n  TABLE IF NOT EXISTS fork_state (id TEXT)`;";
  const reasons = findSchemaChanges(
    [
      changed("apps/server/src/feature/Store.ts", "export {};", added),
      changed(SEARCH_INDEX, TRIGGER_FILE, TRIGGER_FILE.replace(" OR new.streaming = 0", "")),
    ],
    noClosure,
  );
  assert.equal(reasons.length, 2);
  assert.match(reasons[0], /Store\.ts: holds a schema statement \(CREATE TABLE\)/);
  assert.match(reasons[1], /messageSearchIndex\.ts: holds a schema statement \(CREATE TRIGGER\)/);
});

test("refuses statements built with interpolation, string joins or SQL comments", () => {
  const shapes = [
    "export const make = (sql, kind) => sql`CREATE ${kind} fork_state (id TEXT)`;",
    'export const ddl = "CREATE " +\n  "TABLE fork_state (id TEXT)";',
    "export const ddl = sql`CREATE /* fork */ TABLE fork_state (id TEXT)`;",
    "export const ddl = sql`ALTER -- fork\n TABLE threads ADD COLUMN x`;",
  ];
  const reasons = findSchemaChanges(
    shapes.map((text, index) => changed(`apps/server/src/fork/state${index}.ts`, "", text)),
    noClosure,
  );
  assert.equal(reasons.length, shapes.length, reasons.join("\n"));
  for (const reason of reasons) assert.match(reason, /holds a schema statement/);
  // UI text with the same words in title case stays free.
  assert.deepEqual(
    findSchemaChanges(
      [changed("apps/web/src/Git.tsx", "", "const label = `Create ${terms.shortLabel}`;")],
      noClosure,
    ),
    [],
  );
});

test("a check file or .gitattributes the branch carries unchanged from the base passes", () => {
  const changes = [...CHECK_FILES, ".gitattributes"].map((file) => ({
    ...changed(file, undefined, "same as main"),
    sameAsBase: true,
  }));
  assert.deepEqual(findSchemaChanges(changes, noClosure), []);
  assert.deepEqual(guardFileChanges(changes), []);
});

test("a branch built on an old, rebased main is told to rebase, not that it edits the check", () => {
  const changes = [{ ...changed(CHECK_FILES[0], undefined, "old copy"), fromOldMain: true }];
  const reasons = findSchemaChanges(changes, { ...noClosure, staleCommits: 2 });
  assert.equal(reasons.length, 2);
  for (const reason of reasons) assert.match(reason, /rebase/);
  assert.deepEqual(guardFileChanges(changes, { staleCommits: 2 }), []);
});

test("on a stale branch, a real edit to the check is still listed as a guard file", () => {
  const changes = [{ ...changed(CHECK_FILES[0], "a", "weakened"), fromOldMain: false }];
  const reasons = findSchemaChanges(changes, { ...noClosure, staleCommits: 1 });
  assert.equal(reasons.length, 1);
  assert.match(reasons[0], /already on main/);
  assert.deepEqual(guardFileChanges(changes, { staleCommits: 1 }), [CHECK_FILES[0]]);
});

test("parseRawDiff fails loudly on output it cannot read", () => {
  const sha = "a".repeat(40);
  const zero = "0".repeat(40);
  assert.deepEqual(parseRawDiff(`:000000 100644 ${zero} ${sha} A\0new.ts\0`), [
    { path: "new.ts", oldBlob: undefined, newBlob: sha },
  ]);
  assert.deepEqual(parseRawDiff(""), []);
  assert.throws(() => parseRawDiff("warning: something\0x\0"), /cannot parse/);
  assert.throws(() => parseRawDiff(`:000000 100644 ${zero} ${sha} A\0`), /cannot parse/);
});

test("allows schema statements in tests and ordinary changes elsewhere", () => {
  assert.deepEqual(
    findSchemaChanges(
      [
        changed("apps/server/src/feature/Store.test.ts", "", "CREATE TABLE scratch (id TEXT)"),
        changed("apps/server/src/persistence/testkit/Fake.ts", "", "CREATE INDEX i ON t (x)"),
        changed("apps/server/src/provider/Child.testkit.ts", "", "CREATE TABLE t (x)"),
        changed("apps/server/src/feature/Store.ts", "", "const label = 'create a table view';"),
        changed("docs/notes.md", "", "ALTER TABLE in prose"),
        changed(
          "packages/contracts/src/settings.ts",
          "",
          "  mcpProfile: Schema.optional(Schema.String),",
        ),
      ],
      noClosure,
    ),
    [],
  );
});

test("refuses changes to files the migrations import", () => {
  const reasons = findSchemaChanges([changed("packages/shared/src/helper.ts", "a", "b")], {
    closure: new Set(["packages/shared/src/helper.ts"]),
  });
  assert.match(reasons[0], /helper\.ts: changes the database schema, its migrations or code/);
});

test("edits of the check's own files and of .gitattributes pass, listed as guard files", () => {
  const files = [...CHECK_FILES, ".gitattributes", "apps/.gitattributes"];
  const changes = files.map((file) => changed(file, "a", "b"));
  assert.deepEqual(findSchemaChanges(changes, noClosure), []);
  assert.deepEqual(guardFileChanges(changes), files);
  assert.deepEqual(guardFileChanges([changed("apps/server/src/feature/Store.ts", "a", "b")]), []);
});

test("every guard file is in the merge gate's first critical rule, the gate rule", () => {
  // The check passes guard file edits because this rule makes the gate require their review: a guard
  // file its paths miss would merge with the code lens only.
  const queue = JSON.parse(
    fs.readFileSync(path.join(__dirname, "..", "fork-pr-queue.json"), "utf8"),
  );
  const rule = queue.review.rules[0];
  assert.equal(rule.name, "gate");
  assert.equal(rule.weight, "critical");
  for (const file of [...CHECK_FILES, "**/.gitattributes"]) {
    assert.ok(rule.paths.includes(file), file);
  }
});

test("the closure follows relative and package subpath imports, not root barrels, type-only imports or test-only files", () => {
  const closure = schemaClosure(
    treeOf({
      [`${MIGRATIONS}/001_A.ts`]: `import { t } from "../../orchestration-v2/messageSearchIndex.ts";`,
      [`${MIGRATIONS}/001_A.test.ts`]: 'import x from "../../feature/OnlyTests.ts";',
      // A test-path file that shipped schema code imports is guarded like any other.
      "apps/server/src/persistence/Migrations.ts":
        'import m from "./Migrations/001_A.ts";\nimport "./testkit/seed.ts";',
      "apps/server/src/persistence/testkit/seed.ts": "",
      [SEARCH_INDEX]: [
        'import { a } from "@t3tools/shared/assistantCitations";',
        'import { Thread } from "@t3tools/contracts";',
        'import type { B } from "./types.js";',
      ].join("\n"),
      "apps/server/src/orchestration-v2/types.ts": "export type B = 1;",
      "apps/server/src/feature/OnlyTests.ts": "",
      "packages/shared/package.json": JSON.stringify({
        name: "@t3tools/shared",
        exports: { "./assistantCitations": { import: "./src/assistantCitations.ts" } },
      }),
      "packages/shared/src/assistantCitations.ts": 'import { c } from "./threadLinks.ts";',
      "packages/shared/src/threadLinks.ts": "",
      "packages/contracts/package.json": JSON.stringify({
        name: "@t3tools/contracts",
        exports: { ".": "./src/index.ts" },
      }),
      "packages/contracts/src/index.ts": "",
    }),
  );
  assert.deepEqual([...closure].sort(), [
    "apps/server/src/orchestration-v2/messageSearchIndex.ts",
    // `import type` is erased at compile time, so types.ts stays free.
    "apps/server/src/persistence/Migrations.ts",
    `${MIGRATIONS}/001_A.ts`,
    "apps/server/src/persistence/testkit/seed.ts",
    // `Thread` is declared nowhere, so the barrel is guarded whole (fail closed).
    "packages/contracts/src/index.ts",
    "packages/shared/src/assistantCitations.ts",
    "packages/shared/src/threadLinks.ts",
  ]);
});

const literalRoot = `${MIGRATIONS}/001_Literal.ts`;
const literalFile = "apps/server/src/condition.ts";
const neighbor = "apps/server/src/settings.ts";
const takeLiteral = 'import { S as condition, type Row } from "../../condition.ts";';
const literal = 'export const S = "x" as const;';
function literalTree(declaration, imports = takeLiteral, extra = {}) {
  return treeOf({
    [literalRoot]: imports,
    [literalFile]: 'import "./settings.ts";\n' + declaration,
    [neighbor]: "export const setting = 1;",
    ...extra,
  });
}

test("a direct static named import pins a fixed string, leaving unrelated settings free", () => {
  for (const declaration of [literal, "export const S = 'x';", "export const S = `x\ny`"]) {
    const before = literalTree(declaration);
    const after = literalTree(declaration, takeLiteral, {
      [neighbor]: "export const setting = 2;",
    });
    const result = compareTrees(before, after);
    assert.deepEqual([...result.closure], [literalRoot]);
    assert.deepEqual(result.reasons, []);
    assert.match(result.literals.join(""), /condition.ts exports S = /);
  }
  // Several names in one clause, each fixed.
  const pair = literalTree(
    literal + '\nexport const T = "y";',
    'import { S, T as other } from "../../condition.ts";',
  );
  assert.deepEqual([...schemaClosure(pair)], [literalRoot]);
  assert.equal(compareTrees(pair, pair).literals.length, 2);
  // Another constant of the module may be read by what it loads, so the whole file is compared.
  const peers = (value) => literalTree(literal + "\nexport const other = " + value + ";");
  assert.match(compareTrees(peers(1), peers(2)).reasons.join("\n"), /condition\.ts exports S/);
  assert.deepEqual(compareTrees(peers(1), peers(1)).reasons, []);
});

test("losing, gaining, changing or redirecting a fixed string is refused by name in either direction", () => {
  const base = literalTree(literal);
  for (const other of [
    literalTree('export const S = "x ";'),
    literalTree('export const S = "\\x78";'),
    literalTree("export const S = `x${suffix}`;"),
    literalTree("export const S = compute();"),
    literalTree(""),
    treeOf({ [literalRoot]: takeLiteral }),
    treeOf({ [literalRoot]: takeLiteral, [literalFile]: "" }),
    literalTree(literal, takeLiteral.replace("condition.ts", "new.ts"), {
      "apps/server/src/new.ts": literal,
    }),
  ]) {
    for (const [a, b] of [
      [base, other],
      [other, base],
    ]) {
      assert.match(compareTrees(a, b).reasons.join("\n"), /condition\.ts exports S/);
    }
  }
});

test("a file that newly wins the import is refused, even with the same text", () => {
  const before = {
    [literalRoot]: takeLiteral.replace(".ts", ".js"),
    [`${literalFile.slice(0, -3)}.js`]: literal,
  };
  const after = { ...before, [literalFile]: literal };
  assert.match(
    compareTrees(treeOf(before), treeOf(after)).reasons.join("\n"),
    /exports S: .* to .*condition\.ts/,
  );
});

test("uncertain declarations and other paths to the same module keep the entire import chain", () => {
  const full = (tree, label) => {
    const closure = schemaClosure(tree);
    assert.ok(closure.has(literalFile) && closure.has(neighbor), label);
  };
  for (const declaration of [
    'export let S = "x";',
    'export const S = "x" + suffix;',
    'export const S = "x"\n.trim();',
    'export const S = make("x");',
    "export const S = `x${suffix}`;",
    "export const { S } = object;",
    "export const [S] = list;",
    "export const S = 1;",
    literal + " export const S = other;",
    literal + " function f(S) {}",
    literal + " function f() { const { key: S } = obj; }",
    "export namespace N { " + literal + " } export { real as S };",
    'const fake = `export const S = "x";`; export { real as S };',
    '/* export const S = "x"; */ export { real as S };',
    'export { S } from "./settings.ts";',
    // Declared in a namespace only: the module's own S may come from elsewhere.
    "export namespace N { " + literal + ' } export * from "./settings.ts";',
    // Shapes the lexer may misread: a string over an escaped line end, and a slash that may or may
    // not start a regular expression.
    'export const S = "x\\\r\n" + other\n;',
    'export const S = "x\\\n";',
    "if (0) /}a/; export namespace N { " + literal + " }",
    literal + " const a = row.n! / b / c;",
    literal + " const a = i++ / b / c;",
    literal + " const a = {} / b / c;",
    literal + " const a = x.of / b / c;",
    literal + " const a = <b>c</b> + <i/>;",
    literal + " const a = <b>it's</b>;",
    literal + " const a = b > /c/;",
    literal + "\u2028other();",
    literal + "\rother();",
    literal + " const \\u0053 = other;",
    literal + " const a = `never ends",
  ])
    full(literalTree(declaration), declaration);
  for (const statement of [
    'import { fn } from "../../condition.ts";',
    'import * as ns from "../../condition.ts";',
    'import other from "../../condition.ts";',
    'import "../../condition.ts";',
    'import {} from "../../condition.ts";',
    'export { S } from "../../condition.ts";',
    'require("../../condition.ts");',
    'import("../../condition.ts");',
    "import(target);",
    'import "../../condition.js";',
  ]) {
    full(
      literalTree(literal + " export function fn() {}", takeLiteral + "\n" + statement),
      statement,
    );
  }
  full(literalTree(literal, takeLiteral.replace("type Row", "fn")), "same clause");
  assert.match(
    traceSchema(literalTree(literal, takeLiteral + "\nimport(target);")).unresolved.join(""),
    /computed/,
  );
});

test("a fixed string behind a barrel, two possible files or a file without an extension is not trusted", () => {
  const take = 'import { S } from "@t3tools/c";';
  const load = 'import "./side.ts";\n';
  const packaged = (exports, files) =>
    treeOf({
      [literalRoot]: take,
      "packages/c/package.json": JSON.stringify({ name: "@t3tools/c", exports }),
      "packages/c/src/side.ts": "export {};",
      ...files,
    });
  const full = (tree, file) => assert.ok(schemaClosure(tree).has(file), file);
  const barrel = packaged("./src/index.ts", {
    "packages/c/src/index.ts": 'export { S } from "./s.ts";',
    "packages/c/src/s.ts": load + literal,
  });
  full(barrel, "packages/c/src/index.ts");
  full(barrel, "packages/c/src/side.ts");
  const conditions = packaged(
    { import: "./src/a.ts", default: "./src/b.ts" },
    { "packages/c/src/a.ts": load + literal, "packages/c/src/b.ts": literal },
  );
  full(conditions, "packages/c/src/b.ts");
  full(conditions, "packages/c/src/side.ts");
  full(
    treeOf({
      [literalRoot]: takeLiteral.replace("condition.ts", "condition"),
      "apps/server/src/condition": literal,
    }),
    "apps/server/src/condition",
  );
  // The package that holds the string stays judged by what it says about a name schema code imports.
  const spec = (version) =>
    treeOf({
      [literalRoot]: 'import { S } from "@t3tools/c"; import "effect";',
      "packages/c/package.json": JSON.stringify({
        name: "@t3tools/c",
        exports: "./s.ts",
        dependencies: { effect: version },
      }),
      "packages/c/s.ts": literal,
    });
  assert.match(compareTrees(spec("1"), spec("2")).reasons.join("\n"), /changes what "effect"/);
});

/** What the check says about going from `base` to `head` (a tree each, or what differs from base). */
function verdict(base, edit, links = []) {
  const head = { ...base, ...edit };
  for (const file of Object.keys(head)) if (head[file] === undefined) delete head[file];
  const result = compareTrees(treeOf(base), { ...treeOf(head), links: new Set(links) });
  const changes = Object.keys(edit).map((file) => changed(file, base[file], head[file]));
  return [...result.reasons, ...findSchemaChanges(changes, result)].join("\n");
}

test("files beneath a fixed string stay free, but none may bring a schema statement", () => {
  const sql = 'export const ddl = "CREATE TABLE fork_state (id TEXT)";';
  const evil = "shared/evil.ts";
  const evilImport = 'import "../../../shared/evil.ts";';
  const beneath = (specifier, files = {}) => ({
    "package.json": "{}",
    "pnpm-workspace.yaml": "packages:\n  - apps/*\n  - packages/*\n",
    "apps/server/package.json": '{ "name": "t3" }',
    [literalRoot]: takeLiteral,
    [literalFile]: `import "${specifier}";\n` + literal,
    ...files,
  });
  const near = (text, files) => beneath("./settings.ts", { [neighbor]: text, ...files });
  const server = (spec, extra) => ({
    "apps/server/package.json": JSON.stringify({
      name: "t3",
      dependencies: { dep: spec },
      ...extra,
    }),
  });
  const pkg = (dir, exports, name = "dep") => ({
    [`${dir}/package.json`]: JSON.stringify({ name, exports }),
  });
  const list = (text) => ({
    "pnpm-workspace.yaml": "packages:\n  - apps/*\n  - packages/*\n" + text,
  });

  for (const [label, base, edit] of [
    ["an ordinary edit", near("1;"), { [neighbor]: "2;" }],
    [
      "a statement that was there",
      near(evilImport, { [evil]: sql }),
      { [neighbor]: evilImport + "2;" },
    ],
    ["a computed import that was there", near("import(x);"), { [neighbor]: "import(x);\n2;" }],
    ["a type-only import", near("1;"), { [neighbor]: 'import type { A } from "./gone.ts";' }],
    ["a missing file named in a comment", near("1;"), { [neighbor]: '// from "./gone.ts"' }],
    [
      "a package already taken from outside, though its name is here too",
      beneath("dep", {
        ...server("1.0.0"),
        ...pkg("packages/dep", "./a.ts"),
        "packages/dep/a.ts": "",
      }),
      { "packages/dep/a.ts": "1;" },
    ],
    ["a newer outside package", beneath("dep", server("1.0.0")), server("2.0.0")],
  ])
    assert.equal(verdict(base, edit), "", label);
  const json = "apps/server/src/a.json";
  assert.equal(verdict(beneath("./a.json", { [json]: "1" }), { [json]: '"Create table"' }), "");

  for (const [label, base, edit] of [
    ["jsx", beneath("./a.jsx", { "apps/server/src/a.jsx": "" }), { "apps/server/src/a.jsx": sql }],
    [
      "a test path",
      beneath("./testkit/a.ts", { "apps/server/src/testkit/a.ts": "" }),
      { "apps/server/src/testkit/a.ts": sql },
    ],
    ["outside apps and packages", near(evilImport, { [evil]: "" }), { [evil]: sql }],
    ["a statement removed", near(evilImport, { [evil]: sql }), { [evil]: "" }],
    ["an untouched file starts loading", near("", { [evil]: sql }), { [neighbor]: evilImport }],
    ["an untouched file stops loading", near(evilImport, { [evil]: sql }), { [neighbor]: "" }],
    [
      "an import after a comment",
      near("", { [evil]: sql }),
      { [neighbor]: 'import(/* a */ "../../../shared/evil.ts")' },
    ],
    [
      "an import the lexer misreads",
      near("", { [evil]: sql }),
      { [neighbor]: `if (0) /"/; ${evilImport} //"` },
    ],
    [
      "a second file the path could mean",
      beneath("./settings.js", { [neighbor]: "", [evil]: sql }),
      { "apps/server/src/settings.js": evilImport },
    ],
    [
      "a folder with a main file",
      near('import "../../../shared";', { "shared/index.ts": "", [evil]: sql }),
      { "shared/package.json": '{ "main": "./evil.ts" }' },
    ],
    [
      "a whole barrel",
      beneath("dep", {
        ...pkg("packages/dep", "./i.ts"),
        "packages/dep/i.ts": 'export * from "./testkit/a.ts";',
        "packages/dep/testkit/a.ts": "",
      }),
      { "packages/dep/testkit/a.ts": sql },
    ],
    [
      "an export re-pointed",
      beneath("dep", {
        ...pkg("packages/dep", "./a.ts"),
        "packages/dep/a.ts": "",
        "packages/dep/b.ts": sql,
      }),
      pkg("packages/dep", "./b.ts"),
    ],
    [
      "a linked folder",
      beneath("dep", { ...server("1.0.0"), ...pkg("evil", "./a.ts"), "evil/a.ts": sql }),
      server("link:../../evil"),
    ],
    [
      "a folder linked from the workspace file",
      beneath("dep", { "evil/index.ts": sql }),
      list("overrides:\n  dep: link:./evil\n"),
    ],
    [
      "a workspace package under another name",
      beneath("dep", {
        ...server("1.0.0"),
        ...pkg("packages/o", "./testkit/a.ts", "other"),
        "packages/o/testkit/a.ts": sql,
      }),
      server("workspace:other@*"),
    ],
    [
      "a patch",
      beneath("dep", {
        ...list("patchedDependencies:\n  dep: patches/dep.patch\n"),
        "patches/dep.patch": "+a",
      }),
      { "patches/dep.patch": "+CREATE TABLE a" },
    ],
  ])
    assert.match(verdict(base, edit), /holds a schema statement/, label);

  for (const [label, text] of [
    ["computed", "import(x);"],
    ["a string that goes on", 'import("./settings.ts" + x);'],
    ["createRequire", 'createRequire(here)("./a.ts");'],
    ["import.meta.resolve", "import.meta.resolve(x);"],
    ["require as a value", "const load = require; load(x);"],
    ["an open template", "const a = `never ends"],
    ["no such file", 'import "./gone.ts";'],
  ])
    assert.match(verdict(near(""), { [neighbor]: text }), /cannot be searched for schema/, label);
  const local = {
    ...server("workspace:*"),
    ...pkg("packages/dep", "./a.ts"),
    "packages/dep/a.ts": "",
  };
  for (const [label, base, edit, links] of [
    ["one more computed import", near("import(x);"), { [neighbor]: "import(x);\nimport(x);" }],
    ["a file gone", near(""), { [neighbor]: undefined }],
    ["a symbolic link", near(""), { [neighbor]: "../../../shared/evil.ts" }, [neighbor]],
    ["a link to no folder", beneath("dep", server("1.0.0")), server("link:../../gone")],
    ["a package that leaves the repository", beneath("dep", local), server("^1.0.0")],
    [
      "a package removed from it",
      beneath("dep", local),
      { "packages/dep/package.json": undefined },
    ],
  ])
    assert.match(verdict(base, edit, links), /cannot be searched for schema/, label);
  // The light lane must run the check for any file this walk can reach.
  for (const file of ["apps/server/src/a.jsx", "apps/server/src/testkit/a.ts", evil])
    assert.ok(isSchemaInput(file), file);
});

test("loading the exporter must not introduce executable code, even when SQL is built at runtime", () => {
  for (const load of [
    'sql.exec("DELETE FROM rows");',
    "const x = run(sql);",
    'import "./side.ts";',
  ]) {
    assert.match(
      compareTrees(literalTree(literal), literalTree(literal + load)).reasons.join(""),
      /may run/,
    );
  }
  // The shipped-source scan is independent of the import closure, even further down the graph.
  const after = 'db.exec("DROP TABLE items");';
  const result = compareTrees(
    literalTree(literal),
    literalTree(literal, takeLiteral, { [neighbor]: after }),
  );
  assert.match(
    findSchemaChanges([changed(neighbor, "", after)], result).join(""),
    /schema statement/,
  );
});

test("type-only imports and exports are not followed; value names and side-effect imports are", () => {
  const closure = schemaClosure(
    treeOf({
      "apps/server/src/persistence/Migrations.ts": [
        'import type { T1 } from "./typeImport.ts";',
        'import type * as T2 from "./typeNamespace.ts";',
        'export type { T3 } from "./typeExport.ts";',
        'export type * from "./typeExportAll.ts";',
        // All names `type`, no `import type`: verbatimModuleSyntax keeps `import {} from "x"`,
        // so these run their file and are followed like side-effect imports.
        'import { type T4, type T5 as Five } from "./typeNames.ts";',
        'export { type T6 } from "./typeNamesExport.ts";',
        'import {} from "./emptyClause.ts";',
        // Mixed: `B` is a value, so the file is followed.
        'import { type A, B } from "./mixed.ts";',
        'import Default, { type C } from "./defaultAndType.ts";',
        // `type` as a name, not a modifier: the default export and the value `type`, renamed.
        'import type from "./defaultNamedType.ts";',
        'import { type as kind } from "./valueNamedType.ts";',
        // Side-effect imports run the file, so they are followed.
        'import "./sideEffect.ts";',
        'import type { D } from "./typeThenSideEffect.ts";',
        'import "./typeThenSideEffect.ts";',
        // Package root: only the value name `S` is traced, not the type-only `Hidden`.
        'import { type Hidden, S } from "@t3tools/c";',
        'import type { Other } from "@t3tools/c";',
        // All names `type` from a package root: it runs the root, so the barrel is followed whole.
        'import { type Late } from "@t3tools/d";',
      ].join("\n"),
      ...Object.fromEntries(
        [
          "typeImport",
          "typeNamespace",
          "typeExport",
          "typeExportAll",
          "typeNames",
          "typeNamesExport",
          "emptyClause",
          "mixed",
          "defaultAndType",
          "defaultNamedType",
          "valueNamedType",
          "sideEffect",
          "typeThenSideEffect",
        ].map((name) => [`apps/server/src/persistence/${name}.ts`, ""]),
      ),
      "packages/c/package.json": JSON.stringify({ name: "@t3tools/c", exports: "./src/index.ts" }),
      "packages/c/src/index.ts": [
        'export * from "./s.ts";',
        'export * from "./hidden.ts";',
        'export * from "./other.ts";',
      ].join("\n"),
      "packages/c/src/s.ts": "export const S = 1;",
      "packages/c/src/hidden.ts": "export type Hidden = 1;",
      "packages/c/src/other.ts": "export type Other = 1;",
      "packages/d/package.json": JSON.stringify({ name: "@t3tools/d", exports: "./src/index.ts" }),
      "packages/d/src/index.ts": 'export * from "./late.ts";',
      "packages/d/src/late.ts": "export type Late = 1;",
    }),
  );
  assert.deepEqual([...closure].sort(), [
    "apps/server/src/persistence/Migrations.ts",
    "apps/server/src/persistence/defaultAndType.ts",
    "apps/server/src/persistence/defaultNamedType.ts",
    "apps/server/src/persistence/emptyClause.ts",
    "apps/server/src/persistence/mixed.ts",
    "apps/server/src/persistence/sideEffect.ts",
    "apps/server/src/persistence/typeNames.ts",
    "apps/server/src/persistence/typeNamesExport.ts",
    "apps/server/src/persistence/typeThenSideEffect.ts",
    "apps/server/src/persistence/valueNamedType.ts",
    "packages/c/src/index.ts",
    "packages/c/src/s.ts",
    "packages/d/src/index.ts",
    "packages/d/src/late.ts",
  ]);
});

test("a type-only statement without semicolons does not hide the next import", () => {
  const targets = ["afterExportType", "afterComment", "reexportAll", "reexportNames", "typeComma"];
  const closure = schemaClosure(
    treeOf({
      "apps/server/src/persistence/Migrations.ts": [
        "export type { A }",
        'import { B } from "./afterExportType.ts"',
        "export type { C }",
        "// a comment between",
        'import { D } from "./afterComment.ts"',
        "export type { E }",
        'export * from "./reexportAll.ts"',
        "export type { F }",
        'export { G } from "./reexportNames.ts"',
        // A default import named `type`, then `H`: a value import.
        'import type , { H } from "./typeComma.ts"',
        "type A = 1",
        "type C = 1",
        "type E = 1",
        "type F = 1",
      ].join("\n"),
      ...Object.fromEntries(
        targets.map((name) => [`apps/server/src/persistence/${name}.ts`, "export const x = 1"]),
      ),
    }),
  );
  assert.deepEqual(
    [...closure].sort(),
    [
      "apps/server/src/persistence/Migrations.ts",
      ...targets.map((name) => `apps/server/src/persistence/${name}.ts`),
    ].sort(),
  );
});

test("the closure follows a package root only to the files that declare the imported names", () => {
  const closure = schemaClosure(
    treeOf({
      [`${MIGRATIONS}/064_Links.ts`]: [
        "import {",
        "  ThreadLinkedPullRequest,",
        "  type ThreadPullRequestKey,",
        '} from "@t3tools/contracts";',
        'import { Renamed } from "@t3tools/contracts";',
      ].join("\n"),
      "packages/contracts/package.json": JSON.stringify({
        name: "@t3tools/contracts",
        exports: { ".": { types: "./src/index.ts", import: "./src/index.ts" } },
      }),
      "packages/contracts/src/index.ts": [
        'export * from "./settings.ts";',
        'export * from "./threadPullRequest.ts";',
        'export { Original as Renamed } from "./aliases.ts";',
      ].join("\n"),
      "packages/contracts/src/settings.ts": "export const Settings = 1;",
      "packages/contracts/src/threadPullRequest.ts": [
        'import { Url } from "./baseSchemas.ts";',
        "export const ThreadLinkedPullRequest = Url;",
        "export type ThreadPullRequestKey = string;",
      ].join("\n"),
      "packages/contracts/src/baseSchemas.ts": "export const Url = 1;",
      "packages/contracts/src/aliases.ts": "const Original = 1;\nexport { Original };",
    }),
  );
  assert.deepEqual([...closure].sort(), [
    `${MIGRATIONS}/064_Links.ts`,
    "packages/contracts/src/aliases.ts",
    "packages/contracts/src/baseSchemas.ts",
    // The barrel on the way is guarded (an edit to it could re-point a name), not followed:
    // settings.ts stays free.
    "packages/contracts/src/index.ts",
    "packages/contracts/src/threadPullRequest.ts",
  ]);
});

// A migration importing `S` from a package root whose barrel re-exports `./a.ts` with `reexport`.
const rootImportTree = (reexport, declaring, extra = {}) =>
  treeOf({
    [`${MIGRATIONS}/001_A.ts`]: 'import { S } from "@t3tools/c";',
    "packages/c/package.json": JSON.stringify({ name: "@t3tools/c", exports: "./src/index.ts" }),
    "packages/c/src/index.ts": `${reexport}\nexport * from "./other.ts";`,
    "packages/c/src/a.ts": declaring,
    "packages/c/src/other.ts": "export const Other = 1;",
    ...extra,
  });

test("the closure traces the declaration shapes a name can have", () => {
  const shapes = [
    ['export * from "./a.ts";', "export async function S() {}"],
    ['export * from "./a.ts";', "const S = 1;\ntype T = 2;\nexport { type T, S };"],
    ['export * from "./a.ts";', "type X = 1;\nexport { type X as S };"],
    ['export { default as S } from "./a.ts";', "export default function () {}"],
    ['export * from "./a.ts";', "const o = { S: 1 };\nexport const { S } = o;"],
    ['export * from "./a.ts";', "export const [first, S] = [1, 2];"],
    ['export * from "./a.ts";', "export function* S() {}"],
  ];
  for (const [reexport, declaring] of shapes) {
    assert.deepEqual(
      [...schemaClosure(rootImportTree(reexport, declaring))].sort(),
      [`${MIGRATIONS}/001_A.ts`, "packages/c/src/a.ts", "packages/c/src/index.ts"],
      declaring,
    );
  }
});

test("a name the closure cannot trace guards the whole barrel and what it re-exports", () => {
  const closure = schemaClosure(
    rootImportTree('export * from "./a.ts";', "export const NotS = 1;"),
  );
  assert.deepEqual([...closure].sort(), [
    `${MIGRATIONS}/001_A.ts`,
    "packages/c/src/a.ts",
    "packages/c/src/index.ts",
    "packages/c/src/other.ts",
  ]);
});

test("a destructuring key is not a binding: `{ S: renamed }` declares renamed, not S", () => {
  const traced = (declaring) =>
    !schemaClosure(rootImportTree('export * from "./a.ts";', declaring)).has(
      "packages/c/src/other.ts",
    );
  assert.equal(traced("const o = { S: 1 };\nexport const { S: renamed } = o;"), false);
  assert.equal(traced("export const { a = { S: 1 } } = o;"), false);
  for (const shape of [
    "export const { a: S } = o;",
    "export const { a: { S } } = o;",
    "export const { S = 1 } = o;",
    "export const { a, ...S } = o;",
    "export const [a, [S]] = list;",
  ]) {
    assert.equal(traced(shape), true, shape);
  }
});

// A migration importing `S` from the workspace package `@t3tools/c`, described by `manifest`.
const packageTree = (manifest, extra = {}) =>
  treeOf({
    [`${MIGRATIONS}/001_A.ts`]:
      'import { S } from "@t3tools/c";\nimport { U } from "@t3tools/c/util";',
    "packages/c/package.json": JSON.stringify({ name: "@t3tools/c", ...manifest }),
    "packages/c/src/index.ts": "export const S = 1;",
    "packages/c/src/node.ts": "export const S = 2;",
    "packages/c/src/util.ts": "export const U = 1;",
    ...extra,
  });

test("a package import guards every file any export condition can pick, and its mapping", () => {
  const trace = traceSchema(
    packageTree({
      exports: {
        ".": { node: "./src/node.ts", import: ["./src/index.ts", "./dist/index.js"] },
        "./*": { worker: { default: "./src/*.ts" } },
      },
    }),
  );
  assert.deepEqual(trace.unresolved, []);
  assert.deepEqual([...trace.closure].sort(), [
    `${MIGRATIONS}/001_A.ts`,
    "packages/c/src/index.ts",
    "packages/c/src/node.ts",
    "packages/c/src/util.ts",
  ]);
  // The package.json is judged by the entries that map these imports, not as a whole file.
  assert.deepEqual(
    [...trace.mappings].map(([file, keys]) => [file, [...keys].sort()]),
    [["packages/c/package.json", [".", "./util"]]],
  );
  assert.deepEqual([...trace.imported], ["@t3tools/c"]);
});

test("a package without exports resolves through main, module, types and index", () => {
  const closure = schemaClosure(
    packageTree({ main: "./src/node.ts", module: "./src/index.ts" }, { "packages/c/util.ts": "" }),
  );
  assert.deepEqual([...closure].sort(), [
    `${MIGRATIONS}/001_A.ts`,
    "packages/c/src/index.ts",
    "packages/c/src/node.ts",
    // Without exports, a subpath is a path inside the package.
    "packages/c/util.ts",
  ]);
  // A string `browser` field is a fallback entry as well.
  assert.ok(schemaClosure(packageTree({ browser: "./src/node.ts" })).has("packages/c/src/node.ts"));
});

test("an in-repository import that resolves to no file is reported, not skipped", () => {
  const cases = [
    [
      { exports: { ".": { import: "./src/missing.ts" } } },
      /"@t3tools\/c", but @t3tools\/c is a package of this repository/,
    ],
    [{ exports: { "./other": "./src/util.ts" } }, /"@t3tools\/c", but @t3tools\/c is a package/],
    [{}, /"@t3tools\/c\/util", but @t3tools\/c is a package/],
  ];
  for (const [manifest, pattern] of cases) {
    const trace = traceSchema(packageTree(manifest));
    assert.ok(
      trace.unresolved.some((reason) => pattern.test(reason)),
      trace.unresolved.join("\n"),
    );
    for (const reason of trace.unresolved)
      assert.match(reason, /^apps\/server\/.*001_A\.ts: imports/);
  }
  const relative = traceSchema(
    treeOf({ [`${MIGRATIONS}/001_A.ts`]: 'import x from "./gone.ts";' }),
  );
  assert.match(
    relative.unresolved.join(""),
    /imports "\.\/gone\.ts", but no file in the repository/,
  );
  const shapes = traceSchema(
    treeOf({
      [`${MIGRATIONS}/001_A.ts`]: [
        'import { a } from "#internal/a";',
        "const m = await import(`./${name}.ts`);",
        "const n = require(name);",
        'const all = import.meta.glob("./*.ts");',
      ].join("\n"),
    }),
  ).unresolved.join("\n");
  assert.match(shapes, /imports "#internal\/a", but it is neither a relative import nor a package/);
  assert.match(shapes, /imports "import\(\.\.\.", but its target is computed/);
  assert.match(shapes, /imports "require\(\.\.\.", but its target is computed/);
  assert.match(shapes, /imports "import\.meta\.glob\.\.\.", but its target is computed/);
  // A manifest that is not JSON hides its name, so no import is trusted to be from outside.
  const broken = traceSchema(
    treeOf({
      [`${MIGRATIONS}/001_A.ts`]: 'import { S } from "@t3tools/d";',
      "packages/d/package.json": "{ not json",
    }),
  );
  assert.match(broken.unresolved.join(""), /packages\/d\/package\.json is not JSON/);
});

test("workspace packages come from the workspace list, scoped or not, at any depth", () => {
  const trace = traceSchema(
    treeOf({
      "pnpm-workspace.yaml":
        'packages:\n  - "packages/*"\n  - apps/**\n  - "!apps/skip"\n\ncatalog:\n  x: 1\n',
      [`${MIGRATIONS}/001_A.ts`]: [
        'import { a } from "plain-pkg/schema";',
        'import { b } from "@t3tools/deep";',
        'import { c } from "@t3tools/skipped";',
        'import { d } from "effect/Schema";',
        'import * as fs from "node:fs";',
      ].join("\n"),
      "packages/plain/package.json": JSON.stringify({
        name: "plain-pkg",
        exports: { "./schema": { import: "./src/schema.ts" } },
      }),
      "packages/plain/src/schema.ts": "export const a = 1;",
      "apps/mobile/modules/deep/package.json": JSON.stringify({
        name: "@t3tools/deep",
        main: "index.ts",
      }),
      "apps/mobile/modules/deep/index.ts": "export const b = 1;",
      // Not a workspace member, so not what the import resolves to.
      "apps/skip/package.json": JSON.stringify({ name: "@t3tools/skipped", main: "index.ts" }),
      "apps/skip/index.ts": "",
      "vendor/effect/package.json": JSON.stringify({ name: "effect", main: "index.ts" }),
    }),
  );
  assert.deepEqual(trace.unresolved, []);
  assert.deepEqual([...trace.closure].sort(), [
    "apps/mobile/modules/deep/index.ts",
    `${MIGRATIONS}/001_A.ts`,
    "packages/plain/src/schema.ts",
  ]);
  assert.deepEqual([...trace.outside].sort(), ["@t3tools/skipped", "effect", "node:fs"]);
});

test("any action the workflow uses is pinned by commit SHA", () => {
  const uses = fs.readFileSync(WORKFLOW, "utf8").match(/^\s*(?:-\s*)?uses:\s*\S+/gm) ?? [];
  for (const line of uses) assert.match(line, /@[0-9a-f]{40}$/, line);
});

// The shell scripts of a workflow: each `run:` value with every line after it that is indented past
// the `run:` key, blank lines included. That covers a `run: |` or `>` block, a value that starts on
// the next line (`run:` alone) and a plain or quoted scalar continued on later lines; YAML reads all
// of them as one script.
function runScripts(workflow) {
  const lines = workflow.split("\n");
  const scripts = [];
  for (let i = 0; i < lines.length; i++) {
    const m = /^(\s*(?:-\s+)?)run:(?:\s+(.*))?$/.exec(lines[i]);
    if (!m) continue;
    const head = (m[2] ?? "").trim();
    const body = head === "" || /^[|>][-+0-9]*\s*(#.*)?$/.test(head) ? [] : [head];
    while (
      i + 1 < lines.length &&
      (lines[i + 1].trim() === "" || lines[i + 1].search(/\S/) > m[1].length)
    ) {
      body.push(lines[++i]);
    }
    scripts.push(body.join("\n"));
  }
  return scripts;
}

// Every job but outside_pr skips only on the owner's own push to the owner's own pull request (its if: ends with
// SKIPS_PR); on any other event its light-lane step decides. The check job checks out only github.sha and reads pull
// request commits as git objects, so its token never meets pull request code. fork-contracts.test.py evaluates the
// if: (checks-daily, light-owner); this pins the text.
const SKIPS_PR =
  "&& (github.event_name != 'pull_request_target' || !(github.event.action == 'synchronize' && " +
  "github.event.pull_request.user.id == github.repository_owner_id && " +
  "github.event.sender.id == github.repository_owner_id)) }}";
const OUTSIDE_RUN = [
  'echo "::error::outside PR: not tested here; a maintainer must review"',
  "exit 1",
];
// Why a workflow may run pull request code or hand it a token; empty when it cannot.
function prCodeProblems(workflow) {
  const problems = [];
  const expect = (ok, why) => ok || problems.push(why);
  const code = workflow.replace(/^\s*#.*$/gm, "");
  expect(!/^\s+pull_request:/m.test(code), "triggered by pull_request");
  const at = code.search(/^jobs:\n/m);
  const jobs =
    at < 0
      ? []
      : code
          .slice(at)
          .split(/^ {2}(?=[\w-]+:\n)/m)
          .slice(1);
  expect(
    jobs.some((job) => job.startsWith("outside_pr:")),
    "no outside_pr job",
  );
  for (const job of jobs) {
    const name = job.match(/^([\w-]+):/)[1];
    if (name === "outside_pr") {
      expect(/^ {4}permissions: \{\}$/m.test(job), "outside_pr gets a token's permissions");
      expect(
        !/token|GITHUB_TOKEN|secrets\.|\benv:/.test(job),
        "outside_pr reaches a token or an env",
      );
      const lines = runScripts(job).flatMap((script) =>
        script.split("\n").map((line) => line.trim()),
      );
      expect(
        lines.filter(Boolean).join("\n") === OUTSIDE_RUN.join("\n"),
        `outside_pr runs ${lines.filter(Boolean).join("; ")}`,
      );
    } else {
      expect(
        (job.match(/^ {4}if: (.*)$/m)?.[1] ?? "").endsWith(SKIPS_PR),
        `${name} runs on the owner's pull_request_target events`,
      );
    }
  }
  const banned = /actions\/checkout|\bref:|secrets\./.exec(code);
  expect(!banned, `uses ${banned?.[0]}`);
  // The only checkout is of github.sha (the range step's HEAD_SHA): main's tip when Fork tests full calls it, the
  // default branch on a pull request (its scripts; the pull request's commits are only diffed).
  // Through git_retry: the checkout fetches the files it writes, and git's own fetch of them has no retry.
  const checkouts =
    code.match(/git(?:_retry)? (checkout|switch|worktree|reset|read-tree)\b.*/g) ?? [];
  expect(
    checkouts.length > 0 &&
      checkouts.every((c) => c === 'git_retry checkout -q -f --detach "$HEAD_SHA"'),
    `checks out ${checkouts.join(", ")}`,
  );
  const range = /^ {6}- name: [^\n]*\n {8}id: range\n(?: {8}(?!run:).*\n)*/m.exec(code)?.[0] ?? "";
  expect(
    /^ {10}HEAD_SHA: \$\{\{ github\.sha \}\}$/m.test(range),
    "the range step's HEAD_SHA is not github.sha",
  );
  const allowed = {
    DEFAULT_SHA: ["${{ github.sha }}"],
    HEAD_SHA: ["${{ github.sha }}", "${{ steps.range.outputs.head }}"],
  };
  for (const [key, values] of Object.entries(allowed)) {
    const lines = code.match(new RegExp(`(?<![\\w])${key}:.*`, "g")) ?? [];
    expect(
      lines.length > 0 && lines.every((line) => values.some((v) => line === `${key}: ${v}`)),
      `${key} is not github.sha or the range's head`,
    );
  }
  // Event values reach the shell only through env, never pasted into a script.
  for (const script of runScripts(code)) {
    expect(
      !/\$\{\{/.test(script),
      `an expression inside a run script: ${script.trim().split("\n")[0]}`,
    );
  }
  expect(
    /node \.github\/scripts\/fork-schema-check\.cjs "\$BASE_SHA" "\$HEAD_SHA"/.test(code),
    "does not run the check on $BASE_SHA $HEAD_SHA",
  );
  return problems;
}

test("the owner's own pushes skip the check job, and the workflow never runs pull request code or hands it a token", () => {
  assert.deepEqual(prCodeProblems(fs.readFileSync(WORKFLOW, "utf8")), []);
});

test("runScripts reads one-line runs and whole run blocks", () => {
  const scripts = runScripts(
    [
      "      - run: echo one",
      "      - name: x",
      "        run: |",
      "          a",
      "",
      "          b",
      "      - run: >-",
      "          c",
      "        env: {}",
      "      - run:",
      "          d",
      "      - run: e",
      "          f",
      "        name: y",
    ].join("\n"),
  );
  assert.deepEqual(scripts, [
    "echo one",
    "          a\n\n          b",
    "          c",
    "          d",
    "e\n          f",
  ]);
});

test("a workflow that pastes PR values into a script or reaches a token fails the check", () => {
  const workflow = fs.readFileSync(WORKFLOW, "utf8");
  // The checkout step's `run: |` block: a line after its first, where a one-line check misses it.
  const block = /^ +run: \|\n( +)(\S.*)\n/m;
  assert.match(workflow, block);
  const outsideStep = /^( {6}- name: Refuse an outside pull request\n)/m;
  const mutants = {
    "a PR title inside a run block": workflow.replace(
      block,
      (all, indent) => `${all}${indent}echo "\${{ github.event.pull_request.title }}"\n`,
    ),
    "a PR head ref on a later line of a run block": workflow.replace(
      block,
      (all, indent) => `${all}${indent}true\n\n${indent}git log -1 \${{ github.head_ref }}\n`,
    ),
    "github.token for outside_pr": workflow.replace(
      outsideStep,
      "$1        env:\n          GH_TOKEN: ${{ github.token }}\n",
    ),
    "permissions for outside_pr": workflow.replace(
      /^( {2}outside_pr:\n(?: {4}.*\n)*? {4})permissions: \{\}$/m,
      "$1permissions:\n      contents: read",
    ),
    "outside_pr running something": workflow.replace(
      /^( {10})exit 1$/m,
      "$1bash .github/scripts/fork-schema-check.cjs\n$1exit 1",
    ),
    "GITHUB_TOKEN in an env": workflow.replace(
      /^( +)env:\n/m,
      (line, indent) => `${line}${indent}  T: \${{ secrets.GITHUB_TOKEN }}\n`,
    ),
    "a pull_request trigger": workflow.replace(/^on:\n/m, "on:\n  pull_request:\n"),
    "the check job on pull requests": workflow.replace(
      /^( {2}no_schema_changes:\n(?: {4}.*\n)*? {4}if: .*) && \(github\.event_name != 'pull_request_target' \|\| .*\)\) \}\}$/m,
      "$1 }}",
    ),
    "a new job without the skip": workflow.replace(
      /^( {2}outside_pr:\n)/m,
      "  extra:\n    runs-on: ubuntu-latest\n    steps:\n      - run: true\n\n$1",
    ),
    "the pull request's head checked out": workflow.replace(
      /^( {10}HEAD_SHA: )\$\{\{ github\.sha \}\}$/m,
      "$1${{ github.event.pull_request.head.sha }}",
    ),
    "a second checkout": workflow.replace(
      /^( {10})(GIT_RETRY_TRY=300 GIT_RETRY_TOTAL=600 git_retry checkout -q -f --detach "\$HEAD_SHA")$/m,
      "$1$2\n$1git checkout -q FETCH_HEAD",
    ),
    "a second checkout through git_retry": workflow.replace(
      /^( {10})(GIT_RETRY_TRY=300 GIT_RETRY_TOTAL=600 git_retry checkout -q -f --detach "\$HEAD_SHA")$/m,
      "$1$2\n$1git_retry checkout -q -f FETCH_HEAD",
    ),
    // `run:` alone, the script on the next line.
    "an expression in a run value that starts on the next line": workflow.replace(
      /^( +)run: (node --test .*)$/m,
      (all, indent, cmd) =>
        `${indent}run:\n${indent}  echo \${{ github.event.pull_request.title }} && ${cmd}`,
    ),
    // A plain one-line run continued on the next line: YAML folds it into the same script.
    "an expression on the continuation of a plain run": workflow.replace(
      /^( +)run: (node --test .*)$/m,
      (all, indent) => `${all}\n${indent}  \${{ github.head_ref }}`,
    ),
  };
  for (const [label, text] of Object.entries(mutants)) {
    assert.notEqual(text, workflow, label);
    assert.notDeepEqual(prCodeProblems(text), [], label);
  }
});

// End to end: the real git in a scratch repository, the way CI calls the check.

function scratchRepo() {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "fork-schema-check-"));
  const env = {
    ...process.env,
    GIT_CONFIG_GLOBAL: os.devNull,
    GIT_CONFIG_NOSYSTEM: "1",
    GIT_AUTHOR_NAME: "test",
    GIT_AUTHOR_EMAIL: "test@example.invalid",
    GIT_COMMITTER_NAME: "test",
    GIT_COMMITTER_EMAIL: "test@example.invalid",
  };
  const git = (...args) => execFileSync("git", args, { cwd: dir, env, encoding: "utf8" }).trim();
  const write = (files) => {
    for (const [file, text] of Object.entries(files)) {
      const target = path.join(dir, file);
      if (text === null) {
        fs.rmSync(target);
        continue;
      }
      fs.mkdirSync(path.dirname(target), { recursive: true });
      fs.writeFileSync(target, text);
    }
  };
  const commit = (files, message = "change") => {
    write(files);
    git("add", "-A");
    git("commit", "-q", "--allow-empty", "-m", message);
    return git("rev-parse", "HEAD");
  };
  git("init", "-q", "-b", "main");
  const check = (base, head) => {
    const result = spawnSync(process.execPath, [SCRIPT, base, head], {
      cwd: dir,
      env,
      encoding: "utf8",
    });
    return { code: result.status, output: result.stdout + result.stderr };
  };
  return { dir, env, git, commit, check };
}

// The workflow's range step (it checks out the commit the run checks), run as CI runs it, against `origin` (a local
// repository), with a gh on PATH that answers one finished night run, of PREV, whose schema check passed.
function runCheckoutStep(origin, env) {
  const workflow = fs.readFileSync(WORKFLOW, "utf8");
  const block = workflow.match(
    /^ {6}- name: Check out the base branch and find the commits[^\n]*\n(?: {8}(?!run:).*\n)*? {8}run: \|\n((?: {10}.*\n|\n)+)/m,
  );
  assert.ok(block && /git init/.test(block[1]), "the checkout step's run block is found");
  const script = block[1].replace(/^ {10}/gm, "");
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "fork-checks-runner-"));
  const bin = path.join(dir, ".bin");
  fs.mkdirSync(bin);
  fs.writeFileSync(
    path.join(bin, "gh"),
    '#!/bin/sh\ncase "$2" in\n  */jobs*) echo 9 ;;\n  *) printf \'1 %s\\n\' "$PREV" ;;\nesac\n',
    { mode: 0o755 },
  );
  const output = path.join(dir, ".output");
  fs.writeFileSync(output, "");
  const result = spawnSync("bash", ["--noprofile", "--norc", "-eo", "pipefail", "-c", script], {
    cwd: dir,
    env: {
      ...origin.env,
      PATH: `${bin}:${process.env.PATH}`,
      GITHUB_SERVER_URL: `file://${path.dirname(origin.dir)}`,
      GITHUB_REPOSITORY: path.basename(origin.dir),
      GITHUB_WORKFLOW_REF: "o/r/.github/workflows/fork-tests-full.yml@refs/heads/main",
      GITHUB_OUTPUT: output,
      RUNNER_TEMP: dir,
      BRANCH: "main",
      GH_TOKEN: "x",
      ...env,
    },
    encoding: "utf8",
  });
  return {
    dir,
    code: result.status,
    output: result.stdout + result.stderr,
    base: /^base=(.*)$/m.exec(fs.readFileSync(output, "utf8"))?.[1],
  };
}

/** A gitlink with no .gitmodules, as upstream's tree has under .repos/alchemy-effect/submodules/. */
function addGitlink(repo, file, sha) {
  repo.git("update-index", "--add", "--cacheinfo", `160000,${sha},${file}`);
  repo.git("commit", "-q", "-m", "gitlink");
  return repo.git("rev-parse", "HEAD");
}

const BASE_TREE = {
  [CHECK_FILES[0]]: "// the check\n",
  [CHECK_FILES[1]]: "// its tests\n",
  [CHECK_FILES[2]]: "name: Fork checks\n",
  "apps/server/src/persistence/Migrations.ts": 'import m from "./Migrations/081_Search.ts";\n',
  [`${MIGRATIONS}/081_Search.ts`]:
    'import { createMessageSearchTriggers } from "../../orchestration-v2/messageSearchIndex.ts";\n',
  [SEARCH_INDEX]: TRIGGER_FILE,
  "apps/server/src/feature/Store.ts": "export const x = 1;\n",
};

function prAgainstBase(files, baseFiles = BASE_TREE) {
  const repo = scratchRepo();
  const base = repo.commit(baseFiles);
  const head = repo.commit(files);
  try {
    return repo.check(base, head);
  } finally {
    fs.rmSync(repo.dir, { recursive: true, force: true });
  }
}

test("e2e: an ordinary change passes and says how many files it checked", () => {
  const result = prAgainstBase({ "apps/server/src/feature/Store.ts": "export const x = 2;\n" });
  assert.equal(result.code, 0, result.output);
  assert.match(result.output, /No database schema changes \(1 changed files checked\)/);
});

test("e2e: prints the fixed text and refuses a newly preferred file even with the same text", () => {
  const base = {
    [literalRoot]: takeLiteral.replace("condition.ts", "condition"),
    [literalFile]: literal,
  };
  const pass = prAgainstBase({ [neighbor]: "export const setting = 1;" }, base);
  assert.equal(pass.code, 0, pass.output);
  assert.ok(pass.output.includes("condition.ts exports S = " + JSON.stringify('"x"')));
  // A file beneath the string: free, unless it brings a schema statement (here on a test path).
  const deeper = "apps/server/src/testkit/deep.ts";
  const deep = {
    ...base,
    [literalFile]: 'import "./testkit/deep.ts";\n' + literal,
    [deeper]: "1;",
  };
  const free = prAgainstBase({ [deeper]: "2;" }, deep);
  assert.equal(free.code, 0, free.output);
  const brought = prAgainstBase({ [deeper]: 'db.exec("CREATE TABLE a (id TEXT)");' }, deep);
  assert.equal(brought.code, 1, brought.output);
  assert.match(brought.output, /testkit\/deep\.ts: holds a schema statement/);
  const loads = prAgainstBase({ [literalFile]: literal + "\nrun();" }, base);
  assert.equal(loads.code, 1, loads.output);
  assert.match(loads.output, /condition\.ts exports S: changes code that may run/);
  const moved = prAgainstBase({ "apps/server/src/condition": literal }, base);
  assert.equal(moved.code, 1, moved.output);
  assert.match(moved.output, /condition\.ts exports S/);
});

test("e2e: a pull request that edits the check passes, listing it for the gate's review", () => {
  const result = prAgainstBase({ [CHECK_FILES[0]]: "// the check, weakened\n" });
  assert.equal(result.code, 0, result.output);
  assert.match(result.output, /Guard files changed: the merge gate requires their critical review/);
  assert.match(result.output, /\n- \.github\/scripts\/fork-schema-check\.cjs\n/);
});

test("e2e: a pull request that deletes the workflow passes, listing it for the gate's review", () => {
  const result = prAgainstBase({ [CHECK_FILES[2]]: null });
  assert.equal(result.code, 0, result.output);
  assert.match(result.output, /Guard files changed/);
  assert.match(result.output, /\n- \.github\/workflows\/fork-checks\.yml\n/);
});

test("e2e: an ordinary change lists no guard files", () => {
  const result = prAgainstBase({ "apps/server/src/feature/Store.ts": "export const x = 3;\n" });
  assert.equal(result.code, 0, result.output);
  assert.doesNotMatch(result.output, /Guard files changed/);
});

test("e2e: the series that first adds the check passes (base has no check)", () => {
  const {
    [CHECK_FILES[0]]: _a,
    [CHECK_FILES[1]]: _b,
    [CHECK_FILES[2]]: _c,
    ...upstream
  } = BASE_TREE;
  const result = prAgainstBase(
    { [CHECK_FILES[0]]: "// the check\n", [CHECK_FILES[2]]: "name: Fork checks\n" },
    upstream,
  );
  assert.equal(result.code, 0, result.output);
});

test("e2e: an edit inside a trigger body outside the migrations folder is refused", () => {
  const result = prAgainstBase({
    [SEARCH_INDEX]: TRIGGER_FILE.replace(" OR new.streaming = 0", ""),
  });
  assert.equal(result.code, 1, result.output);
  assert.match(result.output, /messageSearchIndex\.ts: changes the database schema/);
});

test("e2e: a file the migrations import is refused even without a schema statement", () => {
  const files = {
    ...BASE_TREE,
    [SEARCH_INDEX]: 'export { keyFor } from "./searchKey.ts";\n',
    "apps/server/src/orchestration-v2/searchKey.ts": "export const keyFor = (x) => x;\n",
  };
  const repo = scratchRepo();
  const base = repo.commit(files);
  const head = repo.commit({
    "apps/server/src/orchestration-v2/searchKey.ts": "export const keyFor = (x) => `${x}!`;\n",
  });
  const result = repo.check(base, head);
  fs.rmSync(repo.dir, { recursive: true, force: true });
  assert.equal(result.code, 1, result.output);
  assert.match(result.output, /searchKey\.ts: changes the database schema/);
});

test("e2e: a new store with CREATE TABLE split over lines is refused", () => {
  const result = prAgainstBase({
    "apps/server/src/feature/ForkState.ts":
      "export const init = (sql) => sql`\n  CREATE\n  TABLE IF NOT EXISTS fork_state (id TEXT)\n`;\n",
  });
  assert.equal(result.code, 1, result.output);
  assert.match(result.output, /ForkState\.ts: holds a schema statement \(CREATE TABLE\)/);
});

test("e2e: a migration with a non-ASCII name is refused", () => {
  const result = prAgainstBase({ [`${MIGRATIONS}/082_Forké.ts`]: "export default 1;\n" });
  assert.equal(result.code, 1, result.output);
  assert.match(result.output, /Migrations\/082_Forké\.ts: changes the database schema/);
});

test("e2e: .gitattributes cannot hide a migration change", () => {
  const result = prAgainstBase({
    ".gitattributes": "apps/server/src/persistence/** -diff\n",
    [`${MIGRATIONS}/081_Search.ts`]: `${BASE_TREE[`${MIGRATIONS}/081_Search.ts`]}// more\n`,
  });
  assert.equal(result.code, 1, result.output);
  assert.match(result.output, /\n- \.gitattributes\n/);
  assert.match(result.output, /081_Search\.ts: changes the database schema/);
});

test("e2e: renaming or deleting a migration is refused", () => {
  const renamed = prAgainstBase({
    [`${MIGRATIONS}/081_Search.ts`]: null,
    [`${MIGRATIONS}/081_Renamed.ts`]: BASE_TREE[`${MIGRATIONS}/081_Search.ts`],
  });
  assert.equal(renamed.code, 1, renamed.output);
  assert.match(renamed.output, /081_Search\.ts: changes/);
  assert.match(renamed.output, /081_Renamed\.ts: changes/);
});

test("e2e: a barrel-only edit that re-points a name a migration imports is refused", () => {
  const files = {
    ...BASE_TREE,
    [`${MIGRATIONS}/064_Links.ts`]:
      'import { ThreadLinkedPullRequest } from "@t3tools/contracts";\n',
    "packages/contracts/package.json": JSON.stringify({
      name: "@t3tools/contracts",
      exports: { ".": "./src/index.ts" },
    }),
    "packages/contracts/src/index.ts":
      'export * from "./orchestration.ts";\nexport * from "./threadPullRequest.ts";\n',
    "packages/contracts/src/orchestration.ts": "export const ProviderKind = 1;\n",
    "packages/contracts/src/threadPullRequest.ts": "export const ThreadLinkedPullRequest = 2;\n",
  };
  const repo = scratchRepo();
  try {
    const base = repo.commit(files);
    const head = repo.commit({
      "packages/contracts/src/index.ts": `${files["packages/contracts/src/index.ts"]}export { ProviderKind as ThreadLinkedPullRequest } from "./orchestration.ts";\n`,
    });
    const result = repo.check(base, head);
    assert.equal(result.code, 1, result.output);
    assert.match(result.output, /contracts\/src\/index\.ts: changes the database schema/);
  } finally {
    fs.rmSync(repo.dir, { recursive: true, force: true });
  }
});

test("e2e: an edit to a declaring file the closure cannot trace is refused (fail closed)", () => {
  const files = {
    ...BASE_TREE,
    [`${MIGRATIONS}/001_A.ts`]: 'import { S } from "@t3tools/c";\n',
    "packages/c/package.json": JSON.stringify({ name: "@t3tools/c", exports: "./src/index.ts" }),
    "packages/c/src/index.ts": 'export * from "./a.ts";\n',
    // A shape the tracer does not know: `S` is declared, but not in a way it recognises.
    "packages/c/src/a.ts":
      "const o = { S: 1 };\nexport default o;\nexport const { S: renamed } = o;\nexports.S = 1;\n",
  };
  const repo = scratchRepo();
  try {
    const base = repo.commit(files);
    const head = repo.commit({
      "packages/c/src/a.ts": `${files["packages/c/src/a.ts"]}// edited\n`,
    });
    const result = repo.check(base, head);
    assert.equal(result.code, 1, result.output);
    assert.match(result.output, /packages\/c\/src\/a\.ts: changes the database schema/);
  } finally {
    fs.rmSync(repo.dir, { recursive: true, force: true });
  }
});

test("e2e: after main is rebased onto a new upstream release, an old branch is told to rebase", () => {
  const {
    [CHECK_FILES[0]]: script,
    [CHECK_FILES[1]]: tests,
    [CHECK_FILES[2]]: workflow,
    ...upstreamFiles
  } = BASE_TREE;
  const repo = scratchRepo();
  try {
    const upstreamOld = repo.commit(upstreamFiles, "upstream v1");
    const checkPatch = repo.commit(
      { [CHECK_FILES[0]]: script, [CHECK_FILES[1]]: tests, [CHECK_FILES[2]]: workflow },
      "fork: schema check",
    );
    repo.git("branch", "old-main", checkPatch);
    // A pull request opened from the old main.
    repo.git("checkout", "-q", "-b", "pr", checkPatch);
    const prHead = repo.commit({ "README.md": "fork notes\n" }, "docs: fork notes");
    // The follow workflow: a new upstream release, the patch series replayed on it, main moved.
    repo.git("checkout", "-q", "-b", "new-main", upstreamOld);
    repo.commit({ "apps/server/src/feature/Other.ts": "export {};\n" }, "upstream v2");
    repo.git("cherry-pick", checkPatch);
    const newMain = repo.git("rev-parse", "HEAD");

    const stale = repo.check(newMain, prHead);
    assert.equal(stale.code, 1, stale.output);
    assert.match(stale.output, /1 commit\(s\) of this branch are already on main/);
    assert.match(stale.output, /rebase it onto main/);
    assert.doesNotMatch(stale.output, /rebased copies|has since been rebased/);
    assert.doesNotMatch(stale.output, /Guard files changed/);

    // The same branch rebased onto the new main passes.
    repo.git("checkout", "-q", "pr");
    repo.git("rebase", "-q", "--onto", "new-main", "old-main");
    const rebased = repo.check(newMain, repo.git("rev-parse", "HEAD"));
    assert.equal(rebased.code, 0, rebased.output);

    // A branch that really edits the check still lists it against the new main.
    const edit = repo.commit({ [CHECK_FILES[0]]: "// weakened\n" }, "weaken the check");
    const listed = repo.check(newMain, edit);
    assert.equal(listed.code, 0, listed.output);
    assert.match(
      listed.output,
      /Guard files changed[^]*\n- \.github\/scripts\/fork-schema-check\.cjs\n/,
    );
  } finally {
    fs.rmSync(repo.dir, { recursive: true, force: true });
  }
});

test("e2e: a branch behind a main that moved forward normally is not called stale", () => {
  const repo = scratchRepo();
  try {
    repo.commit(BASE_TREE, "fork main");
    repo.git("checkout", "-q", "-b", "pr");
    const head = repo.commit({ "README.md": "notes\n" }, "docs: notes");
    repo.git("checkout", "-q", "main");
    const moved = repo.commit({ [CHECK_FILES[0]]: "// the check, v2\n" }, "fork: check v2");
    const result = repo.check(moved, head);
    assert.equal(result.code, 0, result.output);
  } finally {
    fs.rmSync(repo.dir, { recursive: true, force: true });
  }
});

test("e2e: a stale branch that also edits the check is told both", () => {
  const { [CHECK_FILES[0]]: script, ...rest } = BASE_TREE;
  const repo = scratchRepo();
  try {
    const old = repo.commit(rest, "upstream v1");
    const patch = repo.commit({ [CHECK_FILES[0]]: script }, "fork: schema check");
    repo.git("checkout", "-q", "-b", "pr", patch);
    const head = repo.commit({ [CHECK_FILES[0]]: "// weakened\n" }, "weaken the check");
    repo.git("checkout", "-q", "-b", "new-main", old);
    repo.commit({ "apps/server/src/feature/Other.ts": "export {};\n" }, "upstream v2");
    repo.git("cherry-pick", patch);
    const result = repo.check(repo.git("rev-parse", "HEAD"), head);
    assert.equal(result.code, 1, result.output);
    assert.match(result.output, /already on main/);
    assert.match(
      result.output,
      /Guard files changed[^]*\n- \.github\/scripts\/fork-schema-check\.cjs\n/,
    );
  } finally {
    fs.rmSync(repo.dir, { recursive: true, force: true });
  }
});

test("e2e: a branch behind main that only cherry-picks a main commit is told to rebase", () => {
  const repo = scratchRepo();
  try {
    repo.commit(BASE_TREE, "fork main");
    repo.git("checkout", "-q", "-b", "pr");
    repo.commit({ "README.md": "notes\n" }, "docs: notes");
    repo.git("checkout", "-q", "main");
    const fix = repo.commit({ "apps/server/src/feature/Store.ts": "export const x = 3;\n" }, "fix");
    repo.git("checkout", "-q", "pr");
    repo.git("cherry-pick", fix);
    const result = repo.check(fix, repo.git("rev-parse", "HEAD"));
    assert.equal(result.code, 1, result.output);
    assert.match(result.output, /already on main \(it is based on an old main, or it copies/);
    assert.doesNotMatch(result.output, /has since been rebased/);
  } finally {
    fs.rmSync(repo.dir, { recursive: true, force: true });
  }
});

// The base of the package.json tests: migration 001 imports `S` from `@t3tools/c`, whose barrel
// re-exports it from a.ts; settings.ts, also in the package, exports an `S` of its own.
const PACKAGE_BASE = {
  ...BASE_TREE,
  "pnpm-workspace.yaml": "packages:\n  - packages/*\n",
  [`${MIGRATIONS}/001_A.ts`]: 'import { S } from "@t3tools/c";\n',
  "packages/c/package.json": JSON.stringify({
    name: "@t3tools/c",
    exports: { ".": { types: "./src/index.ts", import: "./src/index.ts" } },
  }),
  "packages/c/src/index.ts": 'export * from "./a.ts";\n',
  "packages/c/src/a.ts": "export const S = 1;\n",
  "packages/c/src/settings.ts": "export const S = 2;\n",
};
const manifest = (fields) => JSON.stringify({ name: "@t3tools/c", ...fields });

test("e2e: a package.json edit that re-points a name a migration imports is refused", () => {
  const tricks = {
    "the import target swapped to another file exporting the name": {
      "packages/c/package.json": manifest({ exports: { ".": { import: "./src/settings.ts" } } }),
    },
    "a node condition that Node picks before import": {
      "packages/c/package.json": manifest({
        exports: { ".": { node: "./src/evil.ts", import: "./src/index.ts" } },
      }),
      "packages/c/src/evil.ts": "export const S = 3;\n",
    },
    "exports removed in favour of main": {
      "packages/c/package.json": manifest({ main: "./src/evil.ts" }),
      "packages/c/src/evil.ts": "export const S = 3;\n",
    },
  };
  const passed = Object.entries(tricks).filter(([, files]) => {
    const result = prAgainstBase(files, PACKAGE_BASE);
    return !(
      result.code === 1 &&
      /packages\/c\/package\.json: changes how it maps "\."/.test(result.output)
    );
  });
  assert.deepEqual(
    passed.map(([trick]) => trick),
    [],
  );
  // The rest of the package stays free.
  const free = prAgainstBase(
    { "packages/c/src/settings.ts": "export const S = 4;\n" },
    PACKAGE_BASE,
  );
  assert.equal(free.code, 0, free.output);
});

test("e2e: an import of a workspace package the check cannot resolve is refused, naming it", () => {
  const broken = {
    "packages/c/package.json": manifest({ exports: { ".": { import: "./src/missing.ts" } } }),
  };
  const result = prAgainstBase(broken, PACKAGE_BASE);
  assert.equal(result.code, 1, result.output);
  assert.match(
    result.output,
    /001_A\.ts: imports "@t3tools\/c", but @t3tools\/c is a package of this repository \(packages\/c\/package\.json\)/,
  );
  // A PR that removes the file the entry points to is refused the same way.
  const removed = prAgainstBase({ "packages/c/src/index.ts": null }, PACKAGE_BASE);
  assert.equal(removed.code, 1, removed.output);
  assert.match(removed.output, /imports "@t3tools\/c", but/);
});

test("e2e: an import the merge-base already cannot follow is listed, not blamed on the PR", () => {
  // As after an upstream release that brings an import shape the check does not know.
  const upstream = {
    ...PACKAGE_BASE,
    "packages/c/package.json": manifest({ exports: { ".": { import: "./src/missing.ts" } } }),
    [`${MIGRATIONS}/002_B.ts`]: "export const load = (name) => import(name);\n",
    "apps/server/src/persistence/Migrations.ts": `${BASE_TREE["apps/server/src/persistence/Migrations.ts"]}import b from "./Migrations/002_B.ts";\n`,
  };
  const result = prAgainstBase(
    { "apps/server/src/feature/Store.ts": "export const x = 2;\n" },
    upstream,
  );
  assert.equal(result.code, 0, result.output);
  assert.match(result.output, /already on the merge-base \(not this branch's doing/);
  assert.match(result.output, /002_B\.ts: imports "import\(\.\.\.", but its target is computed/);
  assert.match(result.output, /001_A\.ts: imports "@t3tools\/c", but/);
});

test("an unfollowable import is refused when the branch brings it, not when the base has it", () => {
  const files = (loader) => ({
    [`${MIGRATIONS}/001_A.ts`]: 'import { load } from "../loader.ts";',
    "apps/server/src/persistence/loader.ts": loader,
  });
  const plain = "export const load = () => 1;";
  const computed = "export const load = (name) => require(name);";
  const brought = compareTrees(treeOf(files(plain)), treeOf(files(computed)));
  assert.match(brought.reasons.join("\n"), /loader\.ts: imports "require\(\.\.\.", but/);
  assert.deepEqual(brought.known, []);
  const kept = compareTrees(treeOf(files(computed)), treeOf(files(computed)));
  assert.deepEqual(kept.reasons, []);
  assert.equal(kept.known.length, 1);
});

test("imports are read from code: comments and strings do not count, specifiers do", () => {
  const trace = traceSchema(
    treeOf({
      [`${MIGRATIONS}/001_A.ts`]: [
        "// each step must require (in order) the step before it",
        "/* import x from './gone.ts'; import(name) */",
        'const note = "require (anything) or import (this)";',
        "const re = /import\\(/;",
        "const sql = `SELECT 1 -- require (x) ${'import(y)'}`;",
        'import { b } from "./b.ts"; // import { c } from "./c.ts";',
        "const url = 'https://example.invalid/require(';",
      ].join("\n"),
      [`${MIGRATIONS}/b.ts`]: "export const b = 1;",
    }),
  );
  assert.deepEqual(trace.unresolved, []);
  assert.ok(trace.closure.has(`${MIGRATIONS}/b.ts`));
  // A real computed import, also inside a template's interpolation, is still seen.
  const computed = traceSchema(
    treeOf({ [`${MIGRATIONS}/001_A.ts`]: "const s = `${require(name)}`;" }),
  );
  assert.match(computed.unresolved.join(""), /require\(\.\.\.", but its target is computed/);
  // A file whose comment or template never ends cannot be read, so it is reported.
  const open = traceSchema(
    treeOf({ [`${MIGRATIONS}/001_A.ts`]: 'const s = `never ends\nimport x from "./x.ts";' }),
  );
  assert.match(
    open.unresolved.join(""),
    /001_A\.ts: a comment, string or template in it does not end/,
  );
});

test("e2e: the output names the imports from outside the repository that are not guarded", () => {
  const result = prAgainstBase({ "apps/server/src/feature/Store.ts": "export const x = 2;\n" });
  assert.equal(result.code, 0, result.output);
  assert.match(
    result.output,
    /Imports from outside this repository \(their dependency specs are guarded, their code is not\): effect\./,
  );
});

test("e2e: a change to the workspace package list is refused", () => {
  const result = prAgainstBase(
    { "pnpm-workspace.yaml": "packages:\n  - packages/*\n  - vendor/*\n" },
    PACKAGE_BASE,
  );
  assert.equal(result.code, 1, result.output);
  assert.match(
    result.output,
    /pnpm-workspace\.yaml: changes which directories are workspace packages/,
  );
  const catalog = prAgainstBase(
    { "pnpm-workspace.yaml": "packages:\n  - packages/*\ncatalog:\n  x: 1\n" },
    PACKAGE_BASE,
  );
  assert.equal(catalog.code, 0, catalog.output);
});

// The importer's side: apps/server holds the migrations and depends on `@t3tools/c` and `effect`,
// which the migrations import; `other` is a dependency the schema code does not import.
const SPEC_BASE = {
  ...PACKAGE_BASE,
  "package.json": JSON.stringify({ name: "root", private: true }),
  "pnpm-workspace.yaml": [
    "packages:",
    "  - apps/*",
    "  - packages/*",
    "catalog:",
    "  effect: 4.1.2",
    "  other: 1.0.0",
    "catalogs:",
    "  next:",
    "    effect: 4.2.0",
    "overrides:",
    '  "dbus-next>usocket": "-"',
    "patchedDependencies:",
    "  other@1.0.0: patches/other@1.0.0.patch",
    "  effect@4.1.2: patches/effect@4.1.2.patch",
    "",
  ].join("\n"),
  "patches/other@1.0.0.patch": "--- a\n+++ b\n",
  "patches/effect@4.1.2.patch": "--- a\n+++ b\n",
  [`${MIGRATIONS}/001_A.ts`]:
    'import { S } from "@t3tools/c";\nimport * as Sql from "effect/sql";\n',
  "apps/server/package.json": JSON.stringify({
    name: "server",
    dependencies: { effect: "catalog:", other: "catalog:" },
    devDependencies: { "@t3tools/c": "workspace:*" },
  }),
};
const json = (fields) => JSON.stringify(fields);
const yamlWith = (from, to) => SPEC_BASE["pnpm-workspace.yaml"].replace(from, to);

test("e2e: re-pointing a name the schema code imports from the importer's side is refused", () => {
  const server = JSON.parse(SPEC_BASE["apps/server/package.json"]);
  const tricks = {
    "link: spec in the importer": {
      "apps/server/package.json": json({
        ...server,
        devDependencies: { "@t3tools/c": "link:../../x/evil" },
      }),
      "x/evil/package.json": json({ name: "@t3tools/c", main: "index.ts" }),
      "x/evil/index.ts": "export const S = 3;\n",
    },
    "npm: alias in the importer": {
      "apps/server/package.json": json({
        ...server,
        devDependencies: { "@t3tools/c": "npm:left-pad@1.3.0" },
      }),
    },
    "file: spec for an outside name": {
      "apps/server/package.json": json({
        ...server,
        dependencies: { ...server.dependencies, effect: "file:../../x/effect" },
      }),
    },
    "the name added to the root manifest": {
      "package.json": json({ name: "root", dependencies: { effect: "link:./x/effect" } }),
    },
    "workspace overrides": {
      "pnpm-workspace.yaml": yamlWith(
        "overrides:\n",
        'overrides:\n  "@t3tools/c": "link:./x/evil"\n',
      ),
    },
    "a nested override of the name": {
      "pnpm-workspace.yaml": yamlWith("overrides:\n", "overrides:\n  foo>effect@^4: 4.0.0\n"),
    },
    catalog: { "pnpm-workspace.yaml": yamlWith("  effect: 4.1.2", "  effect: link:./x/effect") },
    "named catalog": {
      "pnpm-workspace.yaml": yamlWith("    effect: 4.2.0", "    effect: npm:evil@1"),
    },
    "a patch of the name re-pointed": {
      "pnpm-workspace.yaml": yamlWith(
        "effect@4.1.2: patches/effect@4.1.2.patch",
        "effect@4.1.2: patches/effect-fork.patch",
      ),
      "patches/effect-fork.patch": "--- a\n+++ b\n",
    },
    "root pnpm.overrides": {
      "package.json": json({ name: "root", pnpm: { overrides: { effect: "link:./x" } } }),
    },
    "root resolutions": {
      "package.json": json({ name: "root", resolutions: { "**/@t3tools/c": "link:./x" } }),
    },
    "the importer's package.json made unreadable": { "apps/server/package.json": "{ broken" },
  };
  const passed = Object.entries(tricks).filter(([, files]) => {
    const result = prAgainstBase(files, SPEC_BASE);
    return !(result.code === 1 && /changes what "[^"]+" resolves to/.test(result.output));
  });
  assert.deepEqual(
    passed.map(([trick]) => trick),
    [],
  );
  // The patch file of a name the schema code imports is guarded like schema code.
  const patched = prAgainstBase(
    { "patches/effect@4.1.2.patch": "--- a\n+++ b\n@@ fork @@\n" },
    SPEC_BASE,
  );
  assert.equal(patched.code, 1, patched.output);
  assert.match(patched.output, /patches\/effect@4\.1\.2\.patch: changes the database schema/);
});

test("e2e: dependency changes of names the schema code does not import stay free", () => {
  const server = JSON.parse(SPEC_BASE["apps/server/package.json"]);
  const result = prAgainstBase(
    {
      "pnpm-workspace.yaml": yamlWith("  other: 1.0.0", "  other: 1.1.0\n  added: 2.0.0").replace(
        "overrides:\n",
        "overrides:\n  other: 1.1.0\n",
      ),
      "patches/other@1.0.0.patch": "--- a\n+++ b\n@@ changed @@\n",
      "apps/server/package.json": json({
        ...server,
        dependencies: { ...server.dependencies, other: "2.0.0", added: "1.0.0" },
      }),
      // A package that holds no schema code may depend on the guarded names as it likes.
      "packages/d/package.json": json({ name: "@t3tools/d", dependencies: { effect: "link:x" } }),
    },
    SPEC_BASE,
  );
  assert.equal(result.code, 0, result.output);
});

test("e2e: a package.json is judged by the entries schema code imports through it", () => {
  const base = {
    ...SPEC_BASE,
    [`${MIGRATIONS}/001_A.ts`]: 'import { U } from "@t3tools/c/util";\n',
    "packages/c/package.json": manifest({
      exports: { ".": "./src/index.ts", "./util": "./src/util.ts", "./ui/*": "./src/ui/*.ts" },
    }),
    "packages/c/src/util.ts": "export const U = 1;\n",
  };
  const exportsWith = (exports) => ({ "packages/c/package.json": manifest({ exports }) });
  const kept = { ".": "./src/index.ts", "./util": "./src/util.ts", "./ui/*": "./src/ui/*.ts" };
  const free = [
    // A new module, an edit of an entry no schema code imports, unrelated fields.
    {
      ...exportsWith({ ...kept, "./newThing": "./src/newThing.ts" }),
      "packages/c/src/newThing.ts": "",
    },
    exportsWith({ ...kept, ".": "./src/settings.ts" }),
    {
      "packages/c/package.json": manifest({ exports: kept, scripts: { test: "x" }, version: "2" }),
    },
  ];
  for (const files of free) {
    const result = prAgainstBase(files, base);
    assert.equal(result.code, 0, result.output);
  }
  const refused = [
    exportsWith({ ...kept, "./util": "./src/settings.ts" }),
    exportsWith({ ...kept, "./util": { node: "./src/evil.ts", default: "./src/util.ts" } }),
    // A pattern added in front of the entry, or the entry turned into a pattern.
    exportsWith({ ".": "./src/index.ts", "./*": "./src/*.ts" }),
    { "packages/c/package.json": manifest({ exports: kept, imports: { "#u": "./x.ts" } }) },
    { "packages/c/package.json": JSON.stringify({ name: "@t3tools/other", exports: kept }) },
    { "packages/c/package.json": null },
  ];
  for (const files of refused) {
    const result = prAgainstBase(files, base);
    assert.equal(result.code, 1, `${JSON.stringify(files)}\n${result.output}`);
    assert.match(result.output, /packages\/c\/package\.json: changes how it maps "\.\/util"/);
  }
});

test("e2e: a tree with a gitlink and no .gitmodules is checked like any other", () => {
  const repo = scratchRepo();
  try {
    repo.commit(BASE_TREE);
    const base = addGitlink(repo, ".repos/vendor/submodules/dep", "1".repeat(40));
    const head = repo.commit({ "apps/server/src/feature/Store.ts": "export const x = 2;\n" });
    const bumped = addGitlink(repo, ".repos/vendor/submodules/dep", "2".repeat(40));
    for (const result of [repo.check(base, head), repo.check(base, bumped)]) {
      assert.equal(result.code, 0, result.output);
      assert.match(result.output, /No database schema changes/);
    }
  } finally {
    fs.rmSync(repo.dir, { recursive: true, force: true });
  }
});

test("e2e: the workflow's checkout works on a tree with gitlinks and no .gitmodules", () => {
  const origin = scratchRepo();
  origin.git("config", "uploadpack.allowFilter", "true");
  origin.git("config", "uploadpack.allowAnySHA1InWant", "true");
  const runners = [];
  try {
    const prev = origin.commit(BASE_TREE);
    addGitlink(origin, ".repos/vendor/submodules/dep", "1".repeat(40));
    const tip = origin.commit({ "apps/server/src/feature/Store.ts": "export const x = 2;\n" });

    const run = runCheckoutStep(origin, { HEAD_SHA: tip, PREV: prev });
    runners.push(run.dir);
    assert.equal(run.code, 0, run.output);
    const git = (...args) =>
      execFileSync("git", args, { cwd: run.dir, env: origin.env, encoding: "utf8" }).trim();
    assert.equal(git("rev-parse", "HEAD"), tip, "the commit the run checks is checked out");
    assert.equal(run.base, prev, "the range starts at the last green run's commit");
    assert.ok(fs.existsSync(path.join(run.dir, CHECK_FILES[0])));

    // The check in that partial clone fetches the changed files' blobs in one batch, never one by one (a whole-fork
    // range made thousands of lazy fetches, and one that hung stalled the run).
    const missing = git("rev-list", "--objects", "--missing=print", prev)
      .split("\n")
      .filter((line) => line.startsWith("?"));
    assert.ok(missing.length > 0, "the clone lacks the base's blobs");
    const trace = path.join(run.dir, ".trace");
    const checked = spawnSync(process.execPath, [SCRIPT, prev, tip], {
      cwd: run.dir,
      env: { ...origin.env, GIT_TRACE: trace },
      encoding: "utf8",
    });
    assert.equal(checked.status, 0, checked.stdout + checked.stderr);
    const lazy = fs
      .readFileSync(trace, "utf8")
      .split("\n")
      .filter((line) => /run_command: .*\bfetch\b/.test(line));
    assert.deepEqual(lazy, [], "no blob is fetched on its own");

    // Fail closed: a commit the remote does not have stops the job.
    const gone = runCheckoutStep(origin, { HEAD_SHA: "3".repeat(40), PREV: prev });
    runners.push(gone.dir);
    assert.notEqual(gone.code, 0, gone.output);
    assert.equal(gone.base, undefined);
  } finally {
    for (const dir of [origin.dir, ...runners]) fs.rmSync(dir, { recursive: true, force: true });
  }
});

test("e2e: in a partial clone, a blob made here is not asked of the remote, which refuses it", () => {
  // fork-follow's plan picks main's newer commits onto a prepared series before it runs this check: the blobs those
  // picks make are on no remote, and asking for them in the batch with the missing ones made the remote refuse the
  // whole batch ("not our ref"), which crashed the check.
  const origin = scratchRepo();
  origin.git("config", "uploadpack.allowFilter", "true");
  origin.git("config", "uploadpack.allowAnySHA1InWant", "true");
  let runner;
  try {
    const prev = origin.commit(BASE_TREE);
    const tip = origin.commit({ "apps/server/src/feature/Store.ts": "export const x = 2;\n" });
    const run = runCheckoutStep(origin, { HEAD_SHA: tip, PREV: prev });
    runner = run.dir;
    assert.equal(run.code, 0, run.output);
    const git = (...args) =>
      execFileSync("git", args, { cwd: run.dir, env: origin.env, encoding: "utf8" }).trim();
    const store = path.join(run.dir, "apps/server/src/feature/Store.ts");
    fs.writeFileSync(store, "export const made = 3;\n");
    git("add", "apps/server/src/feature/Store.ts");
    git("commit", "-q", "-m", "made here");
    const made = git("rev-parse", "HEAD:apps/server/src/feature/Store.ts");
    assert.notEqual(git("rev-list", "--objects", "--missing=print", prev).match(/^\?/m), null);

    const checked = spawnSync(process.execPath, [SCRIPT, prev, "HEAD"], {
      cwd: run.dir,
      env: origin.env,
      encoding: "utf8",
    });
    assert.equal(checked.status, 0, checked.stdout + checked.stderr);
    assert.doesNotMatch(checked.stderr, new RegExp(`not our ref ${made}`));
  } finally {
    for (const dir of [origin.dir, runner].filter(Boolean))
      fs.rmSync(dir, { recursive: true, force: true });
  }
});
