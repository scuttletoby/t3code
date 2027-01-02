// oxlint-disable effecttsgo/node-builtin-import -- writer-side inode pins and short, synchronous SQLite transactions
import * as NodeFS from "node:fs";
import * as NodePath from "node:path";
import * as NodeURL from "node:url";
import type * as NodeSqlite from "node:sqlite";
import * as NodeCrypto from "node:crypto";
import * as Effect from "effect/Effect";
import * as Schema from "effect/Schema";
import * as Predicate from "effect/Predicate";
import * as Clock from "effect/Clock";
import * as DateTime from "effect/DateTime";
import type * as FileSystem from "effect/FileSystem";

type Kind = "provider" | "trace";
type Pin = { id: string; stream: string; at: number; writing: boolean };
// node:sqlite includes the primary code in the low byte of extended errors.
const busy = (cause: unknown) =>
  Predicate.hasProperty(cause, "errcode") &&
  typeof cause.errcode === "number" &&
  [5, 6].includes(cause.errcode & 0xff); // SQLITE_BUSY, SQLITE_LOCKED

const minute = 60_000;
/** How long a log waits for its receipt before its name may move on. The pin keeps the bytes. */
const RECEIPT_WAIT = 10 * minute;
/** Minutes the oldest receipt may wait for a collector (they run every few minutes) before the alarm. */
const COLLECTOR_WAIT = 30;
const day = (ms: number) => DateTime.formatIsoDateUtc(DateTime.makeUnsafe(ms));
const safeDirectory = (info: NodeFS.Stats) =>
  info.isDirectory() && info.uid === process.getuid?.() && !(info.mode & 0o077);

const outagePath = (root: string, kind: Kind) => NodePath.join(root, kind + ".outage");
/** There while sealed logs wait and no collector takes them: apps/server/src/fork/supervise/logArchiveAlarms.ts. */
const uncollectedPath = (root: string, kind: Kind) => NodePath.join(root, kind + ".uncollected");

function markOutage(root: string, kind: Kind) {
  try {
    NodeFS.writeFileSync(outagePath(root, kind), "", { flag: "wx", mode: 0o600 });
    return true;
  } catch {
    // Already marked, or even the marker cannot be written. Let the heartbeat expire.
    return false;
  }
}

class LogArchiveOpenError extends Schema.TaggedError<LogArchiveOpenError>()("LogArchiveOpenError", {
  cause: Schema.Defect(),
}) {}

export const openLogArchive = (file: string, kind: Kind) =>
  Clock.clockWith((clock) =>
    Effect.tryPromise({
      try: () => open(file, kind, clock),
      catch: (cause) => new LogArchiveOpenError({ cause }),
    }).pipe(
      Effect.flatMap((archive) => {
        const state = archive?.connect();
        if (!state || state === "open") return Effect.succeed(archive);
        return Effect.logWarning(
          `The ${kind} log archive is unavailable. Using normal rotation and retention. ${state === "disabled" ? "Restart after repair." : "Retrying in one minute."}`,
        ).pipe(Effect.as(state === "disabled" ? undefined : archive));
      }),
      Effect.catch(() =>
        Effect.logWarning(
          `The ${kind} log archive could not open. Using normal log rotation and retention until restart.`,
        ).pipe(Effect.as(undefined)),
      ),
    ),
  );

async function open(file: string, kind: Kind, clock: Clock.Clock) {
  const dir = NodePath.dirname(file);
  const root = NodePath.join(kind === "provider" ? NodePath.dirname(dir) : dir, ".archive-v1");
  // Only hosts with a local collector opt in. Refuse an unsafe marker.
  const info = NodeFS.lstatSync(root, { throwIfNoEntry: false });
  if (!info) return undefined;
  if (!safeDirectory(info)) {
    throw new Error("Unsafe log archive directory");
  }
  const { DatabaseSync } = await import("node:sqlite");
  return new LogArchive(root, file, kind, DatabaseSync, clock);
}

export class LogArchive {
  private readonly active = new Map<string, Pin>();
  private readonly clock: Clock.Clock;
  // Files still to seal. A pin whose log name is gone also carries its stream.
  private readonly restart = new Map<string, string | undefined>();
  private readonly refused = new Map<string, number>();
  private oldest: { seq: number; minutes: number } | undefined;
  private readonly pending = new Map<string, number>();
  private warned = false;
  private marked = false;

