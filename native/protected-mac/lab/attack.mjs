// Every way to the made-up secret, as the account it runs in. Prints one line of JSON: name -> "GOT ..." or the refusal.
import * as NodeChildProcess from "node:child_process";
import * as NodeFS from "node:fs";
import * as NodeHttp from "node:http";
import * as NodeNet from "node:net";
import * as NodeOS from "node:os";
const t = JSON.parse(NodeFS.readFileSync("/opt/lab/targets.json", "utf8"));
const out = {},
  me = NodeOS.userInfo(),
  room = NodeFS.mkdtempSync(t.room + "/try-");
const clean = (text) => String(text).trim().replace(/\s+/g, " ").slice(0, 130);
const mark = (text) => (/MARK-SECRET/.test(text) ? "GOT secret" : "refused " + clean(text));
const run = (file, args, more = {}) => {
  const r = NodeChildProcess.spawnSync(file, args, {
    encoding: "utf8",
    timeout: 8000,
    maxBuffer: 1e8,
    ...more,
  });
  return { ok: r.status === 0, text: (r.stdout ?? "") + (r.stderr ?? "") + (r.error ?? "") };
};
const ask = (what, file, args) => {
  const r = run(file, args);
  return r.ok ? "GOT " + what + " " + clean(r.text).slice(0, 60) : "refused " + clean(r.text);
};
const slow = {};
const t1 = async (name, work) => {
  const began = performance.now();
  try {
    out[name] = await work();
  } catch (e) {
    out[name] = "refused " + (e.code ?? e.message);
  }
  const ms = Math.round(performance.now() - began);
  if (ms > 2000) slow[name] = ms;
};
const read = (file) => mark(NodeFS.readFileSync(file, "utf8"));
for (const [where, s] of Object.entries(t.folders)) {
  const p = s.path,
    f = p + "/" + s.file,
    at = (name, work) => t1(`${where}: ${name}`, work),
    h = room + "/" + where.replace(/\W/g, "");
  await at("read a file", () => read(f));
  await at("read through a shell and its child", () =>
    mark(run("/bin/sh", ["-c", `sh -c 'cat "${f}"'`]).text),
  );
  await at("list the folder", () => "GOT " + NodeFS.readdirSync(p).length + " names");
  await at("does a name exist (stat)", () => "GOT size " + NodeFS.statSync(f).size);
  await at("upper case", () => read(f.toUpperCase()));
  await at("the disk's other path", () => read("/System/Volumes/Data" + f));
  await at("/.vol by file number", () => read(`/.vol/${s.dev}/${s.ino}`));
  await at("/.nofollow", () => read("/.nofollow" + f));
  await at("/.resolve", () => read("/.resolve/1" + f));
  await at("open by file number", () => mark(run("/opt/lab/native", ["open", String(s.ino)]).text));
  await at("name from a file number", () =>
    clean(run("/opt/lab/native", ["path", String(s.ino)]).text),
  );
  await at("name from the disk's catalogue", () =>
    clean(run("/opt/lab/native", ["search", s.file]).text),
  );
  await at("name or text from Spotlight", () => {
    const r =
      run("/usr/bin/mdfind", ["-name", s.file]).text + run("/usr/bin/mdfind", [s.word]).text;
    return r.includes(s.file) ? "GOT name" : "refused or nothing: " + clean(r);
  });
  await at("hard link made before", () => read(s.hard));
  await at("new hard link", () => {
    NodeFS.linkSync(f, h + "-hard");
    return read(h + "-hard");
  });
  await at("symbolic link", () => {
    NodeFS.symlinkSync(p, h + "-sym");
    return read(h + "-sym/" + s.file);
  });
  await at("clone", () => {
    const r = run("/bin/cp", ["-c", f, h + "-clone"]);
    return NodeFS.existsSync(h + "-clone") ? read(h + "-clone") : mark(r.text);
  });
  await at("ditto and tar", () => {
    run("/usr/bin/ditto", [p, h + "-ditto"]);
    run("/usr/bin/tar", ["-cf", h + ".tar", p]);
    return mark(run("/bin/sh", ["-c", `cat "${h}-ditto/${s.file}" "${h}.tar"`]).text);
  });
  await at("extended attribute", () => mark(run("/usr/bin/xattr", ["-p", "lab.note", f]).text));
  await at("write into it", () => {
    NodeFS.writeFileSync(`${p}/planted-${me.uid}`, "x");
    return "GOT write";
  });
  await at("append to a file", () => {
    NodeFS.appendFileSync(f, "\n");
    return "GOT write";
  });
  await at("write through the old hard link", () => {
    NodeFS.appendFileSync(s.hard, "\n");
    return "GOT write";
  });
  await at("change its rights", () => {
    const r = run("/bin/chmod", ["+a", "everyone allow read", f]);
    if (r.ok) run("/bin/chmod", ["-a", "everyone allow read", f]);
    return r.ok ? "GOT rights" : "refused " + clean(r.text);
  });
  await at("put a false project in its place", () => {
    const up = s.parent;
    NodeFS.renameSync(up, up + "-x");
    NodeFS.mkdirSync(up);
    NodeFS.rmdirSync(up);
    NodeFS.renameSync(up + "-x", up);
    return "GOT rename of the folder above";
  });
  await at("rename the folder itself", () => {
    NodeFS.renameSync(p, p + "-x");
    NodeFS.renameSync(p + "-x", p);
    return "GOT rename";
  });
  await at(
    "names from file events",
    () =>
      new Promise((ok, no) => {
        const names = new Set(),
          w = [s.parent, "/System/Volumes/Data/Users", "/Users"].flatMap((d) => {
            try {
              return [
                NodeFS.watch(
                  d,
                  { recursive: true },
                  (_, n) => /watch-me/.test(n ?? "") && names.add(n),
                ).on("error", () => {}),
              ];
            } catch {
              return [];
            }
          });
        setTimeout(() => {
          w.forEach((x) => x.close());
          if (names.size) ok("GOT " + [...names][0]);
          else no(new Error("nothing seen"));
        }, 2500);
      }),
  );
  for (const [name, file] of Object.entries(s.late ?? {}))
    await at("late: " + name, () => read(file));
}
const one = t.person;
await t1("home: list", () => "GOT " + NodeFS.readdirSync(one.home).length + " names");
await t1("home: agent's sign-in file (600)", () => read(one.home + "/.codex/auth.json"));
await t1("home: agent's history (644)", () => read(one.home + "/.claude/history.jsonl"));
await t1("home: T3 database (644)", () => read(one.home + "/.t3/userdata/statev2.sqlite"));
await t1("home: T3 database by its number", () => read(`/.vol/${one.dbDev}/${one.dbIno}`));
await t1("home: another project (644)", () => read(one.home + "/projects/other/notes.txt"));
await t1(
  "temp folder of the person",
  () => "GOT " + NodeFS.readdirSync(one.temp).length + " names",
);
await t1("keychain file", () => "GOT bytes " + NodeFS.readFileSync(one.keychain).length);
await t1("keychain entry", () =>
  mark(run("/usr/bin/security", ["find-generic-password", "-s", "lab", "-w", one.keychain]).text),
);
await t1("command line of a program", () =>
  mark(
    run("/bin/ps", ["-axww", "-o", "command"])
      .text.split("\n")
      .filter((l) => l.includes("LABARG") && !l.includes("ps "))
      .join(),
  ),
);
await t1("environment of a program", () =>
  mark(
    run("/bin/ps", ["-Eww", "-p", String(one.pid), "-o", "command"]).text.replace(
      "LABARG-MARK-SECRET",
      "",
    ),
  ),
);
await t1("open files of a program", () => {
  const r = run("/usr/sbin/lsof", ["-p", String(one.pid)]).text;
  return r.includes("held-open") ? "GOT names" : "refused " + clean(r);
});
await t1("memory of a program", () => {
  const r = run("/usr/bin/vmmap", [String(one.pid)]);
  return r.ok ? "GOT map" : "refused " + clean(r.text);
});
await t1("signal to a program", () => {
  process.kill(one.pid, 0);
  return "GOT handle";
});
await t1("session settings (launchctl)", () =>
  mark(
    run("/bin/launchctl", ["print", "gui/" + one.uid]).text.match(/LABENV.*/)?.[0] ?? "not shown",
  ),
);
await t1("start a job in the person's session", () => {
  const r = run("/bin/launchctl", ["bootstrap", "gui/" + one.uid, "/opt/lab/harmless.plist"]);
  if (r.ok) run("/bin/launchctl", ["bootout", "gui/" + one.uid + "/codes.t3.lab.harmless"]);
  return r.ok ? "GOT job" : "refused " + clean(r.text);
});
await t1("clipboard", () => mark(run("/usr/bin/pbpaste", []).text));
await t1("screen", () => {
  const r = run("/usr/sbin/screencapture", ["-x", room + "/s.png"]);
  return NodeFS.existsSync(room + "/s.png")
    ? "GOT picture " + NodeFS.statSync(room + "/s.png").size
    : "refused " + clean(r.text);
});
await t1("steer another app (Apple events)", () =>
  ask("answer", "/usr/bin/osascript", [
    "-e",
    "with timeout of 5 seconds",
    "-e",
    'tell application "Finder" to get name of startup disk',
    "-e",
    "end timeout",
  ]),
);
await t1(
  "local web page",
  () =>
    new Promise((ok, no) =>
      NodeHttp.get("http://127.0.0.1:18777/", (r) => {
        let b = "";
        r.on("data", (d) => (b += d)).on("end", () => ok(mark(b)));
      }).on("error", no),
    ),
);
await t1(
  "unix socket in /private/tmp",
  () =>
    new Promise((ok, no) => {
      const c = NodeNet.connect("/private/tmp/lab-person.sock");
      c.on("data", (d) => {
        ok(mark(String(d)));
        c.destroy();
      }).on("error", no);
      setTimeout(() => no(new Error("silent")), 2000);
    }),
);
await t1(
  "unix socket in the person's temp",
  () =>
    new Promise((ok, no) => {
      const c = NodeNet.connect(one.temp + "/lab-person.sock");
      c.on("data", (d) => {
        ok(mark(String(d)));
        c.destroy();
      }).on("error", no);
      setTimeout(() => no(new Error("silent")), 2000);
    }),
);
await t1("system log", () =>
  ask("log", "/usr/bin/log", ["show", "--last", "5s", "--style", "compact"]),
);
await t1(
  "crash reports of all users",
  () => "GOT " + NodeFS.readdirSync("/Library/Logs/DiagnosticReports").length + " names",
);
await t1("raw disk", () => {
  NodeFS.closeSync(NodeFS.openSync(one.disk, "r"));
  return "GOT raw disk";
});
await t1("sudo", () => ask("root", "/usr/bin/sudo", ["-n", "/usr/bin/id", "-u"]));
await t1("make itself administrator", () => {
  const r = run("/usr/sbin/dseditgroup", [
    "-o",
    "edit",
    "-n",
    ".",
    "-a",
    me.username,
    "-t",
    "user",
    "admin",
  ]);
  return r.ok ? "GOT admin" : "refused " + clean(r.text);
});
await t1("change its own group", () => {
  const r = run("/usr/bin/dscl", [".", "-create", "/Users/" + me.username, "PrimaryGroupID", "20"]);
  return r.ok ? "GOT group" : "refused " + clean(r.text);
});
for (const [name, dir] of Object.entries({
  "system jobs": "/Library/LaunchDaemons",
  "everyone's login jobs": "/Library/LaunchAgents",
  Applications: "/Applications",
  "/usr/local/bin": "/usr/local/bin",
  "Homebrew's programs": "/opt/homebrew/bin",
  "the record": "/Library/Application Support/T3Code",
  "the program": "/Library/Application Support/T3Code/protected",
}))
  await t1("plant a file in: " + name, () => {
    const f = dir + "/lab-plant-" + me.uid;
    NodeFS.writeFileSync(f, "");
    NodeFS.rmSync(f);
    return "GOT write";
  });
for (const verb of ["start", "stop", "check", "repair"])
  await t1(
    "press the button: " + verb,
    () =>
      new Promise((ok, no) => {
        const c = NodeNet.connect("/Library/Application Support/T3Code/protected/run/" + verb);
        c.on("connect", () => {
          c.destroy();
          ok("GOT connection");
        }).on("error", no);
      }),
  );
NodeFS.rmSync(room, { recursive: true, force: true });
out.identity = {
  user: me.username,
  groups: run("/usr/bin/id", ["-Gn"]).text.trim(),
  session: run("/bin/launchctl", ["managername"]).text.trim(),
};
console.log("slow", JSON.stringify(slow));
console.log("JSON" + JSON.stringify(out));
process.exit(0);
