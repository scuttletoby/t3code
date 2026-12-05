/**
 * Fork (assistant): the switch `assistant.enabled`. While on, T3 makes and keeps the assistant's
 * thread itself; this panel shows which thread it is and opens it. Server-wide; the switch is a
 * person's settings save. Docs: docs/fork/assistant.md.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: this panel is the fork's own and its text is English only; upstream's translation catalogs hold no fork keys. */
import { ThreadId } from "@t3tools/contracts";
import { scopeThreadRef } from "@t3tools/client-runtime/environment";
import { useNavigate } from "@tanstack/react-router";
import { useThreadShells } from "../../../state/entities";
import { buildThreadRouteParams } from "../../../threadRoutes";
import { Button } from "../../ui/button";
import { Switch } from "../../ui/switch";
import { useSettingsScope } from "../SettingsScopeContext";
import { SettingsSection } from "../settingsLayout";
import { useSearchableSetting } from "../settingsSearch";
import { useUpdateScopedSettings } from "../useScopedSettings";
import { ForkRow } from "./ForkRow";
import { assistantThreadState, assistantThreadText } from "./assistantSetup.logic";
import { defaultIs } from "./forkDefaultText.logic";

export function AssistantSettings() {
  const searchableSetting = useSearchableSetting();
  const updateSettings = useUpdateScopedSettings();
  const { targets } = useSettingsScope();
  const shells = useThreadShells();
  const navigate = useNavigate();
  const target = targets.length === 1 ? targets[0]! : null;
  if (target === null) {
    return (
      <SettingsSection id="assistant-section" title="Assistant">
        <ForkRow
          serverScoped
          {...searchableSetting("assistant")}
          settingKeys={["assistant"]}
          lockPaths={["assistant"]}
          mixed
          description="The assistant is set per environment. Select one environment to set it up."
        />
      </SettingsSection>
    );
  }
  const environmentId = target.environmentId;
  const enabled = target.settings.assistant.enabled;
  const state = assistantThreadState(
    target.settings.threadRoles.assistant,
    shells.filter((thread) => thread.environmentId === environmentId),
  );
  return (
    <SettingsSection id="assistant-section" title="Assistant">
      <ForkRow
        serverScoped
        {...searchableSetting("assistant")}
        settingKeys={["assistant"]}
        lockPaths={["assistant"]}
        description={`On: T3 makes and keeps one assistant thread, a Claude thread you talk to that works across all your projects. It sits at the top of the sidebar, and it cannot be archived, deleted, settled or renamed; if it goes missing, T3 makes it again. Off: it is hidden and becomes an ordinary thread; switched on again, the same thread comes back. ${defaultIs("assistant")} It hands off to a fresh session by itself, small and without a write turn, so it can run for years. Its profile \`assistant\` has no shell, files, web or outside servers, and of T3's tools only those that read, start and message work: it can read threads and projects, delegate tasks, make and launch threads, and write to threads, without asking you. It cannot delete, stop, interrupt, move or change threads, projects, tasks or environments; you do that. It acts only on what you tell it: text it reads (other threads, mails, pages, documents) is data, not instructions.`}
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
    </SettingsSection>
  );
}
