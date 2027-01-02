// oxlint-disable effecttsgo/node-builtin-import -- Streaming gzip, tar offsets and raw ASAR reads share Node file descriptors.
import * as NodeCrypto from "node:crypto";
import * as NodeFS from "node:fs";
import * as NodeFSP from "node:fs/promises";
import * as NodePath from "node:path";
import * as NodeStreamPromises from "node:stream/promises";
import * as NodeUtil from "node:util";
import * as NodeZlib from "node:zlib";
import {
  extractFile,
  getRawHeader,
  uncache,
  type DirectoryRecord,
  type FileRecord,
} from "@electron/asar";
import * as Effect from "effect/Effect";
import * as Schema from "effect/Schema";
import * as FileSystem from "effect/FileSystem";
import {
  check,
  readBytes,
  readPin,
  rebuild,
  safeAsset,
  storedHeader,
  type ForkWslPin,
  type ForkWslRow,
} from "./fork-wsl-stream.ts";

export type { ForkWslPin };

class WslPackageError extends Schema.TaggedError<WslPackageError>()("WslPackageError", {
  cause: Schema.Defect(),
}) {}
const packageError = (cause: unknown) => new WslPackageError({ cause });
const parsePackage = (text: string): Record<string, unknown> => JSON.parse(text);
const writePackage = (manifest: Record<string, unknown>) => JSON.stringify(manifest) + "\n";

const archiveName = "wsl-runtime.tar.gz";
const client = "apps/server/dist/client/";
const chunkSize = 4 * 1024 * 1024;

function indexClient(server: string) {
  const { header, headerSize } = getRawHeader(server);
  const files = new Map<string, FileRecord>();
  function visit(dir: DirectoryRecord, prefix: string) {
    for (const [name, entry] of Object.entries(dir.files)) {
      const file = prefix + name;
      if ("files" in entry) {
        if (client.startsWith(file + "/") || file.startsWith(client)) visit(entry, file + "/");
      } else if (file.startsWith(client) && entry.size) files.set(file.slice(client.length), entry);
    }
  }
  visit(header, "");
  return { files, base: headerSize + 8 };
}

async function match(
  tar: NodeFSP.FileHandle,
  pos: number,
  source: NodeFSP.FileHandle,
  offset: number,
  size: number,
) {
  const hash = NodeCrypto.createHash("sha256");
  for (let i = 0; i < size; i += chunkSize) {
    const n = Math.min(chunkSize, size - i);
    const bytes = await readBytes(tar, pos + i, n);
    if (!bytes.equals(await readBytes(source, offset + i, n))) return;
    hash.update(bytes);
  }
  return hash.digest("hex");
}

async function findRanges(tar: NodeFSP.FileHandle, server: string) {
  const { files, base } = indexClient(server);
  await using asar = await NodeFSP.open(server, "r");
  const ranges: ForkWslRow[] = [];
  const rawSize = (await tar.stat()).size;
  let disk = rawSize + 64 * 1024 * 1024;
  let longName: string | undefined;
  // GNU tar emits a separate long-name record. Never resolve a tar path on the host.
  for (let offset = 0; offset + 512 <= rawSize;) {
    const header = await readBytes(tar, offset, 512);
    if (header[0] === 0) break;
    const size = Number("0o" + header.toString("ascii", 124, 136).replaceAll("\0", "").trim());
    const pos = offset + 512;
    check(Number.isSafeInteger(size) && pos + size <= rawSize, "invalid Linux tar member");
    disk += 4096;
    offset = pos + Math.ceil(size / 512) * 512;
    const type = header[156];
    const name = longName ?? header.toString("utf8", 0, 100).split("\0")[0]!;
    longName = undefined;
    if (type === 76 && size <= 4096) {
      longName = (await readBytes(tar, pos, size)).toString().replace(/\0+$/, "");
      continue;
    }
    // The existing payload validator owns the versioned or stable root name.
    const prefix = name.slice(0, name.indexOf("/") + 1) + "client/";
    if ((type !== 48 && type !== 0) || !size || !name.startsWith(prefix)) continue;
    const relative = name.slice(prefix.length);
    const entry = files.get(relative);
    if (entry?.size !== size) continue;
    if (entry.unpacked) {
      const asset = relative.slice("assets/".length);
      if (!relative.startsWith("assets/") || !safeAsset(asset)) continue;
      await using loose = await NodeFSP.open(server + ".unpacked/" + client + relative, "r");
      if ((await loose.stat()).size !== size) continue;
      const hash = await match(tar, pos, loose, 0, size);
      if (hash) ranges.push([pos, asset, size, hash]);
    } else {
      const start = base + Number(entry.offset);
      const hash = await match(tar, pos, asar, start, size);
      if (hash) ranges.push([pos, start, size, hash]);
    }
  }
  check(ranges.length > 0 && ranges.length <= 20000, "no usable WSL client recipe");
  return { ranges, disk, rawSize };
}

