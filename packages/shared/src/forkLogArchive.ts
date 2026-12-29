// oxlint-disable effecttsgo/node-builtin-import -- writer-side inode pins and short, synchronous SQLite transactions
import * as NodeFS from "node:fs";
import * as NodePath from "node:path";
import type * as NodeSqlite from "node:sqlite";
import * as NodeCrypto from "node:crypto";
import * as Effect from "effect/Effect";
import * as Clock from "effect/Clock";
import * as DateTime from "effect/DateTime";
import type * as FileSystem from "effect/FileSystem";

type Kind = "provider" | "trace";
type Pin = { id: string; stream: string; at: number; writing: boolean };
const minute = 60_000;
const day = (ms: number) => DateTime.formatIsoDateUtc(DateTime.makeUnsafe(ms));
const schema = `
CREATE TABLE IF NOT EXISTS pins(id TEXT PRIMARY KEY, stream TEXT, pos INTEGER DEFAULT 0, reason TEXT);
CREATE TABLE IF NOT EXISTS receipts(
 seq INTEGER PRIMARY KEY, stream TEXT, generation INTEGER, kind TEXT, pin TEXT,
 lo INTEGER, hi INTEGER, reason TEXT, at INTEGER, mtime INTEGER, ack INTEGER DEFAULT 0, published TEXT,
 UNIQUE(stream,generation));
CREATE INDEX IF NOT EXISTS waiting ON receipts(pin) WHERE ack=0;
CREATE TABLE IF NOT EXISTS days(kind TEXT, day TEXT, first INTEGER, last INTEGER, writes INTEGER, PRIMARY KEY(kind,day));
CREATE TABLE IF NOT EXISTS beats(kind TEXT PRIMARY KEY, at INTEGER, running INTEGER);
CREATE TABLE IF NOT EXISTS gaps(kind TEXT, since INTEGER, until INTEGER, reason TEXT);
PRAGMA user_version=1;`;

export const openLogArchive = (file: string, kind: Kind) =>
  Clock.clockWith((clock) => Effect.promise(() => open(file, kind, clock)));

async function open(file: string, kind: Kind, clock: Clock.Clock) {
  const dir = NodePath.dirname(file);
  const root = NodePath.join(kind === "provider" ? NodePath.dirname(dir) : dir, ".archive-v1");
  // Only hosts with a local collector opt in. Refuse an unsafe marker.
  const info = NodeFS.lstatSync(root, { throwIfNoEntry: false });
  if (!info) return undefined;
  if (!info.isDirectory() || info.uid !== process.getuid?.() || info.mode & 0o077) {
    throw new Error("Unsafe log archive directory");
  }
  const { DatabaseSync } = await import("node:sqlite");
  const db = new DatabaseSync(NodePath.join(root, "producer.sqlite"), { timeout: 1000 });
  try {
    const version = db.prepare("PRAGMA user_version").get()?.user_version;
    if (version !== 0 && version !== 1) throw new Error("Unknown log receipt schema");
    db.exec("PRAGMA journal_mode=WAL; PRAGMA synchronous=FULL;");
    if (!version) db.exec(schema);
    return new LogArchive(root, dir, file, kind, db, clock);
  } catch (error) {
    db.close();
    throw error;
  }
}

export class LogArchive {
  private readonly active = new Map<string, Pin>();
  private readonly clock: Clock.Clock;
  readonly pulse = Effect.sleep(minute).pipe(
    Effect.andThen(Effect.sync(() => this.tick())),
    Effect.forever,
    Effect.interruptible,
    Effect.withTracerEnabled(false),
  );
  private writes = 0;
  private readonly dropped = new Map<string, number>();
  private readonly root: string;
  private readonly kind: Kind;
  private readonly db: NodeSqlite.DatabaseSync;

