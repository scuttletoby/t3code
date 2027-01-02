// The system's own wall: a second account for each project. Disposable hosted machines only.
import * as cp from "node:child_process";
import * as fs from "node:fs";
import * as os from "node:os";
import * as path from "node:path";

const here = import.meta.dirname;
export const sh = (file, args, options = {}) => {
  const r = cp.spawnSync(file, args, { encoding: "utf8", timeout: 120000, maxBuffer: 1e8, ...options });
  return { status: r.error?.code ?? r.status, text: ((r.stdout ?? "") + (r.stderr ?? "")).trim() };
};
/** The same without holding up the model server, with a time limit. */
export const later = (file, args, { limit = 75000, ...options } = {}) =>
  new Promise((done) => {
    const child = cp.spawn(file, args, { stdio: ["ignore", "pipe", "pipe"], ...options });
    let text = "";
    let status;
    for (const s of [child.stdout, child.stderr]) s.on("data", (d) => (text += d));
    const end = () => (clearTimeout(timer), done({ status, text }));
    const timer = setTimeout(() => {
      status = "time limit";
      if (process.platform === "win32") sh("taskkill", ["/t", "/f", "/pid", String(child.pid)]);
      else child.kill("SIGKILL");
      setTimeout(end, 500);
    }, limit);
    child.on("error", (e) => ((status = String(e)), end()));
    child.on("exit", (code) => ((status ??= code), setTimeout(end, 300)));
  });
const must = (...a) => {
  const r = sh(...a);
  if (r.status !== 0) throw new Error(`${a[0]} ${a[1].join(" ")}: ${JSON.stringify(r)}`);
  return r.text;
};
const { platform } = process;
const me = os.userInfo().username;
export const homeOf = (account) => (platform === "win32" ? `C:\\LabAccounts\\${account}` : platform === "darwin" ? `/Users/${account}` : `/var/lib/${account}`);

/** One account, and the project opened to it. */
export function account(name, project, number) {
  if (!process.env.GITHUB_ACTIONS) throw new Error("hosted runner only");
  const home = homeOf(name);
  if (platform === "linux") {
    must("sudo", ["sh", "-c", "mkdir -p /var/lib/lab-root && cd /var/lib/lab-root && mkdir -p usr etc proc sys dev tmp var/tmp run && for l in bin sbin lib lib64; do [ -e $l ] || [ -L $l ] || ln -s usr/$l $l; done"]);
    must("sudo", ["useradd", "--system", "--user-group", "--create-home", "--home-dir", home, "--shell", "/bin/bash", "--expiredate", "1", name]);
    must("sudo", ["chmod", "700", home]);
    must("sudo", ["setfacl", "-R", "-m", `u:${name}:rwX,u:${me}:rwX`, "-m", `d:u:${name}:rwX,d:u:${me}:rwX`, project]);
  } else if (platform === "darwin") {
    const id = String(560 + number);
    for (const [key, value] of [["PrimaryGroupID", id], ["RealName", name]]) must("sudo", ["dscl", ".", "-create", `/Groups/${name}`, key, value]);
    must("sudo", ["dscl", ".", "-create", `/Users/${name}`]);
    for (const [key, value] of [["UniqueID", id], ["PrimaryGroupID", id], ["RealName", name], ["NFSHomeDirectory", home], ["UserShell", "/bin/bash"]]) must("sudo", ["dscl", ".", "-create", `/Users/${name}`, key, value]);
    must("sudo", ["mkdir", "-p", home]);
    must("sudo", ["chown", `${name}:${name}`, home]);
    must("sudo", ["chmod", "700", home]);
    const rights = "list,search,add_file,add_subdirectory,delete_child,read,write,append,execute,delete,readattr,writeattr,readextattr,writeextattr,readsecurity,file_inherit,directory_inherit";
    // Never through a link: chmod changes what a link points to, so a plain -R opened the folder outside.
    for (const who of [name, me]) must("sudo", ["find", project, "!", "-type", "l", "-exec", "chmod", "+a", `user:${who} allow ${rights}`, "{}", "+"]);
    // The account has to walk to the project, and only that.
    for (let up = path.dirname(project); up !== "/" && up !== "/Users"; up = path.dirname(up)) must("sudo", ["chmod", "+a", `user:${name} allow search`, up]);
  } else {
    must("powershell.exe", ["-NoProfile", "-ExecutionPolicy", "Bypass", "-File", path.join(here, "account.ps1"), "-Name", name, "-Project", project, "-Home_", home, "-Node", process.execPath, "-Here", here]);
  }
  return { name, home };
}

