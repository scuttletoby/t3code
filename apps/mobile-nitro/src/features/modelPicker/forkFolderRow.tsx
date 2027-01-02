/** Fork: may work in this project change files outside it? One row beside the access mode. */
import { useAtomValue } from "@effect/atom-react";
import {
  FOLDER_SWITCH_CHOICES,
  FOLDER_SWITCH_TITLE,
  folderLimitOf,
  folderLimitPatch,
  serverKeepsFolderLimit,
} from "@t3tools/client-runtime/fork/folder-switch";
import { runAtomCommand } from "@t3tools/client-runtime/state/runtime";
import { AuthSettingsWriteScope, type EnvironmentId, type ProjectId } from "@t3tools/contracts";
import type { ComponentType } from "react";

import { useMessages } from "../../i18n/messages.ts";
import { appAtomRegistry } from "../../state/registry.ts";
import { readEnvironmentScope, serverEnvironment } from "../../state/server.ts";

type Row = ComponentType<{
  readonly label: string;
  readonly value: string;
  readonly items: ReadonlyArray<{ id: string; title: string; on: boolean }>;
  readonly onSelect: (id: string) => void;
}>;

/** The option card's rows: one while a project is known, else none. */
export const forkFolderRows = (
  environmentId: EnvironmentId | undefined,
  projectId: ProjectId | null,
  Row: Row,
) =>
  environmentId !== undefined && projectId !== null
    ? [
        {
          key: "folder-limit",
          node: <FolderRow environmentId={environmentId} projectId={projectId} Row={Row} />,
        },
      ]
    : [];

function FolderRow(props: {
  readonly environmentId: EnvironmentId;
  readonly projectId: ProjectId;
  readonly Row: Row;
}) {
  const { environmentId, projectId, Row } = props;
  const m = useMessages();
  const shown = useAtomValue(
    serverEnvironment.configValueAtom(environmentId),
    serverKeepsFolderLimit,
  );
  const settings = useAtomValue(serverEnvironment.settingsValueAtom(environmentId));
  if (!shown || !settings) return null;
  const limit = folderLimitOf(settings, projectId);
  return (
    <Row
      label={m(FOLDER_SWITCH_TITLE)}
      value={m(FOLDER_SWITCH_CHOICES.find((choice) => choice.value === limit)!.label)}
      items={FOLDER_SWITCH_CHOICES.map((choice) => ({
        id: choice.value,
        title: m(choice.label),
        on: choice.value === limit,
      }))}
      onSelect={(id) => {
        const next = FOLDER_SWITCH_CHOICES.find((choice) => choice.value === id)?.value;
        if (next === undefined || next === limit) return;
        if (!readEnvironmentScope(environmentId, AuthSettingsWriteScope)) return;
        void runAtomCommand(appAtomRegistry, serverEnvironment.updateSettings, {
          environmentId,
          input: { patch: folderLimitPatch(settings, projectId, next) },
        });
      }}
    />
  );
}
