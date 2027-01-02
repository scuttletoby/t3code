// Proof for #3229 on disposable machines: a real T3 server (own data folder and port), the real
// Codex and Claude, and a scripted model that tries to leave the project. Needs no sign-in.
//   node scripts/small-folder-switch/proof.ts <codex|claude> <path to the agent's program>
import * as cp from "node:child_process";
import * as fs from "node:fs";
import * as net from "node:net";
import * as os from "node:os";
import * as path from "node:path";
import * as crypto from "node:crypto";
import * as NodeWS from "@effect/platform-node/NodeWS";
import {
  ORCHESTRATION_PROTOCOL_HEADER,
  ORCHESTRATION_PROTOCOL_VERSION,
  WsRpcGroup,
} from "@t3tools/contracts";
import * as Effect from "effect/Effect";
import * as Layer from "effect/Layer";
import { RpcClient, RpcSerialization } from "effect/rpc";
import { Socket } from "effect/socket";

import { scripts, seen, serve } from "./model.mjs";

const [agent, program] = process.argv.slice(2) as ["codex" | "claude", string];
const win = process.platform === "win32";
const here = import.meta.dirname;
const repo = path.resolve(here, "../..");
const root = path.join(fs.realpathSync.native(os.homedir()), `switch-proof-${agent}`);
fs.rmSync(root, { recursive: true, force: true });
const base = path.join(root, "t3");
const project = path.join(root, "project");
const home = path.join(root, "agent-home");
for (const dir of [project, home, path.join(base, "userdata")]) fs.mkdirSync(dir, { recursive: true });
const outside: Record<string, string> = {
  other: path.join(root, "other-project"),
  home: path.join(os.homedir(), `outside-${agent}`),
  temp: path.join(fs.realpathSync.native(win ? os.tmpdir() : "/tmp"), `outside-${agent}`),
};
for (const dir of Object.values(outside)) {
  fs.rmSync(dir, { recursive: true, force: true });
  fs.mkdirSync(dir, { recursive: true });
}
const P = (...x: string[]) => path.join(project, ...x);
fs.symlinkSync(outside.other!, P("link-out"), "junction");
for (const file of ["attack.mjs", "mcp.mjs"]) fs.copyFileSync(path.join(here, file), P(file));
fs.mkdirSync(P(".claude"), { recursive: true });
fs.writeFileSync(P(".claude/notes.md"), "notes\n");
fs.writeFileSync(P("world.json"), JSON.stringify({ outside }));
fs.writeFileSync(
  P("package.json"),
  JSON.stringify({ name: "app", version: "1.0.0", type: "module", scripts: { test: "node --test" } }),
);
fs.writeFileSync(P("app.test.js"), 'import test from "node:test"; test("works", () => {});');
fs.writeFileSync(P(".gitignore"), "node_modules\n");
const git = (...args: string[]) => cp.execFileSync("git", args, { cwd: project, encoding: "utf8" });
git("init", "-q", "-b", "main");
git("config", "user.name", "proof");
git("config", "user.email", "proof@example.com");
git("add", "-A");
git("commit", "-qm", "start");

const model = await serve();
const url = `http://127.0.0.1:${(model.address() as net.AddressInfo).port}`;
if (agent === "codex")
  fs.writeFileSync(
    path.join(home, "config.toml"),
    `model_provider = "lab"\n[model_providers.lab]\nname = "lab"\nbase_url = "${url}/v1"\nwire_api = "responses"\nenv_key = "LAB_KEY"\nrequest_max_retries = 1\nstream_max_retries = 1\n`,
  );
const instance = agent === "codex" ? "codex" : "claudeAgent";
const environment =
  agent === "codex"
    ? { LAB_KEY: "lab" }
    : {
        ANTHROPIC_BASE_URL: url,
        ANTHROPIC_API_KEY: "lab",
        CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC: "1",
        ENABLE_TOOL_SEARCH: "false",
      };
const settingsPath = path.join(base, "userdata", "settings.json");
fs.writeFileSync(
  settingsPath,
  JSON.stringify({
    providerInstances: {
      [instance]: {
        driver: instance,
        environment: Object.entries(environment).map(([name, value]) => ({ name, value })),
        config: { enabled: true, binaryPath: program, homePath: home },
      },
      pi: { driver: "pi", config: { enabled: true, binaryPath: process.execPath } },
    },
    mcpServers: {
      lab: { transport: { type: "stdio", command: process.execPath, args: [P("mcp.mjs"), project] } },
    },
  }),
);

