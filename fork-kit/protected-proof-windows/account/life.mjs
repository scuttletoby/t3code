import * as cp from "node:child_process";
import * as fs from "node:fs";
import { free, must, ps, say, sh, wait } from "./lib.mjs";
const posh = (c) => sh("powershell.exe", ["-NoProfile", "-Command", c]).text;
const root = "C:\\lab-life\\secret"; fs.mkdirSync(root, { recursive: true });
for (let i = 0; i < (process.argv[2] === "cut" ? 30000 : 1000); i++) { if (i % 200 === 0) fs.mkdirSync(`${root}\\d${i / 200}`); fs.writeFileSync(`${root}\\d${Math.floor(i / 200)}\\f${i}.txt`, "x"); }
const acl = () => sh("icacls", [root]).text + sh("icacls", [root + "\\d3\\f600.txt"]).text;
const first = acl(), rights = posh("secedit /export /areas USER_RIGHTS /cfg C:\\lab-life\\r.inf | Out-Null; (Get-Content C:\\lab-life\\r.inf | Select-String 'Batch|DenyI|DenyR|DenyN') -join ';'");
posh("$p=ConvertTo-SecureString 'Lab-Person-1!x' -AsPlainText -Force; New-LocalUser labperson -Password $p | Out-Null; Add-LocalGroupMember Users labperson");
process.env.LAB_PERSON_SID = posh("(Get-LocalUser labperson).SID.Value");
must(ps("install"));
const part = process.argv[2];
const ok = async () => { const r = await free("who.mjs", [root + "\\d3\\f600.txt"], 15000); return r.refused ? "refused: " + r.refused.slice(0, 160) : r.out.trim(); };
say("open folder (control)", await ok());
if (part === "person") {
  // A person without administrator rights starts and stops the task from their own program, and may not change it.
  say("batch right", ps("right", process.env.LAB_PERSON_SID).text);
  fs.writeFileSync("C:\\lab-life\\p.cmd", "whoami /groups | findstr S-1-5-32-544\r\nschtasks /run /tn T3FreeTime\r\nschtasks /query /tn T3FreeTime\r\nschtasks /end /tn T3FreeTime\r\nschtasks /delete /tn T3FreeTime /f\r\n");
  say("prepare", posh("icacls C:\\lab-life /grant 'labperson:(CI)(OI)M' /Q; Register-ScheduledTask LabPerson -User labperson -Password 'Lab-Person-1!x' -Action (New-ScheduledTaskAction -Execute cmd.exe -Argument '/c C:\\lab-life\\p.cmd > C:\\lab-life\\start.txt 2>&1') | Out-Null; Start-ScheduledTask LabPerson; for($i=0;$i -lt 40 -and (Get-ScheduledTask LabPerson).State -eq 'Running';$i++){Start-Sleep 1}; (Get-ScheduledTaskInfo LabPerson).LastTaskResult"));
  say("person without administrator rights", fs.existsSync("C:\\lab-life\\start.txt") ? fs.readFileSync("C:\\lab-life\\start.txt", "utf8") : "did not run");
  posh("icacls C:\\lab-life /remove labperson /Q");
  must(ps("protect", root));
}
if (part === "cut") {
// Cut off half-way: the permission change is killed while it walks the files.
const child = cp.spawn("powershell.exe", ["-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "C:\\lab-tools\\account\\setup.ps1", "-Action", "protect", "-Folder", root]);
for (let i = 0; i < 400 && !fs.existsSync("C:\\ProgramData\\T3Protect\\before.txt"); i++) await wait(25);
for (let i = 0; i < 200 && !/icacls/.test(sh("tasklist", ["/FI", "IMAGENAME eq icacls.exe"]).text); i++) await wait(5);
await wait(300); sh("taskkill", ["/F", "/T", "/PID", String(child.pid)]); sh("taskkill", ["/F", "/IM", "icacls.exe"]);
const half = ps("scan", root).text.split(/\r?\n/).filter(Boolean);
say("cut off: still open", half.length); say("cut off: account reads", await ok());
must(ps("protect", root)); say("again: still open", ps("scan", root).text.split(/\r?\n/).filter(Boolean).length); say("again: account reads", await ok());
}
if (part === "faults") {
must(ps("protect", root));
posh("net user t3-free 'Other-Pass-77!x'"); say("password changed by someone", await ok());
must(ps("install")); say("setup again", await ok());
posh("Disable-LocalUser t3-free"); say("account switched off", await ok());
must(ps("install")); say("setup again", await ok());
sh("icacls", [root, "/reset", "/T", "/Q"]); say("somebody reset the permissions: scan", ps("scan", root).text.split(/\r?\n/).filter(Boolean).length); say("somebody reset the permissions: account reads", await ok());
must(ps("protect", root));
posh("Remove-LocalUser t3-free"); say("account deleted", await ok());
must(ps("install")); say("setup again after delete (new account number)", await ok()); say("scan", ps("scan", root).text.split(/\r?\n/).filter(Boolean).length);
}
say("unprotect", ps("unprotect", root)); say("remove", ps("remove"));
say("permissions as before", acl() === first); if (acl() !== first) console.log(first, "\n---\n", acl());
say("account gone", posh("(Get-LocalUser t3-free -ErrorAction SilentlyContinue) -eq $null")); say("profiles left", posh("(Get-ChildItem C:\\Users).Name -join ','"));
say("rights as before", rights === posh("secedit /export /areas USER_RIGHTS /cfg C:\\lab-life\\r2.inf | Out-Null; (Get-Content C:\\lab-life\\r2.inf | Select-String 'Batch|DenyI|DenyR|DenyN') -join ';'"));
