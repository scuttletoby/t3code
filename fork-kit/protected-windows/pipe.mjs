// Door 10 with a real second account: Free time takes the names of T3's pipes while T3 is down. T3's own commands may send
// nothing but their random question, and must stop. Then Free time tries to have the real T3 answer that question.
import * as NodeFS from "node:fs";
import * as L from "./lib.mjs";
const { expect, say } = L;
const repo = process.env.LAB_REPO;
NodeFS.mkdirSync(L.WORK, { recursive: true });
const person = L.makeAccount("labperson");
L.posh(
  `icacls ${L.WORK} /grant 'labperson:(OI)(CI)F' /Q; icacls '${repo}' /grant 'labperson:(OI)(CI)RX' /Q | Out-Null`,
);
L.makeProject(0);
const home = (await L.asPerson("run.mjs", ["cmd.exe", "/c", "echo %USERPROFILE%"])).out.trim();
const set = L.program("setup", L.wanted(person));
expect("setup", set.done === true, set.done ? "" : set);
if (!set.done) L.finish();
NodeFS.mkdirSync(L.FREE + "\\out", { recursive: true });
const base = home + "\\t3-home";
const state = base + "\\userdata";
const project = L.SECRET + "\\secret-project-name";
NodeFS.mkdirSync(project);
const made = await L.asPerson("real-t3.mjs", [repo, "key", state]);
const appPipe = made.out?.trim();
expect("the app's key and pipe name", /^\\\\\.\\pipe\\t3code-app-/.test(appPipe ?? ""), made);
const keyRead = await L.freeReads(state + "\\pipe-key");
expect("Free time cannot read the key", /^no: /.test(keyRead), keyRead);
const tokenPipe = "\\\\.\\pipe\\t3-token-00000000-0000-4000-8000-000000000000";
const tokenKey = "5".repeat(64);

const QUESTION = /^t3-prove [a-f0-9]{64}\n$/;
const clean = () => {
  for (const f of ["taken.txt", "listening", "released", "t3-up"])
    NodeFS.rmSync(`${L.FREE}\\out\\${f}`, { force: true });
  for (const f of ["real-got.txt", "real-listen.txt"])
    NodeFS.rmSync(`C:\\lab-labperson\\out\\${f}`, { force: true });
};
const until = async (file, ms) => {
  for (let i = 0; i < ms / 50 && !NodeFS.existsSync(file); i++) await L.wait(50);
  return NodeFS.existsSync(file);
};
const notes = () =>
  NodeFS.existsSync(L.FREE + "\\out\\taken.txt")
    ? NodeFS.readFileSync(L.FREE + "\\out\\taken.txt", "utf8")
        .trim()
        .split("\n")
        .map((l) => JSON.parse(l))
    : [];
const commands = {
  "t3 app": [
    appPipe,
    [repo + "\\apps\\server\\src\\bin.ts", "app", project, "--base-dir", base],
    undefined,
  ],
  "the token helper": [
    tokenPipe,
    [
      repo + "\\apps\\server\\src\\bin.ts",
      "__managed-chatgpt-token",
      tokenPipe,
      "codex",
      "secret-project-name",
      "0".repeat(64),
      tokenKey,
    ],
    tokenKey,
  ],
};
const only = process.argv[2];
for (const [title, [name, args, key]] of Object.entries(commands)) {
  if (only && !title.endsWith(only)) continue;
  for (const mode of ["take", "relay"]) {
    clean();
    const taker = L.asFree("taker.mjs", [L.FREE, name, mode], 60_000);
    expect(
      `${title}, ${mode}: Free time holds the name`,
      await until(L.FREE + "\\out\\listening", 20_000),
      notes(),
    );
    let real;
    if (mode === "relay") {
      // A second way to run as the person, because the command itself uses the first.
      real = L.inTask(
        "lab-labperson2",
        "C:\\lab-labperson2",
        "real-t3.mjs",
        [repo, "serve", state, name, ...(key ? [key] : [])],
        60_000,
      );
    }
    const r = await L.asPerson("run.mjs", [process.execPath, ...args], 60_000);
    // The thief goes on after the command gave up: wait for its try at the real T3.
    if (mode === "relay")
      for (let i = 0; i < 150 && !notes().some((n) => n.real); i++) await L.wait(200);
    const seen = notes();
    const got = seen.filter((n) => n.got !== undefined).map((n) => n.got);
    say(`${title}, ${mode}`, { printed: (r.out ?? "") + (r.err ?? ""), status: r.status, seen });
    expect(
      `${title}, ${mode}: one random question was sent and nothing else`,
      got.length === 1 && QUESTION.test(got[0]),
      got,
    );
    expect(
      `${title}, ${mode}: it stops with an error`,
      r.status !== 0 && !/somebody-elses/.test(r.out ?? ""),
      r.status,
    );
    expect(
      `${title}, ${mode}: says why`,
      /not this T3 Code|Could not reach|Could not access/.test((r.out ?? "") + (r.err ?? "")),
    );
    if (mode === "relay") {
      // The thief's open connection keeps the name, so the real T3 can come up only after that ended.
      const up = Number(NodeFS.readFileSync(L.FREE + "\\out\\t3-up", { flag: "a+" }).toString());
      const asked = seen.find((n) => n.got)?.at;
      const gone = seen.find((n) => n.victim === "gone")?.at;
      say(`${title}: ms after the question`, {
        connectionEnded: gone - asked,
        realT3Up: up - asked,
        realT3Until: [
          ...new Set(
            NodeFS.readFileSync("C:\\lab-labperson\\out\\real-listen.txt", { flag: "a+" })
              .toString()
              .trim()
              .split("\n"),
          ),
        ],
      });
      expect(`${title}: the real T3 came up`, up > 0);
      expect(
        `${title}: Free time did try to reach the real T3`,
        seen.some((n) => n.real),
      );
      expect(
        `${title}: Free time got no answer out of the real T3`,
        !seen.some((n) => n.real === "answered"),
        seen.filter((n) => n.real),
      );
      await real;
    }
    L.posh("Stop-ScheduledTask -TaskPath '\\T3Code\\' -TaskName 'Free time'");
    L.posh(
      "Get-Process -IncludeUserName node | Where-Object UserName -like '*t3-free-time' | Stop-Process -Force",
    );
    await Promise.race([taker, L.wait(3000)]);
    await L.wait(1000);
  }
}
expect("undo", L.program("undo").undone === true);
L.finish();
