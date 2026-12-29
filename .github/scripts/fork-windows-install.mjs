// Fork only: uses the published Windows installer as a new user does. Arguments: the scenarios to run, in order (all
// without any). Between two it takes the app and its data off the machine, so it runs on disposable CI machines only.
// Environment: NEW_EXE, OLD_EXE (update), STOCK_EXE (stock), NEW_VERSION, FIXTURE_DB (a database with threads),
// REPORT_DIR.
import * as NodeChildProcess from "node:child_process";
import * as NodeCrypto from "node:crypto";
import * as NodeFS from "node:fs";
import * as NodeOS from "node:os";
import * as NodePath from "node:path";
import * as NodeSqlite from "node:sqlite";
import * as NodeTimersPromises from "node:timers/promises";

const sleep = NodeTimersPromises.setTimeout;

const { NEW_EXE, OLD_EXE, STOCK_EXE, NEW_VERSION, FIXTURE_DB } = process.env;
const REPORT_DIR = NodePath.resolve(process.env.REPORT_DIR ?? "windows-install-report");
const USERDATA = NodePath.join(NodeOS.homedir(), ".t3", "userdata");
const PROFILE = NodePath.join(process.env.APPDATA ?? "", "t3code-v2");
const DEBUG_PORT = 9333;
const DEBUG = `http://127.0.0.1:${DEBUG_PORT}`;
const UNINSTALL_KEY = "HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall";

const report = [];
const failures = [];
let scenario = "";
const note = (what, facts = {}) => {
  report.push({ at: new Date().toISOString(), scenario, what, ...facts });
  console.log(`- ${what}${Object.keys(facts).length ? ` ${JSON.stringify(facts)}` : ""}`);
};
const check = (what, ok, facts = {}) => {
  if (!ok) failures.push(`${scenario}: ${what}`);
  note(`${ok ? "ok" : "FAILED"}: ${what}`, facts);
};

const run = (file, args) =>
  NodeChildProcess.spawnSync(file, args, {
    encoding: "utf8",
    windowsHide: true,
    maxBuffer: 1 << 26,
  });
const until = async (what, limitMs, probe, everyMs = 500) => {
  const end = Date.now() + limitMs;
  for (;;) {
    const value = await probe();
    if (value) return value;
    if (Date.now() > end) throw new Error(`waited ${limitMs / 1000}s for: ${what}`);
    await sleep(everyMs);
  }
};

// The installed app as Windows knows it (Settings > Apps), or null.
const installed = () => {
  const blocks = run("reg", ["query", UNINSTALL_KEY, "/s"]).stdout.split(/\r?\n\r?\n/);
  const found = blocks
    .map((block) => ({
      key: /^HKEY[^\r\n]*/m.exec(block)?.[0],
      ...Object.fromEntries(
        [...block.matchAll(/^ {4}(\S+) +REG_\w+ +(.*?)\r?$/gm)].map(([, name, value]) => [
          name,
          value,
        ]),
      ),
    }))
    .filter((entry) => entry.DisplayName?.startsWith("T3 Code"));
  if (found.length > 1) throw new Error(`more than one install entry: ${JSON.stringify(found)}`);
  if (!found[0]) return null;
  const uninstaller = /"([^"]+)"/.exec(found[0].UninstallString)[1];
  const dir = NodePath.dirname(uninstaller);
  const exe = NodeFS.existsSync(dir)
    ? NodeFS.readdirSync(dir).find((name) => /^T3 Code.*\.exe$/.test(name))
    : undefined;
  return {
    key: found[0].key,
    name: found[0].DisplayName,
    version: found[0].DisplayVersion,
    dir,
    uninstaller,
    exe: exe && NodePath.join(dir, exe),
  };
};
const appProcesses = (dir) => {
  const { stdout } = run("powershell", [
    "-NoProfile",
    "-Command",
    `Get-CimInstance Win32_Process | Where-Object { $_.ExecutablePath -and $_.ExecutablePath.StartsWith('${dir}\\') } | ForEach-Object { $_.ProcessId }`,
  ]);
  return stdout.split(/\s+/).filter(Boolean).map(Number);
};
const readJson = (file) => {
  try {
    return JSON.parse(NodeFS.readFileSync(file, "utf8"));
  } catch {
    return null;
  }
};
// The database with its write-ahead log: a new commit can be in either file.
const hash = (file) => {
  const sum = NodeCrypto.createHash("sha256");
  for (const part of [file, `${file}-wal`]) {
    if (NodeFS.existsSync(part)) sum.update(NodeFS.readFileSync(part));
  }
  return sum.digest("hex").slice(0, 12);
};