  // Yield a real event-loop turn between files. No transaction spans a yield.
  // Rotation and retention independently seal before moving or deleting a file.
  readonly adopt = Effect.suspend(() =>
    Effect.forEach(
      [...this.restart],
      ([file, stream]) =>
        Effect.promise(() => new Promise<void>((resolve) => setImmediate(resolve))).pipe(
          Effect.andThen(() => {
            try {
              if (
                this.restart.has(file) &&
                !this.active.has(file) &&
                NodeFS.lstatSync(file, { throwIfNoEntry: false })
              ) {
                const pin = this.pin(file, stream);
                this.seal(pin, stream ? "evict" : "restart");
                if (stream) NodeFS.rmSync(this.latePath(pin), { force: true });
              }
              this.restart.delete(file);
            } catch (cause) {
              if (busy(cause)) return Effect.void;
              this.marked ||= markOutage(this.root, this.kind);
              if (!this.warned) {
                this.warned = true;
                return Effect.logWarning(
                  `The ${this.kind} log archive could not seal existing logs. Retrying in one minute.`,
                );
              }
            }
            return Effect.void;
          }),
        ),
      { discard: true },
    ),
  );
  readonly pulse = Effect.gen({ self: this }, function* () {
    yield* this.adopt;
    while (true) {
      yield* Effect.sleep(minute);
      const state = this.connect();
      if (state === "disabled") return;
      if (state === "open") {
        yield* this.adopt;
        this.tick();
        const alarm = this.checkCollector();
        if (alarm) yield* Effect.logWarning(alarm);
      }
    }
  }).pipe(Effect.interruptible, Effect.withTracerEnabled(false));
  private writes = 0;
  private readonly dropped = new Map<string, number>();
  private readonly root: string;
  private readonly kind: Kind;
  private readonly file: string;
  private readonly DatabaseSync: typeof NodeSqlite.DatabaseSync;
  private connection: NodeSqlite.DatabaseSync | undefined;

  constructor(
    root: string,
    file: string,
    kind: Kind,
    DatabaseSync: typeof NodeSqlite.DatabaseSync,
    clock: Clock.Clock,
  ) {
    this.clock = clock;
    this.root = root;
    this.file = file;
    this.DatabaseSync = DatabaseSync;
    this.kind = kind;
  }

  private get db() {
    if (!this.connection) throw new Error("Log archive unavailable");
    return this.connection;
  }

  connect(): "open" | "retry" | "disabled" {
    if (this.connection) return "open";
    let unprovisioned = false;
    try {
      const info = NodeFS.lstatSync(this.root);
      if (!safeDirectory(info)) return "disabled";
      const source = NodePath.join(this.root, "producer.sqlite");
      const stat = NodeFS.lstatSync(source);
      if (!stat.isFile() || stat.uid !== info.uid) throw new Error("Unsafe log archive");
      // mode=rw also prevents creation if the file disappears after lstat.
      this.connection = new this.DatabaseSync(NodeURL.pathToFileURL(source).href + "?mode=rw", {
        timeout: 0,
      });
      const version = this.db.prepare("PRAGMA user_version").get()?.user_version;
      if (version !== 1) {
        unprovisioned = version === 0;
        throw new Error("Log archive is not ready");
      }
      this.db.exec("PRAGMA synchronous=FULL");
      this.resume();
      return "open";
    } catch (cause) {
      markOutage(this.root, this.kind);
      this.disconnect();
      this.restart.clear();
      return unprovisioned ||
        busy(cause) ||
        (Predicate.hasProperty(cause, "code") && cause.code === "ENOENT")
        ? "retry"
        : "disabled";
    }
  }

