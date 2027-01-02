/* oxlint-disable t3code/no-untranslated-copy -- English subjects only, gated by useSubject. */
import { Link, useLocation } from "@tanstack/react-router";
import { lazy, Suspense, type ReactNode } from "react";
import { DEFAULT_APPEARANCE } from "../../../../hooks/forkDefaultLook";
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
import { unknownAnchor, type Source, type Subject } from "./places";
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
  about: AboutSettingsPanel,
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
    source === "general" || source === "about"
      ? { ...scope, deviceOnly: true }
      : { ...scope, deviceOnly: false };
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
        appearanceMode !== DEFAULT_APPEARANCE ? (
          <SettingResetButton
            ariaLabel="Reset appearance to default"
            onClick={() => choose(DEFAULT_APPEARANCE)}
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
  const context = useSettingsScope();
  const { connectedEnvironments, configPending, scope } = context;
  return (
    <>
      <SettingsSection title="Everyday settings">
        <LookRow />
        <Panel source="general" subject="start" />
        <NotificationSettings />
      </SettingsSection>
      <SettingsScopeContext value={{ ...context, deviceOnly: false }}>
        <SettingsSection
          title="New threads"
          headerAction={
            <Link
              to="/settings/providers"
              className="text-xs font-medium text-primary hover:underline"
            >
              Set up AI accounts
            </Link>
          }
        >
          {scope.kind === "unavailable" ? (
            <p className="p-4 text-sm text-muted-foreground">{scope.message}</p>
          ) : configPending ? (
            <SettingsLoadingNotice />
          ) : connectedEnvironments.length ? (
            <Panel source="threads" subject="start">
              <ProjectDefaultsSettings category="general" />
            </Panel>
          ) : (
            <Connect />
          )}
        </SettingsSection>
      </SettingsScopeContext>
    </>
  );
}

function Connect() {
  return (
    <p className="p-4 text-sm text-muted-foreground">
      <Link to="/settings/connections" className="underline">
        Connect a computer
      </Link>{" "}
      to choose agent permissions and a default model.
    </p>
  );
}

function Combined({ subject }: { subject: Subject }) {
  const { connectedEnvironments, scope, configPending } = useSettingsScope();
  const canShowServer =
    scope.kind !== "unavailable" && !configPending && connectedEnvironments.length > 0;
  if (!canShowServer && !["start", "look", "chat", "help", "alerts", "upkeep"].includes(subject)) {
    return configPending ? <SettingsLoadingNotice /> : <Connect />;
  }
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
          <Panel subject={subject} source="about" />
          {maintenance}
          {fork}
        </>
      );
    case "help":
      return (
        <>
          <Panel subject={subject} source="about" />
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
      return (
        fork || (
          <p className="px-4 text-sm text-muted-foreground">
            Select all projects to see these settings.
          </p>
        )
      );
  }
}

const combinedPaths = new Set(
  ["general", "appearance", "chat", "threads", "fork", "maintenance", "about"].map(
    (name) => "/settings/" + name,
  ),
);

export function SubjectPage({ pathname, children }: { pathname: string; children: ReactNode }) {
  const subject = useSubject(pathname);
  const hash = useLocation({ select: (location) => location.hash });
  // A link from a newer build can point inside a block whose new row we do
  // not know yet. Let the original route reveal it, including its own folds.
  if (!subject || unknownAnchor(pathname, hash)) return children;
  pathname = pathname.replace(/\/+$/, "");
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
