// The real program on a disposable hosted Windows machine, with made-up accounts and files. Never on a computer somebody uses.
import * as NodeChildProcess from "node:child_process";
import * as NodeFS from "node:fs";
if (!process.env.GITHUB_ACTIONS || process.env.RUNNER_OS !== "Windows") {
  throw new Error("Only on a disposable Windows machine: this makes accounts and changes rights.");
}
export const WORK = "C:\\lab-work";
export const SECRET = WORK + "\\secret";
export const OPEN = "C:\\lab-open";
export const FREE = "C:\\T3FreeTime";
export const TOOLS = "C:\\lab-tools";
export const OWN = "C:\\Program Files\\T3Code\\protected";
export const RECORD = "C:\\Program Files\\T3Code\\policy.json";
export const MARK = "MARK-SECRET made-up text\n";
const PROGRAM = TOOLS + "\\program.ps1";
const PASSWORD = "Lab-Person-1!x";

export const wait = (ms) => new Promise((done) => setTimeout(done, ms));
export const sh = (file, args, options = {}) => {
  const r = NodeChildProcess.spawnSync(file, args, {
    encoding: "utf8",
    timeout: 180_000,
    maxBuffer: 1e8,
    ...options,
  });
  return {
    status: r.error?.code ?? r.status,
    out: r.stdout ?? "",
    text: ((r.stdout ?? "") + (r.stderr ?? "")).trim(),
  };
};
export const posh = (command) => {
  const r = sh("powershell.exe", [
    "-NoProfile",
    "-Command",
    "$ErrorActionPreference='Stop'; " + command,
  ]);
  if (r.status !== 0) console.log("powershell:", r.status, r.text.slice(0, 600));
  return r.text;
};

let failed = 0;
export const say = (title, value = "") =>
  console.log(`## ${title}: ${typeof value === "string" ? value : JSON.stringify(value)}`);
export const expect = (title, good, seen = "") => {
  if (!good) failed++;
  console.log(
    `${good ? "ok  " : "FAIL"} ${title}${seen === "" ? "" : ": " + (typeof seen === "string" ? seen : JSON.stringify(seen)).slice(0, 1500)}`,
  );
};
export const finish = () => {
  console.log(failed === 0 ? "ALL GOOD" : `${failed} FAILED`);
  process.exit(failed === 0 ? 0 : 1);
};

export const programArgs = (action, input) => {
  const args = ["-NoProfile", "-ExecutionPolicy", "Bypass", "-File", PROGRAM, "-Action", action];
  if (input === undefined) return args;
  const file = `${TOOLS}\\input-${action}.json`;
  NodeFS.writeFileSync(file, JSON.stringify(input));
  return [...args, "-InputFile", file];
};
export const answerOf = (out) => {
  try {
    return JSON.parse(out.trim().split(/\r?\n/).at(-1));
  } catch {
    return { unreadable: out.slice(-1500) };
  }
};
/** One action of the program as this administrator, in a window without a screen. */
export const program = (action, input) => {
  const began = performance.now();
  const r = sh("powershell.exe", programArgs(action, input));
  return {
    ms: Math.round(performance.now() - began),
    status: r.status,
    text: r.text,
    ...answerOf(r.out),
  };
};