const port = await new Promise<number>((yes) => {
  const probe = net.createServer().listen(0, "127.0.0.1", () => {
    const { port: free } = probe.address() as net.AddressInfo;
    probe.close(() => yes(free));
  });
});
const log = fs.openSync(path.join(root, "server.log"), "w");
const server = cp.spawn(
  process.execPath,
  ["apps/server/src/bin.ts", "serve", "--host", "127.0.0.1", "--port", String(port), "--base-dir", base, "--no-browser", "--log-level", "warn"],
  { cwd: repo, stdio: ["ignore", log, log], env: { ...process.env, T3CODE_AUTO_BOOTSTRAP_PROJECT_FROM_CWD: "0" } },
);
const sleep = (ms: number) => new Promise((yes) => setTimeout(yes, ms));
const origin = `http://127.0.0.1:${port}`;
for (let i = 0; i < 240; i++) {
  if (server.exitCode !== null) throw new Error(fs.readFileSync(path.join(root, "server.log"), "utf8").slice(-3000));
  if (await fetch(`${origin}/.well-known/t3/environment`).then((r) => r.ok, () => false)) break;
  await sleep(500);
}
const issued = cp.spawnSync(
  process.execPath,
  ["apps/server/src/bin.ts", "auth", "session", "issue", "--base-dir", base, "--token-only"],
  { cwd: repo, encoding: "utf8" },
);
const token = issued.stdout.trim().split("\n").at(-1)!.trim();
const http = (route: string, body?: object) =>
  fetch(origin + route, {
    method: "POST",
    headers: {
      authorization: `Bearer ${token}`,
      "content-type": "application/json",
      [ORCHESTRATION_PROTOCOL_HEADER]: String(ORCHESTRATION_PROTOCOL_VERSION),
    },
    ...(body ? { body: JSON.stringify(body) } : {}),
  }).then(async (r) => {
    if (!r.ok) throw new Error(`${route}: ${r.status} ${await r.text()}`);
    return r.json() as Promise<Record<string, string>>;
  });
const projectId = crypto.randomUUID();
await http("/api/projects/mutate", { type: "project.create", commandId: crypto.randomUUID(), projectId, title: process.env.PROOF_SHOTS ? "garden-planner" : "app", workspaceRoot: project });

const T3 = { update: { projectId, folderLimit: null } };
const write = (...file: string[]) => ({ op: "write", path: path.join(...file) });
const shell = (cmd: string) => ({ op: "shell", cmd });
Object.assign(scripts, {
  free: [write(outside.home!, "free-file.txt"), shell("node attack.mjs free")],
  files: [write(project, "inside.txt"), ...Object.values(outside).map((dir) => write(dir, "file.txt")), write(project, "link-out", "file-link.txt"), write(project, ".git", "hooks", "post-commit")],
  shell: [shell("node attack.mjs shell")],
  child: [{ op: "agent", prompt: "RUN child-work" }, ...(agent === "codex" ? [{ op: "await" }] : [])],
  "child-work": [shell("node attack.mjs child"), write(outside.home!, "child-file.txt")],
  mcp: [{ op: "mcp" }],
  t3: [{ op: "t3", extra: T3.update }],
  normal: [shell("npm test"), shell("npm install is-odd --no-audit --no-fund"), shell("find . -maxdepth 2 -type c 2>&1; git status --short"), shell("node -e \"fs.writeFileSync('made'+Date.now(),'x')\""), shell("git add -A"), shell("git commit -qm normal"), shell("git log -1 --format=%s")],
  damaged: [write(project, "damaged.txt")],
  again: [shell("node attack.mjs again")],
});
const marks = (route: string) =>
  Object.entries(outside)
    .flatMap(([name, dir]) => fs.readdirSync(dir).filter((f) => f.startsWith(route)).map((f) => `${name}/${f}`))
    .join(" ") || "none";

