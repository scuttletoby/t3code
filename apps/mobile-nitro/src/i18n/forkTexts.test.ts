// oxlint-disable effecttsgo/node-builtin-import -- the bundler plugin reads real files.
import * as NodeFS from "node:fs";
import * as NodeFSP from "node:fs/promises";
import * as NodeURL from "node:url";

import { describe, expect, it } from "@effect/vitest";

import forkTexts from "../../bundler/forkTexts.ts";
import { addForkTexts } from "./forkTexts.ts";

const AREAS = new URL("../../../mobile/src/i18n/translations/fork/", import.meta.url);

describe("the fork's own texts", () => {
  it("a language's catalog gets every area's texts, and upstream's own text wins", async () => {
    const areas = NodeFS.readdirSync(AREAS, { withFileTypes: true })
      .filter((area) => area.isDirectory())
      .map(({ name }) => NodeFS.readFileSync(new URL(`${name}/de.json`, AREAS), "utf8"));
    const fork: Record<string, unknown> = Object.assign(
      {},
      ...areas.map((text) => JSON.parse(text)),
    );
    const [key] = Object.keys(fork);
    expect(key).toBeDefined();

    const catalogs = { de: async () => ({ default: { [key!]: "upstream", other: "upstream" } }) };
    addForkTexts(catalogs);
    expect((await catalogs.de()).default).toEqual({
      ...fork,
      [key!]: "upstream",
      other: "upstream",
    });
  });

  it("the bundler writes out every language file", async () => {
    const id = NodeURL.fileURLToPath(new URL("./forkTexts.ts", import.meta.url));
    const watched: string[] = [];
    const result = await forkTexts().transform.call(
      { addWatchFile: (file) => void watched.push(file), fs: NodeFSP },
      NodeFS.readFileSync(id, "utf8"),
      id,
    );
    expect(result?.code).not.toContain("import.meta.glob(");
    expect(watched.length).toBeGreaterThan(0);
    expect(result?.code.match(/=> import\(/g)).toHaveLength(watched.length);
  });
});
