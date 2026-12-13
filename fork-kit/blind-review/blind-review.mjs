#!/usr/bin/env node
// blind-review: build blind case packs from view folders (images under seeded opaque IDs, names, metadata and order
// stripped, held-back cases in their own pack, the answers in a sealed key kept outside the packs), write one HTML
// answer form per pack, and score saved answers against the key. Never calls a model. README.md has the formats.
import * as NodeCrypto from "node:crypto";
import * as NodeFS from "node:fs";
import * as NodePath from "node:path";
import * as NodeURL from "node:url";
import * as NodeUtil from "node:util";

import { decodePng, encodePng } from "../matched-views/lib/png.mjs";
import {
  InputError,
  NAME_RE,
  readJson,
  readSide,
  writeAtomic,
} from "../matched-views/matched-views.mjs";
import { renderForm } from "./lib/form.mjs";

export { InputError };

export const SETS = ["calibration", "holdout"];
export const TRUTHS = ["defect", "none"];
export const VERDICTS = ["defect", "none", "cannot-tell", "neither"];
export const KINDS = ["person", "model"];
const VERSION = 1;

const sha256 = (buf) => NodeCrypto.createHash("sha256").update(buf).digest("hex");
const hmac = (seed, label) => NodeCrypto.createHmac("sha256", seed).update(label).digest();
const isInside = (child, parent) => {
  const rel = NodePath.relative(parent, child);
  return rel === "" || (!rel.startsWith("..") && !NodePath.isAbsolute(rel));
};

// Fisher-Yates driven by an HMAC stream of the seed: the same seed and cases give the same order, another seed
// another order, and nothing of the input order survives.
function shuffle(items, seed, label) {
  const out = [...items];
  for (let i = out.length - 1; i > 0; i--) {
    const r = hmac(seed, `${label}:${i}`).readUInt32BE(0) / 2 ** 32;
    const j = Math.floor(r * (i + 1));
    [out[i], out[j]] = [out[j], out[i]];
  }
  return out;
}

// The cases file (a project's adapter input): {"cases": [{"folder", "view", "truth", "control", "heldBack",
// "name", "note"}]}; folders are relative to the cases file. Each image is read with matched-views' readSide.
export function loadCases(file) {
  const doc = readJson(file, "cases file");
  if (!doc || !Array.isArray(doc.cases))
    throw new InputError(`cases file ${file}: needs a "cases" list`);
  if (doc.cases.length === 0)
    throw new InputError(`cases file ${file}: no cases: nothing to build`);
  const base = NodePath.dirname(NodePath.resolve(file));
  const seenHash = new Map();
  return doc.cases.map((c, i) => {
    const where = `cases file ${file}: case ${i + 1}`;
    if (!c || typeof c.folder !== "string" || typeof c.view !== "string" || !NAME_RE.test(c.view)) {
      throw new InputError(
        `${where} needs "folder" and a "view" name of letters, digits and ._@+-`,
      );
    }
    if (!TRUTHS.includes(c.truth)) throw new InputError(`${where}: "truth" must be defect or none`);
    for (const k of ["control", "heldBack"]) {
      if (c[k] !== undefined && typeof c[k] !== "boolean")
        throw new InputError(`${where}: "${k}" must be true or false`);
    }
    if (c.control && c.truth !== "none")
      throw new InputError(`${where}: a clean control must have truth none`);
    const side = readSide(NodePath.resolve(base, c.folder), { name: c.view }, { bytesRead: 0 });
    if (side.missing) throw new InputError(`${where}: ${c.folder}/${c.view}.png does not exist`);
    if (side.error) throw new InputError(`${where}: ${c.folder}/${c.view}.png: ${side.error}`);
    const name = typeof c.name === "string" && c.name ? c.name : `${c.folder}/${c.view}`;
    if (seenHash.has(side.sha256)) {
      throw new InputError(
        `${where}: the same image as ${seenHash.get(side.sha256)}: a pack shows each image once`,
      );
    }
    seenHash.set(side.sha256, name);
    return {
      name,
      source: { folder: c.folder, view: c.view, sha256: side.sha256 },
      truth: c.truth,
      control: c.control === true,
      heldBack: c.heldBack === true,
      ...(typeof c.note === "string" ? { note: c.note } : {}),
      buf: side.buf,
    };
  });
}

