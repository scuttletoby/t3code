/**
 * Fork (fleet activity, fork issues 1533 and 1599): an orchestrator's sub-orchestrators, per online
 * machine the running threads under them by nearest lead and the filler's queue for them, and per
 * offline machine the open thread's unfinished tasks there (from its task records).
 * Fork issue 1548: an orchestrator also shows its project's gardener thread and its last run.
 */
import type { ResolvedThreadRoles } from "@t3tools/client-runtime/state/thread-roles";
import type {
  EnvironmentId,
  ForkGardenerRun,
  ForkSlotQueue,
  ForkSupervisorDryRun,
  ProjectId,
  ProviderDriverKind,
  ThreadId,
} from "@t3tools/contracts";

import { formatAge } from "../workPanel/capacity.logic";

/** A thread as this view reads it. */
export interface FleetThread {
  readonly environmentId: EnvironmentId;
  readonly id: ThreadId;
  readonly projectId: ProjectId;
  readonly title: string;
  readonly lineage: { readonly parentThreadId: ThreadId | null };
  readonly delegatedFrom: {
    readonly environmentId: EnvironmentId;
    readonly threadId: ThreadId;
  } | null;
  /** Whether a run is going now (`threadRuntimeIsActive`). */
  readonly running: boolean;
}

export interface FleetMachineInput {
  readonly environmentId: EnvironmentId;
  readonly label: string;
  readonly online: boolean;
  /** The machine's slot filler queue; absent where none runs or it has not answered. */
  readonly slotQueue?: ForkSlotQueue | undefined;
  /** The machine's gardener runs (machine file `gardener` section); absent where none is set up. */
  readonly gardeners?: ReadonlyArray<ForkGardenerRun> | undefined;
  /** The machine's supervisor dry run (fork issue 1627); absent while it is off or unanswered. */
  readonly supervisor?: ForkSupervisorDryRun | undefined;
}

/**
 * A task the open thread delegated to a linked machine, from its own task record: the record
 * still knows the task while that machine, and so the thread there, cannot be read.
 */
export interface FleetRemoteTask {
  readonly environmentId: EnvironmentId;
  readonly threadId: ThreadId;
  readonly title: string;
  /** The provider's driver for its icon (remoteChildLook.logic.ts); `undefined`: not known. */
  readonly driver: ProviderDriverKind | undefined;
  /** The record's status: pending, running or waiting. */
  readonly status: string;
}

/** A task record as `fleetRemoteTasks` reads it (`OrchestrationV2Subagent`). */
export interface FleetTaskRecord {
  readonly status: string;
  readonly title: string | null;
  readonly remoteChild?:
    | {
        readonly environmentId: EnvironmentId;
        readonly threadId: ThreadId;
        readonly title?: string | undefined;
      }
    | undefined;
}

const FINISHED = new Set(["completed", "failed", "error", "cancelled", "interrupted", "idle"]);

/**
 * The open thread's tasks on linked machines that have not finished, one per thread there (its
 * latest record), each with the driver `driverOf` finds for it.
 */
export function fleetRemoteTasks<Record extends FleetTaskRecord>(
  records: ReadonlyArray<Record>,
  driverOf: (record: Record) => ProviderDriverKind | undefined,
): ReadonlyArray<FleetRemoteTask> {
  const latest = new Map<string, Record>();
  for (const record of records) {
    if (record.remoteChild === undefined) continue;
    latest.set(key(record.remoteChild.environmentId, record.remoteChild.threadId), record);
  }
  return [...latest.values()].flatMap((record) =>
    record.remoteChild === undefined || FINISHED.has(record.status)
      ? []
      : [
          {
            environmentId: record.remoteChild.environmentId,
            threadId: record.remoteChild.threadId,
            title: record.remoteChild.title ?? record.title ?? record.remoteChild.threadId,
            driver: driverOf(record),
            status: record.status,
          },
        ],
  );
}

export interface FleetOfflineMachine {
  readonly environmentId: EnvironmentId;
  readonly label: string;
  /** The open thread's unfinished tasks there, which no running count can include. */
  readonly tasks: ReadonlyArray<FleetRemoteTask>;
}

