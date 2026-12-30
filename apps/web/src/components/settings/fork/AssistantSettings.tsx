/**
 * Fork (assistant): the switch `assistant.enabled` (server-wide; T3 then keeps the thread, shown
 * here with Open), and "Assistant home" (`assistant.home`, fork issue 1598), saved on every server
 * this device may change so all name the same one. Docs: docs/fork/assistant.md.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: this panel is the fork's own and its text is English only; upstream's translation catalogs hold no fork keys. */
import { useGT } from "gt-react";
import { useAtomValue } from "@effect/atom-react";
import { AuthSettingsWriteScope } from "@t3tools/contracts/auth";
import { ThreadId } from "@t3tools/contracts/baseSchemas";
import { scopeThreadRef } from "@t3tools/client-runtime/environment";
import { runAtomCommand } from "@t3tools/client-runtime/state/runtime";
import { useNavigate } from "@tanstack/react-router";
import { appAtomRegistry } from "../../../rpc/atomRegistry";
import { serverEnvironment } from "../../../state/server";
import { readEnvironmentScope } from "../../../state/session";
import { useThreadShells } from "../../fork/forkThreadShells";
import { buildThreadRouteParams } from "../../../threadRoutes";
import { forkAssistantHomeAtom } from "../../fork/calmSidebar/threadRolesAtom";
import { Button } from "../../ui/button";
import { Select, SelectItem, SelectPopup, SelectTrigger, SelectValue } from "../../ui/select";
import { Switch } from "../../ui/switch";
import { useSettingsScope } from "../SettingsScopeContext";
import { settingsScopeEnvironmentLabels } from "../settingsScopeAxis";
import { useSearchableSetting } from "../settingsSearch";
import { useUpdateScopedSettings } from "../useScopedSettings";
import { ForkRow } from "./ForkRow";
import { assistantThreadState, assistantThreadText } from "./assistantSetup.logic";
import { defaultIs } from "./forkDefaultText.logic";

const AUTOMATIC = "automatic";

/** Where the one assistant lives (fork issue 1598): saved on every server, whatever the scope. */
function AssistantHomeRow() {
  const searchableSetting = useSearchableSetting();
  const { environments } = useSettingsScope();
  const view = useAtomValue(forkAssistantHomeAtom);
  const onlyHere = environments.length === 1 && view.home === null && !view.conflict;
  const labelOf = (environmentId: string) => {
    const environment = environments.find((entry) => entry.environmentId === environmentId);
    if (environment === undefined) return "Another device";
    const { primary, secondary } = settingsScopeEnvironmentLabels(environment, environments);
    return secondary ? `${primary} (${secondary})` : primary;
  };
  const value = view.conflict || view.home === null ? AUTOMATIC : view.home;
  const save = (next: string) => {
    const home = next === AUTOMATIC ? null : next;
    for (const { environmentId } of environments) {
      if (!readEnvironmentScope(environmentId, AuthSettingsWriteScope)) continue;
      void runAtomCommand(
        appAtomRegistry,
        serverEnvironment.updateSettings,
        { environmentId, input: { patch: { assistant: { home } } } },
        { reportFailure: false },
      );
    }
  };
  return (
    <ForkRow
      {...searchableSetting("assistant-home")}
      settingKeys={["assistant"]}
      lockPaths={["assistant"]}
      description={
        onlyHere
          ? "The computer the Assistant runs on. This is your only one, so it runs here. With more computers, you choose one for all of them."
          : `There is one assistant for all your devices. It lives on its home: its turns, scheduled tasks and sub-agents run there, and the other devices open the same thread and keep a copy, so you can still read it while the home is off. Automatic: the always-on server, once T3 knows which one it is; until then each device keeps its own. A device that is not the home hides its own assistant (archived, never deleted); made the home again, it comes back.${view.conflict ? " Your servers name different homes: pick one here." : ""}`
      }
      control={
        onlyHere ? null : (
          <Select
            value={value}
            onValueChange={(next) => {
              if (next !== null && next !== value) save(next);
            }}
          >
            <SelectTrigger size="sm" className="w-full sm:w-48" aria-label="Assistant home">
              <SelectValue>{value === AUTOMATIC ? "Automatic" : labelOf(value)}</SelectValue>
            </SelectTrigger>
            <SelectPopup align="end" alignItemWithTrigger={false}>
              <SelectItem hideIndicator value={AUTOMATIC}>
                Automatic
              </SelectItem>
              {environments.map((environment) => (
                <SelectItem
                  hideIndicator
                  key={environment.environmentId}
                  value={environment.environmentId}
                >
                  {labelOf(environment.environmentId)}
                </SelectItem>
              ))}
            </SelectPopup>
          </Select>
        )
      }
    />
  );
}

export function AssistantRows() {
  return (
    <>
      <AssistantHomeRow />
      <AssistantServerRows />
    </>
  );
}

function AssistantServerRows() {
  const gt = useGT();
  const searchableSetting = useSearchableSetting();
  const updateSettings = useUpdateScopedSettings();
  const { targets } = useSettingsScope();
  const shells = useThreadShells();
  const navigate = useNavigate();
  const target = targets.length === 1 ? targets[0]! : null;
  if (target === null) {
    return (
      <ForkRow
        serverScoped
        {...searchableSetting("assistant")}
        settingKeys={["assistant"]}
        lockPaths={["assistant"]}
        mixed
        description="The assistant is set per environment. Select one environment to set it up."
      />
    );
  }
  const environmentId = target.environmentId;
  const enabled = target.settings.assistant.enabled;
  const state = assistantThreadState(
    target.settings.threadRoles.assistant,
    shells.filter((thread) => thread.environmentId === environmentId),
  );
  return (
    <>
      <ForkRow
        serverScoped
        {...searchableSetting("assistant")}
        settingKeys={["assistant"]}
        lockPaths={["assistant"]}
        description={[
          gt`The assistant can read threads across projects, send messages and start work. A new assistant uses your default permission mode. You can change it in the thread. Replies use your Claude or Codex account. Your own MCP servers are off for this thread. Turn this off to hide the shortcut and allow renaming, archiving or deleting the thread.`,
          defaultIs("assistant"),
        ].join(" ")}
        control={
          <Switch
            checked={enabled}
            onCheckedChange={(checked) =>
              updateSettings({ assistant: { enabled: Boolean(checked) } })
            }
            aria-label="Keep an assistant thread"
          />
        }
      />
      {enabled ? (
        <ForkRow
          serverScoped
          {...searchableSetting("assistant-thread")}
          settingKeys={["threadRoles"]}
          lockPaths={["threadRoles", "mcpThreadProfiles"]}
          description={assistantThreadText(state)}
          control={
            state.kind === "ok" ? (
              <Button
                size="sm"
                variant="outline"
                onClick={() =>
                  void navigate({
                    to: "/$environmentId/$threadId",
                    params: buildThreadRouteParams(
                      scopeThreadRef(environmentId, ThreadId.make(state.threadId)),
                    ),
                  })
                }
              >
                Open
              </Button>
            ) : undefined
          }
        />
      ) : null}
    </>
  );
}
