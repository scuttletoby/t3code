// Fork: the fork's ElectronShell tests, kept out of upstream's ElectronShell.test.ts so upstream's
// changes to that file arrive without a conflict. Same Electron mock as upstream's test.
import { assert, describe, it } from "@effect/vitest";
import * as Effect from "effect/Effect";
import { beforeEach, vi } from "vite-plus/test";

const { openExternalMock } = vi.hoisted(() => ({ openExternalMock: vi.fn() }));

vi.mock("electron", () => ({
  shell: { openExternal: openExternalMock },
  clipboard: { writeText: vi.fn() },
}));

import * as ElectronShell from "./ElectronShell.ts";

describe("ElectronShell (fork)", () => {
  beforeEach(() => {
    openExternalMock.mockReset();
  });

  it.effect("does not open remote editor URLs whose dot segments move the host", () =>
    Effect.gen(function* () {
      openExternalMock.mockResolvedValue(undefined);

      const electronShell = yield* ElectronShell.ElectronShell;
      const results = yield* Effect.all([
        electronShell.openExternal("zed://ssh/dev@devbox/../evil.example/tmp/x.ts"),
        electronShell.openExternal("zed://ssh/dev@devbox/%2E%2E/evil.example/tmp/x.ts"),
        electronShell.openExternal(
          "vscode://vscode-remote/ssh-remote+devbox/../ssh-remote+evil.example/etc/x.ts:1:1",
        ),
        electronShell.openExternal(
          "vscode://vscode-remote/ssh-remote+devbox/%2e%2E/ssh-remote+evil.example/etc/x.ts:1:1",
        ),
      ]);

      assert.deepEqual(results, [false, false, false, false]);
      assert.equal(openExternalMock.mock.calls.length, 0);
    }).pipe(Effect.provide(ElectronShell.layer)),
  );
});