// Everything a build writes, in memory: the files of each pack (path -> bytes) and the key text.
export function planBuild(cases, seed) {
  if (typeof seed !== "string" || seed === "") throw new InputError("--seed must not be empty");
  const files = new Map();
  const key = { tool: "blind-review", kind: "key", version: VERSION, seed, sets: {} };
  const warnings = [];
  for (const set of SETS) {
    const members = cases.filter((c) => c.heldBack === (set === "holdout"));
    if (members.length === 0) continue;
    // The pack id and case ids also hash the set's content, so a pack rebuilt from other cases with the same seed
    // gets other ids, and answers saved for the old one are refused instead of scored against the wrong truth.
    const digest = sha256(
      Buffer.from(
        members
          .map((c) => `${c.source.sha256}:${c.truth}:${c.control}`)
          .sort()
          .join("\n"),
      ),
    );
    const pack = hmac(seed, `pack:${set}:${digest}`).toString("hex").slice(0, 12);
    const order = shuffle(members, seed, `order:${set}:${digest}`);
    const rows = order.map((c, pos) => {
      const id = hmac(seed, `case:${set}:${digest}:${pos}`).toString("hex").slice(0, 12);
      // Decoded and written again as plain RGBA: no text, time, colour-profile or other chunk of the source survives.
      const img = decodePng(c.buf);
      const png = encodePng(img);
      return { id, c, png, width: img.width, height: img.height };
    });
    if (new Set(rows.map((r) => r.id)).size !== rows.length)
      throw new InputError("case id collision: use another seed");
    const packJson = {
      tool: "blind-review",
      kind: "pack",
      version: VERSION,
      pack,
      verdicts: VERDICTS,
      cases: rows.map((r) => ({
        id: r.id,
        image: `images/${r.id}.png`,
        width: r.width,
        height: r.height,
        sha256: sha256(r.png),
      })),
    };
    for (const r of [...rows].sort((a, b) => a.id.localeCompare(b.id))) {
      files.set(`${set}/images/${r.id}.png`, r.png);
    }
    files.set(`${set}/pack.json`, Buffer.from(`${JSON.stringify(packJson, null, 2)}\n`));
    files.set(
      `${set}/form.html`,
      Buffer.from(renderForm(packJson, new Map(rows.map((r) => [r.id, r.png])))),
    );
    key.sets[set] = {
      pack,
      cases: rows.map((r) => ({
        id: r.id,
        name: r.c.name,
        source: r.c.source,
        truth: r.c.truth,
        control: r.c.control,
        width: r.width,
        height: r.height,
        ...(r.c.note !== undefined ? { note: r.c.note } : {}),
      })),
    };
    if (set === "calibration") {
      if (!members.some((c) => c.control))
        warnings.push("calibration has no clean control: false alarms on controls cannot be seen");
      if (!members.some((c) => c.truth === "defect"))
        warnings.push("calibration has no defect case: hits and misses cannot be seen");
    }
  }
  if (!key.sets.calibration) warnings.push("every case is held back: there is no calibration pack");
  return { files, keyText: `${JSON.stringify(key, null, 2)}\n`, key, warnings };
}

function listTree(dir, prefix = "") {
  const out = new Map();
  for (const e of NodeFS.readdirSync(dir, { withFileTypes: true })) {
    const rel = prefix ? `${prefix}/${e.name}` : e.name;
    const abs = NodePath.join(dir, e.name);
    if (e.isDirectory()) for (const [k, v] of listTree(abs, rel)) out.set(k, v);
    else out.set(rel, NodeFS.readFileSync(abs));
  }
  return out;
}

