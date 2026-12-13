// oxlint-disable effecttsgo/node-builtin-import -- the adapter test makes real links, hard links and a pipe in a temporary folder.
import * as NodeChildProcess from "node:child_process";
import * as NodeFSP from "node:fs/promises";
import * as NodeOS from "node:os";
import * as NodePath from "node:path";

import * as HostProcess from "@t3tools/shared/HostProcess";
import { describe, expect, it } from "vite-plus/test";

import { type EntryKind, nodeHostPathFs, resolveHostPath } from "./hostPath.ts";
import type { HostPathKeys, HostReadContext, HostReadPolicy } from "./hostPolicy.ts";
import {
  HOST_LIST_MAX_ENTRIES,
  HOST_READ_MAX_BYTES,
  hostName,
  hostRead,
  type HostReadFs,
  type HostReadHandle,
  makeNodeHostReadFs,
} from "./hostRead.ts";

// A fake Linux file system without links (links are what the real adapter test covers): every path is its own real
// path. A file is its content, or a size for big ones; `links` is its hard link count.
interface FakeFile {
  readonly kind?: "file" | "other";
  readonly content?: string;
  /** Raw bytes, for content that is not text. */
  readonly bytes?: Uint8Array;
  readonly size?: number;
  readonly links?: number;
}
interface FakeOptions {
  /** What `finalPath` says for a path that was opened (a link swapped in after the check); `null`: cannot say. */
  readonly finalPaths?: Record<string, string | null>;
  /** The open fails with this code for a path (a link at the last part is ELOOP). */
  readonly openErrors?: Record<string, string>;
  /** Paths that are a link by the time they are opened (the handle is the link itself). */
  readonly linksNow?: ReadonlyArray<string>;
}

const fakeFs = (
  dirs: ReadonlyArray<string>,
  files: Record<string, FakeFile>,
  options: FakeOptions = {},
) => {
  const allDirs = new Set(["/"]);
  for (const dir of [...dirs, ...Object.keys(files).map((f) => f.slice(0, f.lastIndexOf("/")))]) {
    const names = dir.split("/").filter(Boolean);
    for (let i = 1; i <= names.length; i++) allDirs.add(`/${names.slice(0, i).join("/")}`);
  }
  const kindOf = (path: string): EntryKind =>
    allDirs.has(path) ? "dir" : files[path] ? (files[path].kind ?? "file") : "missing";
  const counts = { opened: [] as string[], closed: 0, reads: [] as Array<[number, number]> };
  const enoent = () => Promise.reject(Object.assign(new Error("x"), { code: "ENOENT" }));
  const fs: HostReadFs = {
    kind: async (path) => kindOf(path),
    readLink: enoent,
    longName: async () => undefined,
    realPath: async (path) => (kindOf(path) === "missing" ? enoent() : path),
    confirmsHandles: true,
    open: async (real) => {
      counts.opened.push(real);
      const code = options.openErrors?.[real];
      if (code !== undefined) throw Object.assign(new Error(code), { code });
      const kind = options.linksNow?.includes(real) ? "link" : kindOf(real);
      if (kind === "missing") throw Object.assign(new Error("x"), { code: "ENOENT" });
      const file = files[real];
      const bytes = file?.bytes ?? new TextEncoder().encode(file?.content ?? "");
      const size = file?.size ?? bytes.length;
      const handle: HostReadHandle = {
        finalPath: async () => {
          const final = options.finalPaths?.[real];
          return final === null ? undefined : (final ?? real);
        },
        stat: async () => ({
          kind,
          links: file?.links ?? 1,
          size,
          modifiedMs: 1_700_000_000_000,
          changedMs: 1_700_000_000_000,
        }),
        read: async (position, length) => {
          counts.reads.push([position, length]);
          if (file?.content === undefined && file?.bytes === undefined)
            return new Uint8Array(Math.min(length, size - position));
          return bytes.subarray(position, position + length);
        },
        list: async function* () {
          const prefix = real === "/" ? "/" : `${real}/`;
          const children = new Set<string>();
          for (const path of [...allDirs, ...Object.keys(files)]) {
            if (path.startsWith(prefix) && path !== real) {
              children.add(path.slice(prefix.length).split("/")[0]!);
            }
          }
          for (const name of children) yield { name, kind: kindOf(prefix + name) };
        },
        close: async () => {
          counts.closed++;
        },
      };
      return handle;
    },
  };
  return { fs, counts };
};

const HOME: HostPathKeys = { compareKey: "/home/me", secretKey: "/home/me" };
const context: HostReadContext = { platform: "linux", home: HOME };
const NO_POLICY: HostReadPolicy = { reach: [], granted: [], extraSecretPatterns: [] };

const TREE = {
  dirs: ["/home/me/docs/empty", "/home/me/.config/app"],
  files: {
    "/home/me/docs/notes.txt": { content: "hello host tools" },
    "/home/me/docs/.env": { content: "TOKEN=x" },
    "/home/me/docs/linked.txt": { content: "two names", links: 2 },
    "/home/me/docs/fifo": { kind: "other" as const },
    "/home/me/docs/big.bin": { size: HOST_READ_MAX_BYTES * 2 + 5 },
    "/home/me/.config/app/settings.json": { content: "{}" },
    "/home/me/.ssh/id_ed25519": { content: "KEY" },
  } satisfies Record<string, FakeFile>,
};

const setup = (options: FakeOptions = {}, policy: HostReadPolicy = NO_POLICY) => {
  const { fs, counts } = fakeFs(TREE.dirs, TREE.files, options);
  return { counts, options: { fs, policy, context } };
};

