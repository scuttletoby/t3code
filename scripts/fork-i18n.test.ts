// oxlint-disable effecttsgo/node-builtin-import -- tests use real files and a real git repository.
import * as NodeChildProcess from "node:child_process";
import * as NodeFS from "node:fs";
import * as NodeOS from "node:os";
import * as NodePath from "node:path";

import { assert, describe, it } from "@effect/vitest";

import {
  type AppTexts,
  findProblems,
  plannedAreas,
  readApp,
  takeAdded,
  writeAreas,
} from "./fork-i18n.ts";

const ROOT = NodePath.resolve(import.meta.dirname, "..");
const WEB = NodePath.join(ROOT, "apps/web");
const TRANSLATIONS = "src/i18n/translations";

/** A repository with web's real language files and areas, and `add`: a branch that adds one text. */
function scratch() {
  const dir = NodeFS.mkdtempSync(NodePath.join(NodeOS.tmpdir(), "fork-i18n-test-"));
  const git = (...args: string[]) =>
    NodeChildProcess.execFileSync("git", ["-c", "user.name=t", "-c", "user.email=t@t", ...args], {
      cwd: dir,
      encoding: "utf8",
    });
  git("init", "-q", "-b", "main");
  NodeFS.copyFileSync(NodePath.join(WEB, "gt.config.json"), NodePath.join(dir, "gt.config.json"));
  NodeFS.cpSync(NodePath.join(WEB, TRANSLATIONS), NodePath.join(dir, TRANSLATIONS), {
    recursive: true,
  });
  git("add", ".");
  git("commit", "-q", "-m", "main");
  const add = (branch: string, area: string, key: string) => {
    git("checkout", "-q", "-b", branch, "main");
    const texts = readApp(dir);
    const source = { ...sourceOf(texts), [key]: `Text of ${branch}` };
    writeAreas(dir, texts, plannedAreas(source, texts, area));
    git("add", ".");
    git("commit", "-q", "-m", branch);
  };
  return { dir, git, add, [Symbol.dispose]: () => NodeFS.rmSync(dir, { recursive: true }) };
}

const sourceOf = ({ upstream, areas }: AppTexts) =>
  Object.assign({}, ...Object.values(areas).map((area) => area.en), upstream.en);

const TEXTS: AppTexts = {
  locales: ["en", "de", "ja"],
  upstream: { en: { u: "Up" }, de: { u: "Auf" }, ja: { u: "上" } },
  areas: { one: { en: { a: "A" }, de: { a: "A-de" }, ja: { a: "A-ja" } } },
};

describe("the fork's own texts", () => {
  it("two branches that each add a text in every language merge without a conflict", () => {
    using repo = scratch();
    // Next to each other in any order, the worst case.
    repo.add("one", "feature-one", "0000000000000001");
    repo.add("two", "feature-two", "0000000000000002");
    repo.git("merge", "-q", "--no-edit", "one"); // Throws on a conflict.
    const { locales, areas } = readApp(repo.dir);
    assert.ok(locales.length > 10);
    for (const locale of locales) {
      assert.equal(areas["feature-one"]![locale]!["0000000000000001"], "Text of one");
      assert.equal(areas["feature-two"]![locale]!["0000000000000002"], "Text of two");
    }
  });

  it("a missing text, language or file is a problem, and so is a text that left the source", () => {
    const source = { u: "Up", a: "A" };
    assert.deepEqual(findProblems(source, TEXTS), { problems: [], notes: [] });
    const problemsOf = (texts: AppTexts, from: Record<string, string> = source) =>
      findProblems(from, texts).problems.join("\n");
    assert.match(problemsOf(TEXTS, { ...source, n: "New" }), /^n "New": in the source, in no/);
    const { ja: _ja, ...noJa } = TEXTS.areas.one!;
    assert.match(problemsOf({ ...TEXTS, areas: { one: noJa } }), /^fork\/one: a "A" .* for ja$/);
    const { de: _de, ...noDe } = TEXTS.upstream;
    assert.match(problemsOf({ ...TEXTS, upstream: noDe }), /^u "Up": upstream's .* for de$/);
    assert.match(problemsOf(TEXTS, { u: "Up" }), /^fork\/one: a is no longer in the source$/);
  });

  it("an empty language file is named", () => {
    using repo = scratch();
    repo.add("one", "feature-one", "0000000000000001");
    NodeFS.writeFileSync(NodePath.join(repo.dir, TRANSLATIONS, "fork/feature-one/de.json"), "");
    assert.throws(() => readApp(repo.dir), /fork\/feature-one\/de\.json is empty/);
  });

  it("what GT adds to upstream's files is taken out, and an edit of upstream's text is refused", () => {
    using repo = scratch();
    const file = NodePath.join(repo.dir, TRANSLATIONS, "de.json");
    const upstream = NodeFS.readFileSync(file, "utf8");
    const texts = JSON.parse(upstream) as Record<string, unknown>;
    const write = (now: object) => NodeFS.writeFileSync(file, JSON.stringify(now));
    write({ new: "New", ...texts });
    assert.deepEqual(takeAdded(repo.dir, repo.dir, ["en", "de"]), { de: { new: "New" } });
    assert.equal(NodeFS.readFileSync(file, "utf8"), upstream);
    assert.deepEqual(takeAdded(repo.dir, repo.dir, ["en", "de"]), {});
    write({ ...texts, [Object.keys(texts)[0]!]: "Mine" });
    assert.throws(() => takeAdded(repo.dir, repo.dir, ["de"]), /changes upstream's own text/);
    assert.match(NodeFS.readFileSync(file, "utf8"), /Mine/);
  });

  it("the same text in two areas, or upstream's too, is a note, and generating leaves one", () => {
    const two = { en: { a: "A" }, de: { a: "Zwei" }, ja: { a: "二" } };
    const doubled = { ...TEXTS, areas: { ...TEXTS.areas, two } };
    const source = { u: "Up", a: "A" };
    const { problems, notes } = findProblems(source, doubled);
    assert.deepEqual(problems, []);
    assert.match(notes.join("\n"), /is in one and two; fork\/two is shown/);
    assert.deepEqual(plannedAreas(source, doubled, "new"), { two });

    const taken = { ...TEXTS, upstream: { en: { a: "A" }, de: { a: "B" }, ja: { a: "C" } } };
    assert.deepEqual(findProblems({ a: "A" }, taken).problems, []);
    assert.deepEqual(plannedAreas({ a: "A" }, taken, "new"), {});
  });
});
