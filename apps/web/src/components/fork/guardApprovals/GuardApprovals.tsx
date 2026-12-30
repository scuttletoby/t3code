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
import { toastManager } from "~/components/ui/toast";
import { useEnvironments } from "~/state/environments";
import { buildThreadRouteParams } from "~/threadRoutes";

import { ComposerBanner } from "../../chat/ComposerBanner";
import { decideGuardApproval, readGuardApprovals } from "./guardApprovalsApi";
import { commandSize, guardApprovalsProblem, shownParts, tapEnd } from "./guardApprovals.logic";

/** How often the list is read again while it shows. */
const READ_EVERY_MS = 30_000;

/** An open request, or a decided one whose thread could not be told (`unwoken`). */
export interface GuardApprovalRow {
  readonly approval: GuardApproval;
  /** The machine that keeps it: a tap is sent there. */
  readonly environmentId: EnvironmentId;
  readonly unwoken: { readonly decision: GuardApprovalDecision; readonly text: string } | null;
}

/** A row's key: request ids are only unique on their own machine. */
const guardApprovalRowKey = (row: Pick<GuardApprovalRow, "approval" | "environmentId">) =>
  `${row.environmentId}\u0000${row.approval.id}`;

export interface GuardApprovalsState {
  readonly rows: ReadonlyArray<GuardApprovalRow>;
  readonly problem: string | null;
  readonly loading: boolean;
  /** Rows a tap is being sent for, by `guardApprovalRowKey`. */
  readonly pressing: ReadonlySet<string>;
  readonly decide: (
    row: Pick<GuardApprovalRow, "approval" | "environmentId">,
    decision: GuardApprovalDecision,
  ) => Promise<void>;
  /** Hides a row whose thread could not be told; its decision stands. */
  readonly dismiss: (row: Pick<GuardApprovalRow, "approval" | "environmentId">) => void;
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
  // Requests decided here, by key: hidden (`null`) whatever a read sent before the tap still
  // lists, or shown while their thread could not be told.
  const [decided, setDecided] = useState<ReadonlyMap<string, GuardApprovalRow | null>>(
    () => new Map(),
  );
  const [pressing, setPressing] = useState<ReadonlySet<string>>(() => new Set());
  const controller = useRef<AbortController | null>(null);
  const machines = environmentIds.join("\u0000");