/** An ordinary account that never signed in at a screen, with a task of its own to run things in. */
export const makeAccount = (name) => {
  const sid = posh(
    `$p=ConvertTo-SecureString '${PASSWORD}' -AsPlainText -Force; New-LocalUser ${name} -Password $p | Out-Null; Add-LocalGroupMember -SID S-1-5-32-545 -Member ${name}; (Get-LocalUser ${name}).SID.Value`,
  );
  // Two tasks each: one may hold something open while the other works.
  for (const task of [name, name + "2"]) {
    const base = `C:\\lab-${task}`;
    NodeFS.mkdirSync(base + "\\out", { recursive: true });
    posh(
      `Add-Type -TypeDefinition ((Get-Content -Raw ${PROGRAM}) -replace '(?s)^.*?\\$NativeSource = @''\\r?\\n','' -replace '(?s)\\r?\\n''@.*$',''); [T3Native]::Right('${sid}','SeBatchLogonRight',$true); icacls ${base} /grant '${name}:(OI)(CI)F' /Q | Out-Null; Register-ScheduledTask lab-${task} -User ${name} -Password '${PASSWORD}' -Settings (New-ScheduledTaskSettingsSet -ExecutionTimeLimit 0) -Action (New-ScheduledTaskAction -Execute '${process.execPath}' -Argument '${TOOLS}\\job.mjs ${base}' -WorkingDirectory ${base}) | Out-Null`,
    );
  }
  return sid;
};
let serial = 0;
/** Runs one of these scripts in a task and waits for what it printed. */
export const inTask = async (task, base, script, args = [], timeout = 120_000) => {
  const id = `${++serial}-${Date.now()}`;
  const answer = `${base}\\out\\${id}.json`;
  for (let i = 0; i < 60; i++) {
    if (!/Running/.test(sh("schtasks", ["/Query", "/TN", task]).text)) break;
    await wait(250);
  }
  NodeFS.writeFileSync(base + "\\job.json", JSON.stringify({ id, script, args, timeout }));
  const start = sh("schtasks", ["/Run", "/TN", task]);
  if (start.status !== 0) return { refused: start.text };
  const began = performance.now();
  while (performance.now() - began < timeout + 10_000) {
    if (NodeFS.existsSync(answer)) return JSON.parse(NodeFS.readFileSync(answer, "utf8"));
    await wait(100);
  }
  return {
    refused: posh(
      `$t=Get-ScheduledTaskInfo -TaskPath '${task.includes("\\") ? "\\T3Code\\" : "\\"}' -TaskName '${task.split("\\").at(-1)}'; 'no answer, result {0:x8}' -f $t.LastTaskResult`,
    ),
  };
};
export const asFree = (script, args, timeout) => {
  NodeFS.mkdirSync(FREE + "\\out", { recursive: true });
  return inTask("\\T3Code\\Free time", FREE, script, args, timeout);
};
export const asPerson = (script, args, timeout) =>
  inTask("lab-labperson", "C:\\lab-labperson", script, args, timeout);
/** One action of the program as the person, who is not an administrator and has no window. */
export const personProgram = async (action) => {
  const began = performance.now();
  const r = await asPerson("run.mjs", ["powershell.exe", ...programArgs(action)], 240_000);
  return {
    ms: Math.round(performance.now() - began),
    refused: r.refused,
    err: r.err,
    ...answerOf(r.out ?? ""),
  };
};
/** Free time is refused this file, and ran to find out. */
export const freeIsOut = async (title, file) => {
  const seen = await freeReads(file);
  expect(title, /^no: (EPERM|EACCES) as t3-free-time/.test(seen), seen);
};
/** Can Free time read this file right now? */
export const freeReads = async (file) => {
  const r = await asFree("read.mjs", [file], 20_000);
  return r.refused ?? r.out.trim();
};

export const wanted = (person, more = {}) => ({
  person,
  projects: [
    {
      path: SECRET,
      account: { instanceId: "codex", driver: "codex" },
      ...(more.linkedFolders ? { linkedFolders: more.linkedFolders } : {}),
    },
  ],
  freeTime: { folder: FREE, command: process.execPath, arguments: `${TOOLS}\\job.mjs ${FREE}` },
  removeOldCopies: more.removeOldCopies ?? true,
  leftOpen: more.leftOpen ?? [],
  ...more.top,
});