const sameTree = (a, b) =>
  a.size === b.size && [...a].every(([k, v]) => b.has(k) && b.get(k).equals(v));

const alive = (pid) => {
  try {
    process.kill(pid, 0);
    return true;
  } catch (e) {
    return e.code === "EPERM";
  }
};

// A build that stopped after creating its temporary folder (`<out>.<pid>.tmp`) left it beside the pack folder; the next
// build removes the ones whose process is gone (never mistaken for a pack, but litter beside what is handed out).
function removeStaleTemps(out) {
  const dir = NodePath.dirname(out);
  const prefix = `${NodePath.basename(out)}.`;
  if (!NodeFS.existsSync(dir)) return;
  for (const name of NodeFS.readdirSync(dir)) {
    const m = name.startsWith(prefix) ? /^(\d+)\.tmp$/.exec(name.slice(prefix.length)) : null;
    if (!m || Number(m[1]) === process.pid || alive(Number(m[1]))) continue;
    NodeFS.rmSync(NodePath.join(dir, name), { recursive: true, force: true });
  }
}

// Writes the packs and the key. A rerun with the same cases and seed changes nothing. Packs already handed out are
// never replaced by different ones (answers saved for them would be orphaned): that is refused. The packs are built
// in a temporary folder and renamed into place, so a stopped build never leaves a half pack that looks finished.
export function build({ cases, seed, out, key: keyFile }) {
  out = NodePath.resolve(out);
  keyFile = NodePath.resolve(keyFile);
  if (isInside(keyFile, out))
    throw new InputError(`--key ${keyFile} is inside the pack folder: keep the key outside it`);
  if (NodeFS.existsSync(out) && !NodeFS.statSync(out).isDirectory())
    throw new InputError(`--out ${out} is a file, not a folder`);
  if (NodeFS.existsSync(keyFile) && NodeFS.statSync(keyFile).isDirectory())
    throw new InputError(`--key ${keyFile} is a folder, not a file`);
  const plan = planBuild(cases, seed);
  const outExists = NodeFS.existsSync(out) && NodeFS.readdirSync(out).length > 0;
  const keyExists = NodeFS.existsSync(keyFile);
  const packSame = outExists && sameTree(listTree(out), plan.files);
  const keySame = keyExists && NodeFS.readFileSync(keyFile, "utf8") === plan.keyText;
  if (outExists && !packSame) {
    throw new InputError(
      `${out} already holds other files or another pack: remove it or choose another --out`,
    );
  }
  if (keyExists && !keySame)
    throw new InputError(`${keyFile} already holds another key: remove it or choose another --key`);
  removeStaleTemps(out);
  NodeFS.mkdirSync(NodePath.dirname(keyFile), { recursive: true });
  if (!keySame) writeAtomic(keyFile, plan.keyText);
  if (!packSame) {
    const tmp = `${out}.${process.pid}.tmp`;
    NodeFS.rmSync(tmp, { recursive: true, force: true });
    for (const [rel, bytes] of plan.files) {
      NodeFS.mkdirSync(NodePath.dirname(NodePath.join(tmp, rel)), { recursive: true });
      NodeFS.writeFileSync(NodePath.join(tmp, rel), bytes);
    }
    if (NodeFS.existsSync(out)) NodeFS.rmdirSync(out);
    NodeFS.renameSync(tmp, out);
  }
  return { ...plan, out, keyFile, unchanged: packSame && keySame };
}

const laterFormat = (what, v) =>
  `${what}: version ${v} is not the version this tool reads (${VERSION}): use the blind-review that made it`;

