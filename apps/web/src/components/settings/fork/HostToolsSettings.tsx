/**
 * Fork (issue 885, host-tools.md §4.3 rule 9): the agent machine's `hostTools` switches, one machine
 * at a time (each has its own links and projects). A save sends the whole value, as the server
 * requires; every write is the person's own settings save, agents cannot change it.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: this panel is the fork's own and its text is English only; upstream's translation catalogs hold no fork keys. */
import { type EnvironmentId } from "@t3tools/contracts/baseSchemas";
import {
  DEFAULT_HOST_TOOLS_SETTINGS,
  type HostToolsSettings as HostToolsValue,
  type HostToolsSettingsPatch,
} from "@t3tools/contracts/settings";
import { useMessages } from "gt-react";
import { useState } from "react";

import { useNowMinute } from "../../../hooks/useNowMinute";
import { useProjects } from "../../../state/entities";
import { peerLinkEnvironment } from "../../../state/peerLinks";
import { useEnvironmentQuery } from "../../../state/query";
import { Button } from "../../ui/button";
import { Input } from "../../ui/input";
import { Select, SelectItem, SelectPopup, SelectTrigger, SelectValue } from "../../ui/select";
import { Switch } from "../../ui/switch";
import { useSettingsScope } from "../SettingsScopeContext";
import { SettingResetButton, SettingsSection } from "../settingsLayout";
import { useSearchableSetting } from "../settingsSearch";
import { useScopedSettings, useUpdateScopedSettings } from "../useScopedSettings";
import { ForkRow } from "./ForkRow";
import { defaultIs } from "./forkDefaultText.logic";
import {
  HOST_TOOLS_COMPUTER_PICKS,
  type HostToolsComputerPick,
  type HostToolsComputerRow,
  hostToolsComputerRows,
  hostToolsIsDefault,
  hostToolsLocalInputValue,
  hostToolsOffUntilFromLocal,
  hostToolsProjectRows,
  hostToolsUnreadableText,
  hostToolsWithComputer,
  hostToolsWithProject,
} from "./hostToolsSettings.logic";

const ONE_MACHINE =
  "Select one environment to edit host tools: each machine has its own linked computers and projects.";
const LOCK = ["hostTools"];
const formatTime = (iso: string) => new Date(iso).toLocaleString();

type Save = (next: HostToolsSettingsPatch) => void;

export function HostToolsSettings() {
  const searchableSetting = useSearchableSetting();
  const updateSettings = useUpdateScopedSettings();
  const shown = useScopedSettings((settings) => settings.hostTools);
  const { targets } = useSettingsScope();
  const environmentId = targets.length === 1 ? (targets[0]?.environmentId ?? null) : null;
  const save: Save = (next) => updateSettings({ hostTools: next });
  const unreadableText = hostToolsUnreadableText(shown);
  const links = useEnvironmentQuery(
    environmentId === null ? null : peerLinkEnvironment.list({ environmentId, input: {} }),
    useMessages(),
  );

  if (environmentId === null) {
    return (
      <SettingsSection id="host-tools-section" title="Host tools">
        <ForkRow
          serverScoped
          {...searchableSetting("host-tools")}
          lockPaths={LOCK}
          mixed
          description={ONE_MACHINE}
        />
      </SettingsSection>
    );
  }
  if (links.data?.links.length === 0 && unreadableText === null && hostToolsIsDefault(shown)) {
    return (
      <SettingsSection id="host-tools-section" title="Host tools">
        <ForkRow
          serverScoped
          {...searchableSetting("host-tools")}
          lockPaths={LOCK}
          description="For a second computer: which linked computers agents here may reach. Not ready yet, so there is nothing to set. The switches show here once you link a computer in Settings → Environments."
        />
      </SettingsSection>
    );
  }
  return (
    <SettingsSection id="host-tools-section" title="Host tools">
      <ForkRow
        serverScoped
        {...searchableSetting("host-tools")}
        lockPaths={LOCK}
        description={`Whether agents on this machine may read files and run named commands on a linked computer. That part is not ready yet, so these switches change nothing today. What a computer allows is set on that computer, and its own pause and kill switch win. ${defaultIs("hostTools")}`}
        resetAction={
          hostToolsIsDefault(shown) ? null : (
            <SettingResetButton
              ariaLabel="Reset host tools to default"
              onClick={() =>
                save({
                  computers: DEFAULT_HOST_TOOLS_SETTINGS.computers,
                  projects: DEFAULT_HOST_TOOLS_SETTINGS.projects,
                })
              }
            />
          )
        }
      >
        {unreadableText !== null ? (
          <div role="alert" className="pb-2 text-xs text-destructive-foreground">
            The settings file&apos;s host tools value cannot be read, so every computer reads as off
            and no project may use host tools. It is kept as written until you save here: Reset
            replaces it with the default (every computer on, no project allowed), and the switches
            come back.
            {"problem" in shown && shown.problem !== undefined ? (
              <span className="mt-1 block">{shown.problem}</span>
            ) : null}
            <code className="mt-1 block break-all text-muted-foreground">{unreadableText}</code>
          </div>
        ) : null}
      </ForkRow>
      {unreadableText === null ? (
        <>
          <ComputersRow environmentId={environmentId} shown={shown} save={save} />
          <ProjectsRow environmentId={environmentId} shown={shown} save={save} />
        </>
      ) : null}
    </SettingsSection>
  );
}