/** Folders and files with every kind of rights a project can have. */
export const makeProject = (files = 200) => {
  NodeFS.mkdirSync(SECRET + "\\sub\\deep", { recursive: true });
  for (const f of ["plan.txt", "sub\\deep\\more.txt", "sub\\everyone.txt", "sub\\readonly.txt"]) {
    NodeFS.writeFileSync(`${SECRET}\\${f}`, MARK);
  }
  for (let i = 0; i < files; i++) {
    const d = `${SECRET}\\many\\d${Math.floor(i / 200)}`;
    if (i % 200 === 0) NodeFS.mkdirSync(d, { recursive: true });
    NodeFS.writeFileSync(`${d}\\f${i}.txt`, "x");
  }
  const long = `\\\\?\\${SECRET}\\${Array(12).fill("a-long-folder-name-of-a-package").join("\\")}`;
  NodeFS.mkdirSync(long, { recursive: true });
  NodeFS.writeFileSync(long + "\\long.txt", MARK);
  NodeFS.mkdirSync(SECRET + "\\own");
  NodeFS.writeFileSync(SECRET + "\\own\\in-own.txt", MARK);
  NodeFS.linkSync(SECRET + "\\plan.txt", SECRET + "\\sub\\plan-again.txt");
  NodeFS.writeFileSync(SECRET + "\\sub\\\u00fc\u65e5\u672c.txt", MARK);
  sh("icacls", [SECRET + "\\sub\\everyone.txt", "/grant", "*S-1-1-0:R"]);
  sh("icacls", [SECRET + "\\own", "/inheritance:d"]);
  sh("icacls", [SECRET + "\\own", "/grant", "*S-1-5-11:(OI)(CI)R"]);
  sh("attrib", ["+R", SECRET + "\\sub\\readonly.txt"]);
};
/** Owner and rights of everything setup may touch, as text to compare. */
export const rights = () => {
  const r = sh("powershell.exe", [
    "-NoProfile",
    "-ExecutionPolicy",
    "Bypass",
    "-File",
    TOOLS + "\\rights.ps1",
    "C:\\",
    "C:\\Users",
    WORK,
    SECRET + "\\*",
  ]);
  if (r.status !== 0) throw new Error(`${r.status} ${r.text.slice(-1200)}`);
  return r.out.trim().split(/\r?\n/);
};
export const sameRights = (title, before, after) => {
  const b = new Set(after);
  const a = new Set(before);
  const changed = [
    ...before.filter((x) => !b.has(x)).map((x) => "- " + x),
    ...after.filter((x) => !a.has(x)).map((x) => "+ " + x),
  ];
  expect(title, changed.length === 0, `${before.length} looked at, ${changed.length} lines differ`);
  for (const x of changed.slice(0, 8)) console.log("    " + x);
};
/** What is left on the computer of setup: nothing, after undo. A folder that waits for the next start has to be on Windows' list. */
// An account folder that Windows deletes at its next start does not count.
export const leftovers = () =>
  posh(
    `$o=@(); $later=(Get-ItemProperty 'HKLM:\\SYSTEM\\CurrentControlSet\\Control\\Session Manager' -Name PendingFileRenameOperations -ErrorAction SilentlyContinue).PendingFileRenameOperations; Get-ChildItem C:\\Users -Directory -Filter 't3-free-time*' | ForEach-Object { $at='\\??\\'+$_.FullName; if(-not ($later | Where-Object { $_ -replace '^\\*\\d+' -eq $at })){$o+=$_.FullName} }; if(Get-LocalUser t3-free-time -ErrorAction SilentlyContinue){$o+='account'}; if(Get-ScheduledTask -TaskPath '\\T3Code\\' -ErrorAction SilentlyContinue){$o+='tasks'}; if(Test-Path '${RECORD}'){$o+='record'}; if(Test-Path '${OWN}\\state.json'){$o+='state'}; if(@(Get-ChildItem '${OWN}' -ErrorAction SilentlyContinue | Where-Object Name -notlike 'native-*.dll').Count){$o+='files'}; if((Get-Item 'HKLM:\\SOFTWARE\\Microsoft\\Windows NT\\CurrentVersion\\Winlogon\\SpecialAccounts\\UserList' -ErrorAction SilentlyContinue).Property -contains 't3-free-time'){$o+='sign-in list'}; secedit /export /areas USER_RIGHTS /cfg C:\\lab-tools\\r.inf | Out-Null; if(Select-String -Path C:\\lab-tools\\r.inf -Pattern 't3-free-time'){$o+='account rights'}; if(Get-CimInstance Win32_UserProfile | Where-Object {$_.LocalPath -like '*t3-free-time*'}){$o+='account folder'}; $o -join ', '`,
  );
