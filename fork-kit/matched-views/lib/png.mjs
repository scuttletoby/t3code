// A small PNG reader and writer on Node's own zlib: no packages, so the kit runs from a bare checkout.
// Reads every standard PNG (gray, gray+alpha, RGB, RGBA, palette; bit depths 1 to 16; Adam7 interlace) into
// 8-bit RGBA; writes 8-bit RGBA.
import * as NodeZlib from "node:zlib";

const SIGNATURE = Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]);
const CHANNELS = { 0: 1, 2: 3, 3: 1, 4: 2, 6: 4 };
// Refuse images above this many pixels: a small file can inflate to gigabytes.
export const MAX_PIXELS = 100_000_000;

const CRC_TABLE = (() => {
  const table = new Uint32Array(256);
  for (let n = 0; n < 256; n++) {
    let c = n;
    for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
    table[n] = c >>> 0;
  }
  return table;
})();

function crc32(buf) {
  let c = 0xffffffff;
  for (let i = 0; i < buf.length; i++) c = CRC_TABLE[(c ^ buf[i]) & 0xff] ^ (c >>> 8);
  return (c ^ 0xffffffff) >>> 0;
}

function chunks(buf) {
  if (buf.length < 8 || !buf.subarray(0, 8).equals(SIGNATURE)) throw new Error("not a PNG file");
  const out = [];
  let at = 8;
  while (at + 8 <= buf.length) {
    const length = buf.readUInt32BE(at);
    const type = buf.toString("latin1", at + 4, at + 8);
    if (at + 12 + length > buf.length)
      throw new Error(`PNG chunk ${type} runs past the end of the file`);
    out.push({ type, data: buf.subarray(at + 8, at + 8 + length) });
    at += 12 + length;
    if (type === "IEND") break;
  }
  return out;
}

function header(data) {
  if (!data || data.length < 13) throw new Error("PNG has no IHDR chunk");
  const h = {
    width: data.readUInt32BE(0),
    height: data.readUInt32BE(4),
    bitDepth: data[8],
    colorType: data[9],
    interlace: data[12],
  };
  if (!(h.colorType in CHANNELS)) throw new Error(`PNG color type ${h.colorType} is not valid`);
  if (![1, 2, 4, 8, 16].includes(h.bitDepth))
    throw new Error(`PNG bit depth ${h.bitDepth} is not valid`);
  if (h.width === 0 || h.height === 0) throw new Error("PNG has no pixels");
  return h;
}

// Width and height from the header alone (no inflate): cheap enough for every file on every run.
export function readPngSize(buf) {
  const first = chunks(buf.subarray(0, Math.min(buf.length, 8 + 12 + 13)))[0];
  if (!first || first.type !== "IHDR") throw new Error("PNG has no IHDR chunk");
  const { width, height } = header(first.data);
  return { width, height };
}

function paeth(a, b, c) {
  const p = a + b - c;
  const pa = Math.abs(p - a);
  const pb = Math.abs(p - b);
  const pc = Math.abs(p - c);
  if (pa <= pb && pa <= pc) return a;
  return pb <= pc ? b : c;
}

// Undo the row filters of one (sub)image in place; returns its rows' raw bytes without the filter bytes.
function unfilter(raw, at, width, height, bpp, bitsPerPixel) {
  const stride = Math.ceil((width * bitsPerPixel) / 8);
  const out = new Uint8Array(stride * height);
  for (let y = 0; y < height; y++) {
    const filter = raw[at];
    if (filter === undefined) throw new Error("PNG image data is shorter than its size");
    at += 1;
    const row = y * stride;
    const prev = row - stride;
    for (let x = 0; x < stride; x++) {
      const v = raw[at + x];
      const a = x >= bpp ? out[row + x - bpp] : 0;
      const b = y > 0 ? out[prev + x] : 0;
      const c = x >= bpp && y > 0 ? out[prev + x - bpp] : 0;
      let r;
      if (filter === 0) r = v;
      else if (filter === 1) r = v + a;
      else if (filter === 2) r = v + b;
      else if (filter === 3) r = v + ((a + b) >> 1);
      else if (filter === 4) r = v + paeth(a, b, c);
      else throw new Error(`PNG row filter ${filter} is not valid`);
      out[row + x] = r & 0xff;
    }
    at += stride;
  }
  return { rows: out, stride, next: at };
}

function sample(rows, rowStart, index, bitDepth) {
  if (bitDepth === 8) return rows[rowStart + index];
  if (bitDepth === 16) return (rows[rowStart + index * 2] << 8) | rows[rowStart + index * 2 + 1];
  const bit = index * bitDepth;
  const byte = rows[rowStart + (bit >> 3)];
  return (byte >> (8 - bitDepth - (bit & 7))) & ((1 << bitDepth) - 1);
}

const ADAM7 = [
  [0, 0, 8, 8],
  [4, 0, 8, 8],
  [0, 4, 4, 8],
  [2, 0, 4, 4],
  [0, 2, 2, 4],
  [1, 0, 2, 2],
  [0, 1, 1, 2],
];

