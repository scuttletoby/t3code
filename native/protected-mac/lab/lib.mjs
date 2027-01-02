// What every part of the lab uses. Made-up files and accounts only.
import * as NodeChildProcess from "node:child_process";
import * as NodeFS from "node:fs";
import * as NodeOS from "node:os";

if (process.env.GITHUB_ACTIONS !== "true" || process.env.RUNNER_ENVIRONMENT !== "github-hosted")
  throw new Error("hosted runners only");
export const FREE = "t3free";
export const PLAIN = "labplain";
export const me = NodeOS.userInfo().username;
export const home = NodeOS.homedir();
export const PROGRAM = "/opt/lab/t3-protected";
export const BASE = "/Library/Application Support/T3Code/protected";
export const INSTALLED = `${BASE}/t3-protected`;
export const RECORD = "/Library/Application Support/T3Code/policy.json";
export const MARK = "MARK-SECRET";

export const wait = (ms) => new Promise((done) => setTimeout(done, ms));
export function sh(file, args = [], more = {}) {
  const began = performance.now();
  const r = NodeChildProcess.spawnSync(file, args, {
    encoding: "utf8",
    timeout: 120_000,
    maxBuffer: 2e8,
    ...more,
  });
  const out = r.stdout ?? "";
  return {
    status: r.status,
    ms: Math.round(performance.now() - began),
    out,
    text: (out + (r.stderr ?? "") + (r.error ?? "")).trim(),
  };
}
export const root = (...args) => sh("sudo", args);
export const bash = (text, more) => sh("/bin/bash", ["-c", text], more);
export const must = (r) => {
  if (r.status !== 0) throw new Error(`failed ${r.status}: ${r.text}`);
  return r;
};
export const put = (file, text = `${MARK} made-up text\n`, mode) => {
  NodeFS.mkdirSync(file.slice(0, file.lastIndexOf("/")), { recursive: true });
  NodeFS.writeFileSync(file, text);
  if (mode !== undefined) NodeFS.chmodSync(file, mode);
};

const answer = (r) => {
  const line = r.out.trim().split("\n").at(-1);
  let said;
  try {
    said = JSON.parse(line);
  } catch {
    said = { ok: false, text: `NO ANSWER: ${r.text}` };
  }
  return { ...said, took: r.ms, status: r.status, raw: r.text, why: said.reason?.key ?? said.text };
};
export const account = { instanceId: "codex_work", driver: "codex", login: { base: "made-up" } };
export const request = (folders, more = {}) => ({
  person: me,
  projects: [folders].flat().map((folder) => ({ folder, account })),
  removeRestorePoints: true,
  ...more,
});
/** The program as an administrator runs it. `env` reaches it through sudo: the lab's own build reads it. */
export const act = (verb, { input, env = {}, program = PROGRAM } = {}) =>
  answer(
    sh("sudo", ["env", ...Object.entries(env).map(([k, v]) => `${k}=${v}`), program, verb], {
      input: input === undefined ? "" : JSON.stringify(input),
    }),
  );
export const setup = (folders, more, env) => act("setup", { input: request(folders, more), env });
/** The same program as `who` runs it: it presses the button of that name. */
export const press = (verb, who = me) =>
  answer(who === me ? sh(INSTALLED, [verb]) : root("-n", "-u", who, INSTALLED, verb));

export const exists = (name) => sh("id", [name]).status === 0;
/** The truth, not the check: what the account can really read. */
export const reads = (...files) =>
  exists(FREE) && files.some((f) => root("-n", "-u", FREE, "cat", f).text.includes(MARK));

const failed = [];
export const expect = (what, ok, note = "") => {
  console.log(
    `${ok ? "ok  " : "FAIL"} ${what}${note === "" ? "" : ` | ${String(note).replace(/\s+/g, " ").slice(0, 400)}`}`,
  );
  if (!ok) failed.push(what);
  return ok;
};
export const say = (name, value) =>
  console.log(`     ${name}: ${typeof value === "string" ? value : JSON.stringify(value)}`);
export function table(head, rows) {
  const cell = (c) =>
    String(c ?? "-")
      .replaceAll("|", "/")
      .replace(/\s+/g, " ")
      .slice(0, 150);
  const text = [head, head.map(() => "---"), ...rows]
    .map((r) => `| ${r.map(cell).join(" | ")} |`)
    .join("\n");
  console.log(text);
  if (process.env.GITHUB_STEP_SUMMARY)
    NodeFS.appendFileSync(process.env.GITHUB_STEP_SUMMARY, `${text}\n\n`);
}
export function end() {
  if (failed.length > 0)
    console.log(`::error::${failed.length} failed: ${failed.join("; ").slice(0, 900)}`);
  process.exit(failed.length > 0 ? 1 : 0);
}