// One answers file: {"tool": "blind-review", "kind": "answers", "version": 1, "pack", "reviewer": {"kind", "label"},
// "session", "saved", "answers": [{"case", "verdict", "standsOut", "next", "detail", "box": {"x","y","w","h"} | null}]}.
// Anything that does not join the key cleanly is refused with the file named, before anything is scored.
function loadAnswers(file, packs) {
  let text;
  try {
    text = NodeFS.readFileSync(file);
  } catch (e) {
    throw new InputError(`answers ${file}: cannot be read (${e.code ?? e.message})`);
  }
  let doc;
  try {
    doc = JSON.parse(text.toString("utf8"));
  } catch {
    throw new InputError(`answers ${file}: not JSON`);
  }
  if (doc?.tool !== "blind-review" || doc.kind !== "answers")
    throw new InputError(`answers ${file}: not a blind-review answers file`);
  if (doc.version !== VERSION) throw new InputError(laterFormat(`answers ${file}`, doc.version));
  const set = packs.get(doc.pack);
  if (!set) throw new InputError(`answers ${file}: pack ${doc.pack} is not in the key`);
  const kind = doc.reviewer?.kind;
  if (!KINDS.includes(kind))
    throw new InputError(`answers ${file}: reviewer kind must be person or model`);
  if (!Array.isArray(doc.answers)) throw new InputError(`answers ${file}: needs an "answers" list`);
  const byCase = new Map();
  for (const a of doc.answers) {
    if (!set.byId.has(a?.case))
      throw new InputError(`answers ${file}: case ${a?.case} is not in pack ${doc.pack}`);
    if (byCase.has(a.case))
      throw new InputError(`answers ${file}: case ${a.case} is answered twice`);
    if (a.verdict != null && !VERDICTS.includes(a.verdict)) {
      throw new InputError(
        `answers ${file}: case ${a.case}: verdict must be one of ${VERDICTS.join(", ")}`,
      );
    }
    const box = a.box ?? null;
    if (box !== null) {
      const c = set.byId.get(a.case);
      const ok =
        ["x", "y", "w", "h"].every((k) => Number.isInteger(box[k]) && box[k] >= 0) &&
        box.w > 0 &&
        box.h > 0 &&
        box.x + box.w <= c.width &&
        box.y + box.h <= c.height;
      if (!ok)
        throw new InputError(
          `answers ${file}: case ${a.case}: box must lie inside the ${c.width}x${c.height} image`,
        );
    }
    const str = (v) => (typeof v === "string" ? v : "");
    byCase.set(a.case, {
      verdict: a.verdict ?? null,
      standsOut: str(a.standsOut),
      next: str(a.next),
      detail: str(a.detail),
      box,
    });
  }
  // The label tells reviewers of one kind apart, so one reviewer's several saves can be counted once.
  const label = typeof doc.reviewer.label === "string" ? doc.reviewer.label.trim() : "";
  if (!label) throw new InputError(`answers ${file}: reviewer label must not be empty`);
  if (doc.session !== undefined && (typeof doc.session !== "string" || !doc.session))
    throw new InputError(`answers ${file}: "session" must be a non-empty string`);
  if (doc.saved !== undefined && !(Number.isInteger(doc.saved) && doc.saved >= 0))
    throw new InputError(`answers ${file}: "saved" must be a whole number`);
  return {
    sha256: sha256(text),
    file: NodePath.basename(file),
    pack: doc.pack,
    set: set.name,
    kind,
    label,
    session: doc.session ?? null,
    saved: doc.saved ?? 0,
    byCase,
  };
}

const OUTCOME = {
  "defect:defect": "hit",
  "defect:none": "falseAlarm",
  "none:defect": "miss",
  "none:none": "correctRejection",
};
const emptyCounts = () => ({
  reviewers: 0,
  hits: 0,
  misses: 0,
  falseAlarms: 0,
  correctRejections: 0,
  cannotTell: 0,
  neither: 0,
  unanswered: 0,
  ties: 0,
});
const COUNT_OF = {
  hit: "hits",
  miss: "misses",
  falseAlarm: "falseAlarms",
  correctRejection: "correctRejections",
  "cannot-tell": "cannotTell",
  neither: "neither",
  unanswered: "unanswered",
};