export function decodePng(buf) {
  const list = chunks(buf);
  const h = header(list[0]?.type === "IHDR" ? list[0].data : undefined);
  if (h.width * h.height > MAX_PIXELS) {
    throw new Error(`PNG is ${h.width}x${h.height}, over the ${MAX_PIXELS} pixel limit`);
  }
  const plte = list.find((c) => c.type === "PLTE")?.data;
  const trns = list.find((c) => c.type === "tRNS")?.data;
  const idat = Buffer.concat(list.filter((c) => c.type === "IDAT").map((c) => c.data));
  if (idat.length === 0) throw new Error("PNG has no image data");
  if (h.colorType === 3 && !plte) throw new Error("palette PNG has no PLTE chunk");
  const channels = CHANNELS[h.colorType];
  const bitsPerPixel = channels * h.bitDepth;
  const bpp = Math.max(1, bitsPerPixel >> 3);
  const raw = NodeZlib.inflateSync(idat, { maxOutputLength: (h.width * 8 + 1) * h.height + 64 });
  const rgba = new Uint8Array(h.width * h.height * 4);
  const max = (1 << h.bitDepth) - 1;
  const to8 = (v) =>
    h.bitDepth === 16 ? v >> 8 : h.bitDepth === 8 ? v : Math.round((v * 255) / max);
  const key = trns && h.colorType === 0 ? trns.readUInt16BE(0) : undefined;
  const keyRgb =
    trns && h.colorType === 2
      ? [trns.readUInt16BE(0), trns.readUInt16BE(2), trns.readUInt16BE(4)]
      : undefined;

  const put = (rows, rowStart, sx, dx, dy) => {
    const o = (dy * h.width + dx) * 4;
    const s = sx * channels;
    if (h.colorType === 3) {
      const i = sample(rows, rowStart, sx, h.bitDepth);
      rgba[o] = plte[i * 3] ?? 0;
      rgba[o + 1] = plte[i * 3 + 1] ?? 0;
      rgba[o + 2] = plte[i * 3 + 2] ?? 0;
      rgba[o + 3] = trns && i < trns.length ? trns[i] : 255;
      return;
    }
    if (h.colorType === 0 || h.colorType === 4) {
      const g = sample(rows, rowStart, s, h.bitDepth);
      rgba[o] = rgba[o + 1] = rgba[o + 2] = to8(g);
      rgba[o + 3] =
        h.colorType === 4 ? to8(sample(rows, rowStart, s + 1, h.bitDepth)) : g === key ? 0 : 255;
      return;
    }
    const r = sample(rows, rowStart, s, h.bitDepth);
    const g = sample(rows, rowStart, s + 1, h.bitDepth);
    const b = sample(rows, rowStart, s + 2, h.bitDepth);
    rgba[o] = to8(r);
    rgba[o + 1] = to8(g);
    rgba[o + 2] = to8(b);
    if (h.colorType === 6) rgba[o + 3] = to8(sample(rows, rowStart, s + 3, h.bitDepth));
    else rgba[o + 3] = keyRgb && r === keyRgb[0] && g === keyRgb[1] && b === keyRgb[2] ? 0 : 255;
  };

  if (h.interlace === 0) {
    const { rows, stride } = unfilter(raw, 0, h.width, h.height, bpp, bitsPerPixel);
    if (h.bitDepth === 8 && h.colorType === 6) {
      rgba.set(rows);
    } else if (h.bitDepth === 8 && h.colorType === 2 && !keyRgb) {
      for (let i = 0, o = 0; i < rows.length; i += 3, o += 4) {
        rgba[o] = rows[i];
        rgba[o + 1] = rows[i + 1];
        rgba[o + 2] = rows[i + 2];
        rgba[o + 3] = 255;
      }
    } else {
      for (let y = 0; y < h.height; y++)
        for (let x = 0; x < h.width; x++) put(rows, y * stride, x, x, y);
    }
  } else if (h.interlace === 1) {
    let at = 0;
    for (const [x0, y0, dx, dy] of ADAM7) {
      const w = Math.ceil((h.width - x0) / dx);
      const ht = Math.ceil((h.height - y0) / dy);
      if (w <= 0 || ht <= 0) continue;
      const pass = unfilter(raw, at, w, ht, bpp, bitsPerPixel);
      at = pass.next;
      for (let y = 0; y < ht; y++) {
        for (let x = 0; x < w; x++) put(pass.rows, y * pass.stride, x, x0 + x * dx, y0 + y * dy);
      }
    }
  } else {
    throw new Error(`PNG interlace method ${h.interlace} is not valid`);
  }
  return { width: h.width, height: h.height, data: rgba };
}

function chunk(type, data) {
  const head = Buffer.alloc(8);
  head.writeUInt32BE(data.length, 0);
  head.write(type, 4, "latin1");
  const crc = Buffer.alloc(4);
  crc.writeUInt32BE(crc32(Buffer.concat([head.subarray(4), data])), 0);
  return Buffer.concat([head, data, crc]);
}

// 8-bit RGBA, every row with the Sub filter (small for screenshots and flat test images).
export function encodePng({ width, height, data }) {
  const stride = width * 4;
  const raw = Buffer.alloc((stride + 1) * height);
  for (let y = 0; y < height; y++) {
    const o = y * (stride + 1);
    raw[o] = 1;
    for (let x = 0; x < stride; x++) {
      const v = data[y * stride + x];
      raw[o + 1 + x] = (v - (x >= 4 ? data[y * stride + x - 4] : 0)) & 0xff;
    }
  }
  const ihdr = Buffer.alloc(13);
  ihdr.writeUInt32BE(width, 0);
  ihdr.writeUInt32BE(height, 4);
  ihdr[8] = 8;
  ihdr[9] = 6;
  return Buffer.concat([
    SIGNATURE,
    chunk("IHDR", ihdr),
    chunk("IDAT", NodeZlib.deflateSync(raw, { level: 9 })),
    chunk("IEND", Buffer.alloc(0)),
  ]);
}
