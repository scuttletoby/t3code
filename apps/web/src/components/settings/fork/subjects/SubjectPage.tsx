/* oxlint-disable t3code/no-untranslated-copy -- English subjects only, gated by useSubject. */
import { lazy, Suspense, type ReactNode } from "react";
import { useTheme } from "../../../../hooks/useTheme";
import { Button } from "../../../ui/button";
import { toastManager } from "../../../ui/toast";
import {
  SettingsPageContainer,
  SettingsRow,
  SettingsSection,
  SettingResetButton,
  SettingsLoadingNotice,
} from "../../settingsLayout";
import {
  GeneralSettingsPanel,
  ChatSettingsPanel,
  ThreadsSettingsPanel,
  MaintenanceSettingsPanel,
  AboutSettingsPanel,
} from "../../SettingsPanels";
import { SettingsScopeContext, useSettingsScope } from "../../SettingsScopeContext";
import { ProjectDefaultsSettings } from "../../ProjectDefaultsSettings";
import { NotificationSettings } from "../../NotificationSettings";
import { Inside, Part } from "./selection";
import type { Source, Subject } from "./places";
import { useSubject } from "./navigation";

const Fork = lazy(() =>
  import("../ForkSettingsPanel").then((m) => ({ default: m.ForkSettingsPanel })),
);
const Appearance = lazy(() =>
  import("../../AppearanceSettingsPanel").then((m) => ({ default: m.AppearanceSettingsPanel })),
);
const panels = {
  general: GeneralSettingsPanel,
  threads: ThreadsSettingsPanel,
  maintenance: MaintenanceSettingsPanel,
  fork: Fork,
};

function Panel({
  subject,
  source,
  children,
}: {
  subject: Subject;
  source: Source;
  children?: ReactNode;
}) {
  const scope = useSettingsScope();
  const PanelComponent = source === "labs" ? null : panels[source];
  const scoped =
    source === "general" ? { ...scope, deviceOnly: true } : { ...scope, deviceOnly: false };
  return (
    <SettingsScopeContext value={scoped}>
      <Part value={{ subject, source }}>{children ?? (PanelComponent && <PanelComponent />)}</Part>
    </SettingsScopeContext>
  );
}

function LookRow() {
  const { appearanceMode, setAppearanceMode } = useTheme();
  const choose = (mode: typeof appearanceMode) => {
    if (!setAppearanceMode(mode))
      toastManager.add({
        type: "error",
        title: "Couldn't save the appearance",
        actionProps: { children: "Try again", onClick: () => choose(mode) },
      });
  };
  return (
    <SettingsRow
      id="color-scheme"
      title="Light or dark"
      description="System follows this device."
      resetAction={
        appearanceMode !== "system" ? (
          <SettingResetButton
            ariaLabel="Reset appearance to system"
            onClick={() => choose("system")}
          />
        ) : null
      }
      control={
        <div
          role="group"
          aria-label="Light or dark"
          className="inline-flex rounded-lg bg-muted p-0.5"
        >
          {(["system", "light", "dark"] as const).map((mode) => (
            <Button
              key={mode}
              size="sm"
              variant={appearanceMode === mode ? "outline" : "ghost"}
              aria-pressed={appearanceMode === mode}
              onClick={() => choose(mode)}
            >
              {mode === "system" ? "System" : mode === "light" ? "Light" : "Dark"}
            </Button>
          ))}
        </div>
      }
    />
  );
}

function Start() {
  const { connectedEnvironments, configPending } = useSettingsScope();
  return (
    <>
      <div className="px-3 sm:px-4">
        <h2 className="text-xl font-semibold tracking-tight">Settings</h2>
        <p className="mt-1 text-sm text-muted-foreground">
          Search for a setting or choose a subject.
        </p>
      </div>
      <SettingsSection title="On this device">
        <LookRow />
        <Panel source="general" subject="start" />
        <NotificationSettings />
      </SettingsSection>
      <SettingsSection
        title="New threads"
        description={
          connectedEnvironments.length
            ? connectedEnvironments.map((e) => e.label).join(", ")
            : undefined
        }
      >
        {configPending ? (
          <SettingsLoadingNotice />
        ) : connectedEnvironments.length ? (
          <Panel source="threads" subject="start">
            <ProjectDefaultsSettings category="general" />
          </Panel>
        ) : (
          <p className="p-4 text-sm text-muted-foreground">
            Connect a computer to choose agent permissions and a default model.
          </p>
        )}
      </SettingsSection>
    </>
  );
}

function Combined({ subject }: { subject: Subject }) {
  const { connectedEnvironments, scope } = useSettingsScope();
  const canShowServer = connectedEnvironments.length > 0;
  const project = scope.kind === "project" || scope.kind === "checkout";
  const fork = canShowServer &&
    (!project ||
      ["agents", "machines", "tools", "projects", "limits", "help"].includes(subject)) && (
      <Panel subject={subject} source="fork" />
    );
  const threads = canShowServer && <Panel subject={subject} source="threads" />;
  const general = <Panel subject={subject} source="general" />;
  const maintenance = canShowServer && <Panel subject={subject} source="maintenance" />;
  switch (subject) {
    case "start":
      return <Start />;
    case "alerts":
      return general;
    case "look":
      return (
        <>
          {general}
          {fork}
          <Part value={null}>
            <Appearance />
          </Part>
        </>
      );
    case "chat":
      return (
        <>
          <ChatSettingsPanel />
          {general}
        </>
      );
    case "agents":
      return (
        <>
          {threads}
          {fork}
        </>
      );
    case "accounts":
      return (
        <>
          {threads}
          {maintenance}
        </>
      );
    case "limits":
      return (
        <>
          {fork}
          {threads}
          {general}
        </>
      );
    case "upkeep":
      return (
        <>
          {maintenance}
          {fork}
        </>
      );
    case "help":
      return (
        <>
          <AboutSettingsPanel />
          {fork}
          {maintenance}
        </>
      );
    case "projects":
      return (
        <>
          {threads}
          {fork}
        </>
      );
    default:
      return fork;
  }
}

const combinedPaths = new Set(
  ["general", "appearance", "chat", "threads", "fork", "maintenance", "about"].map(
    (name) => "/settings/" + name,
  ),
);

export function SubjectPage({ pathname, children }: { pathname: string; children: ReactNode }) {
  const subject = useSubject(pathname);
  if (!subject) return children;
  if (pathname === "/settings/labs")
    return <Part value={{ source: "labs", subject }}>{children}</Part>;
  if (!combinedPaths.has(pathname)) return children;
  return (
    <SettingsPageContainer key={subject}>
      <Suspense fallback={<SettingsLoadingNotice />}>
        <Inside value>
          <Combined subject={subject} />
        </Inside>
      </Suspense>
    </SettingsPageContainer>
  );
}