export interface FleetThreadRef {
  readonly environmentId: EnvironmentId;
  readonly threadId: ThreadId;
  readonly title: string;
}

export interface FleetSubOrchestrator extends FleetThreadRef {
  readonly running: boolean;
  /** Running threads under it, on every machine. */
  readonly runningUnder: number;
}

/** The project's gardener thread and, where its machine names that thread, its last run. */
export interface FleetGardener extends FleetThreadRef {
  readonly running: boolean;
  /** The gardener project's name in the machine file; `null`: no project there names this thread. */
  readonly name: string | null;
  readonly lastRunAt: number | null;
  readonly result: ForkGardenerRun["result"];
  readonly findings: number;
  readonly why: string | null;
  readonly reportUrl: string | null;
}

export interface FleetGroup {
  /** The orchestrator or sub-orchestrator they work under. */
  readonly lead: FleetThreadRef;
  readonly threads: ReadonlyArray<FleetThreadRef>;
}

export interface FleetQueued {
  readonly id: string;
  readonly why: string | null;
  /** The thread it will report to. */
  readonly lead: FleetThreadRef;
}

export interface FleetMachineView {
  readonly environmentId: EnvironmentId;
  readonly label: string;
  readonly running: number;
  readonly groups: ReadonlyArray<FleetGroup>;
  readonly queued: ReadonlyArray<FleetQueued>;
  /** What the queue read left out (the server's read caps, items past the list's cap). */
  readonly queueNote?: string;
  /** What the machine's supervisor would send about this project; it sends nothing yet. */
  readonly supervisor?: FleetSupervisorView;
}

export interface FleetSupervisorView {
  readonly wouldSend: number;
  readonly rows: ReadonlyArray<{
    readonly key: string;
    readonly kind: string;
    readonly evidence: string;
    /** "would send", "held: <why>" or "seen on 1 tick". */
    readonly status: string;
  }>;
  /** The dry run's own note: a stale tick, sources it could not read. */
  readonly note?: string;
}

export interface FleetActivityView {
  readonly subOrchestrators: ReadonlyArray<FleetSubOrchestrator>;
  /** The project's gardener (an orchestrator's view only). */
  readonly gardener: FleetGardener | null;
  /** Online machines, those with work first, then by name. */
  readonly machines: ReadonlyArray<FleetMachineView>;
  /** Offline machines by name. */
  readonly offline: ReadonlyArray<FleetOfflineMachine>;
  readonly running: number;
  readonly queued: number;
}

/** The longest chain of parents walked up from one thread (a loop or a deep tree stops here). */
const MAX_DEPTH = 32;

const key = (environmentId: string, threadId: string) => `${environmentId}\u0000${threadId}`;

const refOf = (thread: FleetThread): FleetThreadRef => ({
  environmentId: thread.environmentId,
  threadId: thread.id,
  title: thread.title,
});

/**
 * The view for the open thread: an orchestrator shows its sub-orchestrators and everything under
 * it or them; a sub-orchestrator shows only what works under it. `null` for any other thread.
 */
