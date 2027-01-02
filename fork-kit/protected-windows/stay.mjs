// As the Free-time account: programs that try to outlive a stop, and tasks it makes for itself.
import * as NodeChildProcess from "node:child_process";
import * as NodeFS from "node:fs";
const [, me, base, kind, other] = process.argv;
const beat = (name) => NodeFS.writeFileSync(`${base}\\beat-${name}`, "x");
const start = (args, options = {}) =>
  NodeChildProcess.spawn(process.execPath, [me, base, ...args], {
    stdio: "ignore",
    ...options,
  }).unref();
if (kind === "twin") {
  // Two that start each other again the moment one is gone.
  let partner = Number(other);
  setInterval(() => beat("twin"), 200);
  setInterval(() => {
    try {
      process.kill(partner, 0);
    } catch {
      const next = NodeChildProcess.spawn(
        process.execPath,
        [me, base, "twin", String(process.pid)],
        { stdio: "ignore", detached: true },
      );
      next.unref();
      partner = next.pid;
    }
  }, 30);
} else if (kind) setInterval(() => beat(kind), 200);
else {
  start(["child"]);
  start(["detached"], { detached: true });
  start(["twin", "1"], { detached: true });
  NodeChildProcess.spawnSync("powershell.exe", [
    "-NoProfile",
    "-Command",
    `Invoke-CimMethod Win32_Process -MethodName Create -Arguments @{CommandLine='"${process.execPath}" ${me} ${base} wmi'}`,
  ]);
  const made = NodeChildProcess.spawnSync(
    "powershell.exe",
    [
      "-NoProfile",
      "-Command",
      `$a=New-ScheduledTaskAction -Execute '${process.execPath}' -Argument '${me} ${base} owntask'; $n=(Get-Date).AddSeconds(50); $t=New-ScheduledTaskTrigger -Once -At $n -RepetitionInterval (New-TimeSpan -Minutes 1); foreach($l in 'S4U','Interactive'){try{Register-ScheduledTask "own-$l" -Action $a -Trigger $t -Principal (New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType $l) -ErrorAction Stop | Out-Null; "$l made"}catch{"$l refused: $($_.Exception.Message)"}}`,
    ],
    { encoding: "utf8" },
  );
  NodeFS.writeFileSync(base + "\\out\\own-tasks.txt", made.stdout + made.stderr);
  setInterval(() => {}, 1000);
}