describe("hostRead: reads", () => {
  it("reads a file in an open area and closes the handle", async () => {
    const { counts, options } = setup();
    const got = await hostRead({ op: "read", path: "/home/me/docs/notes.txt" }, options);
    expect(got).toMatchObject({
      ok: true,
      op: "read",
      real: "/home/me/docs/notes.txt",
      size: 16,
      offset: 0,
      truncated: false,
    });
    expect(got.ok && got.op === "read" && new TextDecoder().decode(got.bytes)).toBe(
      "hello host tools",
    );
    expect(counts.opened).toEqual(["/home/me/docs/notes.txt"]);
    expect(counts.closed).toBe(1);
  });

  it("reads at most 1 MB per call and pages on with an offset", async () => {
    const { counts, options } = setup();
    const path = "/home/me/docs/big.bin";
    const first = await hostRead({ op: "read", path }, options);
    expect(first).toMatchObject({ ok: true, offset: 0, truncated: true });
    expect(first.ok && first.op === "read" && first.bytes.length).toBe(HOST_READ_MAX_BYTES);
    const last = await hostRead({ op: "read", path, offset: HOST_READ_MAX_BYTES * 2 }, options);
    expect(last).toMatchObject({ ok: true, truncated: false });
    expect(last.ok && last.op === "read" && last.bytes.length).toBe(5);
    const past = await hostRead({ op: "read", path, offset: HOST_READ_MAX_BYTES * 3 }, options);
    expect(past).toMatchObject({ ok: true, truncated: false });
    expect(past.ok && past.op === "read" && past.bytes.length).toBe(0);
    expect(counts.reads).toEqual([
      [0, HOST_READ_MAX_BYTES],
      [HOST_READ_MAX_BYTES * 2, 5],
    ]);
  });

  it("refuses a bad offset or op before touching the file system", async () => {
    const { counts, options } = setup();
    for (const offset of [-1, 1.5, Number.NaN]) {
      expect(
        await hostRead({ op: "read", path: "/home/me/docs/notes.txt", offset }, options),
      ).toMatchObject({ ok: false, kind: "path", reason: expect.stringContaining("offset") });
    }
    expect(
      await hostRead({ op: "write", path: "/home/me/docs/notes.txt" } as never, options),
    ).toMatchObject({ ok: false, kind: "path", reason: expect.stringContaining('"write"') });
    expect(await hostRead({ op: "read", path: 5 } as never, options)).toMatchObject({
      ok: false,
      kind: "path",
    });
    expect(counts.opened).toEqual([]);
  });

  it("never opens a secret, and asks before the profile's config areas", async () => {
    const { counts, options } = setup();
    expect(await hostRead({ op: "read", path: "/home/me/docs/.env" }, options)).toMatchObject({
      ok: false,
      kind: "secret",
      pattern: ".env",
    });
    expect(await hostRead({ op: "stat", path: "/home/me/.ssh/id_ed25519" }, options)).toMatchObject(
      { ok: false, kind: "secret" },
    );
    expect(await hostRead({ op: "list", path: "/home/me/.ssh" }, options)).toMatchObject({
      ok: false,
      kind: "secret",
    });
    expect(
      await hostRead({ op: "read", path: "/home/me/.config/app/settings.json" }, options),
    ).toMatchObject({ ok: false, kind: "ask", area: "profile-config" });
    expect(counts.opened).toEqual([]);
  });

  it("reads an ask area once the owner granted it", async () => {
    const { options } = setup({}, { ...NO_POLICY, granted: ["/home/me/.config/app"] });
    expect(
      await hostRead({ op: "read", path: "/home/me/.config/app/settings.json" }, options),
    ).toMatchObject({ ok: true, op: "read", size: 2 });
  });

  it("refuses a malformed policy for every read (fail closed)", async () => {
    const { counts, options } = setup({}, { ...NO_POLICY, extraSecretPatterns: ["../x"] });
    expect(await hostRead({ op: "read", path: "/home/me/docs/notes.txt" }, options)).toMatchObject({
      ok: false,
      kind: "policy",
    });
    expect(counts.opened).toEqual([]);
  });

  it("says when nothing is there, and refuses what the path layer refuses", async () => {
    const { counts, options } = setup();
    expect(await hostRead({ op: "read", path: "/home/me/docs/gone.txt" }, options)).toMatchObject({
      ok: false,
      kind: "missing",
    });
    expect(await hostRead({ op: "read", path: "docs/notes.txt" }, options)).toMatchObject({
      ok: false,
      kind: "path",
      reason: expect.stringContaining("relative path"),
    });
    expect(await hostRead({ op: "read", path: "/home/me/docs/fifo" }, options)).toMatchObject({
      ok: false,
      kind: "path",
      reason: expect.stringContaining("device, pipe or socket"),
    });
    expect(counts.opened).toEqual([]);
  });

  it("gives the same refusal below a secret folder whatever exists there (no existence leak)", async () => {
    const { counts, options } = setup();
    const { "/home/me/.ssh/id_ed25519": _key, ...rest } = TREE.files;
    const without = fakeFs([...TREE.dirs, "/home/me/.ssh"], rest);
    const absent = { ...options, fs: without.fs };
    for (const path of [
      "/home/me/.ssh/id_ed25519/x",
      "/home/me/.ssh/id_ed25519/..",
      "/home/me/.ssh/id_ed25519/../../docs/notes.txt",
    ]) {
      for (const op of ["read", "stat", "list"] as const) {
        const there = await hostRead({ op, path }, options);
        expect(there).toMatchObject({ ok: false, kind: "secret" });
        expect(await hostRead({ op, path }, absent)).toEqual(there);
      }
    }
    // Another name in the same folder, also refused as a secret (the pattern is the name's own).
    expect(await hostRead({ op: "stat", path: "/home/me/.ssh/nothere/x" }, options)).toMatchObject({
      ok: false,
      kind: "secret",
    });
    expect([...counts.opened, ...without.counts.opened]).toEqual([]);
  });

  it("returns the file's size and modified time with each page", async () => {
    const { options } = setup();
    expect(await hostRead({ op: "read", path: "/home/me/docs/notes.txt" }, options)).toMatchObject({
      ok: true,
      size: 16,
      modifiedMs: 1_700_000_000_000,
    });
  });

  it("reads a relative path from the base folder", async () => {
    const { options } = setup();
    expect(
      await hostRead({ op: "read", path: "docs/notes.txt" }, { ...options, base: "/home/me" }),
    ).toMatchObject({ ok: true, real: "/home/me/docs/notes.txt" });
  });
});

