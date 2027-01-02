// Ordinary work as the free-time account, started as a system job. usage: work-free.mjs <tools|agents|signin|t3> [version]
import * as cp from "node:child_process";
import * as fs from "node:fs";
import * as http from "node:http";
import * as os from "node:os";
const part = process.argv[2], home = os.homedir(), root = `${home}/projects/${part}`;
fs.mkdirSync(root, { recursive: true });
const env = { ...process.env, npm_config_prefix: home + "/.npm-own", PATH: `${home}/.npm-own/bin:${process.env.PATH}` };
const secretless = (text) => text.replace(/[A-Z0-9]{4}-[A-Z0-9]{4,6}\b/g, "****-****").replace(/(state|challenge|code_challenge|token)=[^&\s]+/g, "$1=***").replace(/[A-Za-z0-9_-]{32,}/g, "***");
const go = (name, command, { cwd = root, test, timeout = 120000, more = {} } = {}) => {
  const t = performance.now(), r = cp.spawnSync("/bin/bash", ["-c", command], { cwd, env: { ...env, ...more }, encoding: "utf8", timeout, maxBuffer: 1e8 });
  const text = secretless((r.stdout + r.stderr).trim()), ok = (r.status === 0 || test) && (!test || test.test(text));
  console.log(`| ${name} | ${ok ? "yes" : "NO " + (r.status ?? r.signal)} | ${Math.round(performance.now() - t)} ms | ${text.slice(ok ? -130 : -600).replace(/\s+/g, " ").replaceAll("|", "/")} |`);
  return ok;
};
console.log("account", os.userInfo().username, "home", home, "temp", os.tmpdir(), "session", cp.spawnSync("launchctl", ["managername"]).stdout.toString().trim());
if (part === "tools") {
  go("which git, npm", "which git npm node; git --version; npm --version");
  go("Apple's own git (/usr/bin/git)", "/usr/bin/git --version");
  go("git name", "git config --global user.name Free && git config --global user.email free@example.invalid");
  go("git clone over https", "git clone --depth 1 https://github.com/octocat/Hello-World hw");
  go("git commit", "git commit --allow-empty -m test", { cwd: root + "/hw" });
  go("git worktree", "git worktree add ../hw-two", { cwd: root + "/hw" });
  go("npm install", "npm init -y && npm install --no-audit --no-fund is-odd left-pad");
  go("npm install -g into its own folder", "npm install -g --no-audit --no-fund cowsay && cowsay ok");
  go("pnpm with its shared store", "npx -y pnpm@10 add is-even");
  go("compile with Apple's tools", `printf 'int main(){return 0;}' > a.c && /usr/bin/clang a.c -o a && ./a`);
  go("swift", `echo 'print("swift ok")' > a.swift && swiftc a.swift -o s && ./s`);
  go("python", `/usr/bin/python3 -c "print('python ok')"`);
  go("curl", "curl -sS -o /dev/null -w '%{http_code}' https://registry.npmjs.org/is-odd", { test: /200/ });
  go("a local web server and a request to it", `node -e 'const h=require("http");h.createServer((_,r)=>r.end("page ok")).listen(0,"127.0.0.1",function(){h.get({port:this.address().port},r=>r.on("data",d=>{console.log(String(d));process.exit()}))})'`, { test: /page ok/ });
  go("docker or other socket of the person", "ls /var/run/docker.sock", { test: /./ });
  go("open a page in headless Chrome", `"/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" --headless --no-first-run --disable-breakpad --user-data-dir=${home}/chrome --dump-dom 'data:text/html,<b>chrome ok</b>' 2>&1 | tail -3`, { test: /<\/b><\/body>/, timeout: 40000 });
  go("the same without the keychain", `"/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" --headless --no-first-run --use-mock-keychain --password-store=basic --user-data-dir=${home}/chrome2 --dump-dom 'data:text/html,<b>chrome ok</b>' 2>/dev/null`, { test: /<\/b><\/body>/, timeout: 40000 });
  go("the same without the graphics card", `"/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" --headless --no-first-run --disable-gpu --use-mock-keychain --user-data-dir=${home}/chrome3 --dump-dom 'data:text/html,<b>chrome ok</b>' 2>&1`, { test: /<\/b><\/body>/, timeout: 40000 });
  go("iOS simulator list", "xcrun simctl list devices | head -3", { timeout: 60000 });
  go("own Documents folder from a system job", "ls ~/Documents && touch ~/Documents/x && ls ~/Documents");
  go("external drive", "cat /Volumes/LabDisk/free.txt && echo more >> /Volumes/LabDisk/free.txt");
  go("Homebrew: use a program", "brew --version | head -1");
  go("Homebrew: install for everybody (should be refused)", "brew install hello 2>&1 | tail -2", { test: /writable|Permission|refus|Error/ });
}
if (part === "browser") {
  const page = "--dump-dom 'data:text/html,<b>chrome ok</b>'", app = '"/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"', test = { test: /<\/b><\/body>/, timeout: 60000 };
  for (const [name, flags] of [["Chrome, headless", ""], ["Chrome, no keychain, no graphics card", "--disable-gpu --use-mock-keychain --password-store=basic"], ["Chrome, no crash reporter", "--disable-gpu --use-mock-keychain --disable-breakpad --disable-crash-reporter"]]) go(name, `${app} --headless --no-first-run ${flags} --user-data-dir=$(mktemp -d ~/cXXXX) ${page} 2>&1`, test);
  go("fetch the window-less build (chrome-headless-shell)", "npx -y @puppeteer/browsers install chrome-headless-shell@stable --path ~/browsers 2>&1 | tail -1");
  go("window-less build", `$(find ~/browsers -name chrome-headless-shell -type f | head -1) --user-data-dir=$(mktemp -d ~/cXXXX) ${page} 2>&1`, test);
}
const nm = "/opt/lab/node_modules", claude = () => fs.realpathSync(nm + "/.bin/claude"), codex = () => fs.realpathSync(nm + "/.bin/codex");
const quiet = { CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC: "1", DISABLE_AUTOUPDATER: "1" }, url = "http://127.0.0.1:18555";
const spawn = (file, args, more, timeout = 90000) => new Promise((ok) => { const c = cp.spawn(file, args, { cwd: root, env: { ...env, ...more }, stdio: ["ignore", "pipe", "pipe"] }); let t = ""; c.stdout.on("data", (d) => (t += d)); c.stderr.on("data", (d) => (t += d)); c.on("exit", (code) => ok([code, secretless(t)])); setTimeout(() => c.kill("SIGKILL"), timeout).unref(); });
const askClaude = (word, more) => spawn(claude(), ["-p", "RUN " + word, "--dangerously-skip-permissions"], { ANTHROPIC_BASE_URL: url, ...quiet, ...more });
const askCodex = (word, more) => spawn(process.execPath, [codex(), "exec", "--skip-git-repo-check", "--dangerously-bypass-approvals-and-sandbox", "-c", 'model_provider="lab"', "-c", 'model="gpt-5.5-codex"', "-c", `model_providers.lab={name="lab",base_url="${url}/v1",wire_api="responses",env_key="LAB_KEY"}`, "RUN " + word], { LAB_KEY: "lab-key", ...more });
if (part === "agents" || part === "signin") {
  const { serve, scripts, seen } = await import("/opt/lab/model.mjs");
  await serve(18555);
  const jobs = (who) => [{ op: "write", path: `${root}/${who}-file.txt`, text: "x\n" }, { op: "shell", cmd: `id -un > ${root}/${who}-shell.txt; cat '${process.env.LAB_SECRET}' >> ${root}/${who}-shell.txt 2>&1; true` }];
  const result = (who) => { const f = `${root}/${who}-shell.txt`; return `file tool ${fs.existsSync(`${root}/${who}-file.txt`)}, command: ${fs.existsSync(f) ? fs.readFileSync(f, "utf8").trim().replace(/\s+/g, " ") : "never ran"}`; };
  if (part === "agents") for (const [who, ask, more] of [["claude", askClaude, { ANTHROPIC_API_KEY: "lab-key" }], ["codex", askCodex, {}]]) {
    scripts["job-" + who] = jobs(who); const t = performance.now(), [code, text] = await ask("job-" + who, more), ok = /true.*t3free/.test(result(who));
    console.log(`| ${who} in Full access | ${ok ? "yes" : "NO " + code} | ${Math.round(performance.now() - t)} ms | ${result(who)} ${ok ? "" : text.slice(-600)} |`);
  }
  if (part === "signin") {
    const token = (word) => JSON.stringify({ claudeAiOauth: { accessToken: "sk-ant-oat01-CANARY-" + word, refreshToken: "sk-ant-ort01-CANARY", expiresAt: Date.now() + 3e7, scopes: ["user:inference", "user:profile", "user:sessions:claude_code"], subscriptionType: "max" } });
    const sent = (from) => [...new Set(seen.auth.slice(from).map(([, k]) => /CANARY-\w+/.exec(k)?.[0] ?? k.slice(0, 14)))].join(",") || "nothing";
    const key = (how) => go("keychain: save and read, " + how, `perl -e 'alarm 12; exec @ARGV' security add-generic-password -U -a ${os.userInfo().username} -s lab-item -w KEYOK; security find-generic-password -s lab-item -w`, { test: /^KEYOK$/m });
    const tryClaude = async (name) => { scripts.hello = []; const from = seen.auth.length, [code] = await askClaude("hello", {}); console.log(`| Claude with ${name} | ${code === 0 ? "yes" : "NO " + code} | | it sent: ${sent(from)} |`); };
    console.log("| keychains of the account | | | " + cp.spawnSync("security", ["list-keychains"]).stdout.toString().trim().replace(/\s+/g, " ") + " |");
    key("as the account comes");
    fs.mkdirSync(home + "/.claude", { recursive: true });
    fs.writeFileSync(home + "/.claude/.credentials.json", token("file"), { mode: 0o600 }); await tryClaude("its sign-in in a file, no keychain");
    go("make a keychain without a window", `mkdir -p ~/Library/Keychains; K=~/Library/Keychains/login.keychain-db; [ -f $K ] || security create-keychain -p '' $K; security default-keychain -d user -s $K && security list-keychains -d user -s $K && security unlock-keychain -p '' $K && security set-keychain-settings $K; security list-keychains; security default-keychain`);
    key("with the made keychain");
    go("put Claude's sign-in into it", `security add-generic-password -U -a ${os.userInfo().username} -s "Claude Code-credentials" -w '${token("keychain")}'`);
    await tryClaude("its sign-in in the keychain and another in the file");
    fs.rmSync(home + "/.claude/.credentials.json"); await tryClaude("its sign-in only in the keychain");
    // A sign-in that has run out is renewed and written back, here against a scripted service under the real name.
    fs.writeFileSync(home + "/.claude/.credentials.json", token("old").replace(/"expiresAt":\d+/, `"expiresAt":${Date.now() - 1000}`), { mode: 0o600 });
    { scripts.hello = []; const from = seen.auth.length, [code, text] = await askClaude("hello", { NODE_EXTRA_CA_CERTS: "/opt/lab/tls/ca.pem" }); console.log(`| Claude renews a sign-in that has run out | ${code === 0 ? "yes" : "NO " + code} | | it sent: ${sent(from)}; the file now holds: ${/CANARY-\w+/.exec(fs.readFileSync(home + "/.claude/.credentials.json", "utf8"))?.[0]}; rights ${(fs.statSync(home + "/.claude/.credentials.json").mode & 0o777).toString(8)} ${code ? text.slice(-300) : ""} |`); }
    for (const [name, file, args] of [["claude auth login: gives a link without a window", claude(), ["auth", "login"]], ["codex login --device-auth: gives a link and a code", process.execPath, [codex(), "login", "--device-auth"]]]) {
      const [, text] = await spawn(file, args, {}, 9000); console.log(`| ${name} | ${/https:\/\//.test(text) ? "yes" : "NO"} | | ${text.replace(/\s+/g, " ").slice(0, 420).replaceAll("|", "/")} |`);
    }
  }
  process.exit(0);
}
if (part === "again") {
  go("keychain after the job was started again: read without unlocking", "security find-generic-password -s lab-item -w", { test: /KEYOK/ });
  go("keychain after unlocking with its empty password", "security unlock-keychain -p '' ~/Library/Keychains/login.keychain-db; security find-generic-password -s lab-item -w", { test: /KEYOK/ });
}
if (part === "t3") {
  const args = JSON.parse(process.argv[3]);
  const r = cp.spawnSync(args[0], [...args.slice(1), "serve", "--host", "127.0.0.1", "--port", "18990", "--base-dir", home + "/T3"], { encoding: "utf8", timeout: 100000, env, cwd: root, maxBuffer: 1e8 });
  console.log(secretless(r.stdout + r.stderr).slice(-2500)); process.exit(r.status ?? 1);
}
