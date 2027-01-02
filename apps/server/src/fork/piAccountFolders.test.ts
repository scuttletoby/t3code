// oxlint-disable effecttsgo/node-builtin-import -- The paths of this computer's kind.
import * as NodePath from "node:path";
import { assert, it } from "@effect/vitest";

import { accountFolders } from "./piAccountFolders.ts";

it("finds the folder of every account that the settings file names", () => {
  const home = NodePath.resolve("/home/someone");
  const at = (...names: string[]) => NodePath.join(home, ...names);
  const variable = (name: string, value?: string) => [{ name, value }];
  const found = accountFolders(
    {
      theme: 7,
      providers: { codex: { homePath: "~/.codex-old" } },
      providerInstances: {
        claude: { enabled: false, config: { homePath: " ~/.claude-work " } },
        codex: { config: { homePath: "", shadowHomePath: at("shadow") } },
        gemini: { environment: variable("gemini_home", at("gemini")) },
        opencode: { environment: variable("XDG_CONFIG_HOME", "~/conf") },
        other: { environment: variable("HOME", at("second")), config: null },
        secret: { environment: variable("CODEX_HOME") },
        unrelated: { environment: variable("API_KEY", "x") },
        broken: 3,
      },
    },
    home,
  );
  for (const folder of [".codex-old", ".claude-work", "shadow", "gemini", "conf/opencode"])
    assert.include(found, at(folder));
  assert.include(found, at("second", ".claude"));
  assert.include(found, at("second", ".config", "opencode"));
  assert.isEmpty(found.filter((folder) => !folder.startsWith(home) || folder === home));
  assert.deepEqual(accountFolders(undefined, home), []);
});