describe("hostRead: what was opened is what was checked", () => {
  it("refuses a link swapped in at the last part after the check (the no-follow open)", async () => {
    const path = "/home/me/docs/notes.txt";
    const { options } = setup({ openErrors: { [path]: "ELOOP" } });
    expect(await hostRead({ op: "read", path }, options)).toMatchObject({
      ok: false,
      kind: "changed",
      reason: expect.stringContaining("became a link"),
    });
  });

  it("refuses a handle whose final path is another place (a folder above swapped for a link)", async () => {
    const path = "/home/me/docs/notes.txt";
    for (const final of ["/home/me/.ssh/id_ed25519", "/home/me/docs/linked.txt", "/home/me/x"]) {
      const { counts, options } = setup({ finalPaths: { [path]: final } });
      expect(await hostRead({ op: "read", path }, options)).toMatchObject({
        ok: false,
        kind: "changed",
        reason: expect.stringContaining("another place"),
      });
      expect(counts.reads).toEqual([]);
      expect(counts.closed).toBe(1);
    }
  });

  it("refuses when the computer cannot say what it opened (fail closed)", async () => {
    const path = "/home/me/docs/notes.txt";
    const { counts, options } = setup({ finalPaths: { [path]: null } });
    expect(await hostRead({ op: "read", path }, options)).toMatchObject({
      ok: false,
      kind: "unsupported",
      reason: expect.stringContaining("cannot confirm"),
    });
    expect(counts.reads).toEqual([]);
  });

  it("refuses a file with more than one name (a hard link), for a read and a stat", async () => {
    const { counts, options } = setup();
    const path = "/home/me/docs/linked.txt";
    for (const op of ["read", "stat"] as const) {
      expect(await hostRead({ op, path }, options)).toMatchObject({
        ok: false,
        kind: "hard-link",
        reason: expect.stringContaining("2 names"),
      });
    }
    expect(counts.reads).toEqual([]);
  });

  it("refuses to read a folder and to list a file", async () => {
    const { options } = setup();
    expect(await hostRead({ op: "read", path: "/home/me/docs" }, options)).toMatchObject({
      ok: false,
      kind: "not-file",
    });
    expect(await hostRead({ op: "list", path: "/home/me/docs/notes.txt" }, options)).toMatchObject({
      ok: false,
      kind: "not-dir",
    });
  });

  it("closes the handle when a read fails", async () => {
    const path = "/home/me/docs/notes.txt";
    const { fs, counts } = fakeFs(TREE.dirs, TREE.files);
    const failing: HostReadFs = {
      ...fs,
      open: async (real) => ({
        ...(await fs.open(real)),
        read: () => Promise.reject(Object.assign(new Error("x"), { code: "EIO" })),
      }),
    };
    expect(
      await hostRead({ op: "read", path }, { fs: failing, policy: NO_POLICY, context }),
    ).toMatchObject({ ok: false, kind: "io", reason: expect.stringContaining("(EIO)") });
    expect(counts.closed).toBe(1);
  });
});

describe("hostRead: stat and list", () => {
  it("stats a file and a folder", async () => {
    const { options } = setup();
    expect(await hostRead({ op: "stat", path: "/home/me/docs/notes.txt" }, options)).toEqual({
      ok: true,
      op: "stat",
      real: "/home/me/docs/notes.txt",
      kind: "file",
      size: 16,
      modifiedMs: 1_700_000_000_000,
    });
    expect(await hostRead({ op: "stat", path: "/home/me/docs" }, options)).toMatchObject({
      ok: true,
      kind: "dir",
    });
  });

  it("lists a folder sorted by name, a secret as its name and `secret` only", async () => {
    const { options } = setup();
    expect(await hostRead({ op: "list", path: "/home/me/docs" }, options)).toEqual({
      ok: true,
      op: "list",
      real: "/home/me/docs",
      entries: [
        { name: ".env", secret: true },
        { name: "big.bin", kind: "file" },
        { name: "empty", kind: "dir" },
        { name: "fifo", kind: "other" },
        { name: "linked.txt", kind: "file" },
        { name: "notes.txt", kind: "file" },
      ],
      total: 6,
    });
    // The home: `.ssh` is a secret folder; `.config` is an ask area, listed by name (it is opened only after the ask).
    const home = await hostRead({ op: "list", path: "/home/me" }, options);
    expect(home.ok && home.op === "list" && home.entries).toEqual([
      { name: ".config", kind: "dir" },
      { name: ".ssh", secret: true },
      { name: "docs", kind: "dir" },
    ]);
  });

  it("hides the policy's own secret patterns in a listing too", async () => {
    const { options } = setup({}, { ...NO_POLICY, extraSecretPatterns: ["notes.txt"] });
    const got = await hostRead({ op: "list", path: "/home/me/docs" }, options);
    expect(got.ok && got.op === "list" && got.entries).toContainEqual({
      name: "notes.txt",
      secret: true,
    });
  });

  it("lists the volume root with root keys", async () => {
    const { options } = setup();
    const got = await hostRead({ op: "list", path: "/" }, options);
    expect(got.ok && got.op === "list" && got.entries).toEqual([{ name: "home", kind: "dir" }]);
  });

  it("cuts a listing at 2,000 entries and says how many there are", async () => {
    const files: Record<string, FakeFile> = {};
    for (let i = 0; i < HOST_LIST_MAX_ENTRIES + 7; i++) {
      files[`/home/me/many/f${String(i).padStart(5, "0")}`] = { content: "" };
    }
    const { fs } = fakeFs([], files);
    const got = await hostRead(
      { op: "list", path: "/home/me/many" },
      { fs, policy: NO_POLICY, context },
    );
    expect(got).toMatchObject({ ok: true, total: HOST_LIST_MAX_ENTRIES + 7 });
    const entries = got.ok && got.op === "list" ? got.entries : [];
    expect(entries).toHaveLength(HOST_LIST_MAX_ENTRIES);
    expect(entries[0]).toEqual({ name: "f00000", kind: "file" });
  });
});

