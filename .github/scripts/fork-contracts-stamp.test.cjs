const assert = require("node:assert/strict");
const { execFileSync } = require("node:child_process");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const test = require("node:test");

const {
  RUNTIME_FILE,
  SERVER_FILE,
  STAMP_FILE,
  contractsStamp,
  runtimeStamp,
  writeRuntimeStamps,
  writeStamp,
} = require("./fork-contracts-stamp.cjs");

test("the stamp follows what the contracts say, not their tests or line ends", (t) => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "contracts-stamp-"));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  const put = (name, text) => fs.writeFileSync(path.join(dir, name), text);
  assert.throws(() => contractsStamp(dir), /no contracts/);
  put("rpc.ts", "a\nb\n");
  const first = contractsStamp(dir);
  put("rpc.test.ts", "anything");
  put("rpc.ts", "a\r\nb\r\n");
  assert.equal(contractsStamp(dir), first);
  put("rpc.ts", "a\nc\n");
  assert.notEqual(contractsStamp(dir), first);

  assert.throws(() => writeStamp(path.join(dir, "missing"), dir), /no web build/);
  put("index.html", "<html></html>");
  const stamp = writeStamp(dir, dir);
  assert.equal(fs.readFileSync(path.join(dir, STAMP_FILE), "utf8"), `${stamp}\n`);
});

test("the runtime stamp follows what the server and the web app run, and nothing else", (t) => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "runtime-stamp-"));
  t.after(() => fs.rmSync(root, { recursive: true, force: true }));
  const git = (...args) =>
    execFileSync("git", ["-c", "user.name=t", "-c", "user.email=t@example.test", ...args], {
      cwd: root,
      encoding: "utf8",
    });
  const put = (file, text) => {
    fs.mkdirSync(path.dirname(path.join(root, file)), { recursive: true });
    fs.writeFileSync(path.join(root, file), text);
  };
  const commit = (file, text) => {
    put(file, text);
    git("add", "-A");
    git("commit", "-qm", file);
    return runtimeStamp(root);
  };
  git("init", "-q");
  let last = commit("apps/server/src/bin.ts", "1");
  for (const file of [
    "fork-kit/golive/lib/golive/switch.py",
    "docs/fork/go-live.md",
    ".github/workflows/fork-tests.yml",
    ".github/scripts/fork-fleet.py",
    "apps/server/src/bin.test.ts",
    "apps/mobile/src/App.tsx",
    "README.md",
  ])
    assert.equal(commit(file, "changed"), last, file);
  for (const file of [
    "apps/server/src/bin.ts",
    "apps/server/src/persistence/Migrations/099_New.ts",
    "apps/server/package.json",
    "apps/web/src/main.tsx",
    "packages/shared/src/model.ts",
    "packages/new-package/src/index.ts",
    "native/resource-monitor/src/main.rs",
    "patches/some.patch",
    "pnpm-lock.yaml",
    ".pnpmfile.cjs",
    ".github/workflows/release-desktop.yml",
    "a-new-folder/file.ts",
  ]) {
    const next = commit(file, "changed");
    assert.notEqual(next, last, file);
    last = next;
  }
  // A release rewrites package versions in its checkout: only what is committed counts.
  put("apps/server/package.json", "version 2");
  assert.equal(runtimeStamp(root), last);

  // The bundler's own source lists: one file the stamp leaves out, or no list, and there is no stamp.
  const web = path.join(root, "apps/server/dist/client");
  const map = (file, ...sources) => put(file, JSON.stringify({ sources }));
  const written = (name = RUNTIME_FILE) => {
    writeRuntimeStamps(web, root);
    return fs.readFileSync(path.join(web, name), "utf8");
  };
  put("apps/server/dist/client/index.html", "<html></html>");
  map("apps/server/dist/bin.mjs.map", "../src/bin.ts", "../../../node_modules/x/index.js");
  assert.match(written(), /^none: /);
  map("apps/server/dist/client/assets/main.js.map", "../../src/main.tsx?tsr-split=component");
  assert.equal(written(), `${last}\n`);

  // The server's own stamp: the web app's folders are not in it, but for a file the server bundle takes in.
  put(".git/info/exclude", "dist\n");
  const shared = "packages/client-runtime/src/balance.ts";
  commit(shared, "1");
  const server = written(SERVER_FILE);
  assert.match(server, /^[0-9a-f]{64}\n$/);
  commit("apps/web/src/main.tsx", "web only");
  commit(shared, "2");
  assert.equal(written(SERVER_FILE), server);
  map("apps/server/dist/bin.mjs.map", "../src/bin.ts", `../../../${shared}`);
  const taken = written(SERVER_FILE);
  assert.notEqual(taken, server);
  commit(shared, "3");
  assert.notEqual(written(SERVER_FILE), taken);
  map("apps/server/dist/bin.mjs.map", "../src/bin.ts");
  assert.equal(written(SERVER_FILE), server);
  commit("packages/shared/src/model.ts", "server too");
  assert.notEqual(written(SERVER_FILE), server);

  map("apps/server/dist/bin.mjs.map", "../src/bin.ts", "../../../docs/fork/go-live.md");
  assert.match(written(), /^none: .*docs\/fork\/go-live\.md/);
  assert.match(written(SERVER_FILE), /^none: /);
});

test("the release stamps its web build before it uploads it, under the name the server reads", () => {
  const root = path.resolve(__dirname, "../..");
  const read = (file) => fs.readFileSync(path.join(root, file), "utf8");
  const release = read(".github/workflows/fork-release.yml");
  const at = release.indexOf("fork-contracts-stamp.cjs apps/server/dist/client");
  assert.ok(at > release.indexOf("- name: Build JS bundle"));
  assert.ok(at < release.indexOf("- name: Upload JS bundle"));
  const server = path.join(root, "apps/server/src/fork/liveWeb.ts");
  if (fs.existsSync(server)) assert.ok(fs.readFileSync(server, "utf8").includes(`"${STAMP_FILE}"`));
});
