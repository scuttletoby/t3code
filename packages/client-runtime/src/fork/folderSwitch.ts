/**
 * Fork: the one choice beside the access mode, saved per project: may work in this project use files
 * outside it? Shared by web, desktop and both phone apps.
 */
import type {
  FolderLimit,
  ProjectId,
  ServerSettings,
  ServerSettingsPatch,
} from "@t3tools/contracts";
import { msg } from "gt-i18n";

/** Hidden until an agent keeps the choice: a switch without effect must not be offered. */
export const FOLDER_SWITCH_SHOWN: boolean = false;

export const FOLDER_SWITCH_TITLE = msg("Files outside this project");

export const FOLDER_SWITCH_CHOICES: ReadonlyArray<{
  readonly value: FolderLimit;
  readonly label: string;
  readonly description: string;
}> = [
  {
    value: "anywhere",
    label: msg("Anywhere"),
    description: msg("Agents can also use files outside this project."),
  },
  {
    value: "only",
    label: msg("Only the project"),
    description: msg("Agents may not use files outside this project, in any access mode."),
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
