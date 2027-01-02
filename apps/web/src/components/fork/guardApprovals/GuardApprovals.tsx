/**
 * Fork (issue 1824): commands an agent guard refused, for a person to approve once or decline.
 * Shown on the "Waiting on you" page and above the composer of each one's top orchestrator thread.
 * A tap writes the decision and wakes the thread that hit the guard; nothing waits on it.
 */
import { useAtomValue } from "@effect/atom-react";
import {
  type EnvironmentId,
  type GuardApproval,
  type GuardApprovalDecision,
  ThreadId,
} from "@t3tools/contracts";
import { useNavigate } from "@tanstack/react-router";
import { Atom } from "effect/reactivity";
import { T, useGT, useMessages, Var } from "gt-react";
import { ShieldAlertIcon } from "lucide-react";
import { useState } from "react";

import { Button } from "~/components/ui/button";
import { toastManager } from "~/components/ui/toast";
import { appAtomRegistry } from "~/rpc/atomRegistry";
import { useConnectedEnvironmentIds, useEnvironments } from "~/state/environments";
import { buildThreadRouteParams } from "~/threadRoutes";

import { ComposerBanner } from "../../chat/ComposerBanner";
import type { WaitingPlace } from "../ownerQuestions/waitingList.logic";
import { useWaitingAge, WaitingRow } from "../ownerQuestions/WaitingRow";
import { watchOwnerMachines } from "../ownerViews/ownerViewsApi";
import { ownerViewCache } from "../ownerViews/ownerViewCache.logic";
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
export const guardApprovalRowKey = (row: Pick<GuardApprovalRow, "approval" | "environmentId">) =>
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

/** Taps sent from this app, one state for every place that shows or counts the requests. */
interface GuardTaps {
  /** Requests decided here, by key: hidden (`null`) whatever a read sent before the tap still
   * lists, or shown while their thread could not be told. */
  readonly decided: ReadonlyMap<string, GuardApprovalRow | null>;
  readonly pressing: ReadonlySet<string>;
}
const NO_TAPS: GuardTaps = { decided: new Map(), pressing: new Set() };
const taps = Atom.make(NO_TAPS).pipe(Atom.keepAlive);

const setDecided = (key: string, row: GuardApprovalRow | null) => {
  const now = appAtomRegistry.get(taps);
  appAtomRegistry.set(taps, { ...now, decided: new Map(now.decided).set(key, row) });
};
const setPressing = (key: string, on: boolean) => {
  const now = appAtomRegistry.get(taps);
  const pressing = new Set(now.pressing);
  if (on) pressing.add(key);
  else pressing.delete(key);
  appAtomRegistry.set(taps, { ...now, pressing });
};

/** A machine that disconnects takes its taps along: it says anew what it holds when it is back. */
function keepTapsOf(connected: ReadonlyArray<EnvironmentId>) {
  const now = appAtomRegistry.get(taps);
  const kept = (key: string) => connected.some((id) => key.startsWith(`${id}\u0000`));
  if ([...now.decided.keys(), ...now.pressing].every(kept)) return;
  appAtomRegistry.set(taps, {
    decided: new Map([...now.decided].filter(([key]) => kept(key))),
    pressing: new Set([...now.pressing].filter(kept)),
  });
}

const guards = ownerViewCache(readGuardApprovals, (retain) =>
  watchOwnerMachines((connected) => {
    retain(connected);
    keepTapsOf(connected);
  }),
);

export function resetGuardApprovalsCache() {
  guards.reset();
  appAtomRegistry.set(taps, NO_TAPS);
}

/**
 * The pending requests of each machine in `environmentIds` (fork issue 2269: every connected one,
 * each over its own RPC), read now and every 30 s while any is given. A machine that keeps none
 * shows nothing; one not read says so.
 */
