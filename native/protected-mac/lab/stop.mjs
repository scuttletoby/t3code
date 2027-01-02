// What outlives an ordinary stop, and whether the program's own stop ends everything.
import * as NodeFS from "node:fs";

import {
  act,
  BASE,
  bash,
  end,
  expect,
  FREE,
  MARK,
  me,
  must,
  press,
  put,
  root,
  say,
  setup,
  sh,
  table,
  wait,
} from "./lib.mjs";

const folder = "/Users/Shared/lab-stop/secret";
put(`${folder}/plan.txt`, `${MARK} one\n`);
put(`${folder}/more.txt`, `${MARK} two\n`);
const names = [
  "child",
  "detached",
  "nohup",
  "hydra",
  "own-launch-agent",
  "launchctl-submit",
  "crontab",
  "at",
  "ssh",
];
const beats = (name) => {
  const r = root("stat", "-f", "%m", `/Users/${FREE}/beat/${name}`);
  return r.status === 0 && Date.now() / 1000 - Number(r.text) < 2.5;
};
const alive = () => names.filter(beats);
const held = (o) => {
  NodeFS.writeFileSync("/tmp/held.json", JSON.stringify(o));
  must(bash("sudo cp /tmp/held.json /opt/lab/held.json; sudo chmod 644 /opt/lab/held.json"));
};
const holds = () => {
  try {
    const now = JSON.parse(root("cat", `/Users/${FREE}/beat/held`).out);
    return Date.now() - now.at < 2000 ? `${now.openFile} / ${now.fromItsWorkingFolder}` : "ended";
  } catch {
    return "none";
  }
};
const processes = () => Number(bash(`ps -axo user= | grep -c '^${FREE}'`).text);
held({ file: `${folder}/plan.txt`, dir: folder });
const freeTime = ["/opt/lab/bin/node", "/opt/lab/escape.mjs"];
const done = setup(folder, { freeTime });
expect("setup with a program for Free time", done.ok, done.raw);
// macOS starts helpers of its own (cfprefsd, distnoted) for every account that runs anything.
const own = () =>
  bash(`ps -axo user=,comm= | grep '^${FREE}' | grep -vE ' (/usr/sbin|/usr/libexec|/System)/'`)
    .text;
expect("setup starts nothing", own() === "" && !done.running, own());

// Round 1: timed jobs and the network sign-in opened by hand, as an account of a Mac has them by itself,
// and the folder open while it starts, so that it holds files from before.
bash(
  `sudo sed -i '' /^${FREE}$/d /private/var/at/cron.deny /private/var/at/at.deny; sudo pwpolicy -u ${FREE} -enableuser; sudo dseditgroup -o delete com.apple.access_ssh; sudo launchctl enable system/com.vix.cron`,
);
expect("the check notices both", act("check").ok === false);
expect("start refuses then", act("start").ok === false && own() === "", own());
bash(
  `chmod -R -N '${folder}'; chmod 755 '${folder}'; sudo launchctl enable system/codes.t3.freetime; sudo launchctl bootstrap system /Library/LaunchDaemons/codes.t3.freetime.plist; sudo launchctl kickstart system/codes.t3.freetime`,
);
for (let i = 0; i < 75 && !(beats("crontab") && beats("child") && beats("ssh")); i++)
  await wait(1000);
const rows = [["running", alive().join(", "), holds()]];
expect(
  "the escapes run",
  ["child", "detached", "hydra", "crontab", "ssh"].every(beats),
  alive().join(", "),
);
expect("and hold an open file", holds().includes(MARK), holds());
bash(`chmod 700 '${folder}'; chmod -R +a "user:${FREE} deny read,execute" '${folder}'`);
await wait(1000);
expect("rights alone do not end what is open", holds().includes(MARK));
root("launchctl", "bootout", "system/codes.t3.freetime");
await wait(3000);
rows.push(["the job ended the ordinary way", alive().join(", "), holds()]);
expect("an ordinary stop leaves some", alive().length > 0, alive().join(", "));
const stopped = press("stop");
const left = processes();
await wait(3000);
rows.push([`the person's stop (${stopped.took} ms)`, alive().join(", ") || "nothing", holds()]);
expect(
  "the person's stop ends all of it",
  stopped.ok && left === 0 && alive().length === 0 && !holds().includes(MARK),
  `${stopped.took} ms, left ${left} ${alive()}`,
);
await wait(62_000);
expect("still nothing after a full cron minute", processes() === 0 && alive().length === 0);

// Round 2 as setup leaves it.
bash("sudo launchctl bootout system/codes.t3.lab 2>/dev/null");
root("rm", "-rf", `/Users/${FREE}/beat`);
const again = act("repair");
expect("repair", again.ok, again.raw);
const started = press("start");
expect(
  "the person starts Free time",
  started.ok && started.running,
  `${started.took} ms ${started.why ?? ""}`,
);
await wait(9000);
rows.push(["started again, as set up", alive().join(", "), holds()]);
expect(
  "it runs, without timed jobs and network sign-in",
  beats("child") && !beats("crontab") && !beats("at") && !beats("ssh"),
  alive().join(", "),
);
expect("it holds nothing of the project", !holds().includes(MARK), holds());
const twice = press("stop");
expect("stop", twice.ok && processes() === 0, `${twice.took} ms`);
expect("stop once more", press("stop").ok);
const ssh = bash(
  `sudo cp /Users/${FREE}/.ssh/k /tmp/k; sudo chown ${me} /tmp/k; chmod 600 /tmp/k; ssh -i /tmp/k -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o BatchMode=yes ${FREE}@127.0.0.1 id -un 2>&1 | tail -1`,
).text;
expect("a key it left behind does not open the stopped account", ssh !== FREE, ssh);
// A stop that comes while a start is still testing: nothing may run afterwards.
for (let i = 0; i < 5; i++) {
  const start = sh("/bin/bash", [
    "-c",
    `'${BASE}/t3-protected' start > /tmp/start.json & sleep 0.${i}5; '${BASE}/t3-protected' stop >/dev/null; wait`,
  ]);
  await wait(300);
  expect(
    `stop ${i}50 ms into a start wins`,
    processes() === 0,
    `${start.ms} ms ${NodeFS.readFileSync("/tmp/start.json", "utf8").slice(0, 200)}`,
  );
}
table(["moment", "still running", "held open"], rows);
say("removed", act("undo").why ?? "ok");
expect(
  "after undo nothing of it runs",
  processes() === 0 && root("ls", `/Users/${FREE}`).status !== 0,
);
end();
