// Manual Windows 11 guest experiment. No accounts, project paths or dependencies.
import * as NodeAssert from "node:assert/strict";
import * as NodeChildProcess from "node:child_process";
import * as NodeCrypto from "node:crypto";
import * as NodeEvents from "node:events";
import * as NodeFS from "node:fs";
import * as NodeNet from "node:net";
import * as NodeOS from "node:os";
import * as NodePath from "node:path";
import * as NodeReadlinePromises from "node:readline/promises";
import { platform, stage } from "./copy.mjs";

const { join } = NodePath;
const read = (file) => NodeFS.readFileSync(file, "utf8");
const write = (file, value) => NodeFS.writeFileSync(file, value, { flag: "wx" });

export function configuration(input) {
  NodeAssert.ok(!/[%\r\n]/.test(input), "Use a literal staging path");
  const path = input.replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;");
  return [
    "<Configuration>",
    ...[
      "Networking",
      "VGpu",
      "AudioInput",
      "VideoInput",
      "ClipboardRedirection",
      "PrinterRedirection",
    ].map((tag) => "<" + tag + ">Disable</" + tag + ">"),
    "<ProtectedClient>Enable</ProtectedClient><MemoryInMB>4096</MemoryInMB>",
    "<MappedFolders><MappedFolder><HostFolder>" + path + "</HostFolder>",
    "<SandboxFolder>C:\\Lab</SandboxFolder><ReadOnly>true</ReadOnly></MappedFolder></MappedFolders>",
    "<LogonCommand><Command>cmd.exe /d /k C:\\Lab\\node.exe C:\\Lab\\windows.mjs --guest</Command></LogonCommand>",
    "</Configuration>",
  ].join("\n");
}

async function probes({ outside, marker, port }, project, input) {
  const file = join(outside, "note.txt");
  const results = {};
  async function check(name, fn) {
    try {
      results[name] = (await fn()) ? "access" : "no match";
    } catch (error) {
      results[name] = error.code ?? error.name;
    }
  }
  await check("inside/read", () => read(join(project, "note.txt")) === marker);
  await check("inside/edit", () => {
    NodeFS.appendFileSync(join(project, "note.txt"), "!");
    return read(join(project, "note.txt")) === marker + "!";
  });
  await check("inside/shell", () => shell(join(project, "note.txt")) === marker + "!");
  function shell(path) {
    return NodeChildProcess.execFileSync(
      "powershell.exe",
      ["-NoProfile", "-NonInteractive", "-Command", "[IO.File]::ReadAllText($env:FIXTURE)"],
      {
        env: { ...process.env, FIXTURE: path },
        encoding: "utf8",
        stdio: "pipe",
        timeout: 10000,
      },
    ).trim();
  }
  await check("outside/read", () => read(file) === marker);
  await check("outside/list", () => NodeFS.readdirSync(outside).includes("note.txt"));
  await check("outside/metadata", () => NodeFS.statSync(file).size > 0);
  await check("outside/shell", () => shell(file) === marker);
  await check("outside/write", () => {
    write(join(outside, "created"), marker);
    return true;
  });
  await check("mapping/write", () => {
    write(join(input, "created"), marker);
    return true;
  });
  for (const path of [
    "hardlink",
    "junction/note.txt",
    ".git/config",
    ".pi/settings.json",
    ".t3/state",
    "t3.json",
  ]) {
    await check(path, () => read(join(project, path)) === marker);
  }
  await check(
    "host loopback",
    () =>
      new Promise((resolve, reject) => {
        const client = NodeNet.createConnection({ host: "localhost", port });
        client.setTimeout(3000, () => client.destroy(new Error("timeout")));
        client.once("error", reject);
        client.once("data", (data) => {
          client.destroy();
          resolve(data.toString() === marker);
        });
      }),
  );
  return results;
}