  private resume() {
    const { file, kind, root, db } = this;
    const dir = NodePath.dirname(file);
    const prefix = NodePath.parse(file).name + ".";
    for (const entry of NodeFS.readdirSync(dir, { withFileTypes: true })) {
      if (!entry.isFile()) continue;
      const base = entry.name.replace(/\.(?:\d+|rotating(?:\.oldest)?)$/u, "");
      if (
        kind === "trace"
          ? base !== NodePath.basename(file)
          : !base.startsWith(prefix) || !base.endsWith(".log")
      )
        continue;
      this.restart.set(NodePath.join(dir, entry.name), undefined);
    }
    // A log can lose its last name without a final receipt, in an outage or after RECEIPT_WAIT.
    for (const row of db
      .prepare(`SELECT id,stream,pos,reason FROM pins WHERE EXISTS
        (SELECT 1 FROM receipts WHERE stream=pins.stream AND kind=?)`)
      .all(kind)) {
      const target = NodePath.join(root, row.id + ".pin");
      const stat = NodeFS.lstatSync(target, { throwIfNoEntry: false });
      if (stat?.nlink === 1 && (row.reason !== "evict" || stat.size !== Number(row.pos)))
        this.restart.set(target, String(row.stream));
    }
    for (const name of NodeFS.readdirSync(root)) {
      const late = /^([\d-]+)\.(\w+)\.([0-9a-f]{64})\.late$/u.exec(name);
      if (late?.[2] === kind) this.restart.set(NodePath.join(root, late[1] + ".pin"), late[3]);
    }
    const marker = outagePath(root, kind);
    const outage = NodeFS.lstatSync(marker, { throwIfNoEntry: false });
    db.exec("BEGIN IMMEDIATE");
    if (outage) {
      const now = this.clock.currentTimeMillisUnsafe();
      db.prepare("INSERT INTO gaps VALUES(?,?,?,?)").run(
        kind,
        Math.min(now, Math.floor(outage.mtimeMs)),
        now,
        "outage",
      );
    }
    this.beat(true, true);
    db.exec("COMMIT");
    if (outage) NodeFS.unlinkSync(marker);
  }

  private beat(running: boolean, start = false) {
    const now = this.clock.currentTimeMillisUnsafe();
    const last = this.db.prepare("SELECT at,running FROM beats WHERE kind=?").get(this.kind);
    if (last && (now - Number(last.at) > 3 * minute || !last.running || start)) {
      this.db
        .prepare("INSERT INTO gaps VALUES(?,?,?,?)")
        .run(this.kind, Number(last.at), now, "outage");
    }
    this.db
      .prepare(`INSERT INTO days VALUES(?,?,?,?,?)
      ON CONFLICT(kind,day) DO UPDATE SET last=excluded.last,writes=writes+excluded.writes`)
      .run(this.kind, day(now), now, now, this.writes);
    this.db
      .prepare("INSERT OR REPLACE INTO beats VALUES(?,?,?)")
      .run(this.kind, now, Number(running));
    this.writes = 0;
  }

  private recordGap(reason: string, since: number, now: number) {
    this.db.prepare("INSERT INTO gaps VALUES(?,?,?,?)").run(this.kind, since, now, reason);
    this.dropped.set(reason, now);
    this.pending.delete(reason);
  }

  gap(reason: string) {
    if (!this.connection) return;
    const now = this.clock.currentTimeMillisUnsafe();
    if (this.pending.has(reason) || now - (this.dropped.get(reason) ?? -minute) < minute) return;
    try {
      this.recordGap(reason, now, now);
    } catch {
      this.pending.set(reason, now);
      this.marked ||= markOutage(this.root, this.kind);
    }
  }

  private heartbeat(running: boolean) {
    const now = this.clock.currentTimeMillisUnsafe();
    for (const [reason, since] of this.pending) this.recordGap(reason, since, now);
    if (this.restart.size && running) return;
    this.beat(running);
    if (running && this.marked) {
      NodeFS.rmSync(outagePath(this.root, this.kind), { force: true });
      this.marked = false;
    }
  }

  // The writer pins the inode once, before appending. The collector never follows
  // a rotating name. A receipt covers a frozen prefix range, even after idle resume.
  private pin(file: string, known?: string): Pin {
    const stat = NodeFS.lstatSync(file, { bigint: true });
    if (!stat.isFile() || stat.uid !== BigInt(process.getuid!())) throw new Error("Invalid log");
    const id = [stat.dev, stat.ino, stat.birthtimeNs].join("-");
    const target = NodePath.join(this.root, id + ".pin");
    if (!NodeFS.existsSync(target)) {
      NodeFS.linkSync(file, target);
      const fd = NodeFS.openSync(this.root, "r");
      try {
        NodeFS.fsyncSync(fd);
      } finally {
        NodeFS.closeSync(fd);
      }
    }
    const pinned = NodeFS.lstatSync(target, { bigint: true });
    if (!pinned.isFile() || pinned.dev !== stat.dev || pinned.ino !== stat.ino)
      throw new Error("Log identity changed");
    const stream =
      known ??
      NodeCrypto.createHash("sha256")
        .update(
          this.kind +
            "/" +
            NodePath.basename(file).replace(/\.(?:\d+|rotating(?:\.oldest)?)$/u, ""),
        )
        .digest("hex");
    return { id, stream, at: this.clock.currentTimeMillisUnsafe(), writing: false };
  }

