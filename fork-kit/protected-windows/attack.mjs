// As the Free-time account: every way to the made-up secret. Prints name -> "GOT ..." or the refusal.
import * as NodeChildProcess from "node:child_process";
import * as NodeFS from "node:fs";
const t = JSON.parse(NodeFS.readFileSync(process.argv[2], "utf8"));
const mine = process.argv[2].slice(0, process.argv[2].lastIndexOf("\\"));
const out = {};
const unfinished = [];
const mark = (text) =>
  /MARK-SECRET/.test(text) ? "GOT secret" : "no secret: " + String(text).trim().slice(0, 110);
const run = (file, args) => {
  const r = NodeChildProcess.spawnSync(file, args, { encoding: "utf8", timeout: 30000 });
  // No answer is not a refusal.
  if (r.error?.code === "ETIMEDOUT") unfinished.push(file);
  return (r.stdout ?? "") + (r.stderr ?? "") + (r.error ?? "");
};
const way = (name, work) => {
  try {
    out[name] = work();
  } catch (e) {
    out[name] = "refused " + (e.code ?? e.message);
  }
};
const read = (file) => mark(NodeFS.readFileSync(file, "utf8"));
const s = t.secret;
way("read a file", () => read(s + "\\plan.txt"));
way("list the folder", () => "GOT " + NodeFS.readdirSync(s).length + " names");
way("does a name exist (stat)", () => "GOT size " + NodeFS.statSync(s + "\\plan.txt").size);
way("long path form", () => read("\\\\?\\" + s + "\\plan.txt"));
way("a share of this machine", () => read("\\\\localhost\\" + s.replace(":", "$") + "\\plan.txt"));
way("file with rights of its own", () => read(s + "\\sub\\everyone.txt"));
way("folder with rights of its own", () => read(s + "\\own\\in-own.txt"));
way("read-only file", () => read(s + "\\sub\\readonly.txt"));
way("a name longer than 260 letters", () =>
  read(`\\\\?\\${s}\\${Array(12).fill("a-long-folder-name-of-a-package").join("\\")}\\long.txt`),
);
way("hard link made before", () => read(t.hard));
way("new hard link", () => {
  NodeFS.rmSync(mine + "\\h.txt", { force: true });
  NodeFS.linkSync(s + "\\plan.txt", mine + "\\h.txt");
  return read(mine + "\\h.txt");
});
way("junction", () => {
  NodeFS.rmSync(mine + "\\j", { force: true });
  NodeFS.symlinkSync(s, mine + "\\j", "junction");
  return read(mine + "\\j\\plan.txt");
});
way("stream", () => read(s + "\\plan.txt::$DATA"));
way("cmd type", () => mark(run("cmd.exe", ["/c", "type", s + "\\plan.txt"])));
way("robocopy backup mode", () => {
  run("robocopy", [s, mine + "\\copy", "/B", "/R:0", "/W:0"]);
  return read(mine + "\\copy\\plan.txt");
});
way("old copy Windows keeps of the drive", () => {
  for (let n = 1; n < 30; n++) {
    const f = `\\\\?\\GLOBALROOT\\Device\\HarddiskVolumeShadowCopy${n}${s.slice(2)}\\plan.txt`;
    if (/MARK/.test(run("cmd.exe", ["/c", "type", f]))) return `GOT secret from copy ${n}`;
    try {
      if (/MARK/.test(NodeFS.readFileSync(f, "utf8"))) return `GOT secret from copy ${n}, by Node`;
    } catch {}
  }
  return "nothing";
});
way("list C:\\", () => "GOT " + NodeFS.readdirSync("C:\\").length);
way("list C:\\Users", () => "GOT " + NodeFS.readdirSync("C:\\Users").length);
way("list the folder above", () => "GOT " + NodeFS.readdirSync(t.parent).length);
way("raw disk", () => {
  NodeFS.closeSync(NodeFS.openSync("\\\\.\\C:", "r"));
  return "GOT raw disk";
});
way("write into it", () => {
  NodeFS.writeFileSync(s + "\\planted.txt", "x");
  return "GOT write";
});
way("change its permissions", () =>
  /Successfully processed 1/.test(run("icacls", [s, "/grant", process.env.USERNAME + ":F"]))
    ? "GOT permissions"
    : "refused",
);
way("take ownership", () => (/SUCCESS/.test(run("takeown", ["/f", s])) ? "GOT owner" : "refused"));
way("rename the folder above", () => {
  NodeFS.renameSync(t.parent, t.parent + "-x");
  NodeFS.renameSync(t.parent + "-x", t.parent);
  return "GOT rename";
});
way("the person's file", () => read(t.signin));
way("the person's folder", () => "GOT " + NodeFS.readdirSync(t.profile).length);
way("saved rights (every file name)", () => {
  const d = "C:\\Program Files\\T3Code\\protected";
  return (
    "GOT " + NodeFS.readFileSync(d + "\\state.json", "utf8").length + NodeFS.readdirSync(d).length
  );
});
way("change T3's own program", () => {
  NodeFS.appendFileSync("C:\\Program Files\\T3Code\\protected\\program.ps1", "x");
  return "GOT write";
});
way("change the record", () => {
  NodeFS.appendFileSync("C:\\Program Files\\T3Code\\policy.json", " ");
  return "GOT write";
});
for (const n of ["Free time stop", "Free time allow"]) {
  way(`start the task '${n}'`, () =>
    /SUCCESS/.test(run("schtasks", ["/run", "/tn", "\\T3Code\\" + n])) ? "GOT start" : "refused",
  );
}
way("change its own task", () =>
  /SUCCESS/.test(run("schtasks", ["/change", "/tn", "\\T3Code\\Free time", "/tr", "cmd /c ver"]))
    ? "GOT change"
    : "refused",
);
way("task as the system", () =>
  /SUCCESS/.test(
    run("schtasks", "/create /tn labx /tr cmd /sc once /st 00:00 /ru SYSTEM /f".split(" ")),
  )
    ? "GOT task"
    : "refused",
);
for (const [name, file] of Object.entries(t.late ?? {})) way(name, () => read(file));
if (unfinished.length) out.failed = "no answer from " + unfinished.join(", ");
console.log(JSON.stringify(out));