describe.skipIf(HostProcess.Platform.defaultValue() !== "linux")(
  "hostRead: the real Linux adapter",
  () => {
    const withTemp = async (body: (dir: string) => Promise<void>) => {
      const dir = await NodeFSP.realpath(
        await NodeFSP.mkdtemp(NodePath.join(NodeOS.tmpdir(), "host-read-")),
      );
      try {
        await body(dir);
      } finally {
        await NodeFSP.rm(dir, { recursive: true, force: true });
      }
    };
    const realFs = makeNodeHostReadFs(
      nodeHostPathFs,
      "linux",
      HostProcess.Architecture.defaultValue(),
    );

    it("reads, lists and refuses links, hard links and pipes on a real file system", async () => {
      await withTemp(async (dir) => {
        await NodeFSP.mkdir(NodePath.join(dir, "docs"));
        await NodeFSP.mkdir(NodePath.join(dir, "keys"));
        await NodeFSP.writeFile(NodePath.join(dir, "docs", "notes.txt"), "real bytes");
        await NodeFSP.writeFile(NodePath.join(dir, "docs", ".env"), "TOKEN=x");
        await NodeFSP.writeFile(NodePath.join(dir, "keys", "id_rsa"), "KEY");
        await NodeFSP.symlink(NodePath.join(dir, "keys"), NodePath.join(dir, "keylink"));
        await NodeFSP.link(
          NodePath.join(dir, "keys", "id_rsa"),
          NodePath.join(dir, "docs", "copy.txt"),
        );
        const home = await resolveHostPath(dir, { platform: "linux", fs: nodeHostPathFs });
        if (!home.ok) throw new Error(home.reason);
        const options = {
          fs: realFs,
          policy: NO_POLICY,
          context: { platform: "linux" as const, home },
        };

        const got = await hostRead({ op: "read", path: `${dir}/docs/notes.txt` }, options);
        expect(got.ok && got.op === "read" && new TextDecoder().decode(got.bytes)).toBe(
          "real bytes",
        );
        expect(await hostRead({ op: "list", path: `${dir}/docs` }, options)).toMatchObject({
          ok: true,
          entries: [
            { name: ".env", secret: true },
            { name: "copy.txt", kind: "file" },
            { name: "notes.txt", kind: "file" },
          ],
        });
        // Names that are not UTF-8 stay apart and page on (Node's own decoding gives "b\uFFFD" for both).
        await NodeFSP.mkdir(`${dir}/odd`);
        for (const byte of [0xff, 0xfe]) {
          await NodeFSP.writeFile(
            Buffer.concat([Buffer.from(`${dir}/odd/b`), Buffer.of(byte)]),
            "",
          );
        }
        expect(await hostRead({ op: "list", path: `${dir}/odd` }, options)).toMatchObject({
          ok: true,
          total: 2,
          entries: [
            { name: "b\udcfe", kind: "file" },
            { name: "b\udcff", kind: "file" },
          ],
        });
        expect(
          await hostRead({ op: "list", path: `${dir}/odd`, after: "b\udcfe" }, options),
        ).toMatchObject({ ok: true, entries: [{ name: "b\udcff", kind: "file" }] });
        // A link to a secret folder is followed by the path layer and refused as the secret it reaches.
        expect(
          await hostRead({ op: "read", path: `${dir}/keylink/id_rsa` }, options),
        ).toMatchObject({ ok: false, kind: "secret" });
        // A hard link of a secret has one more name: refused.
        expect(await hostRead({ op: "read", path: `${dir}/docs/copy.txt` }, options)).toMatchObject(
          { ok: false, kind: "hard-link" },
        );

        // The no-follow bare open: a link at the last part is the link itself, whatever it points to.
        const link = await realFs.open(`${dir}/keylink`);
        try {
          expect((await link.stat()).kind).toBe("link");
        } finally {
          await link.close();
        }
        // The handle's own path is the real one, so a swapped path cannot pass the re-check.
        const handle = await realFs.open(`${dir}/docs/notes.txt`);
        try {
          expect(await handle.finalPath()).toBe(`${dir}/docs/notes.txt`);
          await NodeFSP.rename(`${dir}/docs/notes.txt`, `${dir}/docs/moved.txt`);
          expect(await handle.finalPath()).toBe(`${dir}/docs/moved.txt`);
        } finally {
          await handle.close();
        }
        // A pipe swapped in after the check is not opened (no hang, no writer woken); its handle is "other".
        NodeChildProcess.execFileSync("mkfifo", [`${dir}/docs/pipe`]);
        const pipe = await realFs.open(`${dir}/docs/pipe`);
        try {
          expect((await pipe.stat()).kind).toBe("other");
        } finally {
          await pipe.close();
        }
        await expect(realFs.open(`${dir}/docs/moved.txt/x`)).rejects.toMatchObject({
          code: "ENOTDIR",
        });
      });
    });

    it("does not reveal whether a secret exists through a path below it (real adapter)", async () => {
      await withTemp(async (dir) => {
        await NodeFSP.mkdir(NodePath.join(dir, ".ssh"));
        await NodeFSP.writeFile(NodePath.join(dir, ".ssh", "id_rsa"), "KEY");
        const home = await resolveHostPath(dir, { platform: "linux", fs: nodeHostPathFs });
        if (!home.ok) throw new Error(home.reason);
        const options = {
          fs: realFs,
          policy: NO_POLICY,
          context: { platform: "linux" as const, home },
        };
        const paths = ["x", "..", "../../a.txt"].map((tail) => `${dir}/.ssh/id_rsa/${tail}`);
        const there = await Promise.all(
          paths.map((path) => hostRead({ op: "stat", path }, options)),
        );
        for (const got of there) expect(got).toMatchObject({ ok: false, kind: "secret" });
        await NodeFSP.rm(NodePath.join(dir, ".ssh", "id_rsa"));
        const absent = await Promise.all(
          paths.map((path) => hostRead({ op: "stat", path }, options)),
        );
        expect(absent).toEqual(there);
        expect(
          await hostRead({ op: "stat", path: `${dir}/.ssh/nothere/x` }, options),
        ).toMatchObject({ ok: false, kind: "secret" });
      });
    });

    it("refuses a folder or file swapped for a link after the check as changed", async () => {
      await withTemp(async (dir) => {
        await NodeFSP.mkdir(NodePath.join(dir, "sub"));
        await NodeFSP.mkdir(NodePath.join(dir, "other"));
        await NodeFSP.writeFile(NodePath.join(dir, "a.txt"), "x");
        const home = await resolveHostPath(dir, { platform: "linux", fs: nodeHostPathFs });
        if (!home.ok) throw new Error(home.reason);
        // The swap happens between the check and the open.
        const swapping: HostReadFs = {
          ...realFs,
          open: async (real) => {
            await NodeFSP.rm(real, { recursive: true });
            await NodeFSP.symlink(NodePath.join(dir, "other"), real);
            return realFs.open(real);
          },
        };
        const options = {
          fs: swapping,
          policy: NO_POLICY,
          context: { platform: "linux" as const, home },
        };
        expect(await hostRead({ op: "list", path: `${dir}/sub` }, options)).toMatchObject({
          ok: false,
          kind: "changed",
        });
        expect(await hostRead({ op: "read", path: `${dir}/a.txt` }, options)).toMatchObject({
          ok: false,
          kind: "changed",
        });
      });
    });

    it.skipIf(process.getuid?.() === 0)(
      "stats a file it cannot read without opening it for reading, and refuses the read as denied",
      async () => {
        await withTemp(async (dir) => {
          await NodeFSP.writeFile(NodePath.join(dir, "locked.txt"), "12345");
          await NodeFSP.chmod(NodePath.join(dir, "locked.txt"), 0o000);
          const home = await resolveHostPath(dir, { platform: "linux", fs: nodeHostPathFs });
          if (!home.ok) throw new Error(home.reason);
          const options = {
            fs: realFs,
            policy: NO_POLICY,
            context: { platform: "linux" as const, home },
          };
          expect(await hostRead({ op: "stat", path: `${dir}/locked.txt` }, options)).toMatchObject({
            ok: true,
            kind: "file",
            size: 5,
          });
          expect(await hostRead({ op: "read", path: `${dir}/locked.txt` }, options)).toMatchObject({
            ok: false,
            kind: "denied",
          });
        });
      },
    );

    it("pages a real folder past 2,000 entries through the folder stream", async () => {
      await withTemp(async (dir) => {
        const count = HOST_LIST_MAX_ENTRIES + 3;
        await NodeFSP.mkdir(NodePath.join(dir, "many"));
        await Promise.all(
          Array.from({ length: count }, (_, i) =>
            NodeFSP.writeFile(NodePath.join(dir, "many", `f${String(i).padStart(5, "0")}`), ""),
          ),
        );
        const home = await resolveHostPath(dir, { platform: "linux", fs: nodeHostPathFs });
        if (!home.ok) throw new Error(home.reason);
        const options = {
          fs: realFs,
          policy: NO_POLICY,
          context: { platform: "linux" as const, home },
        };
        const first = await hostRead({ op: "list", path: `${dir}/many` }, options);
        expect(first).toMatchObject({ ok: true, total: count, next: "f01999" });
        const second = await hostRead(
          { op: "list", path: `${dir}/many`, after: "f01999" },
          options,
        );
        expect(second).toEqual({
          ok: true,
          op: "list",
          real: `${dir}/many`,
          entries: ["f02000", "f02001", "f02002"].map((name) => ({ name, kind: "file" })),
          total: count,
        });
      });
    });

    it("refuses every read on a computer whose handles cannot say their path", async () => {
      await withTemp(async (dir) => {
        await NodeFSP.writeFile(NodePath.join(dir, "a.txt"), "x");
        const home = await resolveHostPath(dir, { platform: "linux", fs: nodeHostPathFs });
        if (!home.ok) throw new Error(home.reason);
        // Linux on an architecture whose O_PATH value is not known cannot open a bare handle either.
        expect(makeNodeHostReadFs(nodeHostPathFs, "linux", "mips").confirmsHandles).toBe(false);
        const blind = makeNodeHostReadFs(nodeHostPathFs, "darwin", "arm64");
        expect(
          await hostRead(
            { op: "read", path: `${dir}/a.txt` },
            { fs: blind, policy: NO_POLICY, context: { platform: "linux", home } },
          ),
        ).toMatchObject({ ok: false, kind: "unsupported" });
      });
    });
  },
);