  // Forget a disconnected machine before it can return with an old approval.
  if (Array.from(reads.keys()).some((id) => !environmentIds.includes(id))) {
    setReads(new Map(Array.from(reads).filter(([id]) => environmentIds.includes(id))));
  }
  const latest = useRef(new Map<EnvironmentId, symbol>());
  const readOnce = (only?: EnvironmentId) => {
    const signal = controller.current?.signal;
    if (signal === undefined || signal.aborted) return;
    for (const environmentId of only === undefined ? environmentIds : [only]) {
      const request = Symbol();
      latest.current.set(environmentId, request);
      void readGuardApprovals(environmentId, { signal }).then((answer) => {
        if (signal.aborted || latest.current.get(environmentId) !== request) return;
        latest.current.delete(environmentId);
        setReads((current) => new Map(current).set(environmentId, answer));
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
      latest.current.clear();
      controller.current = null;
      window.clearInterval(timer);
    };
  }, [machines]);

  const decide: GuardApprovalsState["decide"] = async ({ approval, environmentId }, decision) => {
    const key = guardApprovalRowKey({ approval, environmentId });
    setPressing((current) => new Set(current).add(key));
    const { end, text } = await decideGuardApproval(environmentId, approval, decision).then(
      (answer) => tapEnd(answer, decision),
      (error) => ({
        end: "open" as const,
        text: `Not sent: ${error instanceof Error ? error.message : String(error)}`,
      }),
    );
    if (end !== "open") {
      const unwoken = end === "unwoken" ? { decision, text } : null;
      setDecided((current) =>
        new Map(current).set(key, unwoken && { approval, environmentId, unwoken }),
      );
    }
    if (end === "open" || end === "gone") {
      toastManager.add({
        type: end === "open" ? "error" : "info",
        title: end === "open" ? "The tap did not go through" : "This request was closed already",
        description: text,
      });
    }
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
        pending.push({ approval, environmentId, unwoken: null });
    }
    const problem = guardApprovalsProblem(read);
    if (problem !== null) {
      problems.push(environmentIds.length > 1 ? `${labelOf(environmentId)}: ${problem}` : problem);
    }
  }
  const rows: ReadonlyArray<GuardApprovalRow> = [
    ...pending.filter((row) => !decided.has(guardApprovalRowKey(row))),
    ...Array.from(decided.values()).flatMap((row) =>
      row !== null && environmentIds.includes(row.environmentId) ? [row] : [],
    ),
  ];
  return {
    rows,
    loading: environmentIds.some((id) => !reads.has(id)),
    problem: problems.length === 0 ? null : problems.join("\n"),
    pressing,
    decide,
    dismiss: (row) => setDecided((current) => new Map(current).set(guardApprovalRowKey(row), null)),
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

type RowActions = Pick<GuardApprovalsState, "decide" | "dismiss"> & {
  readonly row: GuardApprovalRow;
  readonly pressing: boolean;
};

/** What an override allows, on one line. */
const overrideTitle = (approval: GuardApproval) =>
  approval.title ?? approval.toolName ?? "this start";

/** Approve and Decline, or what is left to do when the thread could not be told. */
function RowButtons({
  row,
  pressing,
  decide,
  dismiss,
  size,
  approveLabel,
  canApprove = true,
}: RowActions & {
  readonly size: "xs" | "sm";
  readonly approveLabel: string;
  readonly canApprove?: boolean;
}) {
  const { unwoken } = row;
  return unwoken === null ? (
    <>
      <Button
        size={size}
        disabled={pressing || !canApprove}
        onClick={() => void decide(row, "approve")}
      >
        {approveLabel}
      </Button>
      <Button
        size={size}
        variant="outline"
        disabled={pressing}
        onClick={() => void decide(row, "decline")}
      >
        Decline
      </Button>
    </>
  ) : (
    <>
      <Button
        size={size}
        variant="outline"
        disabled={pressing}
        onClick={() => void decide(row, unwoken.decision)}
      >
        Try again
      </Button>
      <Button size={size} variant="ghost" onClick={() => dismiss(row)}>
        Dismiss
      </Button>
    </>
  );
}

/**
 * An override's exact tool call, thread and stated reason, and its buttons: like a command, it is
 * allowed only where all of what it lets run shows.
 */
function OverrideDetails(props: RowActions) {
  const { row } = props;
  const { approval, unwoken } = row;
  return (
    <div className="flex min-w-0 flex-col gap-1">
      {approval.reason === "" ? null : (
        <p className="text-xs break-words text-muted-foreground">
          Reason given in the agent's session (not checked): <Shown text={approval.reason} />
        </p>
      )}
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
      <pre className="rounded-md bg-muted px-2 py-1.5 font-mono text-xs break-all whitespace-pre-wrap">
        <Shown text={approval.command} />
      </pre>
      {unwoken === null ? (
        <div className="flex gap-2">
          <RowButtons {...props} size="sm" approveLabel="Allow once" />
        </div>
      ) : null}
    </div>
  );
}

/**
 * One command request: the exact command, where, why, whose, and its buttons. Approve works only
 * while the whole command shows; a long one is folded until opened.
 */
function CommandCard(props: RowActions) {
  const { row } = props;
  const { approval, unwoken } = row;
  const [opened, setOpened] = useState(false);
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
      {unwoken === null ? (
        <div className="flex gap-2">
          <RowButtons {...props} size="sm" approveLabel="Approve once" canApprove={whole} />
        </div>
      ) : null}
    </div>
  );
}

/** More than fits on any line; the whole text is in the details. */
const LINE_MAX = 300;

/** One request on one line; what does not fit opens under it. */
function GuardApprovalLine({ startOpen = false, ...props }: RowActions & { startOpen?: boolean }) {
  const { approval, unwoken } = props.row;
  const [opened, setOpened] = useState(startOpen);
  const isOverride = approval.kind === "override";
  const title = isOverride ? overrideTitle(approval) : approval.command;
  return (
    <li className="flex min-w-0 flex-col gap-1">
      <div className="flex min-w-0 flex-wrap items-center gap-1.5">
        {/* On a phone the buttons go under the line, so what they allow can still be read. */}
        <p
          className="min-w-0 flex-1 basis-48 truncate text-xs text-muted-foreground"
          role={unwoken === null ? undefined : "status"}
        >
          <span className="font-mono">{approval.guard}</span>{" "}
          <span className="font-medium text-foreground">
            <Shown text={title.slice(0, LINE_MAX)} />
          </span>{" "}
          {unwoken !== null ? unwoken.text : isOverride ? null : <Shown text={approval.reason} />}
        </p>
        {/* A request is approved only where all it allows shows: in its card, under the line. */}
        <div className="flex items-center gap-1.5">
          {unwoken !== null ? <RowButtons {...props} size="xs" approveLabel="Allow once" /> : null}
          <Button
            size="xs"
            variant="ghost"
            aria-expanded={opened}
            onClick={() => setOpened((current) => !current)}
          >
            {opened ? "Hide" : "Review"}
          </Button>
        </div>
      </div>
      {opened ? isOverride ? <OverrideDetails {...props} /> : <CommandCard {...props} /> : null}
    </li>
  );
}

/** Every request on a line of its own, in one low block that scrolls (issue 2404). */
export function GuardApprovalLines({
  rows,
  approvals: { pressing, decide, dismiss },
}: {
  readonly rows: ReadonlyArray<GuardApprovalRow>;
  readonly approvals: GuardApprovalsState;
}) {
  return (
    <ComposerBanner.Scroll className="max-h-[min(9rem,25dvh)]">
      <ul aria-label="Requests from agent guards" className="flex flex-col gap-1 ps-8 sm:ps-7">
        {rows.map((row) => (
          <GuardApprovalLine
            key={guardApprovalRowKey(row)}
            row={row}
            pressing={pressing.has(guardApprovalRowKey(row))}
            decide={decide}
            dismiss={dismiss}
          />
        ))}
      </ul>
    </ComposerBanner.Scroll>
  );
}

/** The "Waiting on you" page's section. */
export function GuardApprovalsSection({ approvals }: { readonly approvals: GuardApprovalsState }) {
  const { rows, problem, pressing, decide, dismiss } = approvals;
  if (rows.length === 0 && problem === null) return null;
  return (
    <section aria-label="Commands a guard refused" className="flex flex-col gap-1">
      {rows.length > 0 ? (
        <h2 className="flex items-center gap-1.5 px-3 text-xs font-medium text-muted-foreground">
          <ShieldAlertIcon className="size-4 shrink-0 text-warning" aria-hidden />
          Commands a guard refused: approve once or decline
        </h2>
      ) : null}
      <ul className="flex flex-col gap-2 px-3">
        {rows.map((row) => (
          <GuardApprovalLine
            key={guardApprovalRowKey(row)}
            row={row}
            pressing={pressing.has(guardApprovalRowKey(row))}
            decide={decide}
            dismiss={dismiss}
            startOpen
          />
        ))}
      </ul>
      {problem ? (
        <p className="px-3 py-1 text-xs whitespace-pre-line text-muted-foreground">{problem}</p>
      ) : null}
    </section>
  );
}