  constructor(
    root: string,
    dir: string,
    file: string,
    kind: Kind,
    db: NodeSqlite.DatabaseSync,
    clock: Clock.Clock,
  ) {
    this.clock = clock;
    this.root = root;
    this.db = db;
    this.kind = kind;
    this.beat(true, true);
    // Catch old idle bases and interrupted rotations before the first retention sweep.
    db.exec("BEGIN IMMEDIATE");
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
      const name = NodePath.join(dir, entry.name);
      const pin = this.pin(name);
      try {
        this.seal(pin, "restart");
      } catch {
        this.gap("restart");
        this.active.set(name, pin);
      }
    }
    db.exec("COMMIT");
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
    this.writes = 0;
    this.db
      .prepare("INSERT OR REPLACE INTO beats VALUES(?,?,?)")
      .run(this.kind, now, Number(running));
  }

  gap(reason: string) {
    const now = this.clock.currentTimeMillisUnsafe();
    if (now - (this.dropped.get(reason) ?? -minute) < minute) return;
    this.db.prepare("INSERT INTO gaps VALUES(?,?,?,?)").run(this.kind, now, now, reason);
    this.dropped.set(reason, now);
  }

  // The writer pins the inode once, before appending. The collector never follows
  // a rotating name. A receipt covers a frozen prefix range, even after idle resume.
  private pin(file: string): Pin {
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
    const stream = NodeCrypto.createHash("sha256")
      .update(
        this.kind + "/" + NodePath.basename(file).replace(/\.(?:\d+|rotating(?:\.oldest)?)$/u, ""),
      )
      .digest("hex");
    this.db.prepare("INSERT OR IGNORE INTO pins(id,stream) VALUES(?,?)").run(id, stream);
    return { id, stream, at: this.clock.currentTimeMillisUnsafe(), writing: false };
  }

  writer<E>(files: FileSystem.FileSystem, file: string, fail: (cause: unknown) => E) {
    return (buffer: Buffer) =>
      Effect.try({ try: () => this.start(file), catch: fail }).pipe(
        Effect.flatMap((target) =>
          files.writeFile(target, buffer, { flag: "a" }).pipe(Effect.mapError(fail)),
        ),
        Effect.ensuring(Effect.sync(() => this.finish(file))),
        Effect.as(buffer.length),
      );
  }

  private start(file: string) {
    let pin = this.active.get(file);
    if (!pin) {
      this.capacity(0);
      if (!NodeFS.existsSync(file)) NodeFS.closeSync(NodeFS.openSync(file, "wx", 0o600));
      pin = this.pin(file);
      this.active.set(file, pin);
    }
    const now = this.clock.currentTimeMillisUnsafe();
    if (Math.floor(pin.at / 86400000) !== Math.floor(now / 86400000)) this.seal(pin, "midnight");
    pin.writing = true;
    pin.at = now;
    return NodePath.join(this.root, pin.id + ".pin");
  }

  private finish(file: string) {
    const pin = this.active.get(file);
    if (pin) {
      pin.writing = false;
      this.writes++;
    }
  }

  private seal(pin: Pin, reason: string) {
    const target = NodePath.join(this.root, pin.id + ".pin");
    const identity = NodeFS.lstatSync(target, { bigint: true });
    const stat = { size: Number(identity.size), mtimeMs: Number(identity.mtimeMs) };
    if (pin.id !== [identity.dev, identity.ino, identity.birthtimeNs].join("-"))
      throw new Error("Log identity changed");
    const previous = this.db.prepare("SELECT pos,reason FROM pins WHERE id=?").get(pin.id);
    const lo = Number(previous?.pos);
    if (!Number.isSafeInteger(lo) || stat.size < lo || !identity.isFile()) {
      this.gap("truncated");
      throw new Error("Log range unavailable");
    }
    if (
      lo === stat.size &&
      (previous?.reason === reason || (reason !== "evict" && reason !== "rotate"))
    )
      return;
    this.capacity(stat.size - lo);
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
      this.db.prepare("UPDATE pins SET pos=?,reason=? WHERE id=?").run(stat.size, reason, pin.id);
      this.db.exec("RELEASE seal");
    } catch (error) {
      this.db.exec("ROLLBACK TO seal; RELEASE seal");
      throw error;
    }
  }

  private capacity(bytes: number) {
    const disk = NodeFS.statfsSync(this.root);
    const pending = this.db
      .prepare("SELECT count(*) AS n,coalesce(sum(hi-lo),0) AS bytes FROM receipts WHERE ack=0")
      .get()!;
    if (
      disk.bavail * disk.bsize < 8 * 2 ** 30 ||
      Number(pending.n) >= 4096 ||
      Number(pending.bytes) + bytes > 2 ** 31
    ) {
      this.gap("pressure");
      throw new Error("Log archive backpressure");
    }
  }

  appendSync(file: string, text: string) {
    try {
      NodeFS.appendFileSync(this.start(file), text);
    } catch (error) {
      this.gap("write");
      throw error;
    } finally {
      this.finish(file);
    }
    const pin = this.active.get(file);
    if (pin) this.seal(pin, "shutdown");
  }

  rotate(file: string) {
    const pin = this.active.get(file) ?? this.pin(file);
    this.seal(pin, "rotate");
    this.active.delete(file);
  }

  canRemoveParked(file: string) {
    try {
      this.evict(file);
      return true;
    } catch {
      this.gap("eviction");
      return false;
    }
  }

  evict(file: string) {
    if (
      /\.rotating\.json(?:\.tmp)?$/u.test(file) ||
      !NodeFS.lstatSync(file, { throwIfNoEntry: false })?.isFile()
    )
      return;
    this.seal(this.pin(file), "evict");
    this.active.delete(file);
  }

  tick(now = this.clock.currentTimeMillisUnsafe()) {
    try {
      for (const [file, pin] of this.active) {
        if (!pin.writing && (now - pin.at >= minute || day(pin.at) !== day(now))) {
          this.seal(pin, "idle");
          this.active.delete(file);
        }
      }
      this.beat(true);
    } catch {
      // The heartbeat must go stale if even a gap cannot be committed.
    }
  }

  afterDrain(drain: Effect.Effect<void>) {
    return Effect.cached(drain.pipe(Effect.ensuring(Effect.sync(() => this.close()))));
  }

  close() {
    try {
      for (const pin of this.active.values()) {
        try {
          this.seal(pin, "shutdown");
        } catch {
          this.gap("shutdown");
        }
      }
      this.beat(false);
    } finally {
      this.db.close();
    }
  }
}
