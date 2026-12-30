import { Link } from "@tanstack/react-router";
import { useStableCallback } from "../../../hooks/useStableCallback";
import { createEnvironmentRpcCommand } from "@t3tools/client-runtime/state/runtime";
import { type EnvironmentId } from "@t3tools/contracts/baseSchemas";
import {
  ProviderDriverKind,
  type ProviderInstanceConfig,
} from "@t3tools/contracts/providerInstance";
import {
  LOCAL_MODEL_INSTANCE,
  type LocalModelMode,
  type LocalModelReport,
  type LocalModelWish,
} from "@t3tools/contracts/rpc";
import { type ServerProvider } from "@t3tools/contracts/server";

import { T, useGT } from "gt-react";
import { CpuIcon } from "lucide-react";
import { useEffect, useId, useState } from "react";
import { connectionAtomRuntime } from "../../../connection/runtime";
import { useAtomCommand } from "../../../state/use-atom-command";
import { Button } from "../../ui/button";
import { Select, SelectItem, SelectPopup, SelectTrigger, SelectValue } from "../../ui/select";
import { Switch } from "../../ui/switch";
import { SettingsRow, SettingsSection } from "../settingsLayout";

const localModel = createEnvironmentRpcCommand(connectionAtomRuntime, {
  label: "environment-data:fork:local-model",
  tag: "fork.localModel",
});

export const localDriver = ProviderDriverKind.make("pi");
export const localSlot = {
  instanceId: LOCAL_MODEL_INSTANCE,
  driver: localDriver,
  isDefault: false,
  explicitInstance: undefined,
};

function localChoice(instance: ProviderInstanceConfig | undefined) {
  const config = instance?.config;
  if (
    instance?.driver !== localDriver ||
    !config ||
    typeof config !== "object" ||
    !("managedLocal" in config)
  )
    return;
  const choice = config.managedLocal;
  if (
    choice &&
    typeof choice === "object" &&
    "mode" in choice &&
    (choice.mode === "room" || choice.mode === "full") &&
    "model" in choice &&
    typeof choice.model === "string"
  )
    return { mode: choice.mode, model: choice.model } as const;
  return;
}

export function isLocalRow(id: string, instance: ProviderInstanceConfig | undefined) {
  return id === localSlot.instanceId && (!instance || !!localChoice(instance));
}

export function renderLocalRow(input: {
  view: "list" | "editor";
  selected: boolean;
  select: () => void;
  target: EnvironmentId;
  instance: ProviderInstanceConfig | undefined;
  providers: ReadonlyArray<ServerProvider>;
  readOnly: boolean;
  save: (next: ProviderInstanceConfig) => Promise<boolean>;
}) {
  if (input.view === "list")
    return (
      <LocalModelItem
        key={localSlot.instanceId}
        selected={input.selected}
        onSelect={input.select}
      />
    );
  return (
    <LocalModelSettings
      key={input.target}
      environmentId={input.target}
      instance={input.instance}
      provider={input.providers.find((provider) => provider.instanceId === localSlot.instanceId)}
      readOnly={input.readOnly}
      onSave={input.save}
    />
  );
}

function LocalModelItem({ selected, onSelect }: { selected: boolean; onSelect: () => void }) {
  return (
    <button
      type="button"
      aria-pressed={selected}
      onClick={onSelect}
      className="flex min-h-18 w-full cursor-pointer items-center gap-3 px-3 py-3 text-left text-sm font-medium hover:bg-muted/25 aria-pressed:bg-foreground/[0.06] sm:px-4"
    >
      <CpuIcon className="size-4 shrink-0" />
      <T>Local model</T>
    </button>
  );
}