export function fleetActivityView(input: {
  readonly open: { readonly environmentId: EnvironmentId; readonly threadId: ThreadId };
  readonly shells: ReadonlyArray<FleetThread>;
  readonly roles: ReadonlyMap<EnvironmentId, ResolvedThreadRoles>;
  readonly machines: ReadonlyArray<FleetMachineInput>;
  /** The open thread's unfinished tasks on linked machines. */
  readonly remoteTasks?: ReadonlyArray<FleetRemoteTask>;
}): FleetActivityView | null {
  const byKey = new Map(
    input.shells.map((thread) => [key(thread.environmentId, thread.id), thread]),
  );
  const open = byKey.get(key(input.open.environmentId, input.open.threadId));
  const roles = input.roles.get(input.open.environmentId);
  if (open === undefined || roles === undefined) return null;
  const isOrchestrator = roles.orchestrators.get(open.projectId) === open.id;
  const isSub =
    !isOrchestrator &&
    roles.subOrchestrators?.get(open.id) !== undefined &&
    roles.subOrchestrators.get(open.id) === roles.orchestrators.get(open.projectId);
  if (!isOrchestrator && !isSub) return null;

  // The leads: the open thread, and (for an orchestrator) each of its sub-orchestrators.
  const leads = new Map<string, FleetThread>([[key(open.environmentId, open.id), open]]);
  const subs: Array<FleetThread> = [];
  if (isOrchestrator) {
    for (const [subId, leaderId] of roles.subOrchestrators ?? []) {
      const sub = byKey.get(key(open.environmentId, subId));
      if (leaderId !== open.id || sub === undefined || sub.projectId !== open.projectId) continue;
      subs.push(sub);
      leads.set(key(sub.environmentId, sub.id), sub);
    }
  }

  // The gardener: one per orchestrator, a thread of the same project on the same machine; its run
  // comes from that machine's answer, matched by the thread the machine file names.
  let gardener: FleetGardener | null = null;
  if (isOrchestrator) {
    for (const [gardenerId, leaderId] of roles.gardeners ?? []) {
      const shell = byKey.get(key(open.environmentId, gardenerId));
      if (leaderId !== open.id || shell === undefined || shell.projectId !== open.projectId)
        continue;
      const run = input.machines
        .find((machine) => machine.environmentId === open.environmentId)
        ?.gardeners?.find((candidate) => candidate.threadId === gardenerId);
      gardener = {
        ...refOf(shell),
        running: shell.running,
        name: run?.name ?? null,
        lastRunAt: run?.lastRunAt ?? null,
        result: run?.result ?? null,
        findings: run?.findings ?? 0,
        why: run?.why ?? null,
        reportUrl: run?.reportUrl ?? null,
      };
      break;
    }
  }

  // Each running thread under a lead, by the nearest lead up its chain of parents.
  const leadOf = (thread: FleetThread): FleetThread | null => {
    const seen = new Set<string>();
    let at: FleetThread | undefined = thread;
    for (let depth = 0; at !== undefined && depth < MAX_DEPTH; depth += 1) {
      const parent: string | null =
        at.delegatedFrom !== null
          ? key(at.delegatedFrom.environmentId, at.delegatedFrom.threadId)
          : at.lineage.parentThreadId !== null
            ? key(at.environmentId, at.lineage.parentThreadId)
            : null;
      if (parent === null || seen.has(parent)) return null;
      seen.add(parent);
      const lead = leads.get(parent);
      if (lead !== undefined) return lead;
      at = byKey.get(parent);
    }
    return null;
  };
  const running = new Map<string, Map<string, Array<FleetThreadRef>>>();
  const runningUnder = new Map<string, number>();
  for (const thread of input.shells) {
    if (!thread.running || leads.has(key(thread.environmentId, thread.id))) continue;
    const lead = leadOf(thread);
    if (lead === null) continue;
    const leadKey = key(lead.environmentId, lead.id);
    const groups = running.get(thread.environmentId) ?? new Map();
    running.set(thread.environmentId, groups);
    groups.set(leadKey, [...(groups.get(leadKey) ?? []), refOf(thread)]);
    runningUnder.set(leadKey, (runningUnder.get(leadKey) ?? 0) + 1);
  }

  const machines: Array<FleetMachineView> = [];
  const offline: Array<FleetOfflineMachine> = [];
  for (const machine of input.machines) {
    if (!machine.online) {
      offline.push({
        environmentId: machine.environmentId,
        label: machine.label,
        tasks: (input.remoteTasks ?? []).filter(
          (task) => task.environmentId === machine.environmentId,
        ),
      });
      continue;
    }
    const groups = [...(running.get(machine.environmentId) ?? new Map()).entries()].map(
      ([leadKey, threads]) => ({ lead: refOf(leads.get(leadKey)!), threads }),
    );
    // The filler's children report to a thread on its own machine.
    const queuedAll = (machine.slotQueue?.items ?? []).flatMap((item) => {
      const lead =
        item.parentThreadId === null
          ? undefined
          : leads.get(key(machine.environmentId, item.parentThreadId));
      return lead === undefined ? [] : [{ id: item.id, why: item.why, lead: refOf(lead) }];
    });
    machines.push({
      environmentId: machine.environmentId,
      label: machine.label,
      running: groups.reduce((sum, group) => sum + group.threads.length, 0),
      groups,
      queued: queuedAll,
      ...queueNoteOf(machine.slotQueue),
      ...supervisorOf(machine.supervisor, open.projectId),
    });
  }
  const busy = (m: FleetMachineView) =>
    m.running + m.queued.length + (m.supervisor?.rows.length ?? 0);
  machines.sort(
    (a, b) => Number(busy(b) > 0) - Number(busy(a) > 0) || a.label.localeCompare(b.label),
  );
  return {
    subOrchestrators: subs
      .map((sub) => ({
        ...refOf(sub),
        running: sub.running,
        runningUnder: runningUnder.get(key(sub.environmentId, sub.id)) ?? 0,
      }))
      .toSorted((a, b) => a.title.localeCompare(b.title)),
    gardener,
    machines,
    offline: offline.toSorted((a, b) => a.label.localeCompare(b.label)),
    running: machines.reduce((sum, m) => sum + m.running, 0),
    queued: machines.reduce((sum, m) => sum + m.queued.length, 0),
  };
}

