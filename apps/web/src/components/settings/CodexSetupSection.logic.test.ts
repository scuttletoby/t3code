import type { ProviderAuthState, ProviderInstallState, ServerProvider } from "@t3tools/contracts";
import { describe, expect, it } from "vite-plus/test";

import {
  codexSignInHome,
  codexSignInSharedWith,
  settleAuthorizationPage,
  settleProviderInstall,
} from "./CodexSetupSection.logic";

const install = (overrides: Partial<ProviderInstallState>) =>
  ({
    driver: "codex",
    operationId: "op-1",
    phase: "downloading",
    downloadedBytes: 0,
    totalBytes: null,
    version: "0.2.0",
    installedVersion: "0.1.0",
    canRemove: true,
    message: null,
    ...overrides,
  }) as ProviderInstallState;

const auth = (overrides: Partial<ProviderAuthState>) =>
  ({
    instanceId: "codex",
    phase: "starting",
    flowId: "flow-1",
    authorizationUrl: null,
    expiresAt: null,
    message: null,
    ...overrides,
  }) as ProviderAuthState;

describe("settleProviderInstall", () => {
  it("settles on the started operation's terminal phase", () => {
    const started = install({ operationId: "op-2" });
    expect(
      settleProviderInstall(
        started,
        install({ operationId: "op-2", phase: "succeeded", installedVersion: "0.2.0" }),
      ),
    ).toBe(true);
    expect(settleProviderInstall(started, install({ operationId: "op-2", phase: "failed" }))).toBe(
      false,
    );
    expect(
      settleProviderInstall(started, install({ operationId: "op-2", phase: "cancelled" })),
    ).toBe(false);
  });

  it("settles immediately when start reused an existing runtime", () => {
    expect(settleProviderInstall(install({ operationId: null, phase: "succeeded" }), null)).toBe(
      true,
    );
    expect(
      settleProviderInstall(
        install({ operationId: null, phase: "idle", installedVersion: null }),
        null,
      ),
    ).toBe(false);
  });
});

describe("settleAuthorizationPage", () => {
  it("waits for its own flow to reach the browser step", () => {
    expect(settleAuthorizationPage(null, "flow-1")).toBeUndefined();
    expect(settleAuthorizationPage(auth({ phase: "starting" }), "flow-1")).toBeUndefined();
    expect(
      settleAuthorizationPage(auth({ phase: "waiting", authorizationUrl: "https://a" }), "flow-1"),
    ).toBe("https://a");
    expect(
      settleAuthorizationPage(
        auth({
          phase: "waiting",
          authorizationUrl: "https://a",
          interaction: {
            type: "browser",
            id: "interaction-1",
            url: "https://b",
            requiresConsent: false,
          } as ProviderAuthState["interaction"],
        }),
        "flow-1",
      ),
    ).toBe("https://b");
  });
});

describe("codexSignInSharedWith", () => {
  const codex = (
    instanceId: string,
    runtimePaths: { homePath: string; shadowHomePath: string | null },
    enabled = true,
  ) => ({ driver: "codex" as ServerProvider["driver"], enabled, runtimePaths, instanceId });

  it("names the other enabled CLI providers that sign in to the same auth.json", () => {
    const providers = [
      codex("codex", { homePath: "/home/me/.codex", shadowHomePath: null }),
      codex("codex_2", { homePath: "/home/me/.codex/", shadowHomePath: null }),
      codex("big", { homePath: "/home/me/.codex", shadowHomePath: "/home/me/.codex-accounts/big" }),
      codex("off", { homePath: "/home/me/.codex", shadowHomePath: null }, false),
      codex("managed", { homePath: "/home/me/.codex", shadowHomePath: null }),
    ];
    const homes = providers.map((provider) => ({
      instanceId: provider.instanceId,
      name: provider.instanceId,
      home: codexSignInHome(provider, provider.instanceId === "managed" ? "managed" : "existing"),
    }));
    const sharedWith = (id: string) =>
      codexSignInSharedWith(homes.find((home) => home.instanceId === id)!.home, id, homes);

    expect(sharedWith("codex")).toEqual(["codex_2"]);
    expect(sharedWith("big")).toEqual([]);
    expect(sharedWith("off")).toEqual([]);
    expect(sharedWith("managed")).toEqual([]);
    // A home typed in the add dialog, before the server resolves `~`.
    expect(codexSignInSharedWith("~/.codex", null, homes)).toEqual(["codex", "codex_2"]);
    expect(codexSignInSharedWith("~/.codex-other", null, homes)).toEqual([]);
  });
});
