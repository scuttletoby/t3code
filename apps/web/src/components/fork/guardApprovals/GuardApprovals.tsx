/**
 * Fork (issue 1824): commands an agent guard refused, for a person to approve once or decline.
 * Shown on the "Waiting on you" page and above the composer of each one's top orchestrator thread.
 * A tap writes the decision and wakes the thread that hit the guard; nothing waits on it.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
import {
  type EnvironmentId,
  type GuardApproval,
  type GuardApprovalDecision,
  type GuardApprovals as GuardApprovalsRead,
  ThreadId,
} from "@t3tools/contracts";
import { useNavigate } from "@tanstack/react-router";
import { ShieldAlertIcon } from "lucide-react";
import { useEffect, useEffectEvent, useRef, useState } from "react";

import { Button } from "~/components/ui/button";
import { useEnvironments } from "~/state/environments";
import { buildThreadRouteParams } from "~/threadRoutes";

import { decideGuardApproval, readGuardApprovals } from "./guardApprovalsApi";
import {
  commandSize,
  decideAnswerText,
  guardApprovalsProblem,
  shownParts,
} from "./guardApprovals.logic";

/** How often the list is read again while it shows. */
const READ_EVERY_MS = 30_000;

/** A request, and what a tap here did with it (kept after its machine stops listing it). */
export interface GuardApprovalRow {
  readonly approval: GuardApproval;
  /** The machine that keeps it: a tap is sent there. */
  readonly environmentId: EnvironmentId;
  readonly result: {
    readonly decision: GuardApprovalDecision;
    readonly text: string;
    readonly retry: boolean;
  } | null;
}

/** A row's key: request ids are only unique on their own machine. */
export const guardApprovalRowKey = (row: Pick<GuardApprovalRow, "approval" | "environmentId">) =>
  `${row.environmentId}\u0000${row.approval.id}`;

export interface GuardApprovalsState {
  readonly rows: ReadonlyArray<GuardApprovalRow>;
  readonly problem: string | null;
  /** Rows a tap is being sent for, by `guardApprovalRowKey`. */
  readonly pressing: ReadonlySet<string>;
  readonly decide: (
    row: Pick<GuardApprovalRow, "approval" | "environmentId">,
    decision: GuardApprovalDecision,
  ) => Promise<void>;
  readonly refresh: () => void;
}

type MachineRead = GuardApprovalsRead | "not_run" | null;

/**
 * The pending requests of each machine in `environmentIds` (fork issue 2269: every connected one,
 * each over its own RPC), read now and every 30 s while any is given. A machine that keeps none
 * shows nothing; one not read says so.
 */
export function useGuardApprovals(
  environmentIds: ReadonlyArray<EnvironmentId>,
): GuardApprovalsState {
  const { environments } = useEnvironments();
  const [reads, setReads] = useState<ReadonlyMap<EnvironmentId, MachineRead>>(() => new Map());
  const [decided, setDecided] = useState<ReadonlyMap<string, GuardApprovalRow>>(() => new Map());
  const [pressing, setPressing] = useState<ReadonlySet<string>>(() => new Set());
  const controller = useRef<AbortController | null>(null);
  const machines = environmentIds.join("\u0000");

  const readOnce = (only?: EnvironmentId) => {
    const signal = controller.current?.signal;
    if (signal === undefined || signal.aborted) return;
    for (const environmentId of only === undefined ? environmentIds : [only]) {
      void readGuardApprovals(environmentId, { signal }).then((answer) => {
        if (!signal.aborted) setReads((current) => new Map(current).set(environmentId, answer));
      });
    }
  };
  const readNow = useEffectEvent(() => readOnce());

  // oxlint-disable-next-line t3code/no-unreasoned-state-sync -- reads each machine's pending guard approvals when shown and every 30 s while shown
  useEffect(() => {
    if (machines === "") return;
    const reading = new AbortController();
    controller.current = reading;
    readNow();
    const timer = window.setInterval(readNow, READ_EVERY_MS);
    return () => {
      reading.abort();
      controller.current = null;
      window.clearInterval(timer);
    };
  }, [machines]);

  const decide: GuardApprovalsState["decide"] = async ({ approval, environmentId }, decision) => {
    const key = guardApprovalRowKey({ approval, environmentId });
    setPressing((current) => new Set(current).add(key));
    const result = await decideGuardApproval(environmentId, approval, decision).then(
      decideAnswerText,
      (error) => ({
        text: `Not sent: ${error instanceof Error ? error.message : String(error)}`,
        retry: true,
      }),
    );
    setDecided((current) =>
      new Map(current).set(key, { approval, environmentId, result: { decision, ...result } }),
    );
    setPressing((current) => {
      const next = new Set(current);
      next.delete(key);
      return next;
    });
    readOnce(environmentId);
  };

  const labelOf = (environmentId: EnvironmentId) =>
    environments.find((environment) => environment.environmentId === environmentId)?.label ??
    "a machine";
  const pending: GuardApprovalRow[] = [];
  const problems: string[] = [];
  for (const environmentId of environmentIds) {
    const read = reads.get(environmentId);
    if (read === "not_run") continue;
    if (read?.state === "read") {
      for (const approval of read.approvals)
        pending.push({ approval, environmentId, result: null });
    }
    const problem = guardApprovalsProblem(read);
    if (problem !== null) {
      problems.push(environmentIds.length > 1 ? `${labelOf(environmentId)}: ${problem}` : problem);
    }
  }
  const pendingKeys = new Set(pending.map(guardApprovalRowKey));
  const rows: ReadonlyArray<GuardApprovalRow> = [
    ...pending.map((row) => decided.get(guardApprovalRowKey(row)) ?? row),
    ...Array.from(decided.values()).filter(
      (row) =>
        environmentIds.includes(row.environmentId) && !pendingKeys.has(guardApprovalRowKey(row)),
    ),
  ];
  return {
    rows,
    problem: problems.length === 0 ? null : problems.join("\n"),
    pressing,
    decide,
    refresh: () => readOnce(),
  };
}

