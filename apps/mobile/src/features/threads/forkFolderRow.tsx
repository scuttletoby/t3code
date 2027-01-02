/** Fork: may work in this project change files outside it? One row beside the access mode. */
import { useAtomValue } from "@effect/atom-react";
import {
  FOLDER_SWITCH_CHOICES,
  FOLDER_SWITCH_TITLE,
  folderLimitOf,
  folderLimitPatch,
  serverKeepsFolderLimit,
} from "@t3tools/client-runtime/fork/folder-switch";
import { AuthSettingsWriteScope, type EnvironmentId, type ProjectId } from "@t3tools/contracts";
import { useMessages } from "gt-react-native";
import type { ComponentType } from "react";

import { serverEnvironment } from "../../state/server";
import { useEnvironmentScope } from "../../state/session";
import { useAtomCommand } from "../../state/use-atom-command";

type Row = ComponentType<{
  readonly label: string;
  readonly value: string;
  readonly choices: ReadonlyArray<{
    id: string;
    label: string;
    description: string;
    disabled: boolean;
    selected: boolean;
    onPress: () => void;
  }>;
}>;
type Project = { readonly environmentId: EnvironmentId; readonly projectId: ProjectId };

export function ForkFolderRow(props: {
  readonly environmentId: EnvironmentId | null;
  readonly projectId: ProjectId | null;
  readonly Row: Row;
}) {
  const { environmentId, projectId, Row } = props;
  return environmentId !== null && projectId !== null ? (
    <FolderRow environmentId={environmentId} projectId={projectId} Row={Row} />
  ) : null;
}

function FolderRow({ environmentId, projectId, Row }: Project & { readonly Row: Row }) {
  const m = useMessages();
  const shown = useAtomValue(
    serverEnvironment.configValueAtom(environmentId),
    serverKeepsFolderLimit,
  );
  const settings = useAtomValue(serverEnvironment.settingsValueAtom(environmentId));
  const canWrite = useEnvironmentScope(environmentId, AuthSettingsWriteScope);
  const save = useAtomCommand(serverEnvironment.updateSettings, "folder limit update");
  if (!shown || !settings) return null;
  const limit = folderLimitOf(settings, projectId);
  return (
    <Row
      label={m(FOLDER_SWITCH_TITLE)}
      value={m(FOLDER_SWITCH_CHOICES.find((choice) => choice.value === limit)!.label)}
      choices={FOLDER_SWITCH_CHOICES.map((choice) => ({
        id: choice.value,
        label: m(choice.label),
        description: m(choice.description),
        disabled: !canWrite,
        selected: choice.value === limit,
        onPress: () => {
          if (choice.value === limit) return;
          const patch = folderLimitPatch(settings, projectId, choice.value);
          void save({ environmentId, input: { patch } });
        },
      }))}
    />
  );
}