// Joins answers with the key. Each reviewer kind is counted on its own; held-back cases are scored in their own set.
// "cannot tell" and "neither" are kept as they are, never turned into a miss or a hit; a case on which one kind's
// defect and none verdicts split evenly is a tie, never broken.
export function score({ key, answerFiles }) {
  if (key?.tool !== "blind-review" || key.kind !== "key" || !key.sets)
    throw new InputError("--key is not a blind-review key");
  if (key.version !== VERSION) throw new InputError(laterFormat("--key", key.version));
  const packs = new Map();
  for (const [name, s] of Object.entries(key.sets)) {
    packs.set(s.pack, { name, byId: new Map(s.cases.map((c) => [c.id, c])) });
  }
  const loaded = new Map();
  for (const f of answerFiles) {
    const a = loadAnswers(f, packs);
    if (!loaded.has(a.sha256)) loaded.set(a.sha256, a); // the same file given twice counts once
  }
  // One reviewer (pack, kind and label) counts once. Several files of one review (the same session: the form saved
  // again, e.g. a partial and a complete answers file) keep the latest save; the others are listed as superseded.
  // Files under one label from different sessions (two reviewers, or a review started again) are refused.
  const byReviewer = new Map();
  for (const a of [...loaded.values()].sort((x, y) => x.sha256.localeCompare(y.sha256))) {
    const id = `${a.pack}\0${a.kind}\0${a.label.toLowerCase()}`;
    if (!byReviewer.has(id)) byReviewer.set(id, []);
    byReviewer.get(id).push(a);
  }
  const answers = [];
  const superseded = [];
  for (const group of byReviewer.values()) {
    const [x, y] = group;
    if (
      y &&
      (!x.session ||
        group.some((a) => a.session !== x.session) ||
        new Set(group.map((a) => a.saved)).size !== group.length)
    ) {
      throw new InputError(
        `answers ${x.file} and ${y.file} are both from ${x.kind} "${x.label}" for pack ${x.pack} but are not ` +
          `saves of one review: give each reviewer their own label, or pass only the file to score`,
      );
    }
    group.sort((a, b) => b.saved - a.saved);
    answers.push(group[0]);
    for (const a of group.slice(1))
      superseded.push({ sha256: a.sha256, file: a.file, by: group[0].sha256 });
  }
  answers.sort((a, b) => a.sha256.localeCompare(b.sha256));
  superseded.sort((a, b) => a.sha256.localeCompare(b.sha256));
  const sets = {};
  for (const [name, s] of Object.entries(key.sets)) {
    const mine = answers.filter((a) => a.set === name);
    const byKind = {};
    for (const kind of KINDS) {
      if (mine.some((a) => a.kind === kind))
        byKind[kind] = { ...emptyCounts(), reviewers: mine.filter((a) => a.kind === kind).length };
    }
    const cases = s.cases.map((c) => {
      const rows = mine.map((a) => {
        const got = a.byCase.get(c.id);
        const verdict = got?.verdict ?? null;
        const outcome =
          verdict === null ? "unanswered" : (OUTCOME[`${verdict}:${c.truth}`] ?? verdict);
        byKind[a.kind][COUNT_OF[outcome]]++;
        return {
          answers: a.sha256.slice(0, 12),
          kind: a.kind,
          label: a.label,
          ...got,
          verdict,
          outcome,
        };
      });
      const consensus = {};
      for (const kind of Object.keys(byKind)) {
        const v = rows.filter((r) => r.kind === kind).map((r) => r.verdict);
        const d = v.filter((x) => x === "defect").length;
        const n = v.filter((x) => x === "none").length;
        consensus[kind] = d + n === 0 ? "no verdict" : d > n ? "defect" : n > d ? "none" : "tie";
        if (consensus[kind] === "tie") byKind[kind].ties++;
      }
      return {
        id: c.id,
        name: c.name,
        truth: c.truth,
        control: c.control,
        ...(c.note !== undefined ? { note: c.note } : {}),
        consensus,
        answers: rows,
      };
    });
    sets[name] = { pack: s.pack, scoredApart: name === "holdout", byKind, cases };
  }
  return {
    tool: "blind-review",
    kind: "score",
    version: VERSION,
    answers: answers.map((a) => ({
      sha256: a.sha256,
      file: a.file,
      pack: a.pack,
      set: a.set,
      reviewer: { kind: a.kind, label: a.label },
    })),
    superseded,
    sets,
  };
}