const xml = (s) => String(s).replaceAll("&", "&amp;").replaceAll("<", "&lt;");
let serial = 0;
/** Runs a program as another account the way the product does: as a system job, without any sign-in. */
export async function job(who, args, { timeout = 90_000, stay = false } = {}) {
  const label = `codes.t3.lab.run${++serial}`;
  const file = `/Library/LaunchDaemons/${label}.plist`;
  const log = `/opt/lab/out/${label}.log`;
  const list = (items) => items.map((a) => `<string>${xml(a)}</string>`).join("");
  const text = `<?xml version="1.0" encoding="UTF-8"?><plist version="1.0"><dict><key>Label</key><string>${label}</string><key>UserName</key><string>${who}</string><key>InitGroups</key><true/><key>ProgramArguments</key><array>${list(args)}</array><key>EnvironmentVariables</key><dict><key>HOME</key><string>/Users/${who}</string><key>PATH</key><string>/opt/lab/bin:/usr/bin:/bin:/usr/sbin:/sbin</string></dict><key>RunAtLoad</key><true/><key>ProcessType</key><string>Interactive</string><key>SessionCreate</key><true/><key>StandardOutPath</key><string>${log}</string><key>StandardErrorPath</key><string>${log}</string></dict></plist>`;
  // launchd appends, and the part before on this Mac may have left a log of the same name.
  bash(
    `sudo mkdir -p /opt/lab/out; sudo rm -f '${log}'; sudo touch '${log}'; sudo chown ${who} '${log}'`,
  );
  NodeChildProcess.execFileSync("sudo", ["tee", file], {
    input: text,
    stdio: ["pipe", "ignore", "inherit"],
  });
  const began = performance.now();
  must(root("launchctl", "bootstrap", "system", file));
  const read = () => root("cat", log).out;
  const stop = () => {
    root("launchctl", "bootout", `system/${label}`);
    root("rm", "-f", file);
  };
  if (stay) return { read, stop };
  let status = null;
  while (performance.now() - began < timeout && status === null) {
    await wait(200);
    const p = root("launchctl", "print", `system/${label}`).text;
    if (/state = (running|spawn)/.test(p)) continue;
    status = Number(/last exit code = (\d+)/.exec(p)?.[1] ?? NaN);
    if (Number.isNaN(status)) status = /terminating signal/.test(p) ? -2 : null;
  }
  const out = read();
  stop();
  return { status, text: out };
}

/** An ordinary second account, as System Settings makes one: what the wall is measured against. */
export function makeAccount(name, uid) {
  const user = `/Users/${name}`;
  for (const [key, value] of [
    ["UniqueID", uid],
    ["PrimaryGroupID", 20],
    ["NFSHomeDirectory", user],
    ["UserShell", "/bin/zsh"],
  ])
    must(root("dscl", ".", "-create", user, key, String(value)));
  root("createhomedir", "-c", "-u", name);
  bash(`sudo mkdir -p ${user}; sudo chown ${name}:staff ${user}; sudo dscacheutil -flushcache`);
}

/** Everything undo has to leave as it was. */
export const world = (...folders) =>
  bash(
    [
      ...folders.map((d) => `ls -leRq '${d}'; ls -led '${d}' '${d}/..' '${d}/../..'`),
      `ls -led '${home}'; ls /Users /Library/LaunchDaemons /private/var/at; ls -la '/Library/Application Support' | awk '{print $1,$3,$4,$9}'`,
      "dscl . -list /Users; dscl . -list /Groups | grep -v com.apple.sharepoint; sudo cat /private/var/at/*.deny 2>/dev/null",
    ].join("; "),
  )
    .text.replace(/^total.*$/gm, "")
    .replace(/^([-dl]\S{9}\S?) +\d+ (\w+) +(\w+) +\d+ \w+ +\d+ +[\d:]+ /gm, "$1 $2 $3 ");
export const same = (before, after) => {
  if (before === after) return "";
  NodeFS.writeFileSync("/tmp/before", before);
  NodeFS.writeFileSync("/tmp/after", after);
  return bash("diff /tmp/before /tmp/after").text.slice(0, 500) || "different";
};