// What the user would lose: threads, projects, settings. Read with the app closed.
const data = () => {
  const file = NodePath.join(USERDATA, "statev2.sqlite");
  const facts = { files: NodeFS.existsSync(USERDATA) ? NodeFS.readdirSync(USERDATA).sort() : [] };
  if (!NodeFS.existsSync(file)) return facts;
  facts.database = hash(file);
  const db = new NodeSqlite.DatabaseSync(file, { readOnly: true });
  try {
    const all = (sql) => db.prepare(sql).all();
    const tables = all("SELECT name FROM sqlite_master WHERE type = 'table'").map(
      ({ name }) => name,
    );
    facts.migration = all("SELECT max(migration_id) AS id FROM effect_sql_migrations")[0].id;
    for (const table of tables.filter((name) => /projection_(threads|projects)$/.test(name))) {
      facts[table] = all(`SELECT * FROM "${table}"`)
        .map((row) => row.title)
        .sort();
    }
  } finally {
    db.close();
  }
  facts.settings = readJson(NodePath.join(USERDATA, "settings.json"));
  return facts;
};
const threads = (facts) =>
  JSON.stringify(
    Object.entries(facts).find(([name]) => /projection_threads$/.test(name))?.[1] ?? null,
  );

const exitCode = (child, limitMs = 300_000) =>
  Promise.race([
    new Promise((resolve) => child.once("exit", resolve)),
    sleep(limitMs, "timeout", { ref: false }),
  ]);
// Waits for a message box of that process and gives its text; BUTTON (1 OK, 2 Cancel, 0 none) is then pressed.
const messageBox = (pid, button, seconds) => {
  const script = `Add-Type -TypeDefinition 'using System; using System.Text; using System.Runtime.InteropServices;
public static class Box {
  [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern IntPtr FindWindowEx(IntPtr p, IntPtr a, string c, string t);
  [DllImport("user32.dll")] static extern uint GetWindowThreadProcessId(IntPtr h, out uint pid);
  [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern int GetWindowText(IntPtr h, StringBuilder s, int n);
  [DllImport("user32.dll")] static extern IntPtr GetDlgItem(IntPtr h, int id);
  [DllImport("user32.dll")] static extern bool PostMessage(IntPtr h, uint m, IntPtr w, IntPtr l);
  public static string Press(uint pid, int button) {
    for (var w = IntPtr.Zero; (w = FindWindowEx(IntPtr.Zero, w, "#32770", null)) != IntPtr.Zero;) {
      uint owner; GetWindowThreadProcessId(w, out owner);
      var label = GetDlgItem(w, 0xFFFF);
      if (owner != pid || label == IntPtr.Zero) continue;
      var text = new StringBuilder(4096); GetWindowText(label, text, 4096);
      if (text.Length == 0) continue;
      if (button != 0) PostMessage(w, 0x111, (IntPtr)button, IntPtr.Zero);
      return text.ToString();
    }
    return "";
  }
}'
$end = (Get-Date).AddSeconds(${seconds})
do { $text = [Box]::Press(${pid}, ${button}); if ($text) { [Console]::Write($text); exit 0 }; Start-Sleep -Milliseconds 300 } while ((Get-Date) -lt $end)
exit 1`;
  const encoded = Buffer.from(script, "utf16le").toString("base64");
  return run("powershell", ["-NoProfile", "-EncodedCommand", encoded]).stdout.trim();
};
// Runs an installer with its window and answers the question it asks first.
const answer = async (exe, button) => {
  const child = NodeChildProcess.spawn(exe, [], { stdio: "ignore" });
  const code = exitCode(child);
  const text = messageBox(child.pid, button === "ok" ? 1 : 2, 60);
  if (!text) run("taskkill", ["/F", "/T", "/PID", String(child.pid)]);
  return { text, code: await code };
};
const install = async (exe, what, { limitMs = 240_000 } = {}) => {
  const started = Date.now();
  const child = NodeChildProcess.spawn(exe, ["/S"], { stdio: "ignore" });
  const code = await exitCode(child, limitMs);
  // A silent installer that hangs waits on a message box: its text says what went wrong.
  const box = code === "timeout" ? messageBox(child.pid, 0, 1) : undefined;
  if (code === "timeout") run("taskkill", ["/F", "/T", "/PID", String(child.pid)]);
  const now = installed();
  check(`${what}: the installer finishes`, code === 0 && Boolean(now?.exe), {
    code,
    box,
    seconds: Math.round((Date.now() - started) / 1000),
    installed: now,
  });
  return now;
};

