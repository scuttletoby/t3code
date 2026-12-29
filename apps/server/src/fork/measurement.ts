// oxlint-disable effecttsgo/node-builtin-import, effecttsgo/global-date -- synchronous companion to the two rotating file sinks.
import * as NodeCrypto from "node:crypto";
import * as NodeFS from "node:fs";
import * as NodePath from "node:path";

/** One small, immutable segment per observation. Publish by rename so a reader can
 * acknowledge it without racing the next append. Only enabled by the local collector. */
export function measurementWriter(log: string, source: "slots" | "stalls") {
  const folder = NodePath.join(NodePath.dirname(log), ".measurements");
  const gen = NodeCrypto.randomUUID().replaceAll("-", "");
  let seq = 0;
  return (data: Record<string, string | number | boolean | null | undefined>) => {
    if (!NodeFS.existsSync(folder)) return;
    seq++;
    const file = NodePath.join(folder, `${source}.${gen}.${seq}`);
    const row = { v: 1, gen, seq, first: seq, time: Math.floor(Date.now() / 1000), data };
    try {
      const mode = NodeFS.lstatSync(folder);
      if (!mode.isDirectory() || (mode.mode & 0o077) !== 0 || mode.uid !== process.getuid?.()) {
        return;
      }
      NodeFS.writeFileSync(`${file}.tmp`, `${JSON.stringify(row)}\n`, { flag: "wx", mode: 0o600 });
      NodeFS.renameSync(`${file}.tmp`, `${file}.ready`);
    } catch {
      try {
        NodeFS.rmSync(`${file}.tmp`, { force: true });
      } catch {
        // Ignore cleanup failure when the disk is full or read-only.
      }
      // Preserve the gap in the sequence. A broken outbox must never disable the original log.
      process.emitWarning(`Missed ${source} measurement`);
    }
  };
}
