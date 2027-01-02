import { DEFAULT_SERVER_SETTINGS, ProjectId, type ServerConfig } from "@t3tools/contracts";
import { expect, it } from "vite-plus/test";

import { folderLimitOf, folderLimitPatch, serverKeepsFolderLimit } from "./folderSwitch.ts";

it("saves the choice for one project, keeps its other settings, and clears it again", () => {
  const project = ProjectId.make("project");
  const other = ProjectId.make("other");
  const settings = {
    ...DEFAULT_SERVER_SETTINGS,
    projectSettingsOverrides: { [project]: { defaultAutoPull: false } },
  };
  expect(folderLimitOf(settings, project)).toBe("anywhere");
  const patch = folderLimitPatch(settings, project, "only");
  expect(patch.projectSettingsOverrides).toEqual({
    [project]: { defaultAutoPull: false, folderLimit: "only" },
  });
  const limited = {
    projectSettingsOverrides: {
      [project]: { defaultAutoPull: false, folderLimit: "only" as const },
    },
  };
  expect(folderLimitOf(limited, project)).toBe("only");
  expect(folderLimitOf(limited, other)).toBe("anywhere");
  // `null` clears; a key left out would keep the stored limit.
  expect(folderLimitPatch(limited, project, "anywhere").projectSettingsOverrides).toEqual({
    [project]: { defaultAutoPull: false, folderLimit: null },
  });
});

it("offers the choice only on a server that says it keeps it", () => {
  const server = (capabilities: object) =>
    ({ environment: { capabilities } }) as unknown as ServerConfig;
  expect(serverKeepsFolderLimit(server({ folderLimit: true }))).toBe(true);
  expect(serverKeepsFolderLimit(server({ repositoryIdentity: true }))).toBe(false);
  expect(serverKeepsFolderLimit(null)).toBe(false);
});
