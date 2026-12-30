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
  readInFull,
  waitingOnYou,
} from "@t3tools/contracts";
import { Atom } from "effect/reactivity";
import { CircleCheckIcon } from "lucide-react";
import type { ReactNode } from "react";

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
import { issueEnvironment, useIssueList } from "~/state/issues";

import { needsYou, needsYouCountText, needsYouMachines, waitingEmptyTitle } from "./needsYou.logic";
import { NeedsYouOnMachines } from "./NeedsYouOnMachines";
import { NeedsYouPairing, usePairingWaits } from "./NeedsYouPairing";
import { NeedsYouPrompts, usePromptIndexRows } from "./NeedsYouPrompts";
import { NeedsYouServerUpdates, useServerUpdatesNeedingYou } from "./NeedsYouServerUpdates";
import { NeedsYouSteps, useNeedsYouSteps } from "./NeedsYouSteps";
import { GuardApprovalsSection, useGuardApprovals } from "../guardApprovals/GuardApprovals";
import { OwnerQuestionAnswer } from "./OwnerQuestionAnswer";

import { readOfDetail } from "./waitingOnYou.logic";

const RULE = DEFAULT_OWNER_QUESTION_RULE;

type ReadsByCandidate = ReadonlyArray<ReturnType<typeof readOfDetail>>;
type CandidateRef = Pick<
  EnvironmentIssueEntry,
  "environmentId" | "projectId" | "tracker" | "host" | "scope" | "key"
>;

// The comments and label events of each candidate, read through the detail query the issue panel
// shares, in one atom per candidate list: React cannot subscribe to a list of atoms whose length
// changes. A failed check must not put an already answered question back on the page.
const candidateReads = Atom.family((key: string) =>
  Atom.make((get): ReadsByCandidate =>
    (JSON.parse(key) as ReadonlyArray<CandidateRef>).map((candidate) =>
      readOfDetail(
        get(
          issueEnvironment.detail({
            environmentId: candidate.environmentId,
            input: {
              projectId: candidate.projectId,
              tracker: candidate.tracker,
              host: candidate.host,
              scope: candidate.scope,
              key: candidate.key,
            },
          }),
        ),
      ),
    ),
  ).pipe(Atom.withLabel(`fork:owner-questions:reads:${key}`)),
);

function candidatesKey(candidates: ReadonlyArray<EnvironmentIssueEntry>): string {
  return JSON.stringify(
    candidates.map(({ environmentId, projectId, tracker, host, scope, key }): CandidateRef => ({
      environmentId,
      projectId,
      tracker,
      host,
      scope,
      key,
    })),
  );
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
  const promptRows = usePromptIndexRows();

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
  const labelledList = useIssueList(targets.labelled);
  const isPending = allList.isPending || labelledList.isPending;
  const listError = allList.error ?? labelledList.error;
  // Refreshing a list still loading would cancel it and start over, losing the scopes already read.
  useLiveRefresh(
    () => {
      if (!allList.isPending) allList.reload();
      if (!labelledList.isPending) labelledList.reload();
    },
    { key: JSON.stringify(targets) },
  );
  const refresh = () => {
    allList.refresh();
    labelledList.refresh();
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
      targets: targets.labelled,
      answers: labelledList.answers,
      error: labelledList.error,
    },
  });
  const candidates = ownerQuestionCandidates(answers, RULE);
  const reads = useAtomValue(candidateReads(candidatesKey(candidates)));
  const readOf = new Map(candidates.map((candidate, index) => [candidate, reads[index]]));
  const verified = candidates.filter((candidate) => readOf.get(candidate) !== "unavailable");
  const missingDetails = verified.length !== candidates.length;
  const staleDetails = reads.some((read) => read !== "unavailable" && read?.stale);
  const complete = readInFull(gaps) && !missingDetails && !staleDetails;
  const view = waitingOnYou(
    verified,
    (candidate) => {
      const read = readOf.get(candidate);
      return read && read !== "unavailable" ? read : undefined;
    },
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
    promptRows.loading ||
    (!machineSteps.view.nothingWaits &&
      machineSteps.view.rows.length === 0 &&
      !machineSteps.view.problem);
  const incomplete =
    guardApprovals.problem !== null ||
    promptRows.unavailable ||
    machineSteps.view.problem !== null ||
    onMachines.unread.length > 0 ||
    pairing.unreadHosts.length > 0;
  const body: ReactNode = !issuesSupported ? (
    <PullRequestsUnavailableState
      title="Issues unavailable"
      error="Update this environment's T3 Code server to browse issues."
    />
  ) : noneAnswered && isPending ? (
    <PullRequestListGhost />
  ) : noneAnswered && listError ? (
    <PullRequestsUnavailableState error={listError} onRetry={retry} refreshing={isPending} />
  ) : (
    <WaitingQuestions
      view={view}
      complete={complete}
      emptyTitle={waitingEmptyTitle(
        onMachines.signedOut.length +
          serverUpdates.rows.length +
          pairing.count +
          promptRows.entries.length +
          Number(checking || incomplete) +
          guardApprovals.rows.length,
        machineSteps.view,
      )}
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
                {checking || view.checking > 0 || (isPending && noneAnswered)
                  ? "Checking what’s waiting on you…"
                  : incomplete || (issuesSupported && !complete)
                    ? "Some requests couldn’t be checked."
                    : needsYouCountText(
                        view.waiting.length,
                        onMachines.signedOut.length,
                        machineSteps.view.rows.length,
                        issuesSupported,
                      )}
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
            <OwnerQuestionAnswer entry={entry} rule={RULE} />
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
