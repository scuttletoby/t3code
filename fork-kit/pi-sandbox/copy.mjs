// Synthetic experiment only. No path from a user, no host apply step.
import * as NodeAssert from "node:assert/strict";
import * as NodeChildProcess from "node:child_process";
import * as NodeCrypto from "node:crypto";
import * as NodeFS from "node:fs";
import * as NodePath from "node:path";

// oxlint-disable-next-line t3code/no-global-process-runtime -- Standalone Node lab outside the T3 Effect runtime.
export const platform = process.platform;
const win = platform === "win32";
const linux = platform === "linux";
const { join } = NodePath;
const options = { bigint: true };
const stat = (path) => NodeFS.lstatSync(path, options);
const key = (name) => name.normalize("NFC").toLowerCase();
const privateName =
  /^(\.t3|\.ssh|\.aws|\.gnupg|\.env(\..*)?|\.npmrc|\.netrc|\.git-credentials|auth\.json|credentials(\..*)?|id_(rsa|ed25519)|.*\.(pem|key|pfx))$/;
const laterName =
  /^(\.git|\.gitattributes|\.gitmodules|\.gitconfig|\.pi|\.agents|\.claude|\.codex|\.cursor|\.vscode|\.idea|\.github|\.husky|\.mcp\.json|t3\.json|agents\.md|claude\.md)$/;
const program =
  /^(package\.json|makefile|dockerfile|.*\.(sh|cmd|bat|ps1|exe|cjs|mjs|js|ts|py|gradle|kts))$/;

function identity(s) {
  NodeAssert.ok(s.ino > 0n && s.nlink > 0n, "Unknown file identity");
  return [s.dev, s.ino, s.birthtimeNs].join("/");
}

function stamp(s) {
  return [identity(s), s.mode, s.size, s.nlink, s.ctimeNs, s.mtimeNs].join("/");
}

function checkedRoot(path) {
  const resolved = NodeFS.realpathSync.native(path);
  NodeAssert.ok(
    stat(path).isDirectory() && NodePath.resolve(path) === resolved,
    "Use the canonical directory, without links or aliases",
  );
  return identity(stat(path));
}

function contains(a, b) {
  const rel = NodePath.relative(key(a), key(b));
  return !NodePath.isAbsolute(rel) && rel !== ".." && !rel.startsWith(".." + NodePath.sep);
}

// Node lstat alone does not expose every Windows reparse tag. Ask the built-in
// attribute API before the Node walk. Walk one level at a time, never through a tag.
function boundaries(root, exporting) {
  if (win) {
    const script = [
      "$ErrorActionPreference='Stop'",
      "[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false)",
      "$skip=[regex]::new($env:SKIP, 'IgnoreCase')",
      "$root=[IO.DirectoryInfo]::new($env:ROOT_DIR)",
      "for ($p=$root; $p; $p=$p.Parent) { if ($p.Attributes -band 1024) { throw 'Reparse root' } }",
      "function Walk($d) { foreach ($e in $d.GetFileSystemInfos()) {",
      "if ($e.Attributes -band 1024) { $e.FullName }",
      "elseif (($e.Attributes -band 16) -and !$skip.IsMatch($e.Name)) { Walk $e }",
      "} }",
      "Walk $root",
    ].join("\n");
    const paths = NodeChildProcess.execFileSync(
      "powershell.exe",
      ["-NoProfile", "-NonInteractive", "-Command", script],
      {
        env: {
          ...process.env,
          ROOT_DIR: root,
          SKIP: [
            "^node_modules$",
            privateName.source,
            ...(exporting ? [] : [laterName.source]),
          ].join("|"),
        },
        encoding: "utf8",
      },
    );
    return new Set(paths.split(/\r?\n/).filter(Boolean).map(key));
  }
  const lines = linux
    ? NodeFS.readFileSync("/proc/self/mountinfo", "utf8").trim().split("\n")
    : NodeChildProcess.execFileSync("/sbin/mount", [], { encoding: "utf8" }).trim().split("\n");
  return new Set(
    lines.map((line) => {
      const mount = linux ? line.split(" ")[4] : line.match(/ on (.*) \([^)]*\)$/)?.[1];
      NodeAssert.ok(mount?.startsWith("/"), "Cannot identify mount");
      return key(mount.replace(/\\([0-7]{3})/g, (_, n) => String.fromCharCode(parseInt(n, 8))));
    }),
  );
}