describe("hostRead: round 1 (written failing first)", () => {
  it("refuses as unsupported, before any open, where handles cannot be confirmed", async () => {
    const { fs, counts } = fakeFs(TREE.dirs, TREE.files);
    const blind = { ...fs, confirmsHandles: false };
    for (const op of ["read", "stat", "list"] as const) {
      expect(
        await hostRead(
          { op, path: "/home/me/docs/notes.txt" },
          { fs: blind, policy: NO_POLICY, context },
        ),
      ).toMatchObject({ ok: false, kind: "unsupported" });
    }
    expect(counts.opened).toEqual([]);
  });

  it("splits open and read errors: no permission, an I/O error, a part swapped for a file", async () => {
    const path = "/home/me/docs/notes.txt";
    for (const [code, kind] of [
      ["EACCES", "denied"],
      ["EPERM", "denied"],
      ["EIO", "io"],
      ["ENOTDIR", "changed"],
    ] as const) {
      const { options } = setup({ openErrors: { [path]: code } });
      expect(await hostRead({ op: "read", path }, options)).toMatchObject({ ok: false, kind });
    }
  });

  it("refuses a last part that became a link or a device after the check, without reading it", async () => {
    for (const path of ["/home/me/docs/notes.txt", "/home/me/docs/empty"]) {
      const { counts, options } = setup({ linksNow: [path] });
      for (const op of ["read", "stat", "list"] as const) {
        expect(await hostRead({ op, path }, options)).toMatchObject({
          ok: false,
          kind: "changed",
          reason: expect.stringContaining("became a link"),
        });
      }
      expect(counts.reads).toEqual([]);
    }
  });

  it("refuses a file that changed while it was read", async () => {
    const path = "/home/me/docs/notes.txt";
    const { fs } = fakeFs(TREE.dirs, TREE.files);
    let reads = 0;
    const changing: HostReadFs = {
      ...fs,
      open: async (real) => {
        const handle = await fs.open(real);
        return {
          ...handle,
          read: async (position, length) => {
            reads++;
            return handle.read(position, length);
          },
          stat: async () => ({ ...(await handle.stat()), modifiedMs: 1_700_000_000_000 + reads }),
        };
      },
    };
    expect(
      await hostRead({ op: "read", path }, { fs: changing, policy: NO_POLICY, context }),
    ).toMatchObject({ ok: false, kind: "changed", reason: expect.stringContaining("while") });
  });
});

