// Fork: its test files from before upstream's ban on mocks keep them, as upstream's own older files
// do (legacy-mock-soup-allowlist.json). A new test file does not go on the list.
import files from "./fork-mock-soup-allowlist.json" with { type: "json" };

export const forkMockSoup = { files, rules: { "t3code/no-mock-soup-in-tests": "off" as const } };