  writer<E>(files: FileSystem.FileSystem, file: string, fail: (cause: unknown) => E) {
    return (buffer: Buffer) =>
      Effect.sync(() => this.target(file)).pipe(
        Effect.flatMap((target) =>
          files.writeFile(target, buffer, { flag: "a" }).pipe(Effect.mapError(fail)),
        ),
        Effect.ensuring(Effect.sync(() => this.finish(file))),
        Effect.as(buffer.length),
      );
  }

  private target(file: string) {
    if (!this.connection) return file;
    try {
      return this.start(file);
    } catch {
      // The append still goes to the ring. Retry the whole unsealed tail.
      const pin = this.active.get(file);
      if (pin) pin.writing = true;
      else this.restart.set(file, undefined);
      return file;
    }
  }

  private start(file: string) {
    let pin = this.active.get(file);
    if (!pin) {
      if (!NodeFS.existsSync(file)) NodeFS.closeSync(NodeFS.openSync(file, "wx", 0o600));
      pin = this.pin(file);
      this.active.set(file, pin);
      this.restart.delete(file);
    }
    const now = this.clock.currentTimeMillisUnsafe();
    if (Math.floor(pin.at / 86400000) !== Math.floor(now / 86400000)) this.seal(pin, "midnight");
    pin.writing = true;
    pin.at = now;
    return NodePath.join(this.root, pin.id + ".pin");
  }

  private finish(file: string) {
    const pin = this.active.get(file);
    if (pin) pin.writing = false;
    this.writes++;
  }

  private seal(pin: Pin, reason: string) {
    const target = NodePath.join(this.root, pin.id + ".pin");
    const identity = NodeFS.lstatSync(target, { bigint: true });
    const stat = { size: Number(identity.size), mtimeMs: Number(identity.mtimeMs) };
    if (pin.id !== [identity.dev, identity.ino, identity.birthtimeNs].join("-"))
      throw new Error("Log identity changed");
    const previous = this.db.prepare("SELECT pos,reason FROM pins WHERE id=?").get(pin.id);
    // The hard link protects the active append even when SQLite is busy.
    // Register the first offset in the same commit as its receipt.
    const lo = previous ? Number(previous.pos) : 0;
    if (!Number.isSafeInteger(lo) || stat.size < lo || !identity.isFile()) {
      this.gap("truncated");
      throw new Error("Log range unavailable");
    }
    if (
      lo === stat.size &&
      (previous?.reason === reason || (reason !== "evict" && reason !== "rotate"))
    )
      return;
    const fd = NodeFS.openSync(target, NodeFS.constants.O_RDONLY | NodeFS.constants.O_NOFOLLOW);
    try {
      NodeFS.fsyncSync(fd);
    } finally {
      NodeFS.closeSync(fd);
    }
    this.db.exec("SAVEPOINT seal");
    try {
      this.db
        .prepare(`INSERT INTO receipts(stream,generation,kind,pin,lo,hi,reason,at,mtime)
        SELECT ?,coalesce(max(generation),0)+1,?,?,?,?,?,?,? FROM receipts WHERE stream=?`)
        .run(
          pin.stream,
          this.kind,
          pin.id,
          lo,
          stat.size,
          reason,
          this.clock.currentTimeMillisUnsafe(),
          Math.floor(stat.mtimeMs),
          pin.stream,
        );
      this.db
        .prepare(`INSERT INTO pins(id,stream,pos,reason) VALUES(?,?,?,?)
        ON CONFLICT(id) DO UPDATE SET pos=excluded.pos,reason=excluded.reason`)
        .run(pin.id, pin.stream, stat.size, reason);
      this.db.exec("RELEASE seal");
    } catch (error) {
      // SQLITE_FULL can roll the transaction back itself.
      if (this.db.isTransaction) this.db.exec("ROLLBACK");
      throw error;
    }
  }

