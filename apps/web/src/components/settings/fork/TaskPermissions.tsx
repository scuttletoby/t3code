import {
  SUPERVISED_TASK_HINT,
  scheduledTaskRuntimeMode,
} from "@t3tools/client-runtime/fork/task-permissions";
import type { ProjectId } from "@t3tools/contracts/baseSchemas";
import type { ScheduledTaskModelSource } from "@t3tools/client-runtime/scheduled-task-model";
import { useState, type Dispatch, type SetStateAction } from "react";
import type { DraftState } from "../scheduledTasksSettings.logic";
import { useGT, useMessages } from "gt-react";
import {
  resolveRuntimeModeOptions,
  runtimeModeConfig,
  runtimeModeOptions,
} from "../../chat/runtimeModeConfig";
import { Select, SelectItem, SelectPopup, SelectTrigger, SelectValue } from "../../ui/select";
import { Label } from "../../ui/label";

export function useTaskPermissions(props: {
  readonly source: ScheduledTaskModelSource;
  readonly project: ProjectId | null;
  readonly draft: DraftState;
  readonly setDraft: Dispatch<SetStateAction<DraftState>>;
  readonly isNew: boolean;
  readonly activeInstanceId: string;
  readonly disabled: boolean;
}) {
  const gt = useGT();
  const messages = useMessages();
  const [picked, setPicked] = useState(false);
  const follows = props.isNew && !picked;
  const runtimeMode = scheduledTaskRuntimeMode(
    props.source,
    props.project,
    follows ? null : props.draft.runtimeMode,
  );
  const supported = props.source.providers.find(
    (p) => p.instanceId === props.activeInstanceId,
  )?.supportedRuntimeModes;
  const options = resolveRuntimeModeOptions(
    supported?.length
      ? runtimeModeOptions.filter((mode) => supported.includes(mode))
      : runtimeModeOptions,
    props.source.managedPolicy,
    messages,
  );
  const field = props.draft.threadId ? null : (
    <div className="space-y-1.5">
      <Label htmlFor="scheduled-task-permissions">{gt`Permissions`}</Label>
      <Select
        value={runtimeMode}
        disabled={props.disabled}
        onValueChange={(mode) => {
          if (!mode) return;
          setPicked(true);
          props.setDraft((current) => ({ ...current, runtimeMode: mode }));
        }}
      >
        <SelectTrigger size="sm" id="scheduled-task-permissions">
          <SelectValue>{messages(runtimeModeConfig[runtimeMode].label)}</SelectValue>
        </SelectTrigger>
        <SelectPopup>
          {options.map((option) => (
            <SelectItem
              key={option.mode}
              value={option.mode}
              label={option.label}
              disabled={option.disabledReason !== undefined}
              title={option.disabledReason}
            >
              {option.label}
            </SelectItem>
          ))}
        </SelectPopup>
      </Select>
      {runtimeMode === "approval-required" ? (
        <p className="text-sm text-muted-foreground">{messages(SUPERVISED_TASK_HINT)}</p>
      ) : null}
    </div>
  );
  return { field, override: follows ? { runtimeMode } : {} };
}
