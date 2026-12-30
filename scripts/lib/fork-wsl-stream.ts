// oxlint-disable effecttsgo/node-builtin-import -- Electron's virtual fs cannot read physical ASAR extents.
import * as NodeCrypto from "node:crypto";
import * as NodeFSP from "node:fs/promises";
import * as NodeModule from "node:module";
import * as NodePath from "node:path";
import * as NodeProcess from "node:process";
import * as Schema from "effect/Schema";

const digest = Schema.String.check(Schema.isPattern(/^[a-f0-9]{64}$/));
const length = Schema.Int.check(Schema.isBetween({ minimum: 1, maximum: 0x7fffffff }));
const Pin = Schema.Struct({
  format: Schema.Literal(1),
  version: Schema.String,
  arch: Schema.String,
  original: digest,
  raw: digest,
  sha256: digest,
  headerHash: digest,
  header: length,
  size: length,
  gzip: length,
  disk: length,
});
export type ForkWslPin = typeof Pin.Type;
const Rows = Schema.Array(
  Schema.Tuple([length, Schema.Union([length, Schema.String]), length, digest]),
);
const decodePin = Schema.decodeUnknownSync(Pin);
const decodeRows = Schema.decodeUnknownSync(Schema.fromJsonString(Rows));
export type ForkWslRow = (typeof Rows.Type)[number];

export function check(value: unknown, message: string): asserts value {
  if (!value) throw new Error(message);
}

export function readPin(value: unknown, version: string, arch: string) {
  const pin = decodePin(value);
  check(
    pin.version === version && pin.arch === arch,
    "app.asar/package.json: wrong WSL version or architecture",
  );
  check(pin.header <= 1048576 && pin.header < pin.size && pin.gzip < pin.disk, "invalid WSL sizes");
  return pin;
}

export function safeAsset(name: string) {
  return (
    /^[a-zA-Z0-9_+.-]+$/.test(name) &&
    !name.endsWith(".") &&
    !/^(con|prn|aux|nul|com\d|lpt\d)(\.|$)/i.test(name)
  );
}

export async function readBytes(file: NodeFSP.FileHandle, offset: number, size: number) {
  const bytes = Buffer.allocUnsafe(size);
  for (let i = 0; i < size;) {
    const { bytesRead } = await file.read(bytes, i, size - i, offset + i);
    check(bytesRead, "unexpected end of file");
    i += bytesRead;
  }
  return bytes;
}

export function storedHeader(size: number) {
  const header = Buffer.alloc(5);
  header.writeUInt16LE(size, 1);
  header.writeUInt16LE(65535 - size, 3);
  return header;
}

async function* shared(
  file: NodeFSP.FileHandle,
  offset: number,
  size: number,
  digest: string,
  name: string,
) {
  const hash = NodeCrypto.createHash("sha256");
  check(offset + size <= (await file.stat()).size, name + " is truncated");
  for (let i = 0; i < size; i += 65535) {
    const bytes = await readBytes(file, offset + i, Math.min(65535, size - i));
    hash.update(bytes);
    yield Buffer.concat([storedHeader(bytes.length), bytes]);
  }
  check(hash.digest("hex") === digest, name + " does not match the WSL runtime");
}

async function* chunks(archive: string, pin: ForkWslPin) {
  const raw = NodeProcess.versions.electron
    ? (NodeModule.createRequire(archive)("original-fs") as typeof import("node:fs")).promises
    : NodeFSP;
  const root = await raw.realpath(NodePath.dirname(archive));
  const open = async (relative: string) => {
    const target = NodePath.join(root, relative);
    check(
      (await raw.realpath(target)) === target && (await raw.lstat(target)).isFile(),
      "Unexpected link at " + target,
    );
    return raw.open(target, "r");
  };
  await using thin = await open(NodePath.basename(archive));
  check((await thin.stat()).size === pin.size, archive + " has the wrong length");
  const header = await readBytes(thin, 0, pin.header);
  check(
    NodeCrypto.createHash("sha256").update(header).digest("hex") === pin.headerHash,
    archive + " has a damaged recipe",
  );
  const rows = decodeRows(header.toString());
  check(rows.length > 0 && rows.length <= 20000, "invalid WSL range count");
  await using server = await open("server.asar");
  let pos = 0;
  let total = pin.size - pin.header;
  async function* literals(end: number) {
    check(end >= pos && end <= pin.size - pin.header, "invalid WSL literal range");
    while (pos < end) {
      const bytes = await readBytes(thin, pin.header + pos, Math.min(end - pos, 262144));
      pos += bytes.length;
      yield bytes;
    }
  }
  for (const [end, src, size, hash] of rows) {
    total += size + 5 * Math.ceil(size / 65535);
    check(total <= pin.gzip, "invalid WSL output length");
    yield* literals(end);
    if (typeof src === "number") {
      yield* shared(server, src, size, hash, "server.asar");
    } else {
      check(safeAsset(src), "invalid WSL asset name");
      await using asset = await open("server.asar.unpacked/apps/server/dist/client/assets/" + src);
      check((await asset.stat()).size === size, src + " has the wrong length");
      yield* shared(asset, 0, size, hash, src);
    }
  }
  check(total === pin.gzip, "wrong WSL output length");
  yield* literals(pin.size - pin.header);
}

export async function* rebuild(archive: string, pin: ForkWslPin) {
  const hash = NodeCrypto.createHash("sha256");
  for await (const bytes of chunks(archive, pin)) {
    hash.update(bytes);
    yield bytes;
  }
  check(hash.digest("hex") === pin.sha256, archive + " failed SHA-256 verification");
}
