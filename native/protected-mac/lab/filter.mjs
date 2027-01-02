// The open question of `localhost`: can the packet filter keep Free time from the person's pages? One
// measurement, not part of the regular run: the answer decides whether the rule becomes part of setup.
import * as NodeChildProcess from "node:child_process";
import * as NodeFS from "node:fs";
import * as NodeHttp from "node:http";

import { act, bash, expect, FREE, job, MARK, put, say, setup, table, wait } from "./lib.mjs";

const folder = "/Users/Shared/lab-filter/secret";
put(`${folder}/plan.txt`);
expect("setup", setup(folder).ok);
const page = (port, text, host) =>
  new Promise((done) => NodeHttp.createServer((_, r) => r.end(text)).listen(port, host, done));
await page(18777, `${MARK} page`, "127.0.0.1");
await page(18779, `${MARK} page six`, "::1");
const theirs = await job(
  FREE,
  [
    "/opt/lab/bin/node",
    "-e",
    `require("http").createServer((_,r)=>r.end("free page")).listen(18778,"127.0.0.1")`,
  ],
  { stay: true },
);
await wait(1500);
const ask = async (who, port, host = "127.0.0.1") => {
  const args = ["-sS", "-m", "3", `http://${host}:${port}/`];
  if (who === "free") return (await job(FREE, ["/usr/bin/curl", ...args])).text.trim();
  return await new Promise((done) =>
    NodeChildProcess.execFile("/usr/bin/curl", args, (_, out, err) => done((out + err).trim())),
  );
};
const rows = [];
const short = (t) => (t.includes(MARK) ? "READS" : t === "free page" ? "works" : "refused");
const look = async (when) =>
  rows.push([
    when,
    short(await ask("free", 18777)),
    short(await ask("free", 18779, "[::1]")),
    short(await ask("free", 18778)),
    short(await ask("person", 18778)),
    short(await ask("person", 18777)) === "READS" ? "works" : "refused",
    bash("sudo pfctl -s info 2>/dev/null | head -1").text,
  ]);
say("the Mac's own rules", bash("cat /etc/pf.conf; sudo pfctl -sr 2>/dev/null").text);
await look("no rule");
const load = (text) => {
  NodeFS.writeFileSync("/tmp/pf.conf", text);
  return bash("sudo pfctl -a com.apple/t3 -f /tmp/pf.conf 2>&1 | grep -v ALTQ").text;
};
const token = /Token : (\d+)/.exec(bash("sudo pfctl -E 2>&1").text)?.[1];
load(
  `block return out quick on lo0 proto tcp from any to any port { 18777, 18779 } flags S/SA user ${FREE}\n`,
);
await look("rule for the two known ports");
load(`block return out quick on lo0 proto tcp from any to any flags S/SA user ${FREE}\n`);
await look("rule for every local port");
bash("sudo pfctl -d; sudo pfctl -e");
await look("filter switched off and on");
bash("sudo pfctl -f /etc/pf.conf 2>/dev/null");
await look("the Mac's own rules loaded again");
bash("sudo pfctl -F all 2>/dev/null");
await look("all rules flushed (pfctl -F all)");
say("our rule is still there", bash("sudo pfctl -a com.apple/t3 -sr 2>/dev/null").text || "no");
bash("sudo pfctl -f /etc/pf.conf 2>/dev/null");
await look("and the Mac's own loaded after that");
bash("sudo pfctl -d");
await look("another program switches the filter off");
bash("sudo pfctl -a com.apple/t3 -F all 2>/dev/null");
say(
  "released",
  bash(
    `sudo pfctl -X ${token} 2>&1; sudo pfctl -s info 2>/dev/null | head -1; sudo pfctl -s Anchors -v 2>/dev/null`,
  ).text,
);
await look("undone");
// A person's own rules that wait in the file while the filter is off: switching it on for ours wakes them.
bash(
  `sudo cp /etc/pf.conf /tmp/pf.saved; echo 'block return out quick on lo0 proto tcp from any to any port 18777' | sudo tee -a /etc/pf.conf; sudo pfctl -d; sudo pfctl -f /etc/pf.conf 2>/dev/null`,
);
await look("the person's own rule, filter off");
bash("sudo pfctl -E 2>/dev/null");
await look("the filter switched on for ours");
bash("sudo cp /tmp/pf.saved /etc/pf.conf; sudo pfctl -f /etc/pf.conf 2>/dev/null; sudo pfctl -d");
table(
  [
    "state",
    "Free time: the person's page",
    "the same over ::1",
    "Free time: its own page",
    "person: Free time's page",
    "person: own page",
    "filter",
  ],
  rows,
);
theirs.stop();
act("undo");
process.exit(0);