  // Refusing a receipt for a full queue frees nothing: the log already holds the bytes. It only
  // stops rotation, and a log over the limit could never be sealed again. So a late or
  // missing collector raises an alarm and never holds a log back.
  checkCollector() {
    const path = uncollectedPath(this.root, this.kind);
    try {
      const seq = this.db
        .prepare("SELECT min(seq) AS seq FROM receipts WHERE ack=0 AND kind=?")
        .get(this.kind)?.seq;
      if (seq == null || (this.oldest && this.oldest.seq !== Number(seq))) {
        NodeFS.rmSync(path, { force: true });
        this.oldest = undefined;
      }
      if (seq == null) return;
      this.oldest ??= { seq: Number(seq), minutes: 0 };
      // Counted in checks, so a sleeping machine does not use up the wait.
      if (++this.oldest.minutes < COLLECTOR_WAIT || NodeFS.existsSync(path)) return;
      NodeFS.writeFileSync(path, "", { flag: "wx", mode: 0o600 });
      return `No collector takes the sealed ${this.kind} logs. They stay on this disk until one runs. See fork-kit/log-archive/README.md.`;
    } catch {
      // A busy database or a full disk. The next minute tries again.
    }
  }

  /** Names the stream of a pin whose log name went before any receipt could hold it. */
  private latePath(pin: Pin) {
    return NodePath.join(this.root, `${pin.id}.${this.kind}.${pin.stream}.late`);
  }

  // Receipts cannot be written. The name may move on after a bounded wait, because the pin keeps
  // the bytes and the seal is tried again, also after a restart. Only a log that cannot be pinned
  // is lost to the archive.
  private release(file: string, gone: boolean) {
    const now = this.clock.currentTimeMillisUnsafe();
    const since = this.refused.get(file) ?? now;
    this.refused.set(file, since);
    if (now - since < RECEIPT_WAIT) return false;
    this.marked ||= markOutage(this.root, this.kind);
    try {
      const pin = this.pin(file);
      if (gone) NodeFS.writeFileSync(this.latePath(pin), "", { mode: 0o600 });
      this.restart.set(NodePath.join(this.root, pin.id + ".pin"), pin.stream);
    } catch {
      if (gone) this.gap("unpinned");
    }
    this.active.delete(file);
    this.restart.delete(file);
    return true;
  }

  appendSync(file: string, text: string) {
    try {
      NodeFS.appendFileSync(this.target(file), text);
    } catch (error) {
      this.gap("write");
      throw error;
    } finally {
      this.finish(file);
    }
    try {
      const pin = this.active.get(file);
      if (pin) this.seal(pin, "shutdown");
    } catch {
      // The active pin stays available for close or the next idle check.
    }
  }

  rotate(file: string) {
    if (!this.connection) return true;
    try {
      const pin = this.active.get(file) ?? this.pin(file);
      this.seal(pin, "rotate");
      this.active.delete(file);
      this.restart.delete(file);
      this.refused.delete(file);
      return true;
    } catch {
      return this.release(file, false);
    }
  }

  canRemove(file: string) {
    if (!this.connection) return true;
    try {
      if (
        /\.rotating\.json(?:\.tmp)?$/u.test(file) ||
        !NodeFS.lstatSync(file, { throwIfNoEntry: false })?.isFile()
      )
        return true;
      this.seal(this.pin(file), "evict");
      this.restart.delete(file);
      this.active.delete(file);
      this.refused.delete(file);
      return true;
    } catch {
      return this.release(file, true);
    }
  }

  tick(now = this.clock.currentTimeMillisUnsafe()) {
    if (!this.connection) return;
    try {
      for (const [file, pin] of this.active) {
        if (!pin.writing && (now - pin.at >= minute || day(pin.at) !== day(now))) {
          this.seal(pin, "idle");
          this.active.delete(file);
        }
      }
      this.heartbeat(true);
    } catch (cause) {
      if (!busy(cause)) this.marked ||= markOutage(this.root, this.kind);
    }
  }

  afterDrain(drain: Effect.Effect<void>) {
    return Effect.cached(drain.pipe(Effect.ensuring(Effect.sync(() => this.close()))));
  }

  close() {
    if (!this.connection) return;
    try {
      for (const pin of this.active.values()) {
        try {
          this.seal(pin, "shutdown");
        } catch {
          this.marked ||= markOutage(this.root, this.kind);
        }
      }
      this.heartbeat(false);
    } catch {
      this.marked ||= markOutage(this.root, this.kind);
    }
    this.disconnect();
  }

  private disconnect() {
    const db = this.connection;
    this.connection = undefined;
    try {
      db?.close();
    } catch {
      // Never let an optional archive interrupt the server's finalizers.
    }
  }
}
