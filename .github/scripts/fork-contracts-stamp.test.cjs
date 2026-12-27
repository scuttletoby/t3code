const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const test = require("node:test");

const { STAMP_FILE, contractsStamp, writeStamp } = require("./fork-contracts-stamp.cjs");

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
