// Each step cut off, each thing run twice, and what goes wrong later. usage: life.mjs <cuts|later|drives>
import * as fs from "node:fs";
import * as os from "node:os";
import { acct, bash, cut, FREE, free, must, root, say, sh, table, wait } from "./lib.mjs";
const part = process.argv[2], me = os.userInfo().username, home = os.homedir(), d = "/Users/Shared/lab-life/secret", rows = [];
const fill = (dir) => { fs.mkdirSync(dir + "/sub/deep", { recursive: true }); for (const f of ["plan.txt", "sub/more.txt", "sub/deep/last.txt"]) fs.writeFileSync(dir + "/" + f, "MARK-SECRET\n"); };
const exists = () => sh("id", [FREE]).status === 0;
/** The truth, not the check: what the account can really read. */
const reads = (dir = d) => (!exists() ? "no account" : ["plan.txt", "sub/deep/last.txt"].filter((f) => /MARK/.test(root("-n", "-u", FREE, "cat", dir + "/" + f).text)).length ? "READS" : "refused");
const world = () => bash(`ls -leRq '${d}'; ls -led '${home}' '${d}/..'; ls /Users /Library/LaunchDaemons /private/var/at; dscl . -list /Users; dscl . -list /Groups; ls -la '/Library/Application Support'`).text.replace(/^total.*$/gm, "").replace(/^(d.*|-.*) \d+ \w+ +\d+ [\d:]+ /gm, (l) => l.slice(0, 11) + " ");
const last = (r) => r.text.split("\n").filter((l) => !/Killed|stopped after/.test(l)).slice(-1)[0] ?? "";
if (part === "cuts") {
  fill(d); const clean = world();
  const through = async (verb, arg, prepare) => {
    for (let n = 1; n < 20; n++) {
      prepare(); const r = cut(n, verb, ...arg), wasCut = /cut before step/.test(r.text); if (!wasCut) break;
      const truth = reads(), check = last(acct("check")), stopped = exists() && bash(`ps -axo user= | grep -c '^${FREE}'`).text;
      const again = acct(verb, ...arg), twice = acct(verb, ...arg), end = verb === "remove" ? (world() === clean ? "as before" : (fs.writeFileSync("/tmp/a", clean), fs.writeFileSync("/tmp/b", world()), "DIFFERENT " + bash("diff /tmp/a /tmp/b").text.slice(0, 300))) : verb === "undo" ? reads() : last(acct("check"));
      rows.push([verb, /step (\d+: .*)/.exec(r.text)[1], truth, check.slice(0, 90), `${again.status} ${last(again).slice(0, 60)}`, `${twice.status}`, end.slice(0, 160)]);
      if (/^PROTECTED/.test(check) && truth === "READS") say("LIE", n);
    }
  };
  const gone = () => { acct("remove"); }, in_ = () => must(acct("install", me)), safe = () => { in_(); acct("protect", d); };
  const only = process.argv[3]; 
  if (only === "install") { await through("install", [me], gone); gone(); const now = world(); say("after removal everything is as before", now === clean); if (now !== clean) { fs.writeFileSync("/tmp/a", clean); fs.writeFileSync("/tmp/b", now); say("difference", bash("diff /tmp/a /tmp/b").text); } }
  if (only === "protect") await through("protect", [d], () => { in_(); acct("undo"); });
  if (only === "undo") await through("undo", [], () => { in_(); acct("protect", d); });
  if (only === "remove") await through("remove", [], safe);
  table(["what", "cut before step", "truth then", "status then", "run again", "third run", "end"], rows);
}
if (part === "later") {
  fill(d); must(acct("install", me)); const good = () => { const r = acct("protect", d); return last(r); };
  const row = (what, how) => { const broke = typeof how === "function" ? how() : bash(how).text; const truth = reads(), check = last(acct("check")), fix = acct("repair"); rows.push([what, String(broke ?? "").slice(0, 80), truth, check.slice(0, 120), last(fix).slice(0, 120), reads()]); if (!/^PROTECTED/.test(last(fix))) { bash(`chmod -R u+rwX '${d}' 2>/dev/null`); say("put right by hand after: " + what, good()); } };
  say("protect", good()); row("nothing", "true");
  row("rights of the folder reset (chmod -R -N, 755)", `chmod -R -N '${d}'; chmod -R 755 '${d}'`);
  row("folder opened for its group only", `chmod 755 '${d}'`);
  row("a new file gets an entry that lets everyone in", `echo MARK-SECRET > '${d}/new.txt'; chmod +a "everyone allow read" '${d}/new.txt'; ls -le '${d}/new.txt'; ln '${d}/new.txt' /Users/Shared/l1; sudo -n -u ${FREE} cat /Users/Shared/l1`);
  say("that file by a link outside, after the repair", root("-n", "-u", FREE, "cat", "/Users/Shared/l1").text);
  row("everyone let in before our entry, in all files", `chmod -R +a# 0 "everyone allow read,execute" '${d}'; ls -le '${d}/plan.txt'; chmod 755 '${d}'`);
  row("home folder's entry removed", `chmod -N ~`); bash(`chmod +a "everyone deny delete" ~`);
  row("a file locked in Finder arrives", `echo MARK-SECRET > '${d}/locked.txt'; chmod -N '${d}/locked.txt'; chflags uchg '${d}/locked.txt'; ls -lO '${d}/locked.txt'`);
  row("a file that belongs to the free-time account arrives", () => { root("-n", "-u", FREE, "sh", "-c", "mkdir -p /Users/t3free/projects/x; echo MARK-SECRET > /Users/t3free/projects/x/plan.txt; ln /Users/t3free/projects/x/plan.txt /Users/t3free/link.txt"); const r = bash(`mv /Users/${FREE}/projects/x/plan.txt '${d}/theirs.txt'; ls -le '${d}/theirs.txt'`).text; return "free reads by its own link: " + root("-n", "-u", FREE, "cat", `/Users/${FREE}/link.txt`).text + " " + r; });
  say("the free account's own link after the repair", root("-n", "-u", FREE, "cat", `/Users/${FREE}/link.txt`).text);
  row("account deleted and made again with the same name and number", `sudo dscl . -delete /Users/${FREE}; sudo dscl . -create /Users/${FREE}; sudo dscl . -create /Users/${FREE} UniqueID 540; sudo dscl . -create /Users/${FREE} PrimaryGroupID 540; sudo dscl . -create /Users/${FREE} NFSHomeDirectory /Users/${FREE}; sudo dscl . -create /Users/${FREE} UserShell /bin/zsh; ls -le '${d}/plan.txt'`);
  say("setup again after that", last(acct("install", me)) || "done"); row("setup was run again", "true");
  row("account put into the staff group", `sudo dseditgroup -o edit -a ${FREE} -t user staff`); bash(`sudo dseditgroup -o edit -d ${FREE} -t user staff`);
  row("account made administrator", `sudo dseditgroup -o edit -a ${FREE} -t user admin`); bash(`sudo dseditgroup -o edit -d ${FREE} -t user admin`); say("protect", good());
  row("folder renamed", `mv '${d}' '${d}-2'`); bash(`mv '${d}-2' '${d}'`);
  row("another folder in its place", `mv '${d}' '${d}-2'; mkdir '${d}'; echo MARK-SECRET > '${d}/plan.txt'`); bash(`rm -r '${d}'; mv '${d}-2' '${d}'`);
  row("record deleted", `sudo rm -f "/Library/Application Support/T3Code/protected/record/folder"`); say("protect", good());
  table(["what went wrong", "note", "truth then", "check says", "repair says", "truth after"], rows); rows.length = 0;
  // The switch in System Settings > Login Items turns a system job off; does starting say so?
  say("macOS lists our jobs as background items", bash("sudo sfltool dumpbtm 2>/dev/null | grep -i -A3 -B3 'codes.t3' | head -20").text || "no");
  const off = bash("sudo launchctl bootout system/codes.t3.freetime 2>/dev/null; sudo launchctl disable system/codes.t3.freetime; sudo launchctl bootstrap system /Library/LaunchDaemons/codes.t3.freetime.plist; echo exit $?; sudo launchctl kickstart system/codes.t3.freetime; echo exit $?"); say("starting a job that was switched off", off.text);
  // A person who is not an administrator, pressing the helper's buttons.
  bash("sudo dscl . -create /Users/labstd; sudo dscl . -create /Users/labstd UniqueID 560; sudo dscl . -create /Users/labstd PrimaryGroupID 20; sudo dscl . -create /Users/labstd NFSHomeDirectory /Users/labstd; sudo dscl . -create /Users/labstd UserShell /bin/zsh; sudo createhomedir -c -u labstd");
  acct("remove"); const p = "/Users/labstd/projects/secret"; root("-n", "-u", "labstd", "sh", "-c", `mkdir -p ${p}/sub/deep; echo MARK-SECRET > ${p}/plan.txt; echo MARK-SECRET > ${p}/sub/deep/last.txt`);
  must(acct("install", "labstd")); say("protect for a person without administrator rights", last(acct("protect", p)));
  const button = (who, v) => bash(`sudo -n -u ${who} nc -w 20 -U "/Library/Application Support/T3Code/protected/run/${v}" </dev/null 2>&1 | grep -v Killed | tail -1`).text || "refused or empty", up = () => bash(`ps -axo user= | grep -c '^${FREE}'`).text + " processes";
  for (const v of ["check", "start", "stop"]) rows.push([v, button("labstd", v), up(), button(FREE, v)]);
  root("-n", "-u", "labstd", "chmod", "-R", "755", p); root("-n", "-u", "labstd", "chmod", "-R", "-N", p); rows.push(["repair after the rights were reset", button("labstd", "repair"), reads(p), button(FREE, "repair")]);
  rows.push(["the person stops the job directly", sh("sudo", ["-n", "-u", "labstd", "launchctl", "bootout", "system/codes.t3.freetime"]).text, "", ""]);
  table(["button", "pressed by the person (standard account)", "then", "pressed by the free-time account"], rows); acct("remove"); bash("sudo dscl . -delete /Users/labstd; sudo rm -rf /Users/labstd");
}
if (part === "drives") {
  must(acct("install", me));
  const disk = (name, fs_, more = "") => bash(`hdiutil create -size 200m -fs "${fs_}" ${more} -volname ${name} /tmp/${name}.dmg >/dev/null && hdiutil attach /tmp/${name}.dmg >/dev/null; mount | grep ${name}`).text;
  for (const [name, type] of [["LabA", "APFS"], ["LabH", "HFS+"], ["LabX", "ExFAT"]]) {
    say(name + " " + type, disk(name, type)); const p = `/Volumes/${name}/secret`; fill(p);
    const byHand = () => bash(`chmod -R +a "user:${FREE} deny read" '${p}'`).text + " " + reads(p) + "; after the account took the entry away itself: " + (root("-n", "-u", FREE, "chmod", "-R", "-N", p).text || "allowed") + " " + reads(p);
    say("  rights on it without the helper", byHand()); const row = (state) => rows.push([type, state, reads(p), last(acct("protect", p)).slice(0, 110), reads(p)]);
    row("as the Mac attaches it"); bash(`sudo diskutil enableOwnership /Volumes/${name}`); say("  owners on", bash(`mount | grep ${name}`).text); row("with owners switched on");
    if (type === "ExFAT") continue;
    const f = (await free(["/bin/sh", "-c", `diskutil disableOwnership /Volumes/${name}; diskutil unmount /Volumes/${name}; diskutil eject /Volumes/${name}; hdiutil detach /Volumes/${name}; umount /Volumes/${name}; mount -u -o noowners /Volumes/${name}; true`])).text; say("the free account tries to switch owners off", f); rows.push([type, "after the free account tried to change the drive", reads(p), last(acct("check")).slice(0, 110), ""]);
    bash(`hdiutil detach /Volumes/${name}; hdiutil attach /tmp/${name}.dmg`); say("  attached again", bash(`mount | grep ${name}`).text); rows.push([type, "taken off and attached again", reads(p), last(acct("check")).slice(0, 110), ""]);
    bash(`sudo diskutil disableOwnership /Volumes/${name}`); rows.push([type, "owners switched off by an administrator, as on another Mac", reads(p), last(acct("check")).slice(0, 110), ""]);
  }
  fs.mkdirSync("/tmp/wide", { recursive: true }); for (const p of ["/", "/Users/Shared", home, home + "/Library/x", "/private/tmp/wide"]) { bash(`mkdir -p '${p}' 2>/dev/null`); rows.push(["place", p, "", last(acct("protect", p)).slice(0, 110), ""]); }
  table(["drive", "state", "truth before", "T3's helper says", "truth after"], rows);
}
acct("remove"); process.exit(0);
