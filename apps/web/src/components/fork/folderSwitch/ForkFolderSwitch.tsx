/** Fork: may work in this project change files outside it? One control beside the access mode. */
import {
  FOLDER_SWITCH_CHOICES,
  FOLDER_SWITCH_TITLE,
  folderLimitOf,
  folderLimitPatch,
  serverKeepsFolderLimit,
} from "@t3tools/client-runtime/fork/folder-switch";
import {
  AuthSettingsWriteScope,
  type EnvironmentId,
  type FolderLimit,
  type ProjectId,
} from "@t3tools/contracts";
import { useAtomValue } from "@effect/atom-react";
import { useMessages } from "gt-react";
import { FolderLockIcon, FolderOpenIcon } from "lucide-react";

import { serverEnvironment } from "../../../state/server";
import { useEnvironmentScope } from "../../../state/session";
import { useAtomCommand } from "../../../state/use-atom-command";
import { ComposerContextLabel } from "../../ComposerContextLabel";
import { ComposerControl } from "../../chat/ComposerControl";
import { useComposerMenuProps } from "../../chat/composerEventScope";
import {
  Menu,
  MenuGroup,
  MenuGroupLabel,
  MenuPopup,
  MenuRadioGroup,
  MenuRadioItem,
  MenuTrigger,
} from "../../ui/menu";
import { SharedTooltipTrigger } from "../../ui/shared-tooltip";

type Props = { readonly environmentId: EnvironmentId; readonly projectId: ProjectId | null };

export function ForkFolderSwitch({ environmentId, projectId }: Props) {
  const shown = useAtomValue(
    serverEnvironment.configValueAtom(environmentId),
    serverKeepsFolderLimit,
  );
  return shown && projectId !== null ? (
    <FolderSwitch environmentId={environmentId} projectId={projectId} />
  ) : null;
}

function FolderSwitch(props: { environmentId: EnvironmentId; projectId: ProjectId }) {
  const m = useMessages();
  const menuProps = useComposerMenuProps();
  const settings = useAtomValue(serverEnvironment.settingsValueAtom(props.environmentId));
  const canWrite = useEnvironmentScope(props.environmentId, AuthSettingsWriteScope);
  const save = useAtomCommand(serverEnvironment.updateSettings, "folder limit update");
  if (!settings) return null;
  const limit = folderLimitOf(settings, props.projectId);
  const current = FOLDER_SWITCH_CHOICES.find((choice) => choice.value === limit)!;
  const Icon = limit === "only" ? FolderLockIcon : FolderOpenIcon;
  const title = m(FOLDER_SWITCH_TITLE);
  return (
    <Menu>
      <SharedTooltipTrigger
        render={
          <MenuTrigger
            render={
              <ComposerControl
                size="xs"
                className="min-w-0 shrink-0"
                aria-label={`${title}: ${m(current.label)}`}
                data-composer-context-control
              />
            }
          />
        }
        label={title}
      >
        <Icon aria-hidden="true" className="size-3" />
        {/* On a phone the icon alone, so the controls beside it keep their names. */}
        <span className="contents @max-md/composer-surface:hidden">
          <ComposerContextLabel>{m(current.label)}</ComposerContextLabel>
        </span>
      </SharedTooltipTrigger>
      <MenuPopup side="top" align="end" {...menuProps}>
        <MenuGroup className="w-72">
          <MenuGroupLabel>{title}</MenuGroupLabel>
          <MenuRadioGroup
            value={limit}
            onValueChange={(next: FolderLimit) => {
              if (next === limit) return;
              void save({
                environmentId: props.environmentId,
                input: { patch: folderLimitPatch(settings, props.projectId, next) },
              });
            }}
          >
            {FOLDER_SWITCH_CHOICES.map((choice) => (
              <MenuRadioItem
                key={choice.value}
                value={choice.value}
                disabled={!canWrite}
                closeOnClick
              >
                <span className="grid gap-0.5 py-0.5">
                  <span>{m(choice.label)}</span>
                  <span className="text-muted-foreground text-xs leading-4">
                    {m(choice.description)}
                  </span>
                </span>
              </MenuRadioItem>
            ))}
          </MenuRadioGroup>
        </MenuGroup>
      </MenuPopup>
    </Menu>
  );
}
