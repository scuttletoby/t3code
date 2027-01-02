// The person's own T3 as an always-on service: a password task of an ordinary account that never signed in, next to the free-time account. Both in session 0.
import * as fs from "node:fs";
import { must, ps, say, sh, wait } from "./lib.mjs";
const posh = (c) => sh("powershell.exe", ["-NoProfile", "-Command", c]).text;
const step = process.argv[2] ?? "all";
export const secret = "C:\\lab-work\\secret";
const phase = async (name, timeout = 150000) => {
  const done = `C:\\lab-work\\out-${name}.txt`; fs.rmSync(done, { force: true }); fs.writeFileSync("C:\\lab-work\\phase.txt", name);
  sh("schtasks", ["/Run", "/TN", "LabWork"]); const began = performance.now();
  while (performance.now() - began < timeout && !fs.existsSync(done)) await wait(200);
  await wait(1200); // the task closes
  return fs.existsSync(done) ? fs.readFileSync(done, "utf8") : "NO ANSWER " + posh("(Get-ScheduledTaskInfo LabWork).LastTaskResult");
};
if (step === "all" || step === "boot1") {
  fs.mkdirSync("C:\\lab-work", { recursive: true }); fs.mkdirSync("C:\\lab-open", { recursive: true });
  posh("$p=ConvertTo-SecureString 'Lab-Person-1!x' -AsPlainText -Force; New-LocalUser labperson -Password $p | Out-Null; Add-LocalGroupMember Users labperson");
  process.env.LAB_PERSON_SID = posh("(Get-LocalUser labperson).SID.Value"); process.env.LAB_PW = "Lab-Free-77!xQ";
  fs.writeFileSync("C:\\lab-work\\sid.txt", process.env.LAB_PERSON_SID);
  must(ps("right", process.env.LAB_PERSON_SID)); must(ps("install")); must(ps("fixed"));
  posh("icacls C:\\lab-work /inheritance:r /grant 'labperson:(OI)(CI)F' 'Administrators:(OI)(CI)F' 'SYSTEM:(OI)(CI)F' 'Users:(OI)(CI)RX' /Q");
  say("work task", posh(`Register-ScheduledTask LabWork -User labperson -Password 'Lab-Person-1!x' -Settings (New-ScheduledTaskSettingsSet -ExecutionTimeLimit 0) -Action (New-ScheduledTaskAction -Execute '${process.execPath}' -Argument 'C:\\lab-tools\\account\\work-side.mjs')${step === "boot1" ? " -Trigger (New-ScheduledTaskTrigger -AtStartup)" : ""} | Select-Object -ExpandProperty State`));
  // What each way of signing in does with the right password of the free-time account.
  say("sign in with the right password", posh(`Add-Type -Name L -Namespace W -MemberDefinition '[DllImport("advapi32",SetLastError=true)]public static extern bool LogonUser(string u,string d,string p,int t,int v,out System.IntPtr h);'; foreach($t in @{n='screen';t=2},@{n='network';t=3},@{n='task';t=4},@{n='service';t=5}){$h=[IntPtr]::Zero;$ok=[W.L]::LogonUser('t3-free','.','Lab-Free-77!xQ',$t.t,0,[ref]$h);$e=[Runtime.InteropServices.Marshal]::GetLastWin32Error(); "$($t.n)=$(if($ok){'yes'}else{'refused '+$e})"}`).replace(/\s+/g, " "));
  const before = await phase("before"); 
  say("protect", must(ps("protect", secret)).ms + " ms"); say("parents", must(ps("parents", secret)).text.slice(-60)); say("no listing above", must(ps("quiet", secret + ";C:\\Users\\labperson")).text);
  if (step === "boot1") { console.log(before); process.exit(0); }
  const after = await phase("after");
  const a = JSON.parse(before), b = JSON.parse(after);
  console.log("| way | before | protected |\n| --- | --- | --- |");
  for (const k of new Set([...Object.keys(a.attack), ...Object.keys(b.attack)])) console.log(`| ${k} | ${JSON.stringify(a.attack[k] ?? "-")} | ${JSON.stringify(b.attack[k] ?? "-")} |`);
  console.log("facts before", JSON.stringify(a.facts, null, 1)); console.log("facts protected", JSON.stringify(b.facts, null, 1));
  say("who is signed in", sh("quser", []).text); say("remove", ps("remove").text);
}
process.exit(0);