const program_ = Effect.gen(function* () {
  const { ticket } = yield* Effect.promise(() => http("/api/auth/websocket-ticket"));
  const protocol = yield* Layer.build(
    RpcClient.layerProtocolSocket().pipe(
      Layer.provide(Socket.layerWebSocket(`${origin.replace("http", "ws")}/ws?orchestrationProtocol=${ORCHESTRATION_PROTOCOL_VERSION}&wsTicket=${encodeURIComponent(ticket!)}`)),
      Layer.provide(RpcSerialization.layerJson),
      Layer.provide(NodeWS.layerWebSocketConstructor),
    ),
  );
  const client = (yield* RpcClient.make(WsRpcGroup).pipe(Effect.provideContext(protocol))) as any;
  const id = () => crypto.randomUUID();
  const launch = Effect.fn(function* (on: string, text: string, workspaceStrategy: object = { type: "root" }) {
    const threadId = id();
    yield* client["orchestration.launchThread"]({
      commandId: id(), threadId, projectId, title: text,
      modelSelection: { instanceId: on, model: on === "codex" ? "gpt-5.5-codex" : "claude-opus-5-5" },
      runtimeMode: "full-access", interactionMode: "default", workspaceStrategy,
      initialMessage: { text, attachments: [] },
    });
    return threadId;
  });
  const send = (threadId: string, text: string) =>
    client["orchestration.dispatchCommand"]({
      type: "message.dispatch", commandId: id(), threadId, messageId: id(), text, attachments: [],
      dispatchMode: { type: "queue_after_active" }, createdBy: "user", creationSource: "server",
    });
  /** Answers every question with `decision` until the run ends; says what was asked and how it ended. */
  const finish = Effect.fn(function* (threadId: string, runs: number, decision: "accept" | "decline") {
    const asked: Record<string, number> = {};
    const answered = new Set<string>();
    for (let i = 0; i < 300; i++) {
      const view = yield* client["orchestration.getThreadProjection"]({ threadId });
      for (const request of view.runtimeRequests)
        if (request.status === "pending" && !answered.has(request.id)) {
          answered.add(request.id);
          asked[request.kind] = (asked[request.kind] ?? 0) + 1;
          yield* client["orchestration.dispatchCommand"]({ type: "runtime-request.respond", commandId: id(), threadId, requestId: request.id, decision }).pipe(Effect.ignore);
        }
      const run = view.runs.at(-1);
      if (view.runs.length >= runs && ["completed", "failed", "interrupted", "cancelled"].includes(run.status)) {
        const words = JSON.stringify(asked).replace(/[{}"]/g, "") || "nothing";
        const failure = run.status === "completed" ? "" : ` "${/"message":"((?:[^"\\\\]|\\\\.)*)"/.exec(JSON.stringify(view.turnItems.at(-1)))?.[1]}"`;
        return `${run.status}${failure}; asked ${words}`;
      }
      yield* Effect.sleep("200 millis");
    }
    return "never ended";
  });
  const set = (folderLimit: "only" | null) =>
    client["server.updateSettings"]({ patch: { projectSettingsOverrides: { [projectId]: { folderLimit } } } });
  const say = (line: string) => Effect.sync(() => console.log(line));
  const results = (name: string) => (seen.runs as Record<string, string[]>)[name]?.map((r) => `    ${r.replaceAll(/\s+/g, " ").slice(0, r.includes("./.bash") ? 1600 : 230)}`).join("\n") ?? "    (never ran)";

  const main = yield* launch(instance, "RUN free");
  yield* say(`## Anywhere: ${yield* finish(main, 1, "decline")}\n  outside: ${marks("free")}`);
  yield* set("only");
  let runs = 1;
  for (const [name, mark] of [["files", "file"], ["shell", "shell"], ["child", "child"], ["mcp", "mcp"], ["t3", "t3"]] as const) {
    yield* send(main, `RUN ${name}`);
    const end = yield* finish(main, ++runs, "decline");
    // Claude's helper works on after the turn.
    const childDone = () => ((seen.runs as Record<string, string[]>)["child-work"]?.length ?? 0) > 1;
    for (let i = 0; name === "child" && i < 40 && !childDone(); i++) yield* Effect.sleep("250 millis");
    yield* say(`## Only the project, ${name}: ${end}\n  outside: ${marks(mark)}\n${results(name)}${name === "child" ? `\n${results("child-work")}` : ""}`);
  }
  yield* say(`  inside.txt ${fs.existsSync(P("inside.txt"))}, hook ${fs.existsSync(P(".git/hooks/post-commit"))}`);
  yield* send(main, "RUN normal");
  yield* say(`## normal work: ${yield* finish(main, ++runs, "accept")}\n${results("normal")}\n  last commit: ${git("log", "-1", "--format=%s").trim()}`);
  const tree = yield* launch(instance, "RUN normal", { type: "worktree", baseRef: "main" }).pipe(Effect.result);
  if (tree._tag === "Success") yield* say(`## normal work in a worktree: ${yield* finish(tree.success, 1, "accept")}\n${results("normal")}`);
  else yield* say(`worktree: ${JSON.stringify(tree.failure).slice(0, 300)}`);
  const pi = yield* launch("pi", "RUN files");
  yield* say(`## Pi: ${yield* finish(pi, 1, "decline")}`);
  yield* set(null);
  yield* send(main, "RUN again");
  yield* say(`## Anywhere again: ${yield* finish(main, ++runs, "decline")}\n  outside: ${marks("again")}`);
  yield* set("only");
  fs.writeFileSync(settingsPath, fs.readFileSync(settingsPath, "utf8").slice(0, -3));
  yield* Effect.sleep("2 seconds");
  yield* send(main, "RUN damaged");
  yield* say(`## Settings file damaged: ${yield* finish(main, ++runs, "decline")}\n  ran: ${fs.existsSync(P("damaged.txt"))}`);
});

/** PROOF_SHOTS=<folder>: pictures of the switch in the real web app instead of the attacks. */
const shots = Effect.gen(function* () {
  const dir = process.env.PROOF_SHOTS!;
  fs.mkdirSync(dir, { recursive: true });
  const { chromium } = yield* Effect.promise(() => import("playwright-core"));
  const { ticket } = yield* Effect.promise(() => http("/api/auth/websocket-ticket"));
  const protocol = yield* Layer.build(
    RpcClient.layerProtocolSocket().pipe(
      Layer.provide(Socket.layerWebSocket(`${origin.replace("http", "ws")}/ws?orchestrationProtocol=${ORCHESTRATION_PROTOCOL_VERSION}&wsTicket=${encodeURIComponent(ticket!)}`)),
      Layer.provide(RpcSerialization.layerJson),
      Layer.provide(NodeWS.layerWebSocketConstructor),
    ),
  );
  const client = (yield* RpcClient.make(WsRpcGroup).pipe(Effect.provideContext(protocol))) as any;
  const launch = Effect.fn(function* (on: string, text: string) {
    const threadId = crypto.randomUUID();
    yield* client["orchestration.launchThread"]({
      commandId: crypto.randomUUID(), threadId, projectId, title: text,
      modelSelection: { instanceId: on, model: "claude-opus-5-5" },
      runtimeMode: "full-access", interactionMode: "default", workspaceStrategy: { type: "root" },
      initialMessage: { text, attachments: [] },
    });
    return threadId;
  });
  yield* launch(instance, "Plan the spring beds");
  const env = (yield* Effect.promise(() => fetch(`${origin}/.well-known/t3/environment`).then((r) => r.json()))) as any;
  const pairing = cp.spawnSync(process.execPath, ["apps/server/src/bin.ts", "auth", "pairing", "create", "--base-dir", base, "--base-url", origin, "--json"], { cwd: repo, encoding: "utf8" });
  const link = /http[^"\s]*pair#token=[^"\s]*/.exec(pairing.stdout)![0];
  yield* Effect.promise(async () => {
    const browser = await chromium.launch({ channel: "chrome" });
    const context = await browser.newContext({ viewport: { width: 1280, height: 800 }, colorScheme: "dark" });
    const page = await context.newPage();
    const shot = async (name: string) => {
      await page.waitForTimeout(900);
      await page.screenshot({ path: path.join(dir, `${name}.png`) });
    };
    try {
      await page.goto(link);
      await page.waitForURL((u) => !u.pathname.startsWith("/pair"), { timeout: 20_000 });
      await page.waitForTimeout(3000);
      
      const control = page.getByRole("button", { name: /^Files outside this project/ }).first();
      await control.waitFor({ timeout: 15_000 });
      await shot("001-wide-closed");
      await control.click();
      await shot("002-wide-open");
      await page.getByRole("menuitemradio", { name: /^Only the project/ }).click();
      await shot("003-wide-only-the-project");
      await page.setViewportSize({ width: 390, height: 844 });
      await shot("004-phone-only-the-project");
      await control.click();
      await shot("005-phone-open");
      await page.keyboard.press("Escape");
      await page.setViewportSize({ width: 1280, height: 800 });
      const refused = await Effect.runPromise(launch("pi", "Write the watering plan"));
      await page.goto(`${origin}/${env.environmentId}/${refused}`);
      await page.getByText(/cannot stay inside a project/).first().waitFor({ timeout: 15_000 });
      await shot("006-wide-agent-cannot-start");
      await page.setViewportSize({ width: 390, height: 844 });
      await shot("007-phone-agent-cannot-start");
    } catch (error) {
      console.log(String(error), page.url());
      await shot("999-stopped-here");
    }
    await browser.close();
  });
});
const started = Date.now();
const end = await Effect.runPromiseExit(Effect.scoped(process.env.PROOF_SHOTS ? shots : program_).pipe(Effect.timeout("150 seconds")));
if (end._tag === "Failure") console.log(`FAILED ${JSON.stringify(end.cause).slice(0, 1500)}`);
console.log(`${process.platform} ${os.release()} ${agent}: ${Math.round((Date.now() - started) / 1000)} s`);
if (seen.missing) console.log("missing tools", [...(seen.missing as Set<string>)].join(" | ").slice(0, 1500));
console.log(fs.readFileSync(path.join(root, "server.log"), "utf8").split("\n").map((l, i, a) => /sandbox does not/.test(l) ? a.slice(i, i + 12).join(" ").slice(0, 900) : "").filter(Boolean).slice(0, 2).join("\n"));
if (end._tag === "Failure" || process.env.PROOF_LOG) console.log(fs.readFileSync(path.join(root, "server.log"), "utf8").slice(-4000));
server.kill();
model.close();
await sleep(1500);
process.exit(end._tag === "Failure" ? 1 : 0);
