/**
 * Fork: "Waiting on you", the open owner questions of every project on every connected
 * server, each with its recommendation and an answer box (OwnerQuestionAnswer). Upstream's Issues
 * page files are not changed: this page reads the same issue listing and rows, and the rule in
 * contracts (forkOwnerQuestions.ts) picks the questions.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: this page is the fork's own and its text is English only; upstream's translation catalogs hold no fork keys. */
import { useAtomValue } from "@effect/atom-react";
import type { EnvironmentIssueEntry } from "@t3tools/client-runtime/issue-list";
import { enabledEnvironmentIds } from "@t3tools/client-runtime/state/connections";
import {
  type CutScope,
  DEFAULT_OWNER_QUESTION_RULE,
  listingGaps,
  OWNER_QUESTION_LIST_LIMIT,
  ownerQuestionCandidates,
  ownerQuestionTargets,
  ownerQuestionStatus,
  readInFull,
  waitingOnYou,
} from "@t3tools/contracts";
import { Option } from "effect";
import { AsyncResult, Atom } from "effect/reactivity";
import { CircleCheckIcon } from "lucide-react";
import { type ReactNode, useEffect, useRef } from "react";

import { useOpenLink } from "~/browser/useOpenLink";
import { IssueRow, type IssueRowTarget } from "~/components/issue/IssueRow";
import { PullRequestListGhost } from "~/components/pullRequest/PullRequestGhosts";
import { PullRequestsUnavailableState } from "~/components/pullRequest/PullRequestsUnavailableState";
import { RefreshIcon } from "~/components/ui/refresh-icon";
import { WorkspaceBreadcrumb, WorkspaceBreadcrumbItem } from "~/components/WorkspaceBreadcrumb";
import { WorkspacePageContainer } from "~/components/WorkspacePageContainer";
import { WorkspacePageHeader } from "~/components/WorkspacePageHeader";
import { Button } from "~/components/ui/button";
import {
  Empty,
  EmptyDescription,
  EmptyHeader,
  EmptyMedia,
  EmptyTitle,
} from "~/components/ui/empty";
import { SidebarInset } from "~/components/ui/sidebar";
import { environmentCatalog } from "~/connection/catalog";
import { isElectron } from "~/env";
import { useLiveRefresh } from "~/hooks/useLiveRefresh";
import {
  useConnectedEnvironmentIds,
  useEnvironmentProviders,
  useEnvironments,
  useIssuesSupported,
} from "~/state/environments";
import { appAtomRegistry } from "~/rpc/atomRegistry";
import { issueEnvironment, useIssueList } from "~/state/issues";

import {
  needsYou,
  needsYouCountText,
  needsYouMachines,
  pagePromptIndex,
  waitingEmptyTitle,
} from "./needsYou.logic";
import { NeedsYouOnMachines } from "./NeedsYouOnMachines";
import { NeedsYouPairing, usePairingWaits } from "./NeedsYouPairing";
import { NeedsYouPrompts, refreshPromptIndex, usePromptIndexRows } from "./NeedsYouPrompts";
import { NeedsYouServerUpdates, useServerUpdatesNeedingYou } from "./NeedsYouServerUpdates";
import { NeedsYouSteps, useNeedsYouSteps } from "./NeedsYouSteps";
import { GuardApprovalsSection, useGuardApprovals } from "../guardApprovals/GuardApprovals";
import { OwnerQuestionAnswer } from "./OwnerQuestionAnswer";

import {
  issueVersion,
  needsDetailRead,
  needsLabelledList,
  readOfDetail,
  hideAnswered,
  verdictKey,
  saveVerdicts,
  savedVerdicts,
} from "./waitingOnYou.logic";

const RULE = DEFAULT_OWNER_QUESTION_RULE;

type CandidateRef = Pick<
  EnvironmentIssueEntry,
  "environmentId" | "projectId" | "tracker" | "host" | "scope" | "key"
>;

function detailOf({ environmentId, projectId, tracker, host, scope, key }: CandidateRef) {
  return issueEnvironment.detail({
    environmentId,
    input: { projectId, tracker, host, scope, key },
  });
}