function LocalModelSettings({
  environmentId,
  instance,
  provider,
  onSave,
  readOnly,
}: {
  environmentId: EnvironmentId;
  instance: ProviderInstanceConfig | undefined;
  provider: ServerProvider | undefined;
  onSave: (next: ProviderInstanceConfig) => Promise<boolean>;
  readOnly: boolean;
}) {
  const gt = useGT();
  const choice = localChoice(instance);
  const [mode, setMode] = useState<LocalModelMode>(choice?.mode ?? "room");
  const [wish, setWish] = useState<LocalModelWish>("Coding");
  const [check, setCheck] = useState(0);
  const wishes = { Coding: gt`Coding`, "Writing and questions": gt`Writing and questions` };
  const stop = useAtomCommand(localModel);
  const enabled = instance?.enabled === true;
  const ready = enabled && provider?.status === "ready";
  const failed = provider?.status === "error";
  return (
    <SettingsSection title={gt`Local model`}>
      <SettingsRow
        title={gt`Run on this computer`}
        description={gt`No account needed. Good for small edits and first drafts of tests. Check its work. Supervised asks before edits and commands. Reads can reach outside the project.`}
      />
      {enabled && instance ? (
        <>
          <SettingsRow
            title={provider?.models[0]?.name ?? gt`Setup`}
            description={
              <span role="status">{provider?.message ?? gt`Checking this computer…`}</span>
            }
            control={
              ready ? (
                <Button
                  size="sm"
                  variant="outline"
                  disabled={readOnly}
                  onClick={() => void stop({ environmentId, input: { action: "stop", mode } })}
                >
                  <T>Stop model</T>
                </Button>
              ) : undefined
            }
          />
          <SettingsRow
            title={ready ? gt`Use local model` : gt`Local files`}
            description={
              ready
                ? gt`Pick Local model in a new thread. The model starts with a message and stops after five quiet minutes.`
                : gt`Files are kept so you can resume.`
            }
            control={
              <Button
                size="sm"
                variant="outline"
                disabled={readOnly}
                onClick={() => void onSave({ ...instance, enabled: false })}
              >
                {ready ? gt`Turn off` : failed ? gt`Back to setup` : gt`Pause download`}
              </Button>
            }
          />
        </>
      ) : !readOnly ? (
        <>
          <SettingsRow
            title={gt`Use all of this computer`}
            description={gt`Leave this off to keep room for other programs. Only setting up a model starts a download.`}
            control={
              <Switch
                aria-label={gt`Use all of this computer`}
                checked={mode === "full"}
                onCheckedChange={(value) => setMode(value ? "full" : "room")}
              />
            }
          />
        </>
      ) : null}
      {!readOnly && (!enabled || ready || failed) ? (
        <>
          <SettingsRow
            title={gt`This computer`}
            description={
              enabled ? gt`Go back to setup or turn off the local model to change it.` : undefined
            }
            control={
              <Button
                size="sm"
                variant="outline"
                onClick={() => setCheck((value) => value + 1)}
              >{gt`Check again`}</Button>
            }
          />
          {!enabled || check > 0 ? (
            <>
              <SettingsRow
                title={gt`What do you want to do?`}
                control={
                  <Select
                    value={wish}
                    onValueChange={(value) => {
                      if (value) setWish(value);
                    }}
                  >
                    <SelectTrigger size="sm" aria-label={gt`What do you want to do?`}>
                      <SelectValue>{wishes[wish]}</SelectValue>
                    </SelectTrigger>
                    <SelectPopup align="end" alignItemWithTrigger={false}>
                      <SelectItem value="Coding">{wishes.Coding}</SelectItem>
                      <SelectItem value="Writing and questions">
                        {wishes["Writing and questions"]}
                      </SelectItem>
                    </SelectPopup>
                  </Select>
                }
              />
              <Suggestions
                key={`${mode}-${wish}-${check}`}
                wish={wish}
                labels={wishes}
                environmentId={environmentId}
                mode={mode}
                save={enabled ? undefined : onSave}
                previous={choice?.model}
              />
            </>
          ) : null}
        </>
      ) : null}
    </SettingsSection>
  );
}

