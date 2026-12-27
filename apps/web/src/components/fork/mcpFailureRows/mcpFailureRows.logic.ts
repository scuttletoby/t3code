/**
 * Fork (issue 2101): Settings -> MCP -> "Needs attention" shows one row per failed server from an
 * agent's own config, with the projects it failed in listed on it. Upstream keeps one failure per
 * project a session ran in, so one global entry in the agent's config read as several. Servers T3
 * supplies (settings, a project's own servers) keep one row each, as upstream shows them.
 */
import type { ProjectId } from "@t3tools/contracts/baseSchemas";

interface FailureRow {
  readonly instanceId: string;
  readonly name: string;
  readonly definedBy: "agent" | "project" | "settings";
  readonly projectId: ProjectId | null;
  readonly signIn?: unknown;
}

/** The projects a merged row stands for, kept beside the list upstream's panel renders. */
const mergedProjects = new WeakMap<object, ReadonlyArray<ProjectId | null>>();

/**
 * The rows with the agent-config failures of one provider instance and server name merged into
 * the first one's place, as a new list (upstream's list can be the atom's own). A server that
 * failed in more than one project gets no project of its own (upstream's label stays hidden) and
 * its projects listed by `projectsOf`; the row keeps a sign-in when any of them asks for one.
 */
export function onePerServer<Row extends FailureRow>(rows: ReadonlyArray<Row>): Row[] {
  const merged: Row[] = [];
  const seen = new Set<string>();
  for (const row of rows) {
    if (row.definedBy !== "agent") {
      merged.push(row);
      continue;
    }
    const key = JSON.stringify([row.instanceId, row.name]);
    if (seen.has(key)) continue;
    seen.add(key);
    const group = rows.filter(
      (other) =>
        other.definedBy === "agent" &&
        other.instanceId === row.instanceId &&
        other.name === row.name,
    );
    const projects = [...new Set(group.map((other) => other.projectId))];
    if (projects.length === 1) {
      merged.push(row);
      continue;
    }
    const shown = group.find((other) => other.signIn !== undefined) ?? row;
    const one: Row = { ...shown, projectId: null };
    mergedProjects.set(one, projects);
    merged.push(one);
  }
  return merged;
}

/**
 * The projects a merged agent row failed in, by label ("no project" for sessions without one);
 * null for every other row, whose own project upstream's label shows.
 */
export function projectsOf(
  rows: ReadonlyArray<FailureRow>,
  checkouts: ReadonlyMap<ProjectId, { readonly label: string }>,
  name: string,
  instanceId: string,
  definedBy: FailureRow["definedBy"],
): string | null {
  if (definedBy !== "agent") return null;
  const row = rows.find(
    (other) =>
      other.definedBy === "agent" && other.instanceId === instanceId && other.name === name,
  );
  const projects = row === undefined ? undefined : mergedProjects.get(row);
  if (projects === undefined) return null;
  return projects
    .map((id) => (id === null ? "no project" : (checkouts.get(id)?.label ?? id)))
    .join(", ");
}