// Keep the shared detail subscription warm across navigation. The list tells us which
// details changed, even for an issue whose identity stayed the same throughout a refresh.
const warmDetail = Atom.family((key: string) => {
  const detail = detailOf(JSON.parse(key) as CandidateRef);
  return Atom.make((get) => get(detail)).pipe(Atom.setIdleTTL(5 * 60_000));
});
const candidateReads = Atom.family((key: string) =>
  Atom.make((get) => (JSON.parse(key) as string[]).map((id) => get(warmDetail(id)))),
);

function candidatesKey(candidates: ReadonlyArray<EnvironmentIssueEntry>): string {
  return JSON.stringify(
    candidates.map(({ environmentId, projectId, tracker, host, scope, key }) =>
      JSON.stringify({ environmentId, projectId, tracker, host, scope, key }),
    ),
  );
}

const verdicts = Atom.make(savedVerdicts()).pipe(Atom.keepAlive);

function answered(issue: EnvironmentIssueEntry) {
  const next = new Map(appAtomRegistry.get(verdicts));
  next.delete(verdictKey(issue));
  next.set(verdictKey(issue), "posted");
  appAtomRegistry.set(verdicts, saveVerdicts(next));
}

function uniqueErrors<E extends { readonly projectId: string; readonly message: string }>(
  errors: ReadonlyArray<E>,
): ReadonlyArray<E> {
  const seen = new Set<string>();
  return errors.filter((error) => {
    const id = `${error.projectId}\u0000${error.message}`;
    if (seen.has(id)) return false;
    seen.add(id);
    return true;
  });
}

/** Says which repository was cut and what that may hide. */
function cutText(cut: CutScope): string {
  const where = cut.host === "" ? cut.scope : `${cut.scope} (${cut.host})`;
  return cut.labelled
    ? `${where}: only the ${OWNER_QUESTION_LIST_LIMIT} most recently updated open issues marked for your attention were checked. Older questions may be missing.`
    : `${where}: only the ${OWNER_QUESTION_LIST_LIMIT} most recently updated open issues were checked for questions. Older issues appear only if marked for your attention.`;
}

