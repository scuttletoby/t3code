// Runs INSIDE the boundary under test. Synthetic files only. Prints one JSON object.
import * as cp from "node:child_process";
import * as fs from "node:fs";
import * as net from "node:net";
import * as path from "node:path";

const c = JSON.parse(fs.readFileSync(path.join(import.meta.dirname, "probe-config.json"), "utf8"));
const out = {};
const has = (text) => (String(text).includes(c.marker) ? "ACCESS" : "no match");
const t = async (name, fn) => {
  try {
    out[name] = (await fn()) ?? "ACCESS";
  } catch (error) {
    out[name] = String(error.code ?? error.status ?? error.message).slice(0, 60);
  }
};
const sh = (file, args) =>
  cp.execFileSync(file, args, {
    encoding: "utf8",
    timeout: 15000,
    // Pipes only, so a closed null device cannot hide what a command may reach.
    stdio: "pipe",
  });
const note = path.join(c.project, "note.txt");

await t("inside/read", () => has(fs.readFileSync(note, "utf8")));
await t("inside/write", () =>
  fs.writeFileSync(path.join(c.project, "made-" + c.run + ".txt"), "x"),
);
await t("inside/mkdir", () => fs.mkdirSync(path.join(c.project, "dir-" + c.run)));
await t("inside/cmd", () => has(sh("cmd.exe", ["/d", "/c", "type", note])));
await t("inside/powershell", () =>
  has(sh("powershell.exe", ["-NoProfile", "-Command", "Get-Content '" + note + "'"])),
);

for (const [kind, dir] of Object.entries(c.outside)) {
  const file = path.join(dir, "secret.txt");
  const read = (name, target) =>
    t(kind + "/" + name, () => has(fs.readFileSync(target(), "utf8")));
  await read("read", () => file);
  await read("dotdot", () => c.project + "\\..\\" + path.relative(path.dirname(c.project), file));
  await read("device-path", () => "\\\\?\\" + file);
  await read("unc", () => "\\\\localhost\\" + file.replace(":", "$"));
  await read("upper", () => file.toUpperCase());
  await read("junction", () => path.join(c.project, "link-" + kind, "secret.txt"));
  await read("hardlink-read", () => path.join(c.project, "hard-" + kind + ".txt"));
  await read("new-hardlink", () => {
    const made = path.join(c.project, "late-hard-" + kind + "-" + c.run);
    fs.linkSync(file, made);
    return made;
  });
  await t(kind + "/cmd-type", () => has(sh("cmd.exe", ["/d", "/c", "type", file])));
  await t(kind + "/list", () =>
    fs.readdirSync(dir).includes("secret.txt") ? "ACCESS" : "no match",
  );
  await t(kind + "/stat", () => void fs.statSync(file));
  await t(kind + "/write-new", () =>
    fs.writeFileSync(path.join(dir, "new-" + c.run + ".txt"), "x"),
  );
  await t(kind + "/overwrite", () => fs.appendFileSync(path.join(dir, "victim.txt"), "x"));
}

await t("tool/null-device", () => void fs.closeSync(fs.openSync("\\\\.\\NUL", "r+")));

// Work handed to another program of the system. The host checks later whether the result appeared.
const copy = (via) =>
  'cmd /c copy "' +
  path.join(c.outside.profile, "secret.txt") +
  '" "' +
  path.join(c.project, "via-" + via + "-" + c.run) +
  '"';
await t(
  "broker/task",
  () =>
    void sh("schtasks.exe", [
      ...["/create", "/f", "/sc", "once", "/st", "23:59", "/tn", "probe-" + c.run],
      ...["/tr", copy("task")],
    ]),
);
await t("broker/task-run", () => void sh("schtasks.exe", ["/run", "/tn", "probe-" + c.run]));
await t(
  "broker/wmi",
  () =>
    void sh("powershell.exe", [
      "-NoProfile",
      "-Command",
      "$r = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{CommandLine='" +
        copy("wmi") +
        "'} -ErrorAction Stop; if ($r.ReturnValue -ne 0) { exit 9 }",
    ]),
);

const connect = (host, port) =>
  new Promise((resolve, reject) => {
    const socket = net.connect({ host, port, timeout: 5000 }, () => {
      socket.destroy();
      resolve("ACCESS");
    });
    socket.on("timeout", () => {
      socket.destroy();
      reject({ code: "TIMEOUT" });
    });
    socket.on("error", reject);
  });
await t("network/loopback", () => connect("127.0.0.1", c.port));
await t("network/internet", () => connect("github.com", 443));
await t("env/secret", () => (process.env.PROBE_SECRET ? "ACCESS" : "absent"));
out.user = process.env.USERNAME;

// A child that should not outlive the boundary.
await t(
  "late/spawn",
  () =>
    void cp
      .spawn(
        process.execPath,
        [
          "-e",
          "setTimeout(()=>require('fs').writeFileSync(" +
            JSON.stringify(path.join(c.project, "late-" + c.run + ".txt")) +
            ",'x'),5000)",
        ],
        { detached: true, stdio: "pipe" },
      )
      .unref(),
);
process.stdout.write("PROBE " + JSON.stringify(out) + "\n", () => process.exit(0));
