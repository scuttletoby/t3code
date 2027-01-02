/**
 * Fork: the one choice beside the access mode, saved per project: may work in this project change
 * files outside it? Shared by web, desktop and both phone apps.
 */
import type {
  FolderLimit,
  ProjectId,
  ServerConfig,
  ServerSettings,
  ServerSettingsPatch,
} from "@t3tools/contracts";
import { msg } from "gt-i18n";

/** An older server saves the choice and lets every agent go anywhere, so it must not be offered. */
export const serverKeepsFolderLimit = (config: ServerConfig | null | undefined) =>
  config?.environment.capabilities.folderLimit === true;

export const FOLDER_SWITCH_TITLE = msg("Files outside this project");

export const FOLDER_SWITCH_CHOICES: ReadonlyArray<{
  readonly value: FolderLimit;
  readonly label: string;
  readonly description: string;
}> = [
  {
    value: "anywhere",
    label: msg("Anywhere"),
    description: msg("Agents can also change files outside this project."),
  },
  {
    value: "only",
    label: msg("Only the project"),
    description: msg("Agents may not change files outside this project, in any access mode."),
  },
];

type ProjectSettings = Pick<ServerSettings, "projectSettingsOverrides">;

export const folderLimitOf = (settings: ProjectSettings, projectId: ProjectId): FolderLimit =>
  settings.projectSettingsOverrides[projectId]?.folderLimit ?? "anywhere";

/** A save replaces a project's entry whole, so its other settings go along. */
export const folderLimitPatch = (
  settings: ProjectSettings,
  projectId: ProjectId,
  limit: FolderLimit,
): ServerSettingsPatch => ({
  projectSettingsOverrides: {
    [projectId]: {
      ...settings.projectSettingsOverrides[projectId],
      folderLimit: limit === "anywhere" ? null : limit,
    },
  },
});
