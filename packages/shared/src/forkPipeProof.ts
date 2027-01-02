// oxlint-disable effecttsgo/node-builtin-import -- Wraps the Node sockets of T3's local pipes, before any service runs.
/**
 * Fork: T3's local pipes and sockets prove a key before the caller sends anything. Another account
 * on the computer can take a Windows pipe's name while T3 is not running; it cannot know the key,
 * which is a file in T3's own folder or an argument T3 hands to its own helper.
 */
import * as NodeCrypto from "node:crypto";
import * as NodeFSP from "node:fs/promises";
import type * as NodeNet from "node:net";
import * as NodePath from "node:path";

const HELLO = "t3-prove ";
const PROOF = "t3-proof ";
const MAX_LINE_BYTES = 256;
type Emit = (event: string | symbol, ...args: unknown[]) => boolean;
const KEY = /^[a-f0-9]{64}$/u;
const KEY_FILE = "pipe-key";

export const newPipeKey = () => NodeCrypto.randomBytes(32).toString("hex");

const proofOf = (key: string, nonce: string) =>
  NodeCrypto.createHmac("sha256", key).update(`t3-local-pipe:${nonce}`).digest("hex");

const sameText = (left: string, right: string) => {
  const [a, b] = [Buffer.from(left), Buffer.from(right)];
  return a.length === b.length && NodeCrypto.timingSafeEqual(a, b);
};

/**
 * The listener's half: answers a caller's question before the listener's own code sees any data.
 * A caller that asks nothing is served as before: the question protects the caller, not T3.
 */
export const answerPipeProof = (socket: NodeNet.Socket, key: string): void => {
  const emit = socket.emit.bind(socket) as Emit;
  const held: Array<unknown> = [];
  let settled = false;
  const refuse = () => {
    socket.destroy();
    return true;
  };
  socket.emit = (event: string | symbol, ...args: unknown[]) => {
    if (settled || socket.destroyed || event !== "data") return emit(event, ...args);
    held.push(args[0]);
    const received = held.map(String).join("");
    const end = received.indexOf("\n");
    if (!received.startsWith(HELLO.slice(0, received.length))) {
      settled = true;
      return held.map((chunk) => emit("data", chunk)).some(Boolean);
    }
    if (end === -1) return received.length > MAX_LINE_BYTES ? refuse() : true;
    // The caller waits for the answer, so nothing may follow its question yet.
    if (end !== received.length - 1) return refuse();
    settled = true;
    return socket.write(`${PROOF}${proofOf(key, received.slice(HELLO.length, end))}\n`);
  };
};

const NOT_PROVEN =
  "The other end of this local connection is not this T3 Code. Nothing was sent to it.";

/** Says on stderr why a helper stopped, when it is this. Its stdout is for its result only. */
export const sayPipeNotProven = (error: Error): void => {
  if (error.message === NOT_PROVEN) process.stderr.write(`${error.message}\n`);
};

/**
 * The caller's half: `connect` reaches the caller's own listeners only once the other end has
 * proved the key, so what they send on `connect` waits for it. A wrong or missing proof destroys
 * the socket with an error, and nothing but the random question was sent.
 */
export const requirePipeProof = (socket: NodeNet.Socket, key: string): void => {
  const emit = socket.emit.bind(socket) as Emit;
  const nonce = NodeCrypto.randomBytes(32).toString("hex");
  let received = "";
  let proven = false;
  const refuse = () => {
    socket.destroy(new Error(NOT_PROVEN));
    return true;
  };
  const check = (chunk: unknown) => {
    received += String(chunk);
    const end = received.indexOf("\n");
    if (end === -1) return received.length > MAX_LINE_BYTES ? refuse() : true;
    if (!sameText(received, `${PROOF}${proofOf(key, nonce)}\n`)) return refuse();
    proven = true;
    return emit("connect");
  };
  // Node starts to read on `connect` when asked before it, so reading begins only after that.
  socket.pause();
  socket.emit = (event: string | symbol, ...args: unknown[]) => {
    if (proven || socket.destroyed) return emit(event, ...args);
    if (event === "connect") return socket.resume().write(`${HELLO}${nonce}\n`);
    if (event === "end") return refuse();
    return event === "data" ? check(args[0]) : emit(event, ...args);
  };
};

/** The key in T3's state folder, or undefined when the app has never made one there. */
export const readPipeKey = async (
  stateDir: string,
  userId: number | undefined,
): Promise<string | undefined> => {
  const file = NodePath.join(stateDir, KEY_FILE);
  const stat = await NodeFSP.lstat(file).catch((error: NodeJS.ErrnoException) => {
    if (error.code === "ENOENT") return undefined;
    throw error;
  });
  if (stat === undefined) return undefined;
  // Windows has no user id or mode here: there the key is as private as T3's own folder.
  const ours = userId === undefined || (stat.uid === userId && (stat.mode & 0o077) === 0);
  const key = stat.isFile() && ours ? await NodeFSP.readFile(file, "utf8") : "";
  if (!KEY.test(key)) {
    throw new Error(`${file} is damaged or not private to this user. Delete it, then restart T3.`);
  }
  return key;
};

/** {@link readPipeKey}, made once. A half-written key is never seen: it is linked in whole. */
const ensurePipeKey = async (stateDir: string, userId: number | undefined): Promise<string> => {
  const known = await readPipeKey(stateDir, userId);
  if (known !== undefined) return known;
  await NodeFSP.mkdir(stateDir, { recursive: true });
  const staging = NodePath.join(stateDir, `${KEY_FILE}.${NodeCrypto.randomUUID()}.tmp`);
  const key = newPipeKey();
  await NodeFSP.writeFile(staging, key, { mode: 0o600, flag: "wx" });
  try {
    await NodeFSP.link(staging, NodePath.join(stateDir, KEY_FILE));
    return key;
  } catch (error) {
    if (!(error instanceof Error && "code" in error && error.code === "EEXIST")) throw error;
    // Another app on this folder made it first.
    return (await readPipeKey(stateDir, userId)) ?? key;
  } finally {
    await NodeFSP.unlink(staging);
  }
};

/** The desktop app's key. Without one (an unwritable folder) the app serves as before, and says so. */
export const appPipeKey = (input: {
  readonly stateDir?: string;
  readonly userId: number | undefined;
  readonly onReclaimError: (error: unknown) => void;
}): Promise<string | undefined> =>
  input.stateDir === undefined
    ? Promise.resolve(undefined)
    : ensurePipeKey(input.stateDir, input.userId).catch((error: unknown) => {
        input.onReclaimError(error);
        return undefined;
      });