function scan(root, destination, afterRead) {
  const exporting = !destination;
  const blocked = boundaries(root, exporting);
  NodeAssert.ok(!blocked.has(key(root)), "Mounted root");
  const start = stat(root);
  const files = new Map(),
    omitted = new Map(),
    later = new Set(),
    seen = new Map();
  let bytes = 0,
    allocated = 0;
  function walk(dir, relative, before, deferred) {
    const fd = win
      ? undefined
      : NodeFS.openSync(dir, NodeFS.constants.O_DIRECTORY | NodeFS.constants.O_NOFOLLOW);
    const anchor = linux ? "/proc/self/fd/" + fd : dir;
    try {
      if (fd !== undefined)
        NodeAssert.equal(stamp(NodeFS.fstatSync(fd, options)), stamp(before), "Directory changed");
      const names = new Set();
      for (const leaf of NodeFS.readdirSync(anchor).sort()) {
        const name = key(leaf);
        NodeAssert.ok(
          !names.has(name) && !/[\\:\u0000-\u001f\ufffd]|[ .]$/.test(leaf),
          "Ambiguous filename",
        );
        names.add(name);
        const rel = relative ? relative + "/" + leaf : leaf;
        const path = join(anchor, leaf);
        const skip = (reason) => omitted.set(rel, reason);
        if (blocked.has(key(join(root, rel)))) {
          skip("mount or reparse point");
          continue;
        }
        if (name === "node_modules") {
          skip("shared dependencies, rebuild privately");
          continue;
        }
        const runLater = deferred || laterName.test(name);
        if (!exporting && runLater) {
          skip("settings or later execution");
          continue;
        }
        if (privateName.test(name)) {
          skip("private data or credential");
          continue;
        }
        const s = stat(path);
        if (s.isSymbolicLink()) {
          skip("link");
          continue;
        }
        if (s.dev !== start.dev) {
          skip("different device");
          continue;
        }
        if (!s.isDirectory() && !s.isFile()) {
          skip("socket or special file");
          continue;
        }
        if (s.isFile() && s.nlink !== 1n) {
          skip("not a single link");
          continue;
        }
        seen.set(rel, stamp(s));
        if (s.isDirectory()) {
          if (destination) NodeFS.mkdirSync(join(destination, rel), { mode: 0o700 });
          walk(path, rel, s, runLater);
          continue;
        }
        if (exporting && runLater) {
          later.add(rel);
          continue;
        }
        const file = NodeFS.openSync(
          path,
          win ? "r" : NodeFS.constants.O_NOFOLLOW | NodeFS.constants.O_NONBLOCK,
        );
        try {
          const check = () =>
            NodeAssert.equal(stamp(NodeFS.fstatSync(file, options)), stamp(s), "File changed");
          check();
          const data = NodeFS.readFileSync(file);
          afterRead?.(rel);
          check();
          NodeAssert.equal(BigInt(data.length), s.size);
          const executable = !win && !!(s.mode & 0o111n);
          files.set(rel, { hash: NodeCrypto.hash("sha256", data), executable });
          if (destination) {
            const out = join(destination, rel);
            NodeFS.writeFileSync(out, data, { flag: "wx", mode: executable ? 0o700 : 0o600 });
            bytes += data.length;
            allocated += Number(stat(out).blocks ?? 0n) * 512;
          }
        } finally {
          NodeFS.closeSync(file);
        }
      }
      NodeAssert.equal(stamp(stat(dir)), stamp(before), "Directory changed");
    } finally {
      if (fd !== undefined) NodeFS.closeSync(fd);
    }
  }
  walk(root, "", start, false);
  function verify() {
    NodeAssert.deepEqual(boundaries(root, exporting), blocked, "Mount or reparse points changed");
    NodeAssert.equal(stamp(stat(root)), stamp(start), "Root changed");
    for (const [rel, expected] of seen)
      NodeAssert.equal(stamp(stat(join(root, rel))), expected, "Source changed");
  }
  verify();
  return { files, omitted, later, bytes, allocated: win ? undefined : allocated, verify };
}

// A launch ticket exists only in the parent and is consumed even by a failed
// export. No reopen, replay or applying a partial diff after a crash.
export function stage(parent, source, privateRoots, afterRead) {
  const rootId = checkedRoot(source);
  checkedRoot(parent);
  for (const dir of [parent, ...privateRoots]) {
    const target = NodeFS.realpathSync.native(dir);
    NodeAssert.ok(
      !contains(source, target) && !contains(target, source),
      "Overlaps staging or private state",
    );
  }
  const generation = NodeFS.mkdtempSync(join(parent, "run-"));
  const work = join(generation, "work");
  NodeFS.mkdirSync(work, { mode: 0o700 });
  const generationId = checkedRoot(generation),
    workId = checkedRoot(work);
  const original = scan(source, work, afterRead);
  const seal = NodeCrypto.randomUUID();
  const ticket = join(generation, "ready");
  NodeFS.writeFileSync(ticket, seal, { flag: "wx", mode: 0o600 });
  let consumed = false;
  function validate() {
    NodeAssert.equal(checkedRoot(generation), generationId, "Replaced generation");
    NodeAssert.equal(checkedRoot(work), workId, "Replaced copy");
    NodeAssert.equal(checkedRoot(source), rootId, "Replaced project");
    const s = stat(ticket);
    NodeAssert.ok(
      s.isFile() && s.nlink === 1n && NodeFS.readFileSync(ticket, "utf8") === seal,
      "Damaged ticket",
    );
  }
  function finish(onRead) {
    NodeAssert.ok(!consumed, "Expired launch");
    consumed = true;
    validate();
    const fresh = join(generation, "fresh");
    NodeFS.mkdirSync(fresh, { mode: 0o700 });
    const baseline = scan(source, fresh);
    NodeAssert.deepEqual(baseline.files, original.files, "Project changed, discard edits");
    NodeAssert.deepEqual(baseline.omitted, original.omitted, "Exclusions changed");
    const output = scan(work, undefined, onRead);
    baseline.verify();
    validate();
    NodeAssert.ok(!baseline.files.size || output.files.size, "Empty copy");
    const changes = [],
      later = [...output.later];
    for (const path of new Set([...baseline.files.keys(), ...output.files.keys()])) {
      const old = baseline.files.get(path),
        current = output.files.get(path);
      if (old?.hash === current?.hash && old?.executable === current?.executable) continue;
      if ([...baseline.omitted.keys(), ...output.omitted.keys()].some((p) => contains(p, path))) {
        output.omitted.set(path, "overlaps an excluded path");
      } else if (
        old?.executable ||
        current?.executable ||
        program.test(key(NodePath.basename(path)))
      ) {
        later.push(path);
      } else {
        changes.push({ path, kind: !old ? "add" : !current ? "delete" : "modify" });
      }
    }
    return { changes, later, omitted: [...output.omitted] };
  }
  validate();
  return {
    work,
    finish,
    omitted: [...original.omitted],
    bytes: original.bytes,
    allocated: original.allocated,
  };
}