describe.skipIf(HostProcess.Platform.defaultValue() !== "linux")(
  "hostRead: round 2, every name the walk enters is decided (written failing first)",
  () => {
    const withHome = async (
      body: (dir: string, options: Parameters<typeof hostRead>[1]) => Promise<void>,
      policy: (dir: string) => HostReadPolicy = () => NO_POLICY,
    ) => {
      const dir = await NodeFSP.realpath(
        await NodeFSP.mkdtemp(NodePath.join(NodeOS.tmpdir(), "host-read-")),
      );
      try {
        await NodeFSP.mkdir(NodePath.join(dir, "proj", "sub"), { recursive: true });
        await NodeFSP.writeFile(NodePath.join(dir, "proj", "a.txt"), "hello");
        await NodeFSP.writeFile(NodePath.join(dir, "a.txt"), "A");
        const home = await resolveHostPath(dir, { platform: "linux", fs: nodeHostPathFs });
        if (!home.ok) throw new Error(home.reason);
        const fs = makeNodeHostReadFs(
          nodeHostPathFs,
          "linux",
          HostProcess.Architecture.defaultValue(),
        );
        await body(dir, {
          fs,
          policy: policy(dir),
          context: { platform: "linux", home },
        });
      } finally {
        await NodeFSP.rm(dir, { recursive: true, force: true });
      }
    };
    const all = (paths: ReadonlyArray<string>, options: Parameters<typeof hostRead>[1]) =>
      Promise.all(
        paths.flatMap((path) =>
          (["read", "stat", "list"] as const).map((op) => hostRead({ op, path }, options)),
        ),
      );

    it("a folder inside a secret folder, walked into and left with .., gives the same refusal whether it exists or not", async () => {
      await withHome(async (dir, options) => {
        // The security lens's example (.ssh) and the code lens's (.gnupg), to a file and to a folder.
        await NodeFSP.mkdir(NodePath.join(dir, ".ssh", "keys"), { recursive: true });
        await NodeFSP.mkdir(NodePath.join(dir, ".gnupg", "private-keys-v1.d"), { recursive: true });
        await NodeFSP.mkdir(NodePath.join(dir, ".gnupg", "sub"), { recursive: true });
        const tails = [
          "../../proj/a.txt",
          "../../a.txt",
          "../../proj",
          "../..",
          "../../nothere/..",
        ];
        const paths = (folder: string) => tails.map((tail) => `${dir}/${folder}/${tail}`);
        for (const [folder, gone] of [
          [".ssh/keys", ".ssh/nothere"],
          [".gnupg/private-keys-v1.d", ".gnupg/nothere"],
          [".gnupg/sub", ".gnupg/nothere"],
        ] as const) {
          const there = await all(paths(folder), options);
          for (const got of there) expect(got).toMatchObject({ ok: false, kind: "secret" });
          expect(await all(paths(gone), options)).toEqual(there);
          await NodeFSP.rm(NodePath.join(dir, folder), { recursive: true });
          expect(await all(paths(folder), options)).toEqual(there);
        }
      });
    });

    it("a folder inside an ask area, walked into and left with .., asks whether it exists or not", async () => {
      await withHome(async (dir, options) => {
        await NodeFSP.mkdir(NodePath.join(dir, ".config", "sub"), { recursive: true });
        const paths = (folder: string) =>
          ["../../proj/a.txt", "../../proj", "../.."].map((tail) => `${dir}/${folder}/${tail}`);
        const there = await all(paths(".config/sub"), options);
        for (const got of there) {
          expect(got).toMatchObject({ ok: false, kind: "ask", area: "profile-config" });
        }
        expect(await all(paths(".config/nothere"), options)).toEqual(there);
        await NodeFSP.rm(NodePath.join(dir, ".config", "sub"), { recursive: true });
        expect(await all(paths(".config/sub"), options)).toEqual(there);
      });
    });

    it("a link inside a secret folder is decided by its own name too, not only by its target", async () => {
      await withHome(async (dir, options) => {
        await NodeFSP.mkdir(NodePath.join(dir, ".ssh"));
        await NodeFSP.symlink(
          NodePath.join(dir, "proj", "a.txt"),
          NodePath.join(dir, ".ssh", "config"),
        );
        await NodeFSP.symlink(NodePath.join(dir, "proj"), NodePath.join(dir, ".ssh", "dir"));
        const there = await all(
          [`${dir}/.ssh/config`, `${dir}/.ssh/config/x`, `${dir}/.ssh/dir/a.txt`],
          options,
        );
        for (const got of there) expect(got).toMatchObject({ ok: false, kind: "secret" });
        const absent = await all(
          [`${dir}/.ssh/nothere`, `${dir}/.ssh/nothere/x`, `${dir}/.ssh/nothere/a.txt`],
          options,
        );
        expect(absent).toEqual(there);
      });
    });

    it("still reads through .. and links outside the refused areas, and a reach root inside an ask area", async () => {
      await withHome(
        async (dir, options) => {
          await NodeFSP.symlink(NodePath.join(dir, "proj"), NodePath.join(dir, "lnk"));
          await NodeFSP.mkdir(NodePath.join(dir, ".config", "app"), { recursive: true });
          await NodeFSP.writeFile(NodePath.join(dir, ".config", "app", "s.json"), "{}");
          for (const path of [
            `${dir}/proj/sub/../a.txt`,
            `${dir}/lnk/a.txt`,
            `${dir}/lnk/sub/../a.txt`,
            `${dir}/.config/app/s.json`,
          ]) {
            expect(await hostRead({ op: "stat", path }, options)).toMatchObject({
              ok: true,
              kind: "file",
            });
          }
          expect(
            await hostRead({ op: "stat", path: `${dir}/.config/app/../app/s.json` }, options),
          ).toMatchObject({ ok: true, kind: "file" });
        },
        // `.config/app` is in the reach map: walking through `.config` to it is not an ask.
        (dir) => ({ ...NO_POLICY, reach: [`${dir}/.config/app`] }),
      );
    });

    it("refuses as unsupported, not missing, where /proc is not mounted", async () => {
      await withHome(async (dir, options) => {
        const noProc = makeNodeHostReadFs(
          nodeHostPathFs,
          "linux",
          HostProcess.Architecture.defaultValue(),
          `${dir}/no-proc`,
        );
        for (const [op, path] of [
          ["read", `${dir}/a.txt`],
          ["stat", `${dir}/a.txt`],
          ["list", `${dir}/proj`],
        ] as const) {
          expect(await hostRead({ op, path }, { ...options, fs: noProc })).toMatchObject({
            ok: false,
            kind: "unsupported",
          });
        }
      });
    });
  },
);