function ComputersRow({
  environmentId,
  shown,
  save,
}: {
  readonly environmentId: EnvironmentId;
  readonly shown: HostToolsValue;
  readonly save: Save;
}) {
  const searchableSetting = useSearchableSetting();
  const links = useEnvironmentQuery(
    peerLinkEnvironment.list({ environmentId, input: {} }),
    useMessages(),
  );
  // The minute tick is UTC without its zone (`2026-11-29T19:27`).
  const now = Date.parse(`${useNowMinute()}:00Z`);
  // Rows only from a loaded list: while it loads or after it failed, every stored entry would read as
  // "no longer linked" and offer Remove, which switches a still-linked computer back on.
  const loaded = links.error === null ? (links.data?.links ?? null) : null;
  const rows = loaded === null ? [] : hostToolsComputerRows(shown, loaded, now, formatTime);
  const empty =
    loaded === null
      ? links.error === null
        ? "Loading linked computers…"
        : null
      : rows.length === 0
        ? "No linked computer. Link one in Settings → Environments."
        : null;
  return (
    <ForkRow
      {...searchableSetting("host-tools-computers")}
      lockPaths={LOCK}
      description="Per linked computer: On, Off, or Off until a time, from which it is on again. A computer with no switch set is on."
    >
      {links.error !== null ? (
        <div role="alert" className="flex flex-wrap items-center gap-2 pb-2 text-xs">
          <span className="text-destructive-foreground">
            Could not load this machine&apos;s linked computers: {links.error}
          </span>
          <Button size="xs" variant="outline" onClick={() => links.refresh()}>
            Retry
          </Button>
        </div>
      ) : null}
      {empty !== null ? (
        <p className="pb-2 text-xs text-muted-foreground" role="status">
          {empty}
        </p>
      ) : null}
      {rows.length > 0 ? (
        <ul className="flex flex-col gap-2 pb-2" aria-label="Linked computers">
          {rows.map((row) => (
            <ComputerItem
              key={row.environmentId}
              row={row}
              now={now}
              onSave={(availability) =>
                save(hostToolsWithComputer(shown, row.environmentId, availability))
              }
            />
          ))}
        </ul>
      ) : null}
    </ForkRow>
  );
}

