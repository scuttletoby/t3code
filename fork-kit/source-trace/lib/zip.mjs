// A small zip reader on node:zlib: lists the file entries of an archive held in memory and gives each one's bytes.
// Stored and deflated entries only; zip64, encrypted or damaged archives are refused with a reason, never half-read.
import * as NodeZlib from "node:zlib";

// The most bytes one entry may inflate to: a damaged or hostile archive cannot fill the memory.
export const MAX_ENTRY_BYTES = 512 * 1024 * 1024;

export class ZipError extends Error {}

export const looksLikeZip = (buf) =>
  buf.length >= 22 && buf[0] === 0x50 && buf[1] === 0x4b && buf[2] === 0x03 && buf[3] === 0x04;

function endOfDirectory(buf) {
  const stop = Math.max(0, buf.length - 22 - 0xffff);
  for (let i = buf.length - 22; i >= stop; i--) {
    if (buf.readUInt32LE(i) === 0x06054b50) return i;
  }
  throw new ZipError("no end-of-directory record");
}

// [{name, bytes()}] for every file entry (folders skipped), in archive order. Each entry's size and CRC are checked.
export function readZip(buf) {
  const end = endOfDirectory(buf);
  const count = buf.readUInt16LE(end + 10);
  let at = buf.readUInt32LE(end + 16);
  if (count === 0xffff || at === 0xffffffff) throw new ZipError("zip64 archives are not read");
  const entries = [];
  for (let i = 0; i < count; i++) {
    if (at + 46 > buf.length || buf.readUInt32LE(at) !== 0x02014b50) {
      throw new ZipError(`directory entry ${i + 1} is damaged`);
    }
    const flags = buf.readUInt16LE(at + 8);
    const method = buf.readUInt16LE(at + 10);
    const crc = buf.readUInt32LE(at + 16);
    const packed = buf.readUInt32LE(at + 20);
    const size = buf.readUInt32LE(at + 24);
    const nameLength = buf.readUInt16LE(at + 28);
    const skip = nameLength + buf.readUInt16LE(at + 30) + buf.readUInt16LE(at + 32);
    const local = buf.readUInt32LE(at + 42);
    const name = buf.toString("utf8", at + 46, at + 46 + nameLength);
    at += 46 + skip;
    if (name.endsWith("/")) continue;
    if (flags & 1) throw new ZipError(`${name}: encrypted`);
    if (method !== 0 && method !== 8) throw new ZipError(`${name}: compression method ${method}`);
    if (size > MAX_ENTRY_BYTES) throw new ZipError(`${name}: larger than ${MAX_ENTRY_BYTES} bytes`);
    entries.push({
      name,
      size,
      bytes() {
        if (local + 30 > buf.length || buf.readUInt32LE(local) !== 0x04034b50) {
          throw new ZipError(`${name}: local header is damaged`);
        }
        const start = local + 30 + buf.readUInt16LE(local + 26) + buf.readUInt16LE(local + 28);
        const raw = buf.subarray(start, start + packed);
        let data;
        try {
          data = method === 0 ? raw : NodeZlib.inflateRawSync(raw, { maxOutputLength: size || 1 });
        } catch (e) {
          throw new ZipError(`${name}: ${e.code ?? e.message}`);
        }
        if (data.length !== size || NodeZlib.crc32(data) !== crc) {
          throw new ZipError(`${name}: size or checksum does not match the directory`);
        }
        return data;
      },
    });
  }
  return entries;
}
