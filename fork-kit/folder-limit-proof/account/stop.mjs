// Does stopping the task stop everything the free-time account started, and what keeps its profile folder after removal?
import * as fs from "node:fs";
import { free, must, ps, say, sh, wait } from "./lib.mjs";
const posh = (c) => sh("powershell.exe", ["-NoProfile", "-Command", c]).text;
must(ps("install"));
free("stop-free.mjs", [], 100000);
const beat = (n) => { try { return Date.now() - fs.statSync(`C:\\T3FreeTime\\projects\\beat-${n}`).mtimeMs < 1500; } catch { return false; } };
const alive = () => Object.fromEntries(["child", "detached", "wmi"].map((n) => [n, beat(n)]));
for (let i = 0; i < 40 && !(beat("child") && beat("detached") && beat("wmi")); i++) await wait(500);
say("running", alive());
say("end", sh("schtasks", ["/end", "/tn", "T3FreeTime"]).text); await wait(3000); say("after ending the task", alive());
say("remove", ps("remove").text); say("still running after removal", alive());
say("left", posh("(Get-ChildItem C:\\Users -Directory).Name -join ','"));
say("registry loaded", posh("(Get-ChildItem Registry::HKEY_USERS).PSChildName -join ','"));
say("profile list", posh("Get-CimInstance Win32_UserProfile | ForEach-Object { $_.LocalPath + ' loaded=' + $_.Loaded }"));
say("locked file", posh("Remove-Item -Recurse -Force C:\\Users\\t3-free 2>&1 | Select-Object -First 3 | Out-String"));
say("left after a plain delete", posh("(Get-ChildItem C:\\Users -Directory).Name -join ','"));
process.exit(0);
