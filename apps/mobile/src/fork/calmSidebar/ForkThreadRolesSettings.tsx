/**
 * Fork (calm sidebar): each connected server's thread roles below the phone's Calm view switch, a
 * row per role that is set, with Remove. A role is given in a thread's menu (Role).
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
import { AuthSettingsWriteScope } from "@t3tools/contracts";
import { Pressable, View } from "react-native";

import { AppText as Text } from "../../components/ui/AppText";
import { Menu } from "../../components/ui/Menu";
import { SettingsSection } from "../../features/settings/components/SettingsSection";
import { useProjects, useThreadShells } from "../../state/entities";
import { useEnvironments } from "../../state/environments";
import { serverEnvironment } from "../../state/server";
import { useEnvironmentsWithScope } from "../../state/session";
import { useAtomCommand } from "../../state/use-atom-command";
import { roleSettingsRows } from "./threadRoleSettings.logic";

export function ForkThreadRolesSettings() {
  const { environments } = useEnvironments();
  const shells = useThreadShells();
  const projects = useProjects();
  const connected = environments.filter(
    (environment) =>
      environment.connection.phase === "connected" &&
      environment.serverConfig?.settings.threadRoles != null,
  );
  const writable = useEnvironmentsWithScope(connected, AuthSettingsWriteScope);
  const updateSettings = useAtomCommand(serverEnvironment.updateSettings, {
    label: "thread roles update",
    reportFailure: true,
  });
  if (connected.length === 0) return null;
  return (
    <View className="gap-3">
      {connected.map((environment) => {
        const environmentId = environment.environmentId;
        const rows = roleSettingsRows({
          roles: environment.serverConfig?.settings.threadRoles,
          assistantKept: environment.serverConfig?.settings.assistant?.enabled === true,
          threads: shells.filter((thread) => thread.environmentId === environmentId),
          projects: projects.filter((project) => project.environmentId === environmentId),
        });
        const canWrite = writable.has(environmentId);
        return (
          <SettingsSection
            key={environmentId}
            title={connected.length === 1 ? "Thread roles" : `Thread roles · ${environment.label}`}
          >
            {rows.length > 0 ? null : (
              <Text className="px-4 py-3 text-sm text-foreground-muted">
                No thread holds a role.
              </Text>
            )}
            {rows.map((row, index) => {
              const content = (
                <View
                  className={
                    index > 0
                      ? "min-h-14 gap-0.5 border-t border-border-subtle px-4 py-3"
                      : "min-h-14 gap-0.5 px-4 py-3"
                  }
                >
                  <Text textRole="body" className="text-foreground">
                    {row.label}
                  </Text>
                  <Text className="text-sm text-foreground-muted">{row.value}</Text>
                  {row.problem === null ? null : (
                    <Text className="text-sm text-warning-foreground">{row.problem}</Text>
                  )}
                </View>
              );
              const remove = canWrite ? row.remove : null;
              if (remove === null) return <View key={row.key}>{content}</View>;
              return (
                <Menu
                  key={row.key}
                  title={row.label}
                  actions={[
                    { id: "remove", title: "Remove role", attributes: { destructive: true } },
                  ]}
                  onPressAction={() =>
                    void updateSettings({ environmentId, input: { patch: remove } })
                  }
                >
                  <Pressable
                    accessibilityRole="button"
                    accessibilityLabel={`${row.label}, ${row.value}`}
                    accessibilityHint="Opens a menu to remove this role"
                    className="active:opacity-70"
                  >
                    {content}
                  </Pressable>
                </Menu>
              );
            })}
          </SettingsSection>
        );
      })}
      <Text className="px-2 text-sm text-foreground-muted">
        The assistant and one orchestrator per project are the threads the calm view keeps on top.
        To give a role, press and hold a thread and pick Role. Tap a role here to remove it. Roles
        are kept on each machine, for every device.
      </Text>
    </View>
  );
}
