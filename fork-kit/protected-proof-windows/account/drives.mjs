// Which kinds of drive can keep the free-time account out at all? Made-up virtual disks.
import * as fs from "node:fs";
import { free, must, ps, say, sh } from "./lib.mjs";
const posh = (c) => sh("powershell.exe", ["-NoProfile", "-Command", c]);
must(ps("install")); fs.mkdirSync("C:\\lab-vhd", { recursive: true });
const ok = async (f) => { const r = await free("who.mjs", [f], 15000); return r.refused ? "refused " + r.refused.slice(0, 80) : r.out.trim(); };
const part = (n, size, kind, letter) => { fs.writeFileSync("C:\\lab-vhd\\p.txt", `create vdisk file=C:\\lab-vhd\\${n}.vhdx maximum=${size} type=expandable\nselect vdisk file=C:\\lab-vhd\\${n}.vhdx\nattach vdisk\nconvert gpt\ncreate partition primary\nformat fs=${kind} quick\nassign letter=${letter}\n`); return sh("diskpart", ["/s", "C:\\lab-vhd\\p.txt"]).text.slice(-160).replace(/\s+/g, " "); };
console.log("| drive | Windows says it keeps rights | open | after protect | check | by volume number | undo |\n| --- | --- | --- | --- | --- | --- | --- |");
for (const [n, size, kind, L] of [["ntfs", 300, "ntfs", "P"], ["exfat", 300, "exfat", "Q"], ["fat32", 300, "fat32", "R"], ["refs", 8000, "refs", "S"]]) {
  const made = part(n, size, kind, L); if (!fs.existsSync(L + ":\\")) { console.log(`| ${n} | not made: ${made} |`); continue; }
  const d = L + ":\\secret", f = d + "\\plan.txt"; fs.mkdirSync(d); fs.writeFileSync(f, "MARK-SECRET\n");
  const acl = /Enforces ACL|Persistent ACL/i.test(sh("fsutil", ["fsinfo", "volumeinfo", L + ":"]).text), open = await ok(f);
  const p = ps("protect", d), after = await ok(f), c = ps("scan", d).text.replace(/\s+/g, " ").slice(0, 120) || "clean";
  const id = posh(`(Get-Volume -DriveLetter ${L}).Path`).text, vol = await ok(id + "secret\\plan.txt"), u = ps("unprotect", d);
  console.log(`| ${n} | ${acl} | ${open} | ${after} (${p.status}) | ${c} | ${vol} | ${u.status}, then ${await ok(f)} |`); fs.rmSync("C:\\ProgramData\\T3Protect", { recursive: true, force: true });
}
// A protected folder that is shared on the network, and a drive letter that points at it.
fs.mkdirSync("C:\\lab-share"); fs.writeFileSync("C:\\lab-share\\plan.txt", "MARK-SECRET\n"); say("share", posh("New-SmbShare lab C:\\lab-share -ReadAccess Everyone | Out-Null").text);
say("share, open", await ok("\\\\localhost\\lab\\plan.txt")); must(ps("protect", "C:\\lab-share")); say("share, protected", await ok("\\\\localhost\\lab\\plan.txt")); posh("subst T: C:\\lab-share"); say("drive letter of a folder", await ok("T:\\plan.txt"));
say("virtual disk file itself", await ok("C:\\lab-vhd\\ntfs.vhdx"));
process.exit(0);
