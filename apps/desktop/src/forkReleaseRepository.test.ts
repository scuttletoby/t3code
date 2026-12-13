import { expect, it, vi } from "vite-plus/test";

it("every desktop bundle that takes the public settings names the fork's release repository", async () => {
  vi.stubEnv("T3CODE_RELEASE_REPOSITORY", "");
  vi.stubEnv("T3CODE_DESKTOP_UPDATE_REPOSITORY", "fork-owner/t3code");
  try {
    const { default: config } = await import("../vite.config.ts");
    const packs = (config as { pack: Array<{ entry: string[]; define?: object }> }).pack;
    const named = packs.filter((pack) => pack.define !== undefined);
    expect(named.flatMap((pack) => pack.entry)).toContain("src/main.ts");
    for (const pack of named) {
      expect(pack.define, pack.entry.join()).toMatchObject({
        __T3CODE_RELEASE_REPOSITORY__: JSON.stringify("fork-owner/t3code"),
      });
    }
  } finally {
    vi.unstubAllEnvs();
  }
});
