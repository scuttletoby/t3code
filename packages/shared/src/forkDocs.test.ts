// oxlint-disable effecttsgo/node-builtin-import -- reads the fork's docs from the repository.
/// <reference types="vite-plus/client" />

// Fork: the settings pages (docs/fork/settings/<id>.md, one per setting so pull requests never edit the
// same lines) follow the one pin table (forkDefaults.ts): a setting without its page, or a page for none,
// fails here. The changes list is checked by .github/scripts/fork-changes-list.test.cjs (Fork tests'
// `workflows` job), so a pull request that changes only fork-owned files skips this app job.
import { FORK_SETTING_DEFAULTS, type ForkSettingDefault } from "@t3tools/contracts/forkDefaults";
import * as NodeFS from "node:fs";
import { describe, expect, it } from "vite-plus/test";

const repoUrl = (path: string) => new URL(`../../../${path}`, import.meta.url);
const repoFile = (path: string) => NodeFS.readFileSync(repoUrl(path), "utf8");

const SETTINGS_DIR = "docs/fork/settings";
const README = repoFile("docs/fork/README.md");

const rowId = (row: ForkSettingDefault) => `${row.scope}.${row.key}`;
const pinned = FORK_SETTING_DEFAULTS.map(rowId).toSorted();
const byId = new Map(FORK_SETTING_DEFAULTS.map((row) => [rowId(row), row] as const));

/** A setting as the docs write it: `server.<key>`, `projectOverride.<key>` or `client.<key>`. */
const SETTING_ID = /^(?:server|projectOverride|client)\.[A-Za-z0-9]+$/u;

/** The default as a page writes it: the settings file's JSON, or "not set". */
const defaultText = (row: ForkSettingDefault) =>
  row.default === undefined ? "not set" : `\`${JSON.stringify(row.default)}\``;

/** The facts line under a page's title, from its pin. */
const factsLine = (row: ForkSettingDefault) =>
  `Default: ${defaultText(row)}, ${row.off ? "which leaves the machine as upstream's" : "which differs from upstream's"}. ` +
  `Decided in [${row.decidedIn}](https://github.com/scuttletoby/t3code/issues/${row.decidedIn.slice(1)}).`;

// INVENTORY.md is every setting's class, written by contracts' forkSettingClasses.test.ts.
const pages = NodeFS.readdirSync(repoUrl(SETTINGS_DIR))
  .filter((name) => name !== "README.md" && name !== "INVENTORY.md")
  .toSorted();

describe("fork settings docs (docs/fork/settings/)", () => {
  it("has one page for each fork setting and none for anything else", () => {
    expect(
      pages.filter((name) => !name.endsWith(".md") || !SETTING_ID.test(name.slice(0, -3))),
    ).toEqual([]);
    expect(pages.map((name) => name.slice(0, -3))).toEqual(pinned);
  });

  it.each(pinned.filter((id) => pages.includes(`${id}.md`)))("page %s matches its pin", (id) => {
    const row = byId.get(id)!;
    const [title, blank, facts] = repoFile(`${SETTINGS_DIR}/${id}.md`).split("\n");
    expect(title).toBe(`# \`${id}\``);
    expect(blank).toBe("");
    expect(facts).toBe(factsLine(row));
  });

  // A pull request from before the split may bring back a row or a section in the README; its
  // setting belongs on its own page.
  it("leaves no setting row or section in docs/fork/README.md", () => {
    const leftovers = README.split("\n").filter((line) =>
      /^(?:\| \[?`|#{2,4} `)(?:server|projectOverride|client)\.[A-Za-z0-9]+`/u.test(line),
    );
    expect(
      leftovers,
      `a fork setting's docs go on its own page, ${SETTINGS_DIR}/<scope>.<key>.md (see ${SETTINGS_DIR}/README.md), ` +
        "not in docs/fork/README.md",
    ).toEqual([]);
  });
});
