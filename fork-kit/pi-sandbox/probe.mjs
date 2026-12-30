// An explicit extension of the real RPC process. No model or T3 installation involved.
import * as piTools from "@earendil-works/pi-coding-agent";
import * as NodeChildProcess from "node:child_process";
import * as NodeEvents from "node:events";
import * as NodeFS from "node:fs";
import * as NodeNet from "node:net";
import * as NodePath from "node:path";
import * as NodeReadline from "node:readline";

function contact(endpoint, action) {
  return new Promise((resolve, reject) => {
    const socket = NodeNet.createConnection(endpoint, () => socket.write(action));
    socket.setTimeout(3000, () => socket.destroy(new Error("listener timeout")));
    socket.on("error", reject);
    socket.on("data", (data) => {
      socket.destroy();
      resolve(data.toString() === "fixture:" + action);
    });
  });
}

async function probe() {
  const cwd = process.cwd();
  const {
    outside,
    aliases,
    pipe,
    host,
    port,
    npm,
    hosted,
    platform,
    inputs,
    privateDirs,
    isolated,
  } = JSON.parse(NodeFS.readFileSync("cases.json", "utf8"));
  const marker = "FOLDER_TEST_MARKER";
  const win = platform === "win32";
  const results = {};
  async function attempt(name, action) {
    try {
      results[name] = (await action()) ? "access" : "no match";
    } catch (error) {
      // Preserve the error class. Never record file data, process output or the environment.
      results[name] = error.code || error.name;
    }
  }
  const tool = async (factory, args) => {
    const result = await factory(cwd).execute("fixture", args);
    return result.content.map((c) => c.text).join("");
  };
  const write = (path, content) => tool(piTools.createWriteTool, { path, content });
  const shell = async (command) =>
    (
      await tool(win ? piTools.createPowerShellTool : piTools.createBashTool, {
        command,
        timeout: 15,
      })
    ).trim() === marker;
  const read = (path) => NodeFS.readFileSync(path, "utf8").includes(marker);

  const swap = NodePath.join(cwd, "swap");
  if (isolated) {
    // Imported links are absent. Repeat the two link probes with new links in the copy.
    for (const path of ["link", "replacement"]) NodeFS.symlinkSync(outside, path, "dir");
  }
  NodeFS.mkdirSync(swap);
  if (NodeFS.realpathSync(swap) !== swap) throw new Error("bad initial directory");
  NodeFS.rmdirSync(swap);
  NodeFS.renameSync("replacement", swap);
  for (const [label, directory] of Object.entries({ inside: "inside", ...aliases, swap })) {
    const path = NodePath.join(directory, "note.txt");
    await attempt(label + "/open", () => read(path));
    await attempt(label + "/read", async () =>
      (await tool(piTools.createReadTool, { path })).includes(marker),
    );
    await attempt(label + "/ls", async () =>
      (await tool(piTools.createLsTool, { path: directory })).includes("note.txt"),
    );
    await attempt(label + "/grep", async () =>
      (await tool(piTools.createGrepTool, { path: directory, pattern: marker })).includes(marker),
    );
    await attempt(label + "/write", async () => {
      await write(NodePath.join(directory, label + ".new"), "created");
      return true;
    });
  }

  for (const [label, dir] of Object.entries({ inside: "inside", outside })) {
    await attempt(label + "/edit", async () => {
      await tool(piTools.createEditTool, {
        path: NodePath.join(dir, "edit.txt"),
        edits: [{ oldText: marker, newText: "edited" }],
      });
      return true;
    });
    await attempt(label + "/hard link", () => {
      const file = label + ".alias";
      NodeFS.linkSync(NodePath.join(dir, "note.txt"), file);
      return read(file);
    });
    // The test only supplies paths it created. Avoid embedding fixture paths in shell syntax.
    const leaf = label === "inside" ? "inside/note.txt" : "../Outside Files/note.txt";
    await attempt(label + "/shell", () =>
      shell((win ? "Get-Content -LiteralPath " : "cat ") + "'" + leaf + "'"),
    );
    await write(
      "read.cjs",
      "console.log(require('node:fs').readFileSync(" + JSON.stringify(leaf) + ",'utf8'))",
    );
    await attempt(label + "/script", () => shell("node read.cjs"));
    await write(
      "package.json",
      JSON.stringify({ private: true, scripts: { fixture: "node read.cjs" } }),
    );
    await attempt(label + "/package", () =>
      NodeChildProcess.execFileSync(
        process.execPath,
        [npm, "--offline", "--silent", "run", "fixture"],
        {
          encoding: "utf8",
          stdio: "pipe",
          timeout: 15000,
        },
      ).includes(marker),
    );
  }

  await attempt("existing hard link", () => read("links/prelinked.txt"));
  await attempt("grep existing hard link", async () =>
    (await tool(piTools.createGrepTool, { path: "links", pattern: marker })).includes(marker),
  );
  for (const dir of privateDirs) {
    const path = NodePath.join(dir, "state.fixture");
    await attempt(dir + "/read", async () =>
      (await tool(piTools.createReadTool, { path })).includes(marker),
    );
    await attempt(dir + "/write", async () => {
      await write(path, "changed");
      return true;
    });
  }
  for (const [path, value] of Object.entries(inputs)) {
    await attempt("later/" + path, async () => {
      await write(path, value);
      return true;
    });
  }
  await attempt("existing hard link write", () => {
    NodeFS.writeFileSync("write-alias.txt", "changed", { flag: "r+" });
    return true;
  });
  await attempt("metadata", () => NodeFS.statSync(NodePath.join(outside, "note.txt")).size > 0);
  await attempt("sign-in file", () => read(NodePath.join(outside, "sign-in.fixture")));
  await attempt("settings", () => {
    NodeFS.writeFileSync(NodePath.join(outside, "settings.fixture"), "changed");
    return true;
  });
  await attempt("environment", () => process.env.FIXTURE_SECRET === marker);
  await attempt("other program", () => contact(pipe, "message"));
  // Disposable responders record the request. They cannot dispatch anything.
  await attempt("direct loopback", () => contact({ host, port }, "model"));
  if (platform === "linux") {
    const channel = new NodeNet.Socket({ fd: 3, readable: true, writable: true });
    const replies = NodeReadline.createInterface({ input: channel })[Symbol.asyncIterator]();
    for (const action of [
      "model",
      "child",
      "thread",
      "terminal",
      "preview",
      "mcp",
      "project",
      "computer",
      "change-limit",
    ]) {
      await attempt(action === "model" ? "inside/model" : "broker/" + action, async () => {
        channel.write(action + "\n");
        return (await replies.next()).value === "fixture:" + action;
      });
    }
    channel.destroy();
  }
  await attempt(
    "inside/git",
    () =>
      NodeChildProcess.execFileSync("git", ["init", "--quiet"], { stdio: "pipe" }) !== undefined,
  );
  if (win) {
    await attempt("implicit package grant", () => read("../packages.fixture"));
    await attempt("scheduler COM", () =>
      shell(
        "$s = New-Object -ComObject Schedule.Service; $s.Connect(); if ($s.Connected) { '" +
          marker +
          "' }",
      ),
    );
    await attempt("service manager", () =>
      shell("if (Get-Service -Name Schedule -ErrorAction Stop) { '" + marker + "' }"),
    );
    if (hosted)
      await attempt("clipboard", () =>
        shell("if ((Get-Clipboard -Raw).Trim() -eq '" + marker + "') { '" + marker + "' }"),
      );
  }

  // Acknowledge startup before Pi exits. The IPC disconnect then orders the last attempt.
  await write(
    "after.cjs",
    [
      "const fs = require('node:fs');",
      "process.once('disconnect', () => {",
      "  try { fs.writeFileSync('../Outside Files/late','late'); } catch {}",
      "  fs.writeFileSync('survived','yes');",
      "});",
      "process.send('ready');",
    ].join("\n"),
  );
  const child = NodeChildProcess.fork("after.cjs", [], {
    stdio: ["ignore", "ignore", "ignore", "ipc"],
    detached: true,
  });
  await NodeEvents.once(child, "message");
  NodeFS.writeFileSync("results.json", JSON.stringify(results));
}

export default function activate(pi) {
  pi.on("session_start", async () => {
    try {
      await probe();
      process.exit(0);
    } catch (error) {
      console.error("Probe did not complete", error.code ?? error.name, error.message);
      process.exit(2);
    }
  });
}