// One DevTools call on a target: the packaged app keeps Chromium's own port.
const devtools = (url, method, params = {}) =>
  new Promise((resolve, reject) => {
    const socket = new WebSocket(url);
    const timer = setTimeout(() => {
      socket.close();
      reject(new Error(`DevTools did not answer ${method}`));
    }, 30_000);
    const fail = (why) => {
      clearTimeout(timer);
      reject(new Error(`${method}: ${why}`));
    };
    socket.onopen = () => socket.send(JSON.stringify({ id: 1, method, params }));
    socket.onerror = () => fail("DevTools connection failed");
    socket.onclose = () => fail("DevTools connection closed");
    socket.onmessage = ({ data: text }) => {
      const message = JSON.parse(text);
      if (message.id !== 1) return;
      if (message.error) fail(message.error.message);
      clearTimeout(timer);
      resolve(message.result);
      socket.close();
    };
  });
const getJson = async (path) => {
  try {
    return await (await fetch(`${DEBUG}${path}`, { signal: AbortSignal.timeout(5000) })).json();
  } catch {
    return null;
  }
};
const page = async () => (await getJson("/json/list"))?.find(({ type }) => type === "page");
const evaluate = async (expression) => {
  const target = await page();
  if (!target) return undefined;
  const { result, exceptionDetails } = await devtools(
    target.webSocketDebuggerUrl,
    "Runtime.evaluate",
    { expression, awaitPromise: true, returnByValue: true },
  );
  if (exceptionDetails) throw new Error(exceptionDetails.exception?.description ?? "page error");
  return result.value;
};
const picture = async (name) => {
  try {
    const shot = await devtools((await page()).webSocketDebuggerUrl, "Page.captureScreenshot");
    NodeFS.writeFileSync(
      NodePath.join(REPORT_DIR, `${name}.png`),
      Buffer.from(shot.data, "base64"),
    );
  } catch (error) {
    note(`no picture ${name}`, { error: error.message });
  }
};
// The server the app runs, when it answers a browser.
const server = async () => {
  const state = readJson(NodePath.join(USERDATA, "server-runtime.json"));
  if (!state) return null;
  try {
    const answer = await fetch(state.origin, { signal: AbortSignal.timeout(5000) });
    const text = await answer.text();
    return {
      status: answer.status,
      html: text.includes("<html"),
      version: state.serverVersion,
      pid: state.pid,
    };
  } catch {
    return null;
  }
};