export function useGuardApprovals(requested: ReadonlyArray<EnvironmentId>): GuardApprovalsState {
  const { environments } = useEnvironments();
  // A chat requests just its machine. Only the full connected set can evict shared rows.
  const connected = useConnectedEnvironmentIds();
  const environmentIds = requested.filter((id) => connected.includes(id));
  const reads = guards.useRows(environmentIds, READ_EVERY_MS, connected);
  const { decided, pressing } = useAtomValue(taps);
  const m = useMessages();
  const gt = useGT();
  const decide: GuardApprovalsState["decide"] = async ({ approval, environmentId }, decision) => {
    const connection = guards.connection(environmentId);
    if (!connection) return;
    const key = guardApprovalRowKey({ approval, environmentId });
    setPressing(key, true);
    const { end, text } = await decideGuardApproval(environmentId, approval, decision).then(
      (answer) => tapEnd(answer, decision, m),
      (error) => ({
        end: "open" as const,
        text: gt`Not sent: ${{ problem: error instanceof Error ? error.message : String(error) }}`,
      }),
    );
    if (connection !== guards.connection(environmentId)) return;
    setPressing(key, false);
    if (end !== "open") {
      const unwoken = end === "unwoken" ? { decision, text } : null;
      setDecided(key, unwoken && { approval, environmentId, unwoken });
    }
    if (end === "open" || end === "gone") {
      toastManager.add({
        type: end === "open" ? "error" : "info",
        title:
          end === "open" ? gt`The tap did not go through` : gt`This request was closed already`,
        description: text,
      });
    }
    if (end === "open") void guards.refresh(environmentId);
    else
      guards.saved(environmentId, (read) =>
        read && read !== "not_run" && read.state === "read"
          ? { ...read, approvals: read.approvals.filter((item) => item.id !== approval.id) }
          : read,
      );
  };

  const labelOf = (environmentId: EnvironmentId) =>
    environments.find((environment) => environment.environmentId === environmentId)?.label ??
    gt`a machine`;
  const pending: GuardApprovalRow[] = [];
  const problems: string[] = [];
  for (const environmentId of environmentIds) {
    const read = reads.get(environmentId);
    if (read === "not_run") continue;
    if (read?.state === "read") {
      for (const approval of read.approvals)
        pending.push({ approval, environmentId, unwoken: null });
    }
    const problem = guardApprovalsProblem(read, m);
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
    dismiss: (row) => setDecided(guardApprovalRowKey(row), null),
    refresh: () => {
      for (const id of environmentIds) void guards.refresh(id);
    },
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
  const gt = useGT();
  const navigate = useNavigate();
  if (threadId === null)
    return (
      <span>
        <T>none (not a T3 Code thread)</T>
      </span>
    );
  if (title === null) {
    return <span className="font-mono">{gt`${{ threadId }} (gone or not here)`}</span>;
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

/** What a request allows, on one line: an override's title, a command itself. */
function GuardRequestTitle({ approval }: { readonly approval: GuardApproval }) {
  const gt = useGT();
  const title =
    approval.kind === "override"
      ? (approval.title ?? approval.toolName ?? gt`this start`)
      : approval.command;
  return <Shown text={title.slice(0, LINE_MAX)} />;
}

/** Approve and Decline, or what is left to do when the thread could not be told. */
function GuardButtons({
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
        <T>Decline</T>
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
        <T>Try again</T>
      </Button>
      <Button size={size} variant="ghost" onClick={() => dismiss(row)}>
        <T>Dismiss</T>
      </Button>
    </>
  );
}

/**
 * An override's exact tool call, thread and stated reason, and its buttons: like a command, it is
 * allowed only where all of what it lets run shows.
 */
function OverrideDetails(props: RowActions) {
  const gt = useGT();
  const { row } = props;
  const { approval, unwoken } = row;
  return (
    <div className="flex min-w-0 flex-col gap-1">
      <AgentAsk approval={approval} />
      {approval.reason === "" ? null : (
        <p className="text-xs break-words text-muted-foreground">
          <T>Reason given in the agent's session (not checked):</T> <Shown text={approval.reason} />
        </p>
      )}
      <p className="text-xs break-all text-muted-foreground">
        <T>
          Thread{" "}
          <Var>
            <ThreadLink
              environmentId={row.environmentId}
              threadId={approval.threadId}
              title={approval.threadTitle}
            />
          </Var>
        </T>
        {approval.toolName ? (
          <>
            {" "}
            ·{" "}
            <T>
              tool{" "}
              <span className="font-mono">
                <Var>{approval.toolName}</Var>
              </span>
            </T>
          </>
        ) : null}
      </p>
      <pre className="rounded-md bg-muted px-2 py-1.5 font-mono text-xs break-all whitespace-pre-wrap">
        <Shown text={approval.command} />
      </pre>
      {unwoken === null ? (
        <div className="flex gap-2">
          <GuardButtons {...props} size="sm" approveLabel={gt`Allow once`} />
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
  const gt = useGT();
  const m = useMessages();
  const { row } = props;
  const { approval, unwoken } = row;
  const [opened, setOpened] = useState(false);
  const size = commandSize(approval.command, m);
  const whole = !size.long || opened;
  return (
    <div className="flex min-w-0 flex-col gap-1.5">
      <AgentAsk approval={approval} />
      <pre
        className={`rounded-md bg-muted px-2 py-1.5 font-mono text-xs break-all whitespace-pre-wrap ${whole ? "" : "max-h-48 overflow-hidden"}`}
      >
        <Shown text={approval.command} />
      </pre>
      <p className="flex items-center gap-2 text-xs text-muted-foreground">
        <span>{size.text}</span>
        {whole ? null : (
          <Button size="xs" variant="outline" onClick={() => setOpened(true)}>
            <T>Show the whole command to approve it</T>
          </Button>
        )}
      </p>
      <p className="text-xs break-all text-muted-foreground">
        <T>
          In{" "}
          <span className="font-mono">
            <Var>
              <Shown text={approval.cwd} />
            </Var>
          </span>
        </T>
      </p>
      {approval.scripts.length === 0 ? null : (
        <div className="text-xs text-muted-foreground">
          <p>
            <T>Also approves these scripts exactly as they are now:</T>
          </p>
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
        <T>
          Thread{" "}
          <Var>
            <ThreadLink
              environmentId={row.environmentId}
              threadId={approval.threadId}
              title={approval.threadTitle}
            />
          </Var>
        </T>
        {approval.topThreadId === null || approval.topThreadId === approval.threadId ? null : (
          <>
            {" "}
            ·{" "}
            <T>
              top thread{" "}
              <Var>
                <ThreadLink
                  environmentId={row.environmentId}
                  threadId={approval.topThreadId}
                  title={approval.topThreadTitle}
                />
              </Var>
            </T>
          </>
        )}
      </p>
      {unwoken === null ? (
        <div className="flex gap-2">
          <GuardButtons {...props} size="sm" approveLabel={gt`Approve once`} canApprove={whole} />
        </div>
      ) : null}
    </div>
  );
}

/** More than fits on any line; the whole text is in the details. */
const LINE_MAX = 300;

/** What its agent said when it asked the owner; a request an older guard kit filed says nothing. */
function AgentAsk({ approval: { why, tried } }: { readonly approval: GuardApproval }) {
  return (
    <>
      {why ? (
        <p className="text-xs break-words text-muted-foreground">
          <T>Stops without it:</T> <Shown text={why} />
        </p>
      ) : null}
      {tried ? (
        <p className="text-xs break-words text-muted-foreground">
          <T>Other ways the agent tried:</T> <Shown text={tried} />
        </p>
      ) : null}
    </>
  );
}

/** The whole request, where it is approved or declined: the only place that offers it. */
function GuardRequestDetails(props: RowActions) {
  return props.row.approval.kind === "override" ? (
    <OverrideDetails {...props} />
  ) : (
    <CommandCard {...props} />
  );
}

/** One request on one line; what does not fit opens under it. */
function GuardApprovalLine(props: RowActions) {
  const gt = useGT();
  const { approval, unwoken } = props.row;
  const [opened, setOpened] = useState(false);
  const isOverride = approval.kind === "override";
  const age = useWaitingAge(approval.createdAt);
  return (
    <li className="flex min-w-0 flex-col gap-1">
      <div className="flex min-w-0 flex-wrap items-center gap-1.5">
        {/* On a phone the buttons go under the line, so what they allow can still be read. */}
        <div className="min-w-0 flex-1 basis-48 text-xs text-muted-foreground">
          <p className="truncate" role={unwoken === null ? undefined : "status"}>
            <span className="font-mono">{approval.guard}</span>{" "}
            <span className="font-medium text-foreground">
              <GuardRequestTitle approval={approval} />
            </span>{" "}
            {unwoken !== null ? unwoken.text : isOverride ? null : <Shown text={approval.reason} />}
          </p>
          <p className="truncate">
            {approval.threadId === null ? null : (
              <>
                <T>
                  Asked by{" "}
                  <Var>
                    <ThreadLink
                      environmentId={props.row.environmentId}
                      threadId={approval.threadId}
                      title={approval.threadTitle}
                    />
                  </Var>
                </T>
                {" · "}
              </>
            )}
            {age}
          </p>
        </div>
        {/* A request is approved only where all it allows shows: in its card, under the line. */}
        <div className="flex items-center gap-1.5">
          {unwoken !== null ? (
            <GuardButtons {...props} size="xs" approveLabel={gt`Allow once`} />
          ) : null}
          <Button
            size="xs"
            variant="ghost"
            aria-expanded={opened}
            onClick={() => setOpened((current) => !current)}
          >
            {opened ? <T>Hide</T> : <T context="verb, opens a request to read it">Review</T>}
          </Button>
        </div>
      </div>
      {opened ? <GuardRequestDetails {...props} /> : null}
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
  const gt = useGT();
  return (
    <ComposerBanner.Scroll className="max-h-[min(9rem,25dvh)]">
      <ul aria-label={gt`Requests from agent guards`} className="flex flex-col gap-1 ps-8 sm:ps-7">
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

/** A request's row on "Waiting on you". */
export function GuardRow({
  place,
  row,
  approvals: { pressing, decide, dismiss },
}: {
  readonly place: WaitingPlace;
  readonly row: GuardApprovalRow;
  readonly approvals: GuardApprovalsState;
}) {
  const gt = useGT();
  const [opened, setOpened] = useState(false);
  const { approval, environmentId, unwoken } = row;
  const actions = { row, decide, dismiss, pressing: pressing.has(guardApprovalRowKey(row)) };
  const request = (
    <span className="font-mono">
      <GuardRequestTitle approval={approval} />
    </span>
  );
  return (
    <WaitingRow
      place={place}
      icon={ShieldAlertIcon}
      title={
        <span className="line-clamp-3">
          {approval.kind === "override" ? (
            <T>
              Allow or decline once: <Var>{request}</Var>
            </T>
          ) : (
            <T>
              Approve or decline a command: <Var>{request}</Var>
            </T>
          )}
        </span>
      }
      project={approval.project}
      until={
        approval.threadTitle === null ? null : (
          <T>
            Until then{" "}
            <Var>
              <ThreadLink
                environmentId={environmentId}
                threadId={approval.threadId}
                title={approval.threadTitle}
              />
            </Var>{" "}
            is stopped
          </T>
        )
      }
      button={
        unwoken === null ? (
          <Button
            size="sm"
            variant="outline"
            aria-expanded={opened}
            onClick={() => setOpened((current) => !current)}
          >
            {opened ? <T>Hide</T> : <T context="verb, opens a request to read it">Review</T>}
          </Button>
        ) : (
          <div className="flex gap-1.5">
            <GuardButtons {...actions} size="sm" approveLabel={gt`Approve once`} />
          </div>
        )
      }
    >
      {unwoken === null ? null : (
        <p role="status" className="text-xs text-muted-foreground">
          {unwoken.text}
        </p>
      )}
      {opened ? (
        <div className="mt-1.5">
          <GuardRequestDetails {...actions} />
        </div>
      ) : null}
    </WaitingRow>
  );
}
