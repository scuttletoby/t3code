/**
 * Fork (issue 1824): commands an agent guard refused, for a person to approve once or decline.
 * Shown on the "Waiting on you" page and above the composer of each one's top orchestrator thread.
 * A tap writes the decision and wakes the thread that hit the guard; nothing waits on it.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
import {
  type GuardApproval,
  type GuardApprovalDecision,
  type GuardApprovals as GuardApprovalsRead,
  ThreadId,
} from "@t3tools/contracts";
import { useNavigate } from "@tanstack/react-router";
import { ShieldAlertIcon } from "lucide-react";
import { useEffect, useEffectEvent, useRef, useState } from "react";

import { Button } from "~/components/ui/button";
import { usePrimaryEnvironmentId } from "~/state/environments";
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

/** A request, and what a tap here did with it (kept after the server stops listing it). */
export interface GuardApprovalRow {
  readonly approval: GuardApproval;
  readonly result: {
    readonly decision: GuardApprovalDecision;
    readonly text: string;
    readonly retry: boolean;
  } | null;
}

export interface GuardApprovalsState {
  readonly rows: ReadonlyArray<GuardApprovalRow>;
  readonly problem: string | null;
  readonly pressing: ReadonlySet<string>;
  readonly decide: (approval: GuardApproval, decision: GuardApprovalDecision) => Promise<void>;
  readonly refresh: () => void;
}

/** The primary machine's pending requests, read now and every 30 s while `enabled`. */
export function useGuardApprovals(enabled = true): GuardApprovalsState {
  const primaryId = usePrimaryEnvironmentId();
  const [read, setRead] = useState<GuardApprovalsRead | null | undefined>(undefined);
  const [decided, setDecided] = useState<ReadonlyMap<string, GuardApprovalRow>>(() => new Map());
  const [pressing, setPressing] = useState<ReadonlySet<string>>(() => new Set());
  const reads = useRef<AbortController | null>(null);

  const readOnce = () => {
    const signal = reads.current?.signal;
    if (signal === undefined || signal.aborted) return;
    void readGuardApprovals({ signal }).then((answer) => {
      if (!signal.aborted) setRead(answer);
    });
  };
  const readNow = useEffectEvent(readOnce);

  // oxlint-disable-next-line t3code/no-unreasoned-state-sync -- reads the server's pending guard approvals when shown and every 30 s while shown
  useEffect(() => {
    if (!enabled || primaryId === null) return;
    const controller = new AbortController();
    reads.current = controller;
    readNow();
    const timer = window.setInterval(readNow, READ_EVERY_MS);
    return () => {
      controller.abort();
      reads.current = null;
      window.clearInterval(timer);
    };
  }, [enabled, primaryId]);

  const decide = async (approval: GuardApproval, decision: GuardApprovalDecision) => {
    setPressing((current) => new Set(current).add(approval.id));
    const result = await decideGuardApproval(approval, decision).then(
      decideAnswerText,
      (error) => ({
        text: `Not sent: ${error instanceof Error ? error.message : String(error)}`,
        retry: true,
      }),
    );
    setDecided((current) =>
      new Map(current).set(approval.id, { approval, result: { decision, ...result } }),
    );
    setPressing((current) => {
      const next = new Set(current);
      next.delete(approval.id);
      return next;
    });
    readOnce();
  };

  const pending = read?.state === "read" ? read.approvals : [];
  const rows: ReadonlyArray<GuardApprovalRow> = [
    ...pending.map((approval) => decided.get(approval.id) ?? { approval, result: null }),
    ...Array.from(decided.values()).filter(
      (row) => !pending.some((approval) => approval.id === row.approval.id),
    ),
  ];
  return { rows, problem: guardApprovalsProblem(read), pressing, decide, refresh: readOnce };
}

function ThreadLink({
  threadId,
  title,
}: {
  readonly threadId: string | null;
  readonly title: string | null;
}) {
  const navigate = useNavigate();
  const primaryId = usePrimaryEnvironmentId();
  if (threadId === null) return <span>none (not a T3 thread)</span>;
  if (primaryId === null || title === null) {
    return <span className="font-mono">{`${threadId} (gone or not here)`}</span>;
  }
  return (
    <button
      type="button"
      className="underline underline-offset-2 hover:text-foreground"
      onClick={() =>
        void navigate({
          to: "/$environmentId/$threadId",
          params: buildThreadRouteParams({
            environmentId: primaryId,
            threadId: ThreadId.make(threadId),
          }),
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
        Thread <ThreadLink threadId={approval.threadId} title={approval.threadTitle} />
        {approval.topThreadId === null || approval.topThreadId === approval.threadId ? null : (
          <>
            {" "}
            · top thread{" "}
            <ThreadLink threadId={approval.topThreadId} title={approval.topThreadTitle} />
          </>
        )}
      </p>
      {result === null ? (
        <div className="flex gap-2">
          <Button
            size="sm"
            disabled={pressing || !whole}
            onClick={() => void decide(approval, "approve")}
          >
            Approve once
          </Button>
          <Button
            size="sm"
            variant="outline"
            disabled={pressing}
            onClick={() => void decide(approval, "decline")}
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
              onClick={() => void decide(approval, result.decision)}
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
      <p className="px-3 text-xs text-muted-foreground">
        Approvals from other machines show on that machine&apos;s T3 page.
      </p>
      {rows.map((row) => (
        <div
          key={row.approval.id}
          className="flex items-start gap-3 rounded-md px-3 py-2 hover:bg-accent/40"
        >
          <ShieldAlertIcon className="mt-0.5 size-4 shrink-0 text-warning" aria-hidden />
          <div className="min-w-0 flex-1">
            <GuardApprovalCard row={row} pressing={pressing.has(row.approval.id)} decide={decide} />
          </div>
        </div>
      ))}
      {problem ? (
        <p className="px-3 py-1 text-xs whitespace-pre-line text-muted-foreground">{problem}</p>
      ) : null}
    </section>
  );
}
