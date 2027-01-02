// oxlint-disable effecttsgo/node-builtin-import -- This adapter test binds a real local socket or Windows named pipe.
import * as NodeFSP from "node:fs/promises";
import * as NodeNet from "node:net";
import * as NodeOS from "node:os";
import * as NodePath from "node:path";

import { it } from "@effect/vitest";
import {
  newPipeKey,
  readPipeKey,
  requirePipeProof,
  resolveDesktopAppControlAddress,
} from "@t3tools/shared/desktopAppControl";
import * as HostProcess from "@t3tools/shared/HostProcess";
import * as Effect from "effect/Effect";
import { expect } from "vite-plus/test";

import { startDesktopAppControlServer } from "./DesktopAppActivation.ts";

it.effect("the desktop app proves its own key, and no other, before it reads a request", () =>
  Effect.gen(function* () {
    const platform = yield* HostProcess.Platform;
    const userId = yield* HostProcess.UserId;
    yield* Effect.promise(async () => {
      const root = await NodeFSP.mkdtemp(NodePath.join(NodeOS.tmpdir(), "t3-app-proof-"));
      const stateDir = NodePath.join(root, "userdata");
      const target = resolveDesktopAppControlAddress({
        stateDir,
        platform,
        tempDir: NodeOS.tmpdir(),
        userId,
        joinPath: NodePath.join,
      });
      const server = await startDesktopAppControlServer({
        ...target,
        platform,
        userId,
        handle: () => Promise.reject(new Error("not reached")),
        cancel: () => undefined,
        onReclaimError: (error) => expect.unreachable(String(error)),
      });
      const ask = (key: string) =>
        new Promise<string>((resolve, reject) => {
          const socket = NodeNet.createConnection(target.address);
          requirePipeProof(socket, key);
          socket.once("error", reject);
          socket.once("connect", () => socket.write("{}\n"));
          socket.on("data", (chunk) => resolve(String(chunk)));
        });
      try {
        const key = await readPipeKey(stateDir, userId);
        await expect(ask(key!)).resolves.toContain("The desktop app request is invalid.");
        await expect(ask(newPipeKey())).rejects.toThrow("is not this T3 Code");
      } finally {
        await server.close();
        await NodeFSP.rm(root, { recursive: true, force: true });
      }
    });
  }),
);
