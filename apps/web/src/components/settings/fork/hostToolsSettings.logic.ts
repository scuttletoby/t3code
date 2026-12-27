/**
 * Fork (issue 885, host-tools.md §4.3 rule 9): what the Host tools section shows for the agent
 * machine's `hostTools` switches, and the whole value each change saves. A save always names both
 * fields (the server refuses one that does not), and a computer switched on loses its entry, since no
 * entry is on.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: this panel is the fork's own and its text is English only; upstream's translation catalogs hold no fork keys. */
import type {
  HostToolsComputerAvailability,
  HostToolsSettings,
  HostToolsSettingsPatch,
} from "@t3tools/contracts/settings";

/** What the person picks for one computer. */
export type HostToolsComputerPick = "on" | "off" | "offUntil";

export const HOST_TOOLS_COMPUTER_PICKS: ReadonlyArray<{
  readonly value: HostToolsComputerPick;
  readonly label: string;
}> = [
  { value: "on", label: "On" },
  { value: "off", label: "Off" },
  { value: "offUntil", label: "Off until…" },
];

export interface HostToolsComputerRow {
  readonly environmentId: string;
  /** The link's name, else the id. */
  readonly label: string;
  /** Listed among this machine's links; an entry for a computer no longer linked is not. */
  readonly linked: boolean;
  readonly pick: HostToolsComputerPick;
  /** The stored `offUntil` time, when the pick is `offUntil` (a time ahead; one passed picks `on`). */
  readonly until: string | null;
  /** What a call would find now, in words. */
  readonly state: string;
}

export interface HostToolsProjectRow {
  readonly projectId: string;
  /** The project's title, else the id. */
  readonly label: string;
  /** A project of this machine; a listed id this machine does not know is not. */
  readonly known: boolean;
  readonly allowed: boolean;
}

/** The unreadable value's own text, when the file's value cannot be read; else null. */
export function hostToolsUnreadableText(settings: HostToolsSettings): string | null {
  if (!("unreadable" in settings)) return null;
  return JSON.stringify(settings.unreadable) ?? String(settings.unreadable);
}

/** No computer switched off, no project allowed: the default, as a readable value. */
export function hostToolsIsDefault(settings: HostToolsSettings): boolean {
  return (
    hostToolsUnreadableText(settings) === null &&
    Object.keys(settings.computers).length === 0 &&
    settings.projects.length === 0
  );
}

function computerState(
  availability: HostToolsComputerAvailability | undefined,
  now: number,
  formatTime: (iso: string) => string,
): Pick<HostToolsComputerRow, "pick" | "until" | "state"> {
  if (availability === undefined || availability === "on") {
    return { pick: "on", until: null, state: "On" };
  }
  if (availability === "off") return { pick: "off", until: null, state: "Off" };
  const until = availability.offUntil;
  // As `hostToolsAccess` reads it: from the `offUntil` time on, the computer is on again, so the
  // picker shows On (the entry stays as written until the next change to this computer).
  return Date.parse(until) > now
    ? { pick: "offUntil", until, state: `Off until ${formatTime(until)}` }
    : { pick: "on", until: null, state: `On again since ${formatTime(until)}` };
}

/**
 * One row per linked computer, in the links' order, then one per entry for a computer that is no
 * longer linked (by id), so a switch the person set is never hidden.
 */
export function hostToolsComputerRows(
  settings: HostToolsSettings,
  links: ReadonlyArray<{ readonly environmentId: string; readonly label: string }>,
  now: number,
  formatTime: (iso: string) => string,
): ReadonlyArray<HostToolsComputerRow> {
  const entry = (id: string) =>
    Object.hasOwn(settings.computers, id)
      ? settings.computers[id as keyof typeof settings.computers]
      : undefined;
  const linkedIds = new Set(links.map((link) => link.environmentId));
  const linked = links.map((link) => ({
    environmentId: link.environmentId,
    label: link.label.trim() === "" ? link.environmentId : link.label,
    linked: true,
    ...computerState(entry(link.environmentId), now, formatTime),
  }));
  const unlinked = Object.keys(settings.computers)
    .filter((id) => !linkedIds.has(id))
    .toSorted()
    .map((id) => ({
      environmentId: id,
      label: id,
      linked: false,
      ...computerState(entry(id), now, formatTime),
    }));
  return [...linked, ...unlinked];
}