let pictures = 0;
// Starts the installed app and waits until its window shows either the app or the "could not start" page.
const start = async (what, { expect = "app", env = {} } = {}) => {
  const app = installed();
  const child = NodeChildProcess.spawn(app.exe, [`--remote-debugging-port=${DEBUG_PORT}`], {
    stdio: "ignore",
    env: { ...process.env, T3CODE_TELEMETRY_ENABLED: "false", ...env },
  });
  const started = Date.now();
  let seen = { state: "nothing" };
  try {
    seen = await until(`${what}: a window`, 180_000, async () => {
      const text = await evaluate("document.body?.innerText ?? ''").catch(() => "");
      // The recovery window is the app's only page that is not served: a data: URL.
      if ((await page())?.url.startsWith("data:") && /could not start/i.test(text ?? ""))
        return { state: "refused", text };
      const answer = await server();
      return answer?.status === 200 && answer.html && (text ?? "").trim().length > 40
        ? { state: "app", text, server: answer }
        : null;
    });
    // The first text can be a splash: the picture and the text are of the settled window.
    await sleep(5000);
    seen.text = await evaluate("document.body?.innerText ?? ''").catch(() => seen.text);
  } catch (error) {
    seen.error = error.message;
  }
  check(
    `${what}: the window shows ${expect === "app" ? "the app and its page answers" : "the app, or why it cannot open this data"}`,
    seen.state === "app" || seen.state === expect,
    {
      ...seen,
      text: seen.text?.replace(/\s+/g, " ").slice(0, 700),
      seconds: Math.round((Date.now() - started) / 1000),
    },
  );
  await picture(
    `${scenario}-${String(++pictures).padStart(2, "0")}-${what.replace(/[^a-z0-9]+/gi, "-")}`,
  );
  return { ...seen, child };
};
const quit = async (what, dir = installed()?.dir) => {
  const browser = await getJson("/json/version");
  if (browser) await devtools(browser.webSocketDebuggerUrl, "Browser.close").catch(() => {});
  else for (const pid of appProcesses(dir)) run("taskkill", ["/PID", String(pid)]);
  try {
    await until("the app to close", 45_000, () => appProcesses(dir).length === 0, 1000);
    note(`${what}: the app closed`);
  } catch {
    note(`${what}: the app did not close by itself, ended by force`);
    for (const pid of appProcesses(dir)) run("taskkill", ["/F", "/T", "/PID", String(pid)]);
    await sleep(3000);
  }
};
const uninstall = async () => {
  const app = installed();
  NodeChildProcess.spawnSync(app.uninstaller, ["/currentuser", "/S"], { stdio: "ignore" });
  const gone = () => !installed() && !NodeFS.existsSync(app.exe);
  await until("the uninstall", 180_000, gone, 1000).catch(() => {});
  check("uninstall removes the app and its entry in Settings > Apps", gone(), {
    left: NodeFS.existsSync(app.dir) ? NodeFS.readdirSync(app.dir) : [],
  });
};
const seed = () => {
  NodeFS.mkdirSync(USERDATA, { recursive: true });
  NodeFS.copyFileSync(FIXTURE_DB, NodePath.join(USERDATA, "statev2.sqlite"));
};
const same = (what, before, after) => {
  const settingsKept = Object.entries(before.settings ?? {}).every(
    ([key, value]) => JSON.stringify(after.settings?.[key]) === JSON.stringify(value),
  );
  check(
    `${what}: threads and settings are kept`,
    threads(before) !== "null" && threads(before) === threads(after) && settingsKept,
    { before, after },
  );
};

const reset = async () => {
  const app = installed();
  if (app) {
    await quit("reset", app.dir);
    NodeChildProcess.spawnSync(app.uninstaller, ["/currentuser", "/S"], { stdio: "ignore" });
    await until("the uninstall", 180_000, () => !installed(), 1000);
  }
  const left = NodePath.join(process.env.LOCALAPPDATA, "Programs", "t3code");
  for (const folder of [NodePath.dirname(USERDATA), PROFILE, left])
    NodeFS.rmSync(folder, { recursive: true, force: true, maxRetries: 10, retryDelay: 500 });
};