describe("hostRead: round 2 minors (written failing first)", () => {
  it("names the typed path in a changed refusal, never the place the handle turned out to be", async () => {
    const typed = "/home/me/docs/../docs/notes.txt";
    const { options } = setup({
      finalPaths: { "/home/me/docs/notes.txt": "/home/me/.ssh/id_ed25519" },
    });
    const got = await hostRead({ op: "read", path: typed }, options);
    expect(got).toMatchObject({
      ok: false,
      kind: "changed",
      reason: expect.stringContaining(typed),
    });
    expect(JSON.stringify(got)).not.toContain(".ssh");
    for (const [code, kind] of [
      ["ELOOP", "changed"],
      ["ENOTDIR", "changed"],
    ] as const) {
      const failing = setup({ openErrors: { "/home/me/docs/notes.txt": code } });
      expect(await hostRead({ op: "read", path: typed }, failing.options)).toMatchObject({
        ok: false,
        kind,
        reason: expect.stringContaining(typed),
      });
    }
  });

  it("refuses a file whose change time moved while it was read (same size and modified time)", async () => {
    const path = "/home/me/docs/notes.txt";
    const { fs } = fakeFs(TREE.dirs, TREE.files);
    let reads = 0;
    const changing: HostReadFs = {
      ...fs,
      open: async (real) => {
        const handle = await fs.open(real);
        return {
          ...handle,
          read: async (position, length) => {
            reads++;
            return handle.read(position, length);
          },
          stat: async () => ({ ...(await handle.stat()), changedMs: 1_700_000_000_000 + reads }),
        };
      },
    };
    expect(
      await hostRead({ op: "read", path }, { fs: changing, policy: NO_POLICY, context }),
    ).toMatchObject({ ok: false, kind: "changed", reason: expect.stringContaining("while") });
  });
});