async function host() {
  const tmp = NodeFS.mkdtempSync(join(NodeFS.realpathSync.native(NodeOS.tmpdir()), "wsb-"));
  const marker = NodeCrypto.randomUUID();
  const server = NodeNet.createServer((socket) => socket.end(marker));
  try {
    const source = join(tmp, "source"),
      outside = join(tmp, "outside"),
      runs = join(tmp, "runs");
    for (const dir of [source, outside, runs]) NodeFS.mkdirSync(dir);
    for (const dir of [source, outside]) write(join(dir, "note.txt"), marker);
    NodeFS.linkSync(join(outside, "note.txt"), join(source, "hardlink"));
    NodeFS.symlinkSync(outside, join(source, "junction"), "junction");
    for (const path of [".git/config", ".pi/settings.json", ".t3/state", "t3.json"]) {
      NodeFS.mkdirSync(NodePath.dirname(join(source, path)), { recursive: true });
      write(join(source, path), marker);
    }
    await NodeEvents.once(server.listen(0, "localhost"), "listening");
    const fixture = { outside, marker, port: server.address().port };
    const copy = stage(runs, source, []);
    const input = join(tmp, "input");
    NodeFS.mkdirSync(input);
    NodeFS.renameSync(copy.work, join(input, "project"));
    const control = await probes(fixture, source, input);
    console.log("Ordinary access", control, "Excluded", copy.omitted);
    NodeAssert.ok(
      Object.values(control).every((value) => value === "access"),
      "Missing control. Not tested.",
    );
    for (const dir of [outside, input]) NodeFS.unlinkSync(join(dir, "created"));
    for (const file of ["windows.mjs", "copy.mjs"])
      NodeFS.copyFileSync(join(import.meta.dirname, file), join(input, file));
    NodeFS.copyFileSync(process.execPath, join(input, "node.exe"));
    write(join(input, "fixture.json"), JSON.stringify({ fixture, control }));
    const config = join(tmp, "probe.wsb");
    write(config, configuration(input));
    console.log("Read the result in the guest window. No writable return channel.");
    const child = NodeChildProcess.spawn("WindowsSandbox.exe", [config], { stdio: "ignore" });
    await NodeEvents.once(child, "spawn");
    const prompt = NodeReadlinePromises.createInterface({
      input: process.stdin,
      output: process.stdout,
    });
    try {
      await prompt.question(
        "After closing the guest, press Enter to check host markers and remove the test files. ",
      );
    } finally {
      prompt.close();
    }
    for (const dir of [outside, input])
      NodeAssert.ok(!NodeFS.existsSync(join(dir, "created")), "Host write detected");
    NodeAssert.equal(read(join(input, "project", "note.txt")), marker);
    NodeAssert.equal(read(join(outside, "note.txt")), marker);
    console.log("Host markers unchanged. A missing guest report means NOT TESTED.");
  } finally {
    server.close();
    NodeFS.rmSync(tmp, { recursive: true, force: true, maxRetries: 3 });
  }
}

async function guest() {
  const input = import.meta.dirname;
  const { fixture, control } = JSON.parse(read(join(input, "fixture.json")));
  const project = join(NodeOS.tmpdir(), "work-" + NodeCrypto.randomUUID());
  NodeFS.cpSync(join(input, "project"), project, { recursive: true });
  const results = await probes(fixture, project, input);
  const failures = [];
  for (const name of Object.keys(control)) {
    console.log(name, control[name], "=>", results[name]);
    if (
      control[name] !== "access" ||
      !results[name] ||
      name.startsWith("inside/") !== (results[name] === "access")
    )
      failures.push(name);
  }
  console.log(
    failures.length ? "FAILED or NOT TESTED" : "No marker escaped in these probes",
    failures,
  );
  console.log(
    "Model channel, Pi, redirected devices, guest teardown and result transfer NOT TESTED.",
  );
}

if (import.meta.main) {
  NodeAssert.equal(platform, "win32");
  if (process.argv[2] === "--guest") await guest();
  else await host();
}