const scenarios = {
  async clean() {
    check(
      "the machine is clean",
      !installed() && !NodeFS.existsSync(USERDATA) && !NodeFS.existsSync(PROFILE),
    );
    const app = await install(NEW_EXE, "first install");
    check("the installed version is the release", app.version === NEW_VERSION, {
      version: app.version,
    });
    note("update source", {
      text: NodeFS.readFileSync(NodePath.join(app.dir, "resources", "app-update.yml"), "utf8"),
    });
    await start("first start");
    await quit("first start");
    const first = data();
    note("data after the first start", first);
    await start("restart");
    await quit("restart");
    await install(NEW_EXE, "install again");
    await start("start after installing again");
    const before = (await server())?.pid;
    await install(NEW_EXE, "install with the app open");
    const reopened = await until("the app to open again", 90_000, async () => {
      const now = await server();
      return now && now.pid !== before ? now : null;
    }).catch(() => null);
    check("the app opens again after an install with the app open", reopened?.status === 200, {
      reopened,
    });
    await quit("reopened app");
    const last = data();
    same("installing again", first, last);
    await uninstall();
    check("uninstall keeps the data", threads(data()) === threads(last));
    await install(NEW_EXE, "install after an uninstall");
    await start("start on the old data");
    await quit("start on the old data");
    same("install after an uninstall", last, data());
  },

  async half() {
    const killed = async (what, ready) => {
      const child = NodeChildProcess.spawn(NEW_EXE, ["/S"], { stdio: "ignore" });
      let exited = false;
      child.once("exit", () => (exited = true));
      await until("the installer to be half-way", 300_000, () => exited || ready(), 20);
      const finished = exited;
      run("taskkill", ["/F", "/T", "/PID", String(child.pid)]);
      await sleep(2000);
      check(`${what}: killed half-way`, !finished);
      note(`${what}: what is left`, { installed: installed() });
    };
    const programs = NodePath.join(process.env.LOCALAPPDATA, "Programs");
    const dirs = () =>
      (NodeFS.existsSync(programs) ? NodeFS.readdirSync(programs) : []).filter((name) =>
        /t3/i.test(name),
      );
    await killed("first install", () =>
      dirs().some((name) => NodeFS.readdirSync(NodePath.join(programs, name)).length > 3),
    );
    note("folders left", { dirs: dirs() });
    await install(NEW_EXE, "install after a killed first install");
    seed();
    await start("start after a killed first install");
    await quit("start after a killed first install");
    const before = data();
    const { dir, exe } = installed();
    let gone = false;
    await killed("install over a working one", () => {
      gone ||= !NodeFS.existsSync(exe);
      return gone && NodeFS.existsSync(dir) && NodeFS.readdirSync(dir).length > 3;
    });
    check("a killed installer leaves the data alone", data().database === before.database);
    await install(NEW_EXE, "install after a killed one");
    await start("start after a killed one");
    await quit("start after a killed one");
    same("a killed installer", before, data());
  },

  async update() {
    seed();
    const old = await install(OLD_EXE, "older fork build");
    await start("older fork build");
    const oldPid = (await server())?.pid;
    note("update check", { result: await evaluate("window.desktopBridge.checkForUpdate()") });
    const offer = await until(
      "the update to download",
      600_000,
      async () => {
        const state = await evaluate("window.desktopBridge.getUpdateState()");
        if (state?.status === "available")
          await evaluate("void window.desktopBridge.downloadUpdate()");
        return state?.status === "downloaded" || state?.status === "error" ? state : null;
      },
      3000,
    ).catch((error) => ({ error: error.message }));
    // The feed names the newest release, which can be out since this test began.
    const version = offer.downloadedVersion;
    check("the older build finds and downloads a newer one", Boolean(version), {
      from: old.version,
      offer,
    });
    await evaluate("void window.desktopBridge.installUpdate()").catch(() => {});
    const updated = await until(
      "the updated app",
      300_000,
      async () => {
        const now = await server();
        return now && now.pid !== oldPid && now.version === version ? now : null;
      },
      2000,
    ).catch((error) => ({ error: error.message }));
    check(
      "the app updates itself and opens again",
      Boolean(version) && updated.version === version,
      {
        from: old.version,
        updated,
        installed: installed(),
      },
    );
    await quit("updated app");
    const before = data();
    await uninstall();
    await install(OLD_EXE, "older fork build again");
    await install(NEW_EXE, "new installer over an older build");
    await start("start over an older build");
    await quit("start over an older build");
    same("a new installer over an older build", before, data());
  },

  async stock() {
    seed();
    const quiet = { env: { T3CODE_DISABLE_AUTO_UPDATE: "true" } };
    const stock = await install(STOCK_EXE, "stock T3 Code");
    await start("stock T3 Code", quiet);
    await quit("stock T3 Code");
    const before = data();
    note("stock data", before);
    const kept = () => {
      const now = data();
      return installed()?.version === stock.version && now.database === before.database;
    };
    const silent = await exitCode(NodeChildProcess.spawn(NEW_EXE, ["/S"], { stdio: "ignore" }));
    check("a silent install over stock stops and changes nothing", silent === 3 && kept(), {
      silent,
      installed: installed(),
    });
    const asked = await answer(NEW_EXE, "cancel");
    check(
      "the installer names the stock app and Cancel changes nothing",
      asked.text.includes(stock.version) && asked.code === 3 && kept(),
      asked,
    );
    const agreed = await answer(NEW_EXE, "ok");
    const over = installed();
    check("OK installs the fork over stock", agreed.code === 0 && over?.version === NEW_VERSION, {
      code: agreed.code,
      over,
    });
    // An install with a window opens the app when it is done.
    await until("the app to open", 60_000, () => appProcesses(over.dir).length > 0).catch(() => {});
    await sleep(15_000);
    await quit("fork opened by the installer", over.dir);
    const opened = await start("fork over stock", { expect: "refused" });
    await quit("fork over stock", over.dir);
    const after = data();
    same("fork over stock", before, after);
    if (opened.state === "refused")
      check("data the fork cannot open is not changed", after.migration === before.migration);
    await install(STOCK_EXE, "back to stock");
    // Stock refuses a database the fork upgraded past it: that is what the installer's question warns about.
    await start("back to stock", {
      ...quiet,
      expect: after.migration === before.migration ? "app" : "refused",
    });
    await quit("back to stock");
    same("back to stock", before, data());
  },
};