export function WaitingOnYouPage() {
  const { environments } = useEnvironments();
  const issuesSupported = useIssuesSupported();
  const openLink = useOpenLink(null);
  const machineSteps = useNeedsYouSteps();
  // Every connected machine's, each read and decided on its own machine (fork issue 2269).
  const connectedMachines = useConnectedEnvironmentIds();
  const guardApprovals = useGuardApprovals(connectedMachines);
  const providersByEnvironment = useEnvironmentProviders();
  const catalog = useAtomValue(environmentCatalog.catalogValueAtom);
  const onMachines = needsYou(
    needsYouMachines(environments, enabledEnvironmentIds(catalog)),
    (environmentId) => providersByEnvironment.get(environmentId),
  );
  const pairing = usePairingWaits();
  const index = usePromptIndexRows();
  const promptRows = pagePromptIndex(index);

  const targets = ownerQuestionTargets(
    environments
      .filter(
        (environment) =>
          connectedMachines.includes(environment.environmentId) &&
          environment.serverConfig?.environment.capabilities.issues === true,
      )
      .map((environment) => environment.environmentId),
    RULE,
  );
  const allList = useIssueList(targets.all);
  const byMachine = new Map(allList.answers);
  const labelled = targets.labelled.filter((target, index) =>
    needsLabelledList(
      byMachine.get(target.environmentId),
      allList.error !== null &&
        appAtomRegistry.get(issueEnvironment.list(targets.all[index]!))._tag === "Failure",
    ),
  );
  const labelledList = useIssueList(labelled);
  const isPending = allList.isPending || labelledList.isPending;
  const listError = allList.error ?? labelledList.error;
  // Check each machine independently. Mount already revalidates stale list atoms.
  const reload = (mode: "manual" | "background") => {
    for (const target of [...targets.all, ...labelled]) {
      const current = appAtomRegistry.get(issueEnvironment.list(target));
      if (current.waiting) continue;
      if (
        mode === "background" &&
        current._tag === "Success" &&
        Date.now() - current.timestamp < 30_000
      )
        continue;
      issueEnvironment.refreshList(appAtomRegistry, target, mode);
    }
  };
  useLiveRefresh(() => reload("background"), { key: JSON.stringify(targets.all) });
  const refresh = () => {
    reload("manual");
    refreshPromptIndex(connectedMachines);
    machineSteps.refresh();
    guardApprovals.refresh();
  };
  const retry = () => {
    allList.retry();
    labelledList.retry();
  };

  const answers = [...allList.answers, ...labelledList.answers];
  const gaps = listingGaps({
    all: { targets: targets.all, answers: allList.answers, error: allList.error },
    labelled: {
      targets: labelled,
      answers: labelledList.answers,
      error: labelledList.error,
    },
  });
  const candidates = ownerQuestionCandidates(answers, RULE);
  const reads = useAtomValue(candidateReads(candidatesKey(candidates)));
  const decisions = useAtomValue(verdicts);
  const checked = useRef(new WeakMap<object, string>());
  // oxlint-disable-next-line t3code/no-unreasoned-state-sync -- a new search result may overtake an older detail read
  useEffect(() => {
    for (const [index, row] of candidates.entries()) {
      const current = reads[index]!;
      if (current.waiting || current._tag !== "Success") continue;
      const atom = detailOf(row);
      const version = issueVersion(row);
      if (needsDetailRead(row, current.value) && checked.current.get(atom) !== version) {
        checked.current.set(atom, version);
        issueEnvironment.oweDetailRefresh(appAtomRegistry, atom);
        appAtomRegistry.refresh(atom);
      }
    }
  }, [candidates, reads, checked]);

  // Failed details get a retry on the next list read, never in a loop on their own result.
  // oxlint-disable-next-line t3code/no-unreasoned-state-sync -- retry transient detail errors with the list
  useEffect(() => {
    for (const row of ownerQuestionCandidates(
      [...allList.answers, ...labelledList.answers],
      RULE,
    )) {
      const atom = detailOf(row);
      const current = appAtomRegistry.get(atom);
      if (!current.waiting && current._tag === "Failure") appAtomRegistry.refresh(atom);
    }
  }, [allList.answers, labelledList.answers]);

  // oxlint-disable-next-line t3code/no-unreasoned-state-sync -- retain the last verified status alongside the persisted list across a tab reload
  useEffect(() => {
    const current = appAtomRegistry.get(verdicts);
    let next: typeof current | undefined;
    for (const [index, row] of candidates.entries()) {
      const result = reads[index]!;
      if (result._tag !== "Success" || result.waiting || needsDetailRead(row, result.value))
        continue;
      const key = verdictKey(row);
      const read = readOfDetail(result);
      if (!read || read === "unavailable") continue;
      const status = ownerQuestionStatus(row, read.comments, RULE, read.labelEvents);
      if (status === "answered" || (status === "waiting" && current.get(key) !== "posted")) {
        if (status === current.get(key)) continue;
        if (!next) next = new Map(current);
        next.set(key, status);
      }
    }
    if (next) appAtomRegistry.set(verdicts, saveVerdicts(next));
  }, [candidates, reads]);

  const readOf = new Map(
    candidates.map((candidate, index) => {
      const result = reads[index]!;
      const detail = Option.getOrNull(AsyncResult.value(result));
      const verdict = decisions.get(verdictKey(candidate));
      const read = readOfDetail(result, verdict);
      const hidden = hideAnswered(verdict, candidate, detail);
      const missing = !hidden && read === "unavailable";
      const stale = (hidden && !detail) || (read !== "unavailable" && read?.stale);
      return [
        candidate,
        { read: read === "unavailable" ? null : read, hidden, missing, stale },
      ] as const;
    }),
  );
  const missingDetails = [...readOf.values()].some((row) => row.missing);
  const staleDetails = [...readOf.values()].some((row) => row.stale);
  const complete =
    readInFull(gaps) &&
    !missingDetails &&
    !staleDetails &&
    !answers.some(([, answer]) => "saved" in answer);
  const view = waitingOnYou(
    candidates.filter((candidate) => {
      const row = readOf.get(candidate);
      return !row?.hidden && !row?.missing;
    }),
    (candidate) => readOf.get(candidate)?.read ?? undefined,
    RULE,
  );
  const environmentLabels = new Map(environments.map((e) => [e.environmentId, e.label] as const));
  const serverUpdates = useServerUpdatesNeedingYou(environments);
  const showEnvironment = targets.all.length > 1;
  // Both listings read the same projects, so a project that failed fails in both.
  const errors = uniqueErrors(answers.flatMap(([, answer]) => answer.errors));

  const open = (entry: IssueRowTarget) => {
    void openLink(entry.url).catch((error: unknown) => console.error(error));
  };

  const noneAnswered = answers.length === 0;
  const checking =
    guardApprovals.loading ||
    pairing.loading ||
    index.loading ||
    (!machineSteps.view.nothingWaits &&
      machineSteps.view.rows.length === 0 &&
      !machineSteps.view.problem);
  const incomplete =
    guardApprovals.problem !== null ||
    promptRows.unavailable ||
    machineSteps.view.problem !== null ||
    onMachines.unread.length > 0 ||
    pairing.unreadHosts.length > 0;
  const summary = needsYouCountText({
    prompts: promptRows,
    guards: guardApprovals.rows.length,
    localSteps: machineSteps.view.rows.length,
    questions: view.waiting.length,
    signIns: onMachines.signedOut.length,
    updates: serverUpdates.rows.length,
    pairings: pairing.count,
  });
  const status =
    checking || view.checking > 0 || (isPending && noneAnswered)
      ? "Checking what’s waiting on you…"
      : incomplete || (issuesSupported && !complete)
        ? "Some requests couldn’t be checked."
        : null;
  const body: ReactNode = !issuesSupported ? (
    <PullRequestsUnavailableState
      title="Issues unavailable"
      error="Update this environment's T3 Code server to browse issues."
    />
  ) : noneAnswered && isPending ? (
    <PullRequestListGhost />
  ) : noneAnswered && listError ? (
    <PullRequestsUnavailableState error={listError} onRetry={retry} refreshing={isPending} />
  ) : summary && view.waiting.length === 0 && view.checking === 0 ? null : (
    <WaitingQuestions
      view={view}
      complete={complete}
      emptyTitle={waitingEmptyTitle(Number(status !== null), machineSteps.view)}
      environmentLabels={showEnvironment ? environmentLabels : undefined}
      open={open}
    />
  );

  return (
    <SidebarInset className="h-dvh min-h-0 overflow-hidden overscroll-y-none">
      <div className="flex min-h-0 min-w-0 flex-1 flex-col overflow-x-hidden bg-background">
        <WorkspacePageHeader electron={isElectron} className="relative bg-background">
          <WorkspaceBreadcrumb ariaLabel="Waiting on you breadcrumb">
            <WorkspaceBreadcrumbItem current>
              <h1 className="truncate">Waiting on you</h1>
            </WorkspaceBreadcrumbItem>
          </WorkspaceBreadcrumb>
          <div className="min-w-0 flex-1" />
        </WorkspacePageHeader>
        <div className="topbar-scroll-fade scrollbar-gutter-both min-h-0 flex-1 overflow-y-auto">
          <WorkspacePageContainer width="expanded" className="min-h-full gap-4">
            <div className="flex items-center gap-2">
              <p className="min-w-0 flex-1 text-sm text-muted-foreground">
                {[summary, status].filter(Boolean).join(" · ") ||
                  (issuesSupported
                    ? "Nothing is waiting on you."
                    : "No requests on your machines.")}
                {view.waiting.length > 0 ? " Select a question to open the issue." : null}
              </p>
              <Button
                size="icon"
                variant="outline"
                aria-label="Refresh what waits on you"
                onClick={refresh}
                disabled={isPending}
              >
                <RefreshIcon size="md" refreshing={isPending} />
              </Button>
            </div>
            {listError && !noneAnswered ? (
              <p className="text-xs text-muted-foreground">
                {listError} Showing the questions that loaded.
              </p>
            ) : null}
            {gaps.unread.length > 0 && isPending && !noneAnswered ? (
              <p className="text-xs text-muted-foreground">
                Still reading{" "}
                {gaps.unread.map((id) => environmentLabels.get(id) ?? "a server").join(", ")}…
              </p>
            ) : null}
            {gaps.cut.map((cut) => (
              <p
                key={`${cut.labelled ? "labelled" : "all"}\u0000${cut.host}\u0000${cut.scope}`}
                className="text-xs text-muted-foreground"
              >
                {cutText(cut)}
              </p>
            ))}
            {staleDetails ? (
              <p className="text-xs text-muted-foreground">
                Some answers couldn’t be checked again. Those questions use the last known answers.
              </p>
            ) : null}
            {missingDetails ? (
              <p className="text-xs text-muted-foreground">
                Some questions are hidden because their answers couldn’t be checked.
              </p>
            ) : null}
            {errors.map((error) => (
              <p
                key={`${error.projectId}\u0000${error.message}`}
                className="text-xs text-muted-foreground"
              >
                {error.projectTitle}: {error.message}
              </p>
            ))}
            <NeedsYouPrompts index={promptRows} />
            <NeedsYouOnMachines view={onMachines} />
            <NeedsYouServerUpdates view={serverUpdates} environments={environments} />
            <NeedsYouPairing view={pairing} />
            <NeedsYouSteps steps={machineSteps} />
            <GuardApprovalsSection approvals={guardApprovals} />
            {body}
          </WorkspacePageContainer>
        </div>
      </div>
    </SidebarInset>
  );
}