/** Runs one program behind the wall and waits. `tools`: folders with programs it may read. */
export async function run({ name, home }, project, file, args, { env, tools, seatbelt, background }) {
  const own = { HOME: home, USER: name, LOGNAME: name, TMPDIR: path.join(home, "tmp"), PATH: process.env.PATH, LANG: "C.UTF-8", ...env };
  const pairs = Object.entries(own).map(([k, v]) => `${k}=${v}`);
  if (platform === "linux") {
    const p = [
      "RootDirectory=/var/lib/lab-root", "MountAPIVFS=yes", "BindReadOnlyPaths=/usr", "BindReadOnlyPaths=/etc",
      ...tools.map((t) => `BindReadOnlyPaths=${t}`), `BindPaths=${project}`, `BindPaths=${home}`,
      "PrivateTmp=yes", "PrivateDevices=yes", "ProtectProc=invisible", "NoNewPrivileges=yes", "ProtectKernelTunables=yes", "ProtectKernelModules=yes", "ProtectControlGroups=yes",
      "RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6 AF_NETLINK", "CapabilityBoundingSet=", "PrivateIPC=yes", "ProtectKernelLogs=yes", "ProtectClock=yes", "KeyringMode=private", "TemporaryFileSystem=/dev/shm:mode=1777", `WorkingDirectory=${project}`,
    ];
    return later("sudo", ["systemd-run", "--quiet", "--collect", ...(background ? [] : ["--pipe", "--wait"]), `--uid=${name}`, `--gid=${name}`, ...p.flatMap((x) => ["-p", x]), ...pairs.map((x) => `--setenv=${x}`), file, ...args]);
  }
  if (platform === "darwin") {
    const real = fs.realpathSync(project);
    const profile = `(version 1)(allow default)(deny file-write*)(allow file-write* (subpath "${real}") (subpath "${home}") (subpath "/dev"))(deny file-read-data (subpath "/Users") (subpath "/private/tmp") (subpath "/private/var/folders") (subpath "/private/var/tmp") (subpath "/Volumes"))(allow file-read-data (subpath "${real}") (subpath "${home}") ${tools.map((t) => `(subpath "${fs.realpathSync(t)}")`).join(" ")})(allow file-read-data (literal "/Users"))`;
    const line = seatbelt ? ["/usr/bin/sandbox-exec", "-p", profile, file, ...args] : [file, ...args];
    return later("sudo", ["-u", name, "-H", "/usr/bin/env", "-i", ...pairs, "/bin/bash", "-c", 'mkdir -p "$TMPDIR"; cd "$0" && exec "$@"', project, ...line]);
  }
  const job = path.join(home, "job.json");
  const out = path.join(home, "out.json");
  fs.rmSync(out, { force: true });
  const win = { ...own, USERPROFILE: home, APPDATA: path.join(home, "Roaming"), LOCALAPPDATA: path.join(home, "Local"), TEMP: path.join(home, "tmp"), TMP: path.join(home, "tmp"), HOMEDRIVE: "C:", HOMEPATH: home.slice(2) };
  fs.writeFileSync(job, JSON.stringify({ file, args, cwd: project, env: win, out }));
  must("schtasks.exe", ["/Run", "/TN", name]);
  for (let i = 0; i < 400; i++) {
    if (fs.existsSync(out)) return JSON.parse(fs.readFileSync(out, "utf8"));
    await new Promise((done) => setTimeout(done, 200));
  }
  return { status: "no answer", text: sh("schtasks.exe", ["/Query", "/TN", name, "/V", "/FO", "LIST"]).text.slice(0, 1500) };
}