function ThreadLink({
  environmentId,
  threadId,
  title,
}: {
  readonly environmentId: EnvironmentId;
  readonly threadId: string | null;
  readonly title: string | null;
}) {
  const navigate = useNavigate();
  if (threadId === null) return <span>none (not a T3 thread)</span>;
  if (title === null) {
    return <span className="font-mono">{`${threadId} (gone or not here)`}</span>;
  }
  return (
    <button
      type="button"
      className="underline underline-offset-2 hover:text-foreground"
      onClick={() =>
        void navigate({
          to: "/$environmentId/$threadId",
          params: buildThreadRouteParams({ environmentId, threadId: ThreadId.make(threadId) }),
        })
      }
    >
      {title}
    </button>
  );
}

/** Text with its hidden characters as marked `\u{XXXX}` escapes, so a literal one looks different. */
function Shown({ text }: { readonly text: string }) {
  return shownParts(text).map((part) =>
    part.escaped ? (
      <span key={part.at} className="rounded-sm bg-warning/20 text-warning-foreground">
        {part.text}
      </span>
    ) : (
      <span key={part.at}>{part.text}</span>
    ),
  );
}

/**
 * One request: the exact command, where, why, whose, and the two buttons (or what a tap did).
 * Approve works only while the whole command shows; a long one is folded until opened.
 */