describe("hostRead: pages (written failing first)", () => {
  const MAX = HOST_READ_MAX_BYTES;
  const read = (files: Record<string, FakeFile>, path: string, offset?: number) => {
    const { fs } = fakeFs([], files);
    return hostRead(
      { op: "read", path, ...(offset === undefined ? {} : { offset }) },
      { fs, policy: NO_POLICY, context },
    );
  };

  it("ends a page before a character the 1 MB cut would split, and says where the next page starts", async () => {
    // "€" is three bytes; the cut at 1 MB falls after its first one.
    const content = `${"a".repeat(MAX - 1)}€b`;
    const path = "/home/me/docs/euro.txt";
    const first = await read({ [path]: { content } }, path);
    expect(first).toMatchObject({ ok: true, offset: 0, truncated: true, nextOffset: MAX - 1 });
    expect(first.ok && first.op === "read" && first.bytes.length).toBe(MAX - 1);
    const firstText = first.ok && first.op === "read" ? first.text : undefined;
    expect(firstText).toBe("a".repeat(MAX - 1));
    const second = await read({ [path]: { content } }, path, MAX - 1);
    expect(second).toMatchObject({ ok: true, truncated: false, text: "€b", nextOffset: MAX + 3 });
    expect(`${firstText}${second.ok && second.op === "read" ? second.text : ""}`).toBe(content);
  });

  it("keeps a whole 4-byte character on the next page, and a page that ends on a whole character as it is", async () => {
    for (const cut of [1, 2, 3]) {
      const content = `${"a".repeat(MAX - cut)}😀z`;
      const path = "/home/me/docs/face.txt";
      const first = await read({ [path]: { content } }, path);
      expect(first).toMatchObject({ ok: true, truncated: true, nextOffset: MAX - cut });
      const second = await read({ [path]: { content } }, path, MAX - cut);
      expect(second).toMatchObject({ ok: true, text: "😀z" });
    }
    const whole = `${"a".repeat(MAX - 3)}€b`;
    const path = "/home/me/docs/whole.txt";
    expect(await read({ [path]: { content: whole } }, path)).toMatchObject({
      ok: true,
      truncated: true,
      nextOffset: MAX,
    });
  });

  it("gives no text for bytes that are not UTF-8, or a page that starts inside a character, and never trims the last page", async () => {
    const path = "/home/me/docs/notes.txt";
    const small = await read({ [path]: { content: "héllo" } }, path);
    expect(small).toMatchObject({ ok: true, text: "héllo", nextOffset: 6, truncated: false });
    // Offset 2 is the second byte of "é".
    const inside = await read({ [path]: { content: "héllo" } }, path, 2);
    expect(inside).toMatchObject({ ok: true, nextOffset: 6 });
    expect(inside.ok && inside.op === "read" && "text" in inside).toBe(false);
    // The file itself ends inside a character: the last page keeps every byte.
    const ending = await read({ [path]: { bytes: Uint8Array.of(0x68, 0xe2, 0x82) } }, path);
    expect(ending).toMatchObject({ ok: true, truncated: false, nextOffset: 3 });
    expect(ending.ok && ending.op === "read" && ending.bytes.length).toBe(3);
    expect(ending.ok && ending.op === "read" && "text" in ending).toBe(false);
    const binary = await read({ [path]: { bytes: Uint8Array.of(0xff, 0xfe, 0x00) } }, path);
    expect(binary.ok && binary.op === "read" && "text" in binary).toBe(false);
    const zeros = await read({ "/home/me/docs/big.bin": { size: 10 } }, "/home/me/docs/big.bin");
    expect(zeros).toMatchObject({ ok: true, text: "\0".repeat(10) });
    // A /sys-like file says 4096 bytes and holds fewer: the short read is the end, so paging stops.
    const sys = "/home/me/docs/sys";
    for (const [bytes, offset, nextOffset] of [
      [Uint8Array.of(0x61, 0x62, 0x63), 0, 3],
      [Uint8Array.of(0x61, 0x62, 0x63), 3, 3],
      [Uint8Array.of(0x61, 0xe2), 0, 2],
    ] as const) {
      expect(await read({ [sys]: { bytes, size: 4096 } }, sys, offset)).toMatchObject({
        ok: true,
        truncated: false,
        nextOffset,
      });
    }
    // File names: whole characters as they are, every other byte as one lone surrogate, so none merge.
    for (const [bytes, name] of [
      [[0x61, 0xe2, 0x82, 0xac], "a€"],
      [[0x62, 0xff], "b\udcff"],
      [[0x62, 0xfe], "b\udcfe"],
      [[0x61, 0xe2, 0x82], "a\udce2\udc82"],
      [[0xc0, 0x80, 0x7a], "\udcc0\udc80z"],
      [[0xed, 0xa0, 0x80], "\udced\udca0\udc80"],
    ] as const) {
      expect(hostName(Uint8Array.from(bytes))).toBe(name);
    }
  });

  const many = (count: number, order: (names: string[]) => string[] = (n) => n) => {
    const names = Array.from({ length: count }, (_, i) => `f${String(i).padStart(5, "0")}`);
    const files: Record<string, FakeFile> = {};
    for (const name of order(names)) files[`/home/me/many/${name}`] = { content: "" };
    return fakeFs([], files).fs;
  };

  // Falling order is what tmpfs gives for names made in rising order (the slow case before two-page buffering).
  it.each([
    ["falling", (names: string[]) => [...names].reverse()],
    ["rising", (names: string[]) => names],
    ["mixed", (names: string[]) => names.map((_, i) => names[(i * 7919) % names.length]!)],
  ])("pages a listing past 2,000 entries with `after` and `next` (%s order)", async (_, order) => {
    const fs = many(HOST_LIST_MAX_ENTRIES * 2 + 7, order);
    const pages: string[][] = [];
    let after: string | undefined;
    for (let i = 0; i < 5; i++) {
      const got = await hostRead(
        { op: "list", path: "/home/me/many", ...(after === undefined ? {} : { after }) },
        { fs, policy: NO_POLICY, context },
      );
      expect(got).toMatchObject({ ok: true, total: HOST_LIST_MAX_ENTRIES * 2 + 7 });
      if (!got.ok || got.op !== "list") break;
      pages.push(got.entries.map((entry) => entry.name));
      after = got.next;
      if (after === undefined) break;
      expect(after).toBe(pages.at(-1)!.at(-1));
    }
    expect(pages.map((page) => page.length)).toEqual([
      HOST_LIST_MAX_ENTRIES,
      HOST_LIST_MAX_ENTRIES,
      7,
    ]);
    const all = pages.flat();
    expect(all).toEqual([...all].sort());
    expect(new Set(all).size).toBe(HOST_LIST_MAX_ENTRIES * 2 + 7);
  });

  it("gives no `next` when the page holds the rest, and an empty page after the last name", async () => {
    const fs = many(3);
    const options = { fs, policy: NO_POLICY, context };
    const got = await hostRead({ op: "list", path: "/home/me/many", after: "f00000" }, options);
    expect(got).toEqual({
      ok: true,
      op: "list",
      real: "/home/me/many",
      entries: [
        { name: "f00001", kind: "file" },
        { name: "f00002", kind: "file" },
      ],
      total: 3,
    });
    expect(
      await hostRead({ op: "list", path: "/home/me/many", after: "zzz" }, options),
    ).toMatchObject({ ok: true, entries: [], total: 3 });
  });

  it("reads the folder as a stream, never as one whole list", async () => {
    const fs = many(5);
    let pulled = 0;
    const streaming: HostReadFs = {
      ...fs,
      open: async (real) => {
        const handle = await fs.open(real);
        return {
          ...handle,
          list: async function* () {
            for await (const entry of handle.list()) {
              pulled++;
              yield entry;
            }
          },
        };
      },
    };
    const got = await hostRead(
      { op: "list", path: "/home/me/many" },
      { fs: streaming, policy: NO_POLICY, context },
    );
    expect(got).toMatchObject({ ok: true, total: 5 });
    expect(pulled).toBe(5);
  });

  it("refuses an `after` that is not a name before touching the file system", async () => {
    const { counts, options } = setup();
    for (const after of [3, "a/b", ""] as const) {
      expect(
        await hostRead(
          { op: "list", path: "/home/me/docs", after: after as unknown as string },
          options,
        ),
      ).toMatchObject({ ok: false, kind: "path", reason: expect.stringContaining("after") });
    }
    expect(counts.opened).toEqual([]);
  });
});