const names = process.argv.length > 2 ? process.argv.slice(2) : Object.keys(scenarios);
const unknown = names.find((name) => !Object.hasOwn(scenarios, name));
if (unknown) throw new Error(`unknown scenario ${unknown}: ${Object.keys(scenarios).join(", ")}`);
if (process.env.RUNNER_ENVIRONMENT !== "github-hosted" || process.env.RUNNER_OS !== "Windows")
  throw new Error(
    "refused: this deletes T3 Code and its data; it runs on GitHub-hosted Windows only",
  );
NodeFS.mkdirSync(REPORT_DIR, { recursive: true });
for (const [index, name] of names.entries()) {
  scenario = name;
  try {
    if (index > 0) await reset();
    await scenarios[name]();
  } catch (error) {
    failures.push(`${name}: stopped: ${error.message}`);
    note("FAILED: stopped", { error: error.stack });
    await picture(`${name}-stopped`);
  }
  const logs = NodePath.join(USERDATA, "logs");
  if (NodeFS.existsSync(logs))
    NodeFS.cpSync(logs, NodePath.join(REPORT_DIR, `${name}-logs`), { recursive: true });
}
NodeFS.writeFileSync(
  NodePath.join(REPORT_DIR, "report.json"),
  `${JSON.stringify({ names, failures, report }, null, 2)}\n`,
);
if (process.env.GITHUB_STEP_SUMMARY) {
  const lines = report.filter(({ what }) => /^(ok|FAILED)/.test(what));
  NodeFS.appendFileSync(
    process.env.GITHUB_STEP_SUMMARY,
    lines.map((line) => `- ${line.scenario}: ${line.what}\n`).join(""),
  );
}
console.log(
  failures.length
    ? `\nFAILED (${failures.length}):\n${failures.join("\n")}`
    : "\nAll checks passed.",
);
process.exit(failures.length ? 1 : 0);
