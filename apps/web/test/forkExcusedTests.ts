import { beforeEach } from "vite-plus/test";

/**
 * Fork: upstream browser tests the fork's CI excuses in the open, each with the issue that fixes it and
 * an end date. A listed test is skipped with a note naming its issue; after `until` it runs again, so an
 * entry nobody fixed goes red instead of hiding the test. Remove an entry when its issue is fixed.
 */
const EXCUSED: ReadonlyArray<{
  readonly file: string;
  readonly name: string;
  readonly issue: number;
  readonly until: string;
}> = [
  {
    // Fails only in the fork's one-shard Test Web: the popup opens left of the trigger's resting place.
    file: "src/components/ui/tooltip.browser.test.tsx",
    name: "keeps a held side popup in place when its trigger moves as the pointer enters the popup",
    issue: 2052,
    until: "2026-12-27T00:00:00Z",
  },
];

beforeEach((context) => {
  const entry = EXCUSED.find(
    (excused) =>
      excused.name === context.task.name &&
      context.task.file.name.endsWith(excused.file) &&
      Date.now() < Date.parse(excused.until),
  );
  if (entry !== undefined)
    context.skip(`excused by the fork until ${entry.until}: #${entry.issue}`);
});