function queueNoteOf(queue: ForkSlotQueue | undefined): { queueNote?: string } {
  const parts = [
    ...(queue?.note === undefined ? [] : [queue.note]),
    ...(queue !== undefined && queue.more > 0 ? [`${queue.more} more queued, not listed.`] : []),
  ];
  return parts.length === 0 ? {} : { queueNote: parts.join(" ") };
}

/** The dry run's rows about the open thread's project, those it would send first. */
function supervisorOf(
  run: ForkSupervisorDryRun | undefined,
  projectId: ProjectId,
): { supervisor?: FleetSupervisorView } {
  if (run === undefined) return {};
  const rows = run.rows
    .filter((row) => row.projects.includes(projectId))
    .toSorted((a, b) => Number(b.wouldSend) - Number(a.wouldSend) || a.key.localeCompare(b.key))
    .map((row) => ({
      key: row.key,
      kind: row.kind,
      evidence: row.evidence,
      status: row.wouldSend
        ? "would send"
        : row.held !== undefined
          ? `held: ${row.held}`
          : `seen on ${plural(row.ticks, "tick", "ticks")}`,
    }));
  const notes = [
    ...(run.stale === true ? ["Its last tick is old: the supervisor is not running."] : []),
    ...(run.unread.length > 0 ? [`Not read on its last tick: ${run.unread.join(", ")}.`] : []),
  ];
  if (rows.length === 0 && notes.length === 0) return {};
  return {
    supervisor: {
      wouldSend: run.rows.filter((row) => row.wouldSend && row.projects.includes(projectId)).length,
      rows,
      ...(notes.length === 0 ? {} : { note: notes.join(" ") }),
    },
  };
}

const plural = (n: number, one: string, many: string) => `${n} ${n === 1 ? one : many}`;

/** The one line the section shows first. */
export function fleetCountsText(view: FleetActivityView): string {
  const parts = [
    ...(view.subOrchestrators.length > 0
      ? [plural(view.subOrchestrators.length, "sub-orchestrator", "sub-orchestrators")]
      : []),
    `${view.running} running`,
    `${view.queued} queued`,
  ];
  return parts.join(" · ");
}

/** The gardener row's second line: its last run's result and age, or why it shows none. */
export function gardenerRunText(gardener: FleetGardener, now: number): string {
  if (gardener.name === null) {
    return "no gardener project on this machine names this thread (machine file `thread` key)";
  }
  if (gardener.result === null || gardener.lastRunAt === null) {
    if (gardener.result !== "failed") return "no run yet";
    return gardener.why === null ? "failed" : `failed: ${gardener.why}`;
  }
  const result =
    gardener.result === "findings"
      ? plural(gardener.findings, "finding", "findings")
      : gardener.result === "failed"
        ? "failed"
        : "ok";
  const line = `${result} · last run ${formatAge(now - gardener.lastRunAt)} ago`;
  return gardener.result === "failed" && gardener.why !== null ? `${line} · ${gardener.why}` : line;
}
