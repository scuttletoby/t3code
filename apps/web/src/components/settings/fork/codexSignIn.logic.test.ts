import type { ServerProvider } from "@t3tools/contracts/server";
import { describe, expect, it } from "vite-plus/test";

import { codexDraftSignInHome, codexSignInHome, codexSignInSharedWith } from "./codexSignIn.logic";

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
    // A home typed in the add dialog, before the server resolves `~`; a shadow home wins.
    const typed = codexDraftSignInHome("codex", { homePath: " ~/.codex ", shadowHomePath: "" });
    expect(codexSignInSharedWith(typed, null, homes)).toEqual(["codex", "codex_2"]);
    expect(codexDraftSignInHome("codex", { homePath: "~/.codex", shadowHomePath: "~/x" })).toBe(
      "~/x",
    );
    expect(codexDraftSignInHome("claudeAgent", { homePath: "~/.codex" })).toBeNull();
    expect(codexSignInSharedWith("~/.codex-other", null, homes)).toEqual([]);
  });
});
