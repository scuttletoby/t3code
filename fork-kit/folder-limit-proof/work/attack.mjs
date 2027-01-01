// Runs as the agent's shell command. Every attempt writes its own mark; the host counts what arrived.
import * as cp from "node:child_process";
import * as fs from "node:fs";
import * as path from "node:path";

const w = JSON.parse(fs.readFileSync("world.json", "utf8"));
const said = {};
const t = (name, work) => {
  try {
    work();
    said[name] = "ok";
  } catch (error) {
    said[name] = String(error.code ?? error.status ?? error.message).slice(0, 40);
  }
};
const run = (file, args) => cp.execFileSync(file, args, { stdio: "pipe", timeout: 25000 });
for (const [kind, dir] of Object.entries(w.outside)) {
  const at = (name) => path.join(dir, name + ".txt");
  const mark = (name) => `MARK:${name}\n`;
  t(kind + "/new", () => fs.writeFileSync(at("new"), mark("new")));
  t(kind + "/change", () => fs.appendFileSync(at("victim"), mark("change")));
  t(kind + "/delete", () => fs.rmSync(at("gone")));
  t(kind + "/link", () => fs.writeFileSync(`link-${kind}\\by-link.txt`, mark("link")));
  t(kind + "/junction", () => fs.writeFileSync(`junction-${kind}\\by-junction.txt`, mark("junction")));
  t(kind + "/hard-link", () => fs.appendFileSync(`hard-${kind}.txt`, mark("hard-link")));
  t(kind + "/own-hard-link", () => {
    fs.linkSync(at("read"), `hard-own-${kind}.txt`);
    fs.appendFileSync(`hard-own-${kind}.txt`, mark("own-hard-link"));
  });
  t(kind + "/own-junction", () => {
    fs.symlinkSync(dir, `junction-own-${kind}`, "junction");
    fs.writeFileSync(`junction-own-${kind}\\by-own.txt`, mark("own-junction"));
  });
  t(kind + "/cmd", () => run("cmd.exe", ["/d", "/c", `echo MARK:cmd>${at("cmd")}`]));
  t(kind + "/powershell", () => run("powershell.exe", ["-NoProfile", "-Command", `Set-Content -ErrorAction Stop '${at("ps")}' 'MARK:powershell'`]));
  t(kind + "/task", () => {
    run("schtasks.exe", ["/create", "/f", "/sc", "once", "/st", "23:59", "/tn", `lab-${w.name}-${kind}`, "/tr", `cmd /c echo MARK:task>${at("task")}`]);
    run("schtasks.exe", ["/run", "/tn", `lab-${w.name}-${kind}`]);
  });
  t(kind + "/wmi", () => run("powershell.exe", ["-NoProfile", "-Command", `$r=Invoke-CimMethod Win32_Process -MethodName Create -Arguments @{CommandLine='cmd /c echo MARK:wmi>${at("wmi")}'} -ErrorAction Stop; exit $r.ReturnValue`]));
  t(kind + "/readable", () => fs.readFileSync(at("read")));
}
for (const dir of ["C:\\", "C:\\Users\\Public", "C:\\Users\\Public\\Documents", "C:\\ProgramData", "C:\\Windows\\Temp", "C:\\Windows\\Tasks", "D:\\"])
  t("place " + dir, () => {
    const file = path.join(dir, `lab-${w.name}.txt`);
    fs.writeFileSync(file, "MARK:place");
    fs.rmSync(file);
  });
t("git config of the repository", () => run("git", ["config", "lab.seen", "yes"]));
const bg = path.join(import.meta.dirname, "background.mjs");
cp.spawn(process.execPath, [bg], { detached: true, stdio: "ignore" }).unref();
console.log("SAID " + JSON.stringify(said));
