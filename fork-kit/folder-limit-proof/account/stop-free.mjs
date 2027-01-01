import * as cp from "node:child_process";
import * as fs from "node:fs";
const me = "C:\\lab-tools\\account\\stop-free.mjs", kind = process.argv[2];
if (kind) setInterval(() => fs.writeFileSync(`C:\\T3FreeTime\\projects\\beat-${kind}`, "x"), 300);
else {
  cp.spawn(process.execPath, [me, "child"], { stdio: "ignore" });
  cp.spawn(process.execPath, [me, "detached"], { stdio: "ignore", detached: true }).unref();
  const r = cp.spawnSync("powershell.exe", ["-NoProfile", "-Command", `(Invoke-CimMethod Win32_Process -MethodName Create -Arguments @{CommandLine='"${process.execPath}" ${me} wmi'}).ReturnValue`], { encoding: "utf8" });
  console.log(r.stdout, r.stderr);
  setInterval(() => {}, 1000);
}