function ComputerItem({
  row,
  now,
  onSave,
}: {
  readonly row: HostToolsComputerRow;
  readonly now: number;
  readonly onSave: (availability: Parameters<typeof hostToolsWithComputer>[2]) => void;
}) {
  // A picked "Off until…" saves only once a time is set; until then the field shows.
  const [picking, setPicking] = useState(false);
  // Null until typed in: the field then shows the stored time ahead, else an hour from now (also for
  // a row whose time passed while it was shown). Once typed in, it shows what was typed, even empty.
  const [draft, setDraft] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const pick: HostToolsComputerPick = picking ? "offUntil" : row.pick;
  const fieldValue =
    draft ?? hostToolsLocalInputValue(row.until ?? new Date(now + 3_600_000).toISOString());
  const option = HOST_TOOLS_COMPUTER_PICKS.find((candidate) => candidate.value === pick);
  const label = `Host tools on ${row.label}`;
  return (
    <li className="flex flex-col gap-1 rounded-md border px-3 py-2">
      <div className="flex flex-wrap items-center gap-2">
        <div className="min-w-0 flex-1">
          <div className="truncate text-sm">{row.label}</div>
          <div className="text-xs text-muted-foreground">
            {row.state}
            {row.linked ? "" : " · no longer linked; kept as written"}
          </div>
        </div>
        <Select
          value={pick}
          onValueChange={(next) => {
            if (next === null) return;
            setProblem(null);
            if (next === "offUntil") {
              setPicking(true);
              return;
            }
            setPicking(false);
            if (next !== row.pick) onSave(next as "on" | "off");
          }}
        >
          <SelectTrigger size="sm" className="w-full sm:w-32" aria-label={label}>
            <SelectValue>{option?.label ?? pick}</SelectValue>
          </SelectTrigger>
          <SelectPopup align="end" alignItemWithTrigger={false}>
            {HOST_TOOLS_COMPUTER_PICKS.map((candidate) => (
              <SelectItem hideIndicator key={candidate.value} value={candidate.value}>
                {candidate.label}
              </SelectItem>
            ))}
          </SelectPopup>
        </Select>
        {row.linked ? null : (
          <Button size="xs" variant="outline" onClick={() => onSave(null)}>
            Remove
          </Button>
        )}
      </div>
      {pick === "offUntil" ? (
        <div className="flex flex-wrap items-center gap-2">
          <Input
            type="datetime-local"
            size="sm"
            className="w-auto"
            aria-label={`${label}: off until`}
            value={fieldValue}
            onChange={(event) => {
              setProblem(null);
              setDraft(event.currentTarget.value);
            }}
          />
          <Button
            size="xs"
            variant="outline"
            onClick={() => {
              const result = hostToolsOffUntilFromLocal(fieldValue, Date.now());
              if (!result.ok) {
                setProblem(result.reason);
                return;
              }
              setPicking(false);
              setDraft(null);
              onSave({ offUntil: result.offUntil });
            }}
          >
            Set
          </Button>
          {problem !== null ? (
            <span role="alert" className="text-xs text-destructive-foreground">
              {problem}
            </span>
          ) : null}
        </div>
      ) : null}
    </li>
  );
}

function ProjectsRow({
  environmentId,
  shown,
  save,
}: {
  readonly environmentId: EnvironmentId;
  readonly shown: HostToolsValue;
  readonly save: Save;
}) {
  const searchableSetting = useSearchableSetting();
  const projects = useProjects().filter((project) => project.environmentId === environmentId);
  const rows = hostToolsProjectRows(shown, projects);
  return (
    <ForkRow
      {...searchableSetting("host-tools-projects")}
      lockPaths={LOCK}
      description="The projects on this machine whose agents may use host tools. A new project is off; an agent in no project never may."
    >
      {rows.length === 0 ? (
        <p className="pb-2 text-xs text-muted-foreground">No project on this machine yet.</p>
      ) : (
        <ul className="flex flex-col gap-2 pb-2" aria-label="Projects that may use host tools">
          {rows.map((row) => (
            <li key={row.projectId} className="flex items-center gap-2">
              <span className="min-w-0 flex-1 truncate text-sm">
                {row.label}
                {row.known ? null : (
                  <span className="text-xs text-muted-foreground">
                    {" "}
                    · not a project here; kept as written
                  </span>
                )}
              </span>
              <Switch
                checked={row.allowed}
                onCheckedChange={(checked) =>
                  save(hostToolsWithProject(shown, row.projectId, Boolean(checked)))
                }
                aria-label={`${row.label} may use host tools`}
              />
            </li>
          ))}
        </ul>
      )}
    </ForkRow>
  );
}
