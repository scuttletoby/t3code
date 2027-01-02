import * as cp from "node:child_process";
import * as fs from "node:fs";
import * as path from "node:path";
const part = process.argv[2], home = process.env.USERPROFILE, root = "C:\\T3FreeTime\\projects\\" + part;
fs.mkdirSync(root, { recursive: true });
const env = { ...process.env, PATH: [path.dirname(process.execPath), "C:\\Program Files\\Git\\cmd", home + "\\.cargo\\bin", process.env.PATH].join(";") };
// The runner image sets machine-wide folders for some caches; an ordinary computer keeps them in the account's profile.
for (const k of ["npm_config_cache", "NPM_CONFIG_CACHE", "npm_config_prefix", "NPM_CONFIG_PREFIX", "CARGO_HOME", "RUSTUP_HOME", "NUGET_PACKAGES"]) delete env[k];
env.npm_config_cache = home + "\\npm-cache";
console.log("account", process.env.USERNAME, "home", home);
const go = (name, command, cwd = root, test) => {
  const t = performance.now(), r = cp.spawnSync(command, { shell: true, cwd, env, encoding: "utf8", timeout: 200000, maxBuffer: 1e8 });
  const text = (r.stdout + r.stderr).trim(), ok = r.status === 0 && (!test || test.test(text));
  console.log(`| ${name} | ${ok ? "yes" : "NO " + r.status} | ${Math.round(performance.now() - t)} ms | ${text.slice(ok ? -90 : -500).replace(/\s+/g, " ")} |`);
};
if (part === "node") {
  go("git name", "git config --global user.name Free && git config --global user.email free@example.invalid");
  go("git clone over https", "git clone --depth 1 https://github.com/octocat/Hello-World hw");
  go("git commit", "git commit --allow-empty -m test", root + "\\hw");
  go("npm install", "npm init -y && npm install --no-audit --no-fund is-odd left-pad");
  go("pnpm with its shared store", "npx -y pnpm@10 add is-even");
  go("curl.exe", "C:\\Windows\\System32\\curl.exe -sS -o NUL -w %{http_code} https://registry.npmjs.org/is-odd", root, /200/);
  go("PowerShell web call", `powershell -NoProfile -Command "(Invoke-WebRequest -UseBasicParsing https://registry.npmjs.org/is-odd).StatusCode"`, root, /200/);
  go("local web server and client", `node -e "const h=require('http');const s=h.createServer((q,r)=>r.end('hi')).listen(0,()=>h.get({port:s.address().port},r=>{console.log(r.statusCode);process.exit()}))"`, root, /200/);
}
if (part === "dotnet") {
  go("dotnet new", "dotnet new console -o app --no-restore"); go("dotnet add package (NuGet)", "dotnet add package Newtonsoft.Json", root + "\\app"); go("dotnet run", "dotnet run", root + "\\app", /Hello/);
}
if (part === "rust") {
  go("cargo of the person", "where cargo");
  go("own rustup", "curl.exe -sSLo r.exe https://win.rustup.rs/x86_64 && r.exe -y -q --profile minimal");
  go("cargo add + run", "cargo init --name lab && cargo add itoa && cargo run");
}
if (part === "agents") {
  const { serve, scripts } = await import("file:///C:/lab-tools/work/model.mjs");
  await serve(18555);
  const nm = "C:\\lab-tools\\node_modules";
  const exe = (n) => path.join(nm, fs.readdirSync(nm, { recursive: true }).find((f) => path.basename(f) === n && fs.statSync(path.join(nm, f)).size > 1e6));
  const run = (file, args, more) => new Promise((ok) => { const c = cp.spawn(file, args, { cwd: root, env: { ...env, ...more }, stdio: ["ignore", "pipe", "pipe"] }); let t = ""; c.stdout.on("data", (d) => (t += d)); c.stderr.on("data", (d) => (t += d)); c.on("exit", (code) => ok([code, t])); setTimeout(() => c.kill(), 90000); });
  for (const who of ["claude", "codex"]) {
    const w = root.replaceAll("\\", "/") + "/";
    scripts["job-" + who] = [{ op: "write", path: root + `\\${who}-file.txt`, text: "x\n" }, { op: "shell", cmd: `whoami > ${w}${who}-shell.txt` }];
    const state = home + "\\" + who; fs.mkdirSync(state, { recursive: true }); const t = performance.now();
    const [code, text] = who === "claude"
      ? await run(exe("claude.exe"), ["-p", "RUN job-claude", "--dangerously-skip-permissions"], { ANTHROPIC_BASE_URL: "http://127.0.0.1:18555", ANTHROPIC_API_KEY: "lab-key", CLAUDE_CONFIG_DIR: state, CLAUDE_CODE_GIT_BASH_PATH: "C:\\Program Files\\Git\\bin\\bash.exe", CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC: "1" })
      : await run(exe("codex.exe"), ["exec", "--skip-git-repo-check", "--dangerously-bypass-approvals-and-sandbox", "-c", 'model_provider="lab"', "-c", 'model="gpt-5.5-codex"', "-c", 'model_providers.lab={name="lab",base_url="http://127.0.0.1:18555/v1",wire_api="responses",env_key="LAB_KEY"}', "RUN job-codex"], { CODEX_HOME: state, LAB_KEY: "lab-key" });
    const has = (f) => fs.existsSync(root + `\\${who}-${f}.txt`);
    console.log(`| ${who} in Full access | exit ${code} | ${Math.round(performance.now() - t)} ms | file tool ${has("file")}, command ${has("shell") && fs.readFileSync(root + `\\${who}-shell.txt`).toString().replaceAll("\0", "").trim()} | ${has("file") && has("shell") ? "" : text.slice(-700)}`);
  }
  process.exit(0);
}
if (part === "t3") {
  const r = cp.spawnSync("C:\\lab-tools\\t3app\\t3.exe", ["serve", "--host", "127.0.0.1", "--port", "18990", "--base-dir", home + "\\T3"], { encoding: "utf8", timeout: 140000, env, cwd: root });
  console.log((r.stdout + r.stderr).slice(-2500).replace(/[A-Za-z0-9_-]{24,}/g, "***"));
}