function useLocalReport(environmentId: EnvironmentId, mode: LocalModelMode, wish?: LocalModelWish) {
  const inspect = useStableCallback(useAtomCommand(localModel, { reportFailure: false }));
  const [result, setResult] = useState<LocalModelReport | null>();
  // oxlint-disable-next-line t3code/no-unreasoned-state-sync -- Read the selected server's current hardware when setup opens or its memory mode changes.
  useEffect(() => {
    const controller = new AbortController();
    void inspect(
      { environmentId, input: { action: "inspect", mode, ...(wish ? { wish } : {}) } },
      { signal: controller.signal },
    ).then((response) => {
      if (!controller.signal.aborted)
        setResult(response._tag === "Success" ? response.value : null);
    });
    return () => controller.abort();
  }, [environmentId, mode, wish, inspect]);
  return result;
}

export function LocalModelOffer({ environmentId }: { environmentId: EnvironmentId }) {
  const gt = useGT();
  const report = useLocalReport(environmentId, "room");
  if (!report?.choices.some((choice) => choice.fits)) return null;
  return (
    <div className="flex items-center gap-3 py-1">
      <CpuIcon className="size-4 shrink-0" />
      <div className="min-w-0 flex-1">
        <span className="text-sm font-medium">
          <T>Local model</T>
        </span>
        <p className="text-xs text-muted-foreground">
          <T>Runs on this computer, no account needed.</T>
        </p>
      </div>
      <Button
        size="xs"
        variant="outline"
        aria-label={gt`Set up local model`}
        render={
          <Link
            to="/settings/providers"
            search={{ environmentId, instanceId: LOCAL_MODEL_INSTANCE }}
          />
        }
      >
        <T>Set up</T>
      </Button>
    </div>
  );
}

function Suggestions({
  wish,
  labels,
  environmentId,
  mode,
  save,
  previous,
}: {
  environmentId: EnvironmentId;
  mode: LocalModelMode;
  wish: LocalModelWish;
  labels: Record<LocalModelWish, string>;
  save: ((next: ProviderInstanceConfig) => Promise<boolean>) | undefined;
  previous: string | undefined;
}) {
  const gt = useGT();
  const prefix = useId();
  const result = useLocalReport(environmentId, mode, wish);
  if (!result)
    return (
      <SettingsRow
        title={
          result === null
            ? gt`Could not check this computer. Make sure the server supports local models.`
            : gt`Checking this computer…`
        }
      />
    );
  return (
    <>
      <SettingsRow
        title={<span role="status">{result.summary}</span>}
        description={
          result.choices.length && !result.choices.some((item) => item.suggested)
            ? gt`No model fits this task right now.`
            : undefined
        }
      />
      {previous && result.choices.length && !result.choices.some((item) => item.id === previous) ? (
        <SettingsRow
          title={gt`Your previous model is no longer available. Choose another model.`}
        />
      ) : null}
      {result.choices.map((item) => (
        <SettingsRow
          key={item.id}
          title={
            <span className={item.fits ? undefined : "text-muted-foreground"}>{item.name}</span>
          }
          description={
            <span id={`${prefix}-${item.id}`}>
              {item.abilities?.length ? (
                <span className="block">
                  {item.abilities.map((ability) => labels[ability]).join(" · ")}
                </span>
              ) : null}
              {item.suggested ? (
                <strong>
                  <T>Suggested for this computer. </T>
                </strong>
              ) : null}
              {item.reason} {gt`${{ size: item.downloadGB }} GB to download.`}
            </span>
          }
          control={
            save ? (
              <Button
                size="sm"
                variant={item.suggested ? "default" : "outline"}
                aria-describedby={`${prefix}-${item.id}`}
                aria-disabled={!item.fits}
                onClick={
                  !item.fits
                    ? undefined
                    : () =>
                        void save({
                          driver: localDriver,
                          displayName: "Local model",
                          enabled: true,
                          usageAccess: "denied",
                          config: {
                            managedLocal: { mode, model: item.id },
                            binaryPath: "t3-managed-local",
                          },
                        })
                }
              >
                {previous === item.id ? gt`Resume` : gt`Set up`}
                <span className="sr-only"> {item.name}</span>
              </Button>
            ) : undefined
          }
        />
      ))}
    </>
  );
}