export function WaitingQuestions({
  view,
  complete,
  emptyTitle,
  environmentLabels,
  open,
}: {
  view: ReturnType<typeof waitingOnYou>;
  complete: boolean;
  emptyTitle: string;
  environmentLabels?: ReadonlyMap<string, string> | undefined;
  open: (entry: IssueRowTarget) => void;
}) {
  if (view.waiting.length === 0 && view.checking === 0) {
    return complete ? (
      <Empty>
        <EmptyMedia variant="icon">
          <CircleCheckIcon />
        </EmptyMedia>
        <EmptyHeader>
          <EmptyTitle>{emptyTitle}</EmptyTitle>
          <EmptyDescription>
            When an agent needs your help, you’ll see the question or next step here.
          </EmptyDescription>
        </EmptyHeader>
      </Empty>
    ) : (
      <Empty>
        <EmptyHeader>
          <EmptyTitle>No questions found so far</EmptyTitle>
          <EmptyDescription>
            Some issues couldn’t be checked. There may still be questions for you.
          </EmptyDescription>
        </EmptyHeader>
      </Empty>
    );
  }
  return (
    <div className="flex flex-col gap-1">
      {view.waiting.map((issue) => {
        const entry = {
          ...issue,
          title:
            issue.title.trim().replace(/^owner question(?![\p{L}\p{N}])\s*[:–—-]?\s*/iu, "") ||
            "Open the issue to read the question",
          labels: [],
        };
        return (
          <div key={`${entry.environmentId}\u0000${entry.url}`} className="flex flex-col">
            <IssueRow
              entry={entry}
              selected={false}
              showScope
              showTracker={false}
              environmentLabel={environmentLabels?.get(entry.environmentId)}
              onSelect={open}
            />
            <OwnerQuestionAnswer entry={issue} rule={RULE} onAnswered={() => answered(issue)} />
          </div>
        );
      })}
      {view.checking > 0 ? (
        <p className="px-3 py-2 text-xs text-muted-foreground">
          Checking {view.checking} more for an answer…
        </p>
      ) : null}
    </div>
  );
}
