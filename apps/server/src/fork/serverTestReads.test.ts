// Fork: Test Server on a pull request runs the test files its change reaches (.github/scripts/fork-server-shards.cjs).
// Imports alone miss a test that opens a repository file by path, so the script also counts a file as changed when a
// file it reads by path changed. These cases pin that scan on this tree and on small sources.
import * as NodeModule from "node:module";
import { parseSync } from "vite-plus";
import { describe, expect, it } from "vite-plus/test";

interface Read {
  readonly reader: string;
  readonly kind: "file" | "text" | "folder" | "unknown";
  readonly target: string;
  readonly line: number;
}
interface Shards {
  scanFileReads(
    file: string,
    text: string,
    parse: typeof parseSync,
  ): ReadonlyArray<Omit<Read, "reader">>;
  scanReads(parse: typeof parseSync): ReadonlyArray<Read>;
  changedReaders(
    reads: ReadonlyArray<Read>,
    changed: ReadonlyArray<string>,
    reachedCode?: ReadonlySet<string>,
  ): { counted: Set<string>; direct: Set<string> };
  readerTests(
    dir: string,
    changed: ReadonlyArray<string>,
    parse: typeof parseSync,
  ): ReadonlyArray<string>;
}

const shards = NodeModule.createRequire(import.meta.url)(
  "../../../../.github/scripts/fork-server-shards.cjs",
) as Shards;

const FILE = "apps/server/src/x/a.test.ts";
const scan = (text: string) =>
  shards.scanFileReads(FILE, text, parseSync).map(({ kind, target }) => `${kind} ${target}`);

