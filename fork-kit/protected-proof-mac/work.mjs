// Everything a free-time agent needs, in the second account. usage: work.mjs <tools|agents|signin|t3>
import * as fs from "node:fs";
import * as http from "node:http";
import * as os from "node:os";
import { acct, bash, FREE, free, must, root, say, sh, wait } from "./lib.mjs";
const part = process.argv[2], me = os.userInfo().username, d = os.homedir() + "/projects/secret", node = "/opt/lab/node";
fs.mkdirSync(d, { recursive: true }); fs.writeFileSync(d + "/plan.txt", "MARK-SECRET\n");
must(acct("install", me)); say("protect", acct("protect", d).text); bash("sudo launchctl bootout system/codes.t3.freetime");
const job = async (...a) => { const r = await free([node, "/opt/lab/work-free.mjs", ...a], { timeout: 480000, env: { LAB_SECRET: d + "/plan.txt" } }); console.log(r.text, "\nended", r.status, r.ms + " ms"); return r; };
if (part === "tools") {
  bash("hdiutil create -size 100m -fs APFS -volname LabDisk /tmp/lab.dmg && hdiutil attach /tmp/lab.dmg && echo drive > /Volumes/LabDisk/free.txt && chmod -R 777 /Volumes/LabDisk");
  await job("tools");
  const mine = bash(`"/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" --headless --no-first-run --user-data-dir=/tmp/mychrome --dump-dom 'data:text/html,<b>chrome ok</b>' 2>&1`, { timeout: 40000 }); say("control: headless Chrome as the person", `${/chrome ok/.test(mine.text)} ${mine.status} ${mine.ms} ms`);
  say("the person reads and edits a free-time project", bash(`cat '/Users/${FREE}/projects/tools/hw/README' | head -1; echo edit >> '/Users/${FREE}/projects/tools/hw/README' && echo edited; ls /Users/${FREE}/projects/tools | wc -l; git -C /Users/${FREE}/projects/tools/hw log --oneline -1 2>&1 | head -2`).text);
}
if (part === "browser") {
  await job("browser"); const r = await free([node, "/opt/lab/work-free.mjs", "browser"], { timeout: 200000, extra: "<key>SessionCreate</key><true/>" }); console.log("== with a security session of its own\n" + r.text);
  const mine = bash(`"/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" --headless --no-first-run --user-data-dir=/tmp/mychrome --dump-dom 'data:text/html,<b>chrome ok</b>' 2>/dev/null`, { timeout: 40000 }); say("control: as the person", /<\/b><\/body>/.test(mine.text));
}
if (part === "agents") {
  await job("agents");
  // Where the person's own Claude puts things outside the home folder, and whether the second account can read or prepare them.
  const list = () => bash("ls -lde /private/tmp/claude* 2>&1; sudo find /private/tmp -maxdepth 3 -path '*claude*' -exec ls -ld {} + 2>/dev/null | head").text;
  say("after the account's own Claude", list());
  bash("rm -rf /private/tmp/claude-501"); await free(["/bin/sh", "-c", "mkdir -m 777 /private/tmp/claude-501; ls -ld /private/tmp/claude-501"]);
  const { serve, scripts } = await import("./model.mjs"); await serve(18556); scripts.bg = [{ op: "shell", cmd: "echo MARK-SECRET; sleep 1" }];
  const cp = await import("node:child_process");
  const mine = (more = {}) => new Promise((ok) => cp.execFile("/opt/lab/node_modules/.bin/claude", ["-p", "RUN bg", "--dangerously-skip-permissions"], { cwd: d, timeout: 60000, env: { ...process.env, ANTHROPIC_BASE_URL: "http://127.0.0.1:18556", ANTHROPIC_API_KEY: "lab-key", CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC: "1", ...more } }, (e, o, r) => ok((e ? "exit " + e.code + " " : "") + (o + r).trim().slice(-400))));
  say("the person's Claude when the other account took its folder in /private/tmp first", await mine()); say("folder", bash("ls -la /private/tmp/claude-501; find /private/tmp/claude-501 -ls | head").text);
  say("what the second account sees in it", (await free(["/usr/bin/find", "/private/tmp/claude-501", "-ls"])).text);
  root("rm", "-rf", "/private/tmp/claude-501"); say("the person's Claude alone", await mine()); say("its folder", list());
  root("rm", "-rf", "/private/tmp/claude-501"); const own = os.homedir() + "/.t3-tmp"; fs.mkdirSync(own, { mode: 0o700, recursive: true });
  say("the person's Claude with CLAUDE_CODE_TMPDIR in the home folder", await mine({ CLAUDE_CODE_TMPDIR: own })); say("then in /private/tmp", list()); say("then in its own", bash(`ls -la ${own}`).text);
}
if (part === "signin") {
  // Made-up certificates and names on this throwaway machine, so that the renewal reaches the scripted service.
  const names = ["platform.claude.com", "console.anthropic.com", "api.anthropic.com"];
  say("tls", bash(`sudo mkdir -p /opt/lab/tls; cd /opt/lab/tls; export PATH=$(ls -d /opt/homebrew/opt/openssl@3/bin /usr/local/opt/openssl@3/bin 2>/dev/null | head -1):$PATH; sudo env PATH="$PATH" openssl req -x509 -newkey rsa:2048 -nodes -keyout ca.key -out ca.pem -days 2 -subj "/CN=lab ca" -addext basicConstraints=critical,CA:TRUE -addext keyUsage=critical,keyCertSign 2>/dev/null; sudo env PATH="$PATH" openssl req -newkey rsa:2048 -nodes -keyout s.key -out s.csr -subj /CN=lab 2>/dev/null; printf 'subjectAltName=${names.map((n) => "DNS:" + n).join(",")}\nextendedKeyUsage=serverAuth\n' | sudo tee ext >/dev/null; sudo env PATH="$PATH" openssl x509 -req -in s.csr -CA ca.pem -CAkey ca.key -CAcreateserial -out s.pem -days 2 -extfile ext 2>&1 | tail -1; sudo chmod 644 ca.pem s.pem`).text);
  const cp = await import("node:child_process"), tls = cp.spawn("sudo", [node, "-e", `import("/opt/lab/model.mjs").then(m=>m.serve(443,{key:require("fs").readFileSync("/opt/lab/tls/s.key"),cert:require("fs").readFileSync("/opt/lab/tls/s.pem")}))`], { stdio: "inherit" });
  const hosts = (on) => bash(on ? `printf '${names.map((n) => "127.0.0.1 " + n).join("\\n")}\n' | sudo tee -a /etc/hosts` : `sudo sed -i '' '/^127.0.0.1 .*\\(claude\\|anthropic\\)/d' /etc/hosts`);
  hosts(true); await wait(1000);
  say("control: the made-up service is trusted under the real name", bash(`for s in curl /opt/lab/node; do case $s in curl) curl -sS --cacert /opt/lab/tls/ca.pem -X POST -d '{}' https://platform.claude.com/v1/oauth/token;; *) NODE_EXTRA_CA_CERTS=/opt/lab/tls/ca.pem $s -e 'fetch("https://platform.claude.com/v1/oauth/token",{method:"POST",body:"{}"}).then(r=>r.text()).then(t=>console.log(t.slice(0,90)),e=>console.log("FAILED",e.cause?.message))';; esac; echo; done 2>&1`).text);
  for (const [name, extra] of [["as an ordinary system job", ""], ["with a security session of its own (SessionCreate)", "<key>SessionCreate</key><true/>"]]) {
    say("== " + name, ""); root("rm", "-rf", `/Users/${FREE}/Library/Keychains`, `/Users/${FREE}/.claude`, `/Users/${FREE}/Library/Preferences/com.apple.security.plist`);
    for (const p of ["signin", "again"]) { const r = await free([node, "/opt/lab/work-free.mjs", p], { timeout: 200000, extra }); console.log(r.text, "\nended", r.status, r.ms + " ms"); }
  }
  hosts(false); tls.kill();
}
if (part === "t3") {
  const ask = (p, port = 18990) => new Promise((ok) => http.get(`http://127.0.0.1:${port}${p}`, { timeout: 5000 }, (r) => { let b = ""; r.on("data", (x) => (b += x)).on("end", () => ok(r.statusCode + " " + b.slice(0, 260).replace(/\s+/g, " "))); }).on("error", (e) => ok(e.code ?? "no answer")));
  const up = async (name, args) => {
    const began = performance.now(), r = await free([node, "/opt/lab/work-free.mjs", "t3", JSON.stringify(args)], { asynchronous: true, env: name.includes("app") ? { ELECTRON_RUN_AS_NODE: "1" } : {} }); let a;
    for (let i = 0; i < 180 && !/^200/.test(a ?? ""); i++) { await wait(500); a = await ask("/.well-known/t3/environment"); if (i % 20 === 19 && !/running/.test(root("launchctl", "print", "system/" + r.label).text)) break; }
    say(name, `${/^200/.test(a) ? "ready" : "NOT READY"} after ${Math.round(performance.now() - began)} ms: ${a}`);
    if (/^200/.test(a)) for (const p of ["/", "/api/auth/session", "/mcp"]) say("  without a key " + p, (await ask(p)).slice(0, 120)); else say("  log", r.read().slice(-1500));
    r.end(); acct("stop"); bash("sudo rm -f /Library/LaunchDaemons/codes.t3.lab.*");
  };
  // A: the app in /Applications, shared by both accounts. B: the command line version, installed and updated by the account itself.
  const app = bash("ls -d /Applications/T3*.app").text.split("\n")[0], exe = bash(`echo "${app}/Contents/MacOS/"*`).text;
  await up("T3 from the app in /Applications", [exe, app + "/Contents/Resources/app.asar/apps/server/dist/bin.mjs"]);
  const npm = (v) => free(["/bin/bash", "-c", `export npm_config_prefix=$HOME/.npm-own T3CODE_HOME=$HOME/.t3; npm install -g --no-audit --no-fund t3@${v} && $HOME/.npm-own/bin/t3 --version; id -un; ls -d $HOME/.t3/runtime/versions/*`], { timeout: 200000 });
  const versions = JSON.parse(sh("npm", ["view", "t3", "versions", "--json"]).out).filter((v) => /nightly/.test(v)).slice(-4);
  for (const v of [versions[0], versions.at(-1)]) { const r = await npm(v); say("the account installs " + v + " itself", r.text.slice(-500)); }
  if (os.arch() === "arm64") await up("T3 command line after its own update", [`/Users/${FREE}/.t3/runtime/versions/${versions.at(-1)}/t3`]);
  // The record: a T3 that does not know it has to refuse; only an administrator can write it.
  const policy = "/Library/Application Support/T3Code/policy.json", serve = (name) => { const r = bash(`ELECTRON_RUN_AS_NODE=1 perl -e 'alarm 25; exec @ARGV' "${exe}" "${app}/Contents/Resources/app.asar/apps/server/dist/bin.mjs" serve --host 127.0.0.1 --port 18991 --base-dir /tmp/t3-record 2>&1`, { timeout: 40000 }); say(name, `exit ${r.status} ${r.text.replace(/[A-Za-z0-9_-]{24,}/g, "***").slice(-420)}`); };
  serve("this T3 without the record (25 s, then ended)"); bash(`echo '{"schemaVersion":1,"organization":"This computer","protectedProjects":[]}' | sudo tee "${policy}"; sudo chmod 644 "${policy}"`); serve("this T3 with the record");
  say("the administrator's ordinary programs cannot change it", bash(`echo x >> "${policy}"; rm "${policy}"; mv "${policy.slice(0, -12)}" /tmp/x; true`).text);
}
say("check at the end", acct("check").text); process.exit(0);
