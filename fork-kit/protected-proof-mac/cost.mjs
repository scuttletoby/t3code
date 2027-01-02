// How long protect, check and undo take, and a cut in the middle of the files. usage: cost.mjs <files>
import * as fs from "node:fs";
import * as cp from "node:child_process";
import * as os from "node:os";
import { acct, bash, FREE, must, root, say, table, wait } from "./lib.mjs";
const n = Number(process.argv[2]), d = os.homedir() + "/projects/big", rows = [];
for (let i = 0; i < n; i++) { const dir = `${d}/d${i % 300}`; if (i < 300) fs.mkdirSync(dir, { recursive: true }); fs.writeFileSync(`${dir}/f${i}.txt`, "MARK-SECRET\n"); }
const count = () => bash(`find '${d}' ! -acl ! -type l | wc -l`).text, reads = () => (/MARK/.test(root("-n", "-u", FREE, "cat", `${d}/d0/f0.txt`).text) ? "READS" : "refused");
must(acct("install", os.userInfo().username)); rows.push(["before", "", count(), reads()]);
const p = cp.spawn("sudo", ["/opt/lab/account.sh", "protect", d], { stdio: "ignore", detached: true });
for (let i = 0; i < 200 && reads() === "READS"; i++) await wait(20);
await wait(n > 50000 ? 2500 : n / 60); bash("sudo pkill -KILL -P $(pgrep -f 'account.sh protect' | head -1); sudo pkill -KILL -f 'account.sh protect'; sudo pkill -KILL xargs"); await wait(300);
rows.push(["cut off in the middle", "", count(), reads()]); say("check then", acct("check").text.slice(0, 200));
for (const [v, a] of [["protect", [d]], ["check", []], ["protect again", [d]], ["undo", []]]) { const r = acct(v.split(" ")[0], ...a); rows.push([v, r.ms + " ms " + r.text.split("\n").at(-1).slice(0, 60), count(), reads()]); }
table([n + " files", "time", "files without an entry", "the account"], rows); acct("remove"); process.exit(0);