/** This machine's projects, by title, then every listed id it does not know. */
export function hostToolsProjectRows(
  settings: HostToolsSettings,
  projects: ReadonlyArray<{ readonly id: string; readonly title: string }>,
): ReadonlyArray<HostToolsProjectRow> {
  const allowed = new Set<string>(settings.projects);
  const knownIds = new Set(projects.map((project) => project.id));
  const known = projects
    .map((project) => ({
      projectId: project.id,
      label: project.title.trim() === "" ? project.id : project.title,
      known: true,
      allowed: allowed.has(project.id),
    }))
    .toSorted((a, b) => a.label.localeCompare(b.label) || a.projectId.localeCompare(b.projectId));
  const unknown = settings.projects
    .filter((id) => !knownIds.has(id))
    .map((id) => ({ projectId: id, label: id, known: false, allowed: true }));
  return [...known, ...unknown];
}

/** The value as a save sends it: both fields, never the unreadable text. */
function patchOf(settings: HostToolsSettings): HostToolsSettingsPatch {
  return { computers: { ...settings.computers }, projects: [...settings.projects] };
}

/**
 * The whole value with one computer's switch changed. `on` and `null` remove its entry (no entry is
 * on); `off` and `{ offUntil }` set it.
 */
export function hostToolsWithComputer(
  settings: HostToolsSettings,
  environmentId: string,
  availability: HostToolsComputerAvailability | null,
): HostToolsSettingsPatch {
  const next = patchOf(settings);
  // Built from entries, never by assignment: an id such as `__proto__` is then its own entry.
  const others = Object.entries(next.computers).filter(([id]) => id !== environmentId);
  const computers = Object.fromEntries(
    availability !== null && availability !== "on"
      ? [...others, [environmentId, availability]]
      : others,
  );
  return { ...next, computers: computers as HostToolsSettingsPatch["computers"] };
}

/** The whole value with one project allowed or not; the others keep their order. */
export function hostToolsWithProject(
  settings: HostToolsSettings,
  projectId: string,
  allowed: boolean,
): HostToolsSettingsPatch {
  const next = patchOf(settings);
  const others = next.projects.filter((id) => id !== projectId);
  return {
    ...next,
    projects: (allowed
      ? [...others, projectId]
      : others) as unknown as HostToolsSettingsPatch["projects"],
  };
}

/** A `datetime-local` value (`2026-12-01T08:00`, this device's time) for a stored time. */
export function hostToolsLocalInputValue(iso: string): string {
  const date = new Date(iso);
  if (!Number.isFinite(date.getTime())) return "";
  const two = (value: number) => String(value).padStart(2, "0");
  return `${date.getFullYear()}-${two(date.getMonth() + 1)}-${two(date.getDate())}T${two(
    date.getHours(),
  )}:${two(date.getMinutes())}`;
}

/**
 * The `offUntil` time for a `datetime-local` value read in this device's time zone, as an ISO time
 * with a zone (UTC). A time that is not ahead of `now` is refused: from then on the computer would
 * already be on, so the pick would do nothing.
 */
export function hostToolsOffUntilFromLocal(
  local: string,
  now: number,
):
  | { readonly ok: true; readonly offUntil: string }
  | { readonly ok: false; readonly reason: string } {
  if (!/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2})?$/u.test(local)) {
    return { ok: false, reason: "Pick a day and a time." };
  }
  const time = new Date(local).getTime();
  if (!Number.isFinite(time)) return { ok: false, reason: "Pick a day and a time." };
  // `Date` rolls a day the month lacks (`02-31`) or a time a clock change skips over to another
  // time; refuse it rather than save a time the person did not pick.
  if (hostToolsLocalInputValue(new Date(time).toISOString()) !== local.slice(0, 16)) {
    return { ok: false, reason: "That day or time does not exist here. Pick another." };
  }
  if (time <= now) {
    return { ok: false, reason: "Pick a time ahead: from that time on, the computer is on again." };
  }
  return { ok: true, offUntil: new Date(time).toISOString() };
}