export function GuardApprovalCard({
  row,
  pressing,
  decide,
}: {
  readonly row: GuardApprovalRow;
  readonly pressing: boolean;
  readonly decide: GuardApprovalsState["decide"];
}) {
  const { approval, result } = row;
  const [opened, setOpened] = useState(false);
  if (approval.kind === "override") {
    const taskTitle = approval.title ?? approval.toolName ?? "Start";
    return (
      <div className="flex min-w-0 flex-col gap-1.5">
        <div className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5 text-xs">
          <span className="font-mono font-medium text-foreground">{approval.guard}</span>
          <span className="font-medium text-foreground break-words">
            <Shown text={taskTitle} />
          </span>
        </div>
        {approval.reason === "" ? null : (
          <p className="text-xs break-words text-muted-foreground">
            <Shown text={approval.reason} />
          </p>
        )}
        <div className="flex flex-wrap items-center gap-2">
          {result === null ? (
            <>
              <Button size="sm" disabled={pressing} onClick={() => void decide(row, "approve")}>
                Allow once
              </Button>
              <Button
                size="sm"
                variant="outline"
                disabled={pressing}
                onClick={() => void decide(row, "decline")}
              >
                Decline
              </Button>
            </>
          ) : (
            <>
              <p className="text-xs" role="status">
                {result.text}
              </p>
              {result.retry ? (
                <Button
                  size="sm"
                  variant="outline"
                  disabled={pressing}
                  onClick={() => void decide(row, result.decision)}
                >
                  Try again
                </Button>
              ) : null}
            </>
          )}
          <Button size="xs" variant="ghost" onClick={() => setOpened((prev) => !prev)}>
            {opened ? "Hide details" : "Details"}
          </Button>
        </div>
        {opened ? (
          <div className="flex flex-col gap-1">
            <p className="text-xs break-all text-muted-foreground">
              Thread{" "}
              <ThreadLink
                environmentId={row.environmentId}
                threadId={approval.threadId}
                title={approval.threadTitle}
              />
              {approval.toolName ? (
                <>
                  {" "}
                  · tool <span className="font-mono">{approval.toolName}</span>
                </>
              ) : null}
            </p>
            <pre className="max-h-48 overflow-auto rounded-md bg-muted px-2 py-1.5 font-mono text-xs break-all whitespace-pre-wrap">
              <Shown text={approval.command} />
            </pre>
          </div>
        ) : null}
      </div>
    );
  }
  const size = commandSize(approval.command);
  const whole = !size.long || opened;
  return (
    <div className="flex min-w-0 flex-col gap-1.5">
      <pre
        className={`rounded-md bg-muted px-2 py-1.5 font-mono text-xs break-all whitespace-pre-wrap ${whole ? "" : "max-h-48 overflow-hidden"}`}
      >
        <Shown text={approval.command} />
      </pre>
      <p className="flex items-center gap-2 text-xs text-muted-foreground">
        <span>{size.text}</span>
        {whole ? null : (
          <Button size="xs" variant="outline" onClick={() => setOpened(true)}>
            Show the whole command to approve it
          </Button>
        )}
      </p>
      <p className="text-xs break-all text-muted-foreground">
        In{" "}
        <span className="font-mono">
          <Shown text={approval.cwd} />
        </span>
      </p>
      {approval.scripts.length === 0 ? null : (
        <div className="text-xs text-muted-foreground">
          <p>Also approves these scripts exactly as they are now:</p>
          <ul className="list-inside list-disc">
            {approval.scripts.map((script) => (
              <li key={script.path} className="break-all">
                <span className="font-mono">
                  <Shown text={script.path} />
                </span>{" "}
                <span className="font-mono">({script.sha256.slice(0, 12)})</span>
              </li>
            ))}
          </ul>
        </div>
      )}
      {approval.reason === "" ? null : (
        <p className="text-xs text-muted-foreground">
          {approval.guard}: {approval.reason}
        </p>
      )}
      <p className="text-xs text-muted-foreground">
        Thread{" "}
        <ThreadLink
          environmentId={row.environmentId}
          threadId={approval.threadId}
          title={approval.threadTitle}
        />
        {approval.topThreadId === null || approval.topThreadId === approval.threadId ? null : (
          <>
            {" "}
            · top thread{" "}
            <ThreadLink
              environmentId={row.environmentId}
              threadId={approval.topThreadId}
              title={approval.topThreadTitle}
            />
          </>
        )}
      </p>
      {result === null ? (
        <div className="flex gap-2">
          <Button
            size="sm"
            disabled={pressing || !whole}
            onClick={() => void decide(row, "approve")}
          >
            Approve once
          </Button>
          <Button
            size="sm"
            variant="outline"
            disabled={pressing}
            onClick={() => void decide(row, "decline")}
          >
            Decline
          </Button>
        </div>
      ) : (
        <div className="flex items-center gap-2">
          <p className="text-xs" role="status">
            {result.text}
          </p>
          {result.retry ? (
            <Button
              size="sm"
              variant="outline"
              disabled={pressing}
              onClick={() => void decide(row, result.decision)}
            >
              Try again
            </Button>
          ) : null}
        </div>
      )}
    </div>
  );
}

/** The "Waiting on you" page's section. */
export function GuardApprovalsSection({ approvals }: { readonly approvals: GuardApprovalsState }) {
  const { rows, problem, pressing, decide } = approvals;
  if (rows.length === 0 && problem === null) return null;
  return (
    <section aria-label="Commands a guard refused" className="flex flex-col gap-1">
      {rows.length > 0 ? (
        <h2 className="px-3 text-xs font-medium text-muted-foreground">
          Commands a guard refused: approve once or decline
        </h2>
      ) : null}
      {rows.map((row) => (
        <div
          key={guardApprovalRowKey(row)}
          className="flex items-start gap-3 rounded-md px-3 py-2 hover:bg-accent/40"
        >
          <ShieldAlertIcon className="mt-0.5 size-4 shrink-0 text-warning" aria-hidden />
          <div className="min-w-0 flex-1">
            <GuardApprovalCard
              row={row}
              pressing={pressing.has(guardApprovalRowKey(row))}
              decide={decide}
            />
          </div>
        </div>
      ))}
      {problem ? (
        <p className="px-3 py-1 text-xs whitespace-pre-line text-muted-foreground">{problem}</p>
      ) : null}
    </section>
  );
}