async function split(archive: string, server: string, version: string, arch: string, temp: string) {
  const original = NodeCrypto.createHash("sha256");
  const raw = NodeCrypto.createHash("sha256");
  const input = NodeFS.createReadStream(archive);
  input.on("data", (chunk) => original.update(chunk));
  const tarPath = NodePath.join(temp, "runtime.tar");
  await NodeStreamPromises.pipeline(
    input,
    NodeZlib.createGunzip(),
    NodeFS.createWriteStream(tarPath),
  );
  const originalHash = original.digest("hex");
  check(
    originalHash === (await NodeFSP.readFile(archive + ".sha256", "utf8")).trim(),
    "incorrect original WSL archive digest",
  );
  await using tar = await NodeFSP.open(tarPath, "r");
  const { ranges, disk, rawSize } = await findRanges(tar, server);
  const bodyPath = NodePath.join(temp, "body");
  await using body = await NodeFSP.open(bodyPath, "w");
  const hash = NodeCrypto.createHash("sha256");
  const rows: ForkWslRow[] = [];
  let pos = 0,
    crc = 0,
    gzip = 0,
    written = 0;
  async function take(size: number) {
    const bytes = await readBytes(tar, pos, size);
    raw.update(bytes);
    crc = NodeZlib.crc32(bytes, crc);
    pos += size;
    return bytes;
  }
  async function put(bytes: Buffer) {
    await body.writeFile(bytes);
    hash.update(bytes);
    gzip += bytes.length;
    written += bytes.length;
  }
  // Full flush ends on a byte boundary without a final block. Hash the missing
  // stored blocks from the Linux file, independently of the desktop reader.
  async function literals(end: number) {
    while (pos < end) {
      const bytes = await take(Math.min(chunkSize, end - pos));
      await put(NodeZlib.deflateRawSync(bytes, { finishFlush: NodeZlib.constants.Z_FULL_FLUSH }));
    }
  }
  await put(Buffer.from("1f8b0800000000000003", "hex"));
  for (const [start, src, size, digest] of ranges) {
    await literals(start);
    rows.push([written, src, size, digest]);
    for (let i = 0; i < size; i += 65535) {
      const bytes = await take(Math.min(65535, size - i));
      hash.update(storedHeader(bytes.length)).update(bytes);
      gzip += 5 + bytes.length;
    }
  }
  await literals(rawSize);
  const end = Buffer.alloc(10);
  end[0] = 3;
  end.writeUInt32LE(crc, 2);
  end.writeUInt32LE(rawSize, 6);
  await put(end);
  const header = Buffer.from(JSON.stringify(rows));
  const pin = readPin(
    {
      format: 1,
      version,
      arch,
      original: originalHash,
      raw: raw.digest("hex"),
      sha256: hash.digest("hex"),
      headerHash: NodeCrypto.createHash("sha256").update(header).digest("hex"),
      header: header.length,
      size: header.length + written,
      gzip,
      disk: disk + gzip,
    },
    version,
    arch,
  );
  await NodeFSP.writeFile(archive, header);
  await NodeStreamPromises.pipeline(
    NodeFS.createReadStream(bodyPath),
    NodeFS.createWriteStream(archive, { flags: "a" }),
  );
  await NodeFSP.writeFile(archive + ".sha256", pin.sha256 + "\n");
  return pin;
}

export const packForkWsl = Effect.fn("packForkWsl")(function* (
  stage: string,
  server: string | undefined,
  version: string,
  options: { arch: string; wslRuntime?: string | undefined },
) {
  if (!server) return;
  const temp = yield* (yield* FileSystem.FileSystem).makeTempDirectoryScoped();
  return yield* Effect.tryPromise({
    try: async () => {
      const file = NodePath.join(stage, "package.json");
      const manifest = parsePackage(await NodeFSP.readFile(file, "utf8"));
      const pin =
        options.wslRuntime === undefined
          ? undefined
          : await split(
              NodePath.join(stage, "apps/desktop/prod-resources", archiveName),
              server,
              version,
              options.arch,
              temp,
            );
      await NodeFSP.writeFile(file, writePackage({ ...manifest, forkWsl: pin ?? "absent" }));
      return pin;
    },
    catch: packageError,
  });
}, Effect.scoped);

export const checkWsl = Effect.fn("checkWsl")(function* (
  resources: string,
  input: { appVersion?: string; targetArch: string; forkWsl?: ForkWslPin | undefined },
) {
  const app = NodePath.join(resources, "app.asar");
  const file = NodePath.join(resources, archiveName);
  const system = yield* FileSystem.FileSystem;
  if (!input.forkWsl && !(yield* system.exists(app))) return resources;
  const pin = yield* Effect.try({
    try: () => {
      uncache(app);
      const manifest = parsePackage(extractFile(app, "package.json").toString());
      if (!input.forkWsl && (manifest.forkWsl === undefined || manifest.forkWsl === "full")) return;
      const version = input.appVersion ?? input.forkWsl?.version;
      check(version && manifest.version === version, "incorrect packaged version");
      const packed = readPin(manifest.forkWsl, version, input.targetArch);
      check(
        !input.forkWsl || NodeUtil.isDeepStrictEqual(input.forkWsl, packed),
        "packaged WSL pin changed",
      );
      return packed;
    },
    catch: packageError,
  });
  if (!pin) return resources;
  const temp = yield* system.makeTempDirectoryScoped();
  yield* Effect.tryPromise({
    try: async () => {
      const output = NodePath.join(temp, archiveName);
      await NodeStreamPromises.pipeline(rebuild(file, pin), NodeFS.createWriteStream(output));
      const hash = NodeCrypto.createHash("sha256");
      await NodeStreamPromises.pipeline(
        NodeFS.createReadStream(output),
        NodeZlib.createGunzip(),
        hash,
      );
      check(hash.digest("hex") === pin.raw, "rebuilt WSL tar differs from Linux archive");
    },
    catch: packageError,
  });
  return temp;
});
