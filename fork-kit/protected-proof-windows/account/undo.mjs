// Is undo exact? Inherited rights, a file with an extra right, a folder that takes nothing from above, and a file made while protected.
import * as fs from "node:fs";
import { must, ps, say, sh } from "./lib.mjs";
const root = "C:\\lab-undo\\secret"; for (let d = 0; d < 20; d++) { fs.mkdirSync(`${root}\\d${d}`, { recursive: true }); for (let i = 0; i < 50; i++) fs.writeFileSync(`${root}\\d${d}\\f${i}.txt`, "x"); }
sh("icacls", [root + "\\d1\\f1.txt", "/grant", "Everyone:R"]); sh("icacls", [root + "\\d2", "/inheritance:d"]); sh("icacls", [root + "\\d2", "/remove", "Users"]);
const all = () => sh("icacls", [root, "/T", "/Q"]).text; const first = all();
must(ps("install")); say("protect", must(ps("protect", root)).ms + " ms"); fs.writeFileSync(root + "\\d3\\new.txt", "x"); say("check", ps("scan", root).text.split(/\r?\n/).filter(Boolean).slice(0, 4).join(", ") || "clean"); const sddl = () => sh("powershell.exe", ["-NoProfile", "-Command", "(Get-Acl C:\\).Sddl; (Get-Acl C:\\Users).Sddl"]).text, c0 = sddl(); ps("quiet", root + ";C:\\Users\\x"); const c1 = sddl(); say("C:\\ and C:\\Users get one line and nothing else", [c0.slice(0, 60), c1.slice(0, 60), c1.replace(/\(D;;[^)]*\)/g, "") === c0.replace(/\(D;;[^)]*\)/g, "")]);
const again = ps("protect", root); say("protect twice", again.status); const u = ps("unprotect", root); say("undo", [u.ms, u.text]);
const fresh = sh("icacls", [root + "\\d3\\new.txt"]).text; fs.rmSync(root + "\\d3\\new.txt"); const last = all();
say("every file's rights exactly as before", first === last); if (first !== last) { const a = first.split("\n"), b = last.split("\n"); console.log(a.length, b.length, a.map((x, i) => [x, b[i]]).filter(([x, y]) => x !== y).slice(0, 8)); }
say("a file made meanwhile", fresh); process.exit(0);