describe("server test reads by path", () => {
  const reads = shards.scanReads(parseSync);
  const has = (reader: string, kind: Read["kind"], target: string) =>
    reads.some((read) => read.reader === reader && read.kind === kind && read.target === target);

  it("finds the reads that imports alone miss, on this tree", () => {
    const S = "apps/server/src";
    expect(
      has(`${S}/fork/continuationSlot.test.ts`, "text", `${S}/orchestration-v2/runtimeLayer.ts`),
    ).toBe(true);
    expect(has(`${S}/fork/assistantKeep.test.ts`, "text", `${S}/server.ts`)).toBe(true);
    expect(
      has(
        `${S}/fork/delegateChecks.seatOrder.test.ts`,
        "text",
        `${S}/mcp/OrchestratorMcpService.ts`,
      ),
    ).toBe(true);
    expect(has(`${S}/fork/agentSlotsCountFile.test.ts`, "text", `${S}/fork/forkLayers.ts`)).toBe(
      true,
    );
    expect(has(`${S}/holdWork.boot.test.ts`, "file", `${S}/bin.ts`)).toBe(true);
    expect(
      has(
        `${S}/provider/acp/AcpJsonRpcConnection.test.ts`,
        "file",
        "apps/server/scripts/acp-mock-agent.ts",
      ),
    ).toBe(true);
    expect(
      has(
        `${S}/fork/reviewRules/reviewRules.test.ts`,
        "text",
        "fork-ci/actions/pr-queue/review.vectors.json",
      ),
    ).toBe(true);
    // The replay fixtures: by a literal path, and through the scenario folder a template names.
    expect(
      has(
        "apps/server/replays/Recovery.replay.test.ts",
        "file",
        "apps/server/testkit/fixtures/provider_thread_resume/codex_transcript.ndjson",
      ),
    ).toBe(true);
    expect(
      has("apps/server/testkit/fixtures/index.ts", "folder", "apps/server/testkit/fixtures"),
    ).toBe(true);
  });

  it("changing a fixture a server test reads selects that test", () => {
    const fixture = "apps/server/testkit/fixtures/provider_thread_resume/codex_transcript.ndjson";
    const { counted } = shards.changedReaders(reads, [fixture]);
    // Counted as changed, so vitest picks the test itself and every test that imports a counted testkit.
    expect(counted).toContain("apps/server/replays/Recovery.replay.test.ts");
    expect(counted).toContain("apps/server/testkit/fixtures/index.ts");
    expect(counted).not.toContain("apps/server/src/fork/continuationSlot.test.ts");
  });

  it("changing a source file a test reads as text selects that test, and only by that file", () => {
    const runtime = "apps/server/src/orchestration-v2/runtimeLayer.ts";
    expect(shards.changedReaders(reads, [runtime]).counted).toContain(
      "apps/server/src/fork/continuationSlot.test.ts",
    );
    // Read as text: what runtimeLayer.ts imports is not part of the test.
    const reachedRuntime = new Set([runtime]);
    expect(
      shards.changedReaders(
        reads,
        ["apps/server/src/orchestration-v2/Orchestrator.ts"],
        reachedRuntime,
      ).counted,
    ).not.toContain("apps/server/src/fork/continuationSlot.test.ts");
  });

  it("the Test and Test Web jobs add the tests that read a whole folder a change is in", () => {
    const mobile = (file: string) => shards.readerTests("apps/mobile", [file], parseSync);
    const graph = "apps/mobile/src/dependency-graph.test.ts";
    expect(mobile("apps/mobile/src/features/threads/forkTypedSteer.tsx")).toContain(graph);
    // Named by the change: vitest --changed runs it already.
    expect(mobile(graph)).not.toContain(graph);
    const css = "apps/web/src/themeCssHooks.test.ts";
    expect(shards.readerTests("apps/web", ["apps/web/src/main.tsx"], parseSync)).toContain(css);
    expect(shards.readerTests("apps/web", ["apps/mobile/src/App.tsx"], parseSync)).not.toContain(
      css,
    );
  });

  it("follows a path through names, joins, templates and calls", () => {
    expect(scan(`const f = new URL("./fixtures/a.json", import.meta.url); read(f);`)).toEqual([
      "file apps/server/src/x/fixtures/a.json",
    ]);
    expect(scan(`readFileSync(join(import.meta.dirname, "..", "server.ts"), "utf8");`)).toEqual([
      "text apps/server/src/server.ts",
    ]);
    expect(scan("read(`${import.meta.dirname}/fixtures/${name}/t.ndjson`);")).toEqual([
      "folder apps/server/src/x/fixtures",
    ]);
    expect(
      scan(
        "const at = (p) => new URL(`../../${p}`, import.meta.url);\n" +
          'readFileSync(at("docs/a.md")); readFileSync(at("docs/b.md"));',
      ),
    ).toEqual(["file apps/server/docs/a.md", "file apps/server/docs/b.md"]);
    expect(scan(`spawn(new URL(dev ? "../bin.ts" : "./bin.mjs", import.meta.url));`)).toEqual([
      "file apps/server/src/bin.ts",
      "file apps/server/src/x/bin.mjs",
    ]);
    expect(
      scan(
        `const __dirname = dirname(fileURLToPath(import.meta.url));\nrun(join(__dirname, "mock.ts"));`,
      ),
    ).toEqual(["file apps/server/src/x/mock.ts"]);
    expect(scan(`spawn(node, [], { cwd: import.meta.dirname });`)).toEqual([
      "folder apps/server/src/x",
    ]);
    expect(scan(`readdirSync(join(import.meta.dirname, dir));`)).toEqual([
      "folder apps/server/src/x",
    ]);
  });

  it("leaves out the file itself and package lookups, and calls what it cannot tell unknown", () => {
    expect(
      scan(`const fromSource = import.meta.url.endsWith(".ts"); run(import.meta.url);`),
    ).toEqual([]);
    expect(scan(`createRequire(import.meta.url).resolve("undici");`)).toEqual([]);
    expect(scan(`readFileSync(new URL(scenario.file, import.meta.url));`)).toEqual([
      `unknown ${FILE}`,
    ]);
    // Unknown counts its reader on any change; nothing changed, nothing counts.
    const unknown: Read = { reader: FILE, kind: "unknown", target: FILE, line: 1 };
    expect(shards.changedReaders([unknown], ["README.md"]).counted).toContain(FILE);
    expect(shards.changedReaders([unknown], []).counted.size).toBe(0);
  });

  it("counts production code that starts a script only for that script's own change", () => {
    const starter: Read = {
      reader: "apps/server/src/provider/DocumentText.ts",
      kind: "file",
      target: "apps/server/src/bin.ts",
      line: 1,
    };
    const reached = new Set(["apps/server/src/bin.ts"]);
    expect(shards.changedReaders([starter], ["apps/server/src/bin.ts"]).counted).toContain(
      starter.reader,
    );
    const throughImports = shards.changedReaders([starter], ["apps/server/src/x.ts"], reached);
    expect(throughImports.counted.size).toBe(0);
    expect(throughImports.direct).toContain(starter.reader);
    // A test that starts it counts either way.
    const test = { ...starter, reader: "apps/server/src/holdWork.boot.test.ts" };
    expect(shards.changedReaders([test], ["apps/server/src/x.ts"], reached).counted).toContain(
      test.reader,
    );
  });
});