const plural = (n, one, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

export function scoreLines(result) {
  const lines = [];
  for (const [name, s] of Object.entries(result.sets)) {
    const head = `${name} (pack ${s.pack}${s.scoredApart ? ", held back: scored apart" : ""}), ${s.cases.length} cases`;
    const kinds = Object.entries(s.byKind);
    if (kinds.length === 0) {
      lines.push(`${head}: no answers`);
      continue;
    }
    for (const [kind, k] of kinds) {
      lines.push(
        `${head}, ${kind} (${plural(k.reviewers, "reviewer")}): ${plural(k.hits, "hit")}, ` +
          `${plural(k.misses, "miss", "misses")}, ${plural(k.falseAlarms, "false alarm")}, ` +
          `${plural(k.correctRejections, "correct rejection")}, ${k.cannotTell} cannot tell, ` +
          `${k.neither} neither, ${k.unanswered} unanswered; ${plural(k.ties, "tied case")}`,
      );
    }
  }
  return lines;
}

const USAGE = `usage:
  blind-review.mjs build --cases FILE --seed TEXT --out PACKS --key KEYFILE
  blind-review.mjs score --key KEYFILE --out SCORE.json [ANSWERS.json ...]`;

export function main(argv) {
  const [command, ...rest] = argv;
  const { values, positionals } = NodeUtil.parseArgs({
    args: rest,
    allowPositionals: command === "score",
    options: {
      cases: { type: "string" },
      seed: { type: "string" },
      out: { type: "string" },
      key: { type: "string" },
    },
  });
  if (command === "build") {
    if (!values.cases || values.seed === undefined || !values.out || !values.key)
      throw new InputError(USAGE);
    const r = build({
      cases: loadCases(values.cases),
      seed: values.seed,
      out: values.out,
      key: values.key,
    });
    const lines = [];
    for (const [set, s] of Object.entries(r.key.sets)) {
      const form = r.files.get(`${set}/form.html`).length;
      lines.push(
        `${set}: pack ${s.pack}, ${s.cases.length} cases -> ${NodePath.join(r.out, set, "form.html")} (${(form / 1024).toFixed(1)} KB)`,
      );
    }
    for (const w of r.warnings) lines.push(`warning: ${w}`);
    lines.push(
      r.unchanged
        ? "unchanged: the packs and key already match"
        : `key: ${r.keyFile} (keep it away from reviewers)`,
    );
    return lines;
  }
  if (command === "score") {
    if (!values.key || !values.out) throw new InputError(USAGE);
    const result = score({ key: readJson(values.key, "key"), answerFiles: positionals });
    const text = `${JSON.stringify(result, null, 2)}\n`;
    const out = NodePath.resolve(values.out);
    const same = NodeFS.existsSync(out) && NodeFS.readFileSync(out, "utf8") === text;
    if (!same) writeAtomic(out, text);
    return [...scoreLines(result), same ? `unchanged: ${out}` : `wrote ${out}`];
  }
  throw new InputError(USAGE);
}

if (
  process.argv[1] &&
  NodePath.resolve(process.argv[1]) === NodeURL.fileURLToPath(import.meta.url)
) {
  try {
    for (const line of main(process.argv.slice(2))) console.log(line);
  } catch (e) {
    if (e instanceof InputError || e?.code?.startsWith?.("ERR_PARSE_ARGS")) {
      console.error(`blind-review: ${e.message}`);
      process.exit(2);
    }
    if (e?.syscall) {
      // A file-system refusal the checks above did not foresee: its message, not a stack.
      console.error(`blind-review: ${e.message}`);
      process.exit(1);
    }
    throw e;
  }
}
