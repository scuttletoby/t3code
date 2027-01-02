/**
 * Fork (issue 3290): everything that waits on the owner, as one list: what connected machines ask
 * for and the open owner questions of their projects. The page shows it and the sidebar counts it,
 * from the same rows. Upstream's Issues files are not changed: this reads the same issue listing,
 * and the rule in contracts (forkOwnerQuestions.ts) picks the questions.
 */
import { useAtomValue } from "@effect/atom-react";
import type { EnvironmentIssueEntry } from "@t3tools/client-runtime/issue-list";
import { enabledEnvironmentIds } from "@t3tools/client-runtime/state/connections";
import {
  type CutScope,
  DEFAULT_OWNER_QUESTION_RULE,
  type EnvironmentId,
  listingGaps,
  type OwnerQuestionEntry,
  ownerQuestionCandidates,
  ownerQuestionStatus,
  ownerQuestionTargets,
  readInFull,
  waitingOnYou,
} from "@t3tools/contracts";
import { Option } from "effect";
import { AsyncResult, Atom } from "effect/reactivity";
import { useEffect } from "react";

import { environmentCatalog } from "~/connection/catalog";
import { useLiveRefresh } from "~/hooks/useLiveRefresh";
import { appAtomRegistry } from "~/rpc/atomRegistry";
import {
  useConnectedEnvironmentIds,
  useEnvironmentProviders,
  useEnvironments,
} from "~/state/environments";
import { issueEnvironment, useIssueList } from "~/state/issues";

import {
  type GuardApprovalRow,
  guardApprovalRowKey,
  useGuardApprovals,
} from "../guardApprovals/GuardApprovals";
import { answerHere } from "../promptMirror/promptMirrorAnswer.logic";
import { usePairingWaits } from "./NeedsYouPairing";
import { refreshPromptIndex, usePromptIndexRows, type WaitingPrompt } from "./NeedsYouPrompts";
import { useServerUpdatesNeedingYou } from "./NeedsYouServerUpdates";
import { refreshNeedsYouSteps, type StepToDo, useNeedsYouSteps } from "./NeedsYouSteps";
import {
  needsYou,
  needsYouMachines,
  pagePromptIndex,
  type SignedOutProvider,
} from "./needsYou.logic";
import type { ApprovalWait, LinkWait } from "./pairing.logic";
import type { ServerUpdateRow } from "./serverUpdates.logic";
import { waitingFacts } from "./waitingFacts";
import {
  questionChecksOf,
  versionSince,
  waitingGroups,
  type WaitingPlace,
  type WaitingQuestion,
  waitingQuestion,
} from "./waitingList.logic";
import {
  hideAnswered,
  issueVersion,
  needsDetailRead,
  needsLabelledList,
  readOfDetail,
  savedVerdicts,
  saveVerdicts,
  verdictKey,
} from "./waitingOnYou.logic";

const RULE = DEFAULT_OWNER_QUESTION_RULE;
/** The page reads the issue lists again when it is opened or come back to. The sidebar is always
 * there, so it leaves GitHub's read limit alone in between. */
const LIST_FRESH_MS = { page: 30_000, sidebar: 4 * 60_000 };
const REQUESTS_EVERY_MS = { page: 15_000, sidebar: 30_000 };
const FACTS_EVERY_MS = 60_000;

export type WaitingItem = WaitingPlace &
  (
    | { readonly kind: "question"; readonly question: WaitingQuestion }
    | { readonly kind: "prompt"; readonly prompt: WaitingPrompt }
    | { readonly kind: "guard"; readonly row: GuardApprovalRow }
    | { readonly kind: "step"; readonly step: StepToDo }
    | { readonly kind: "signIn"; readonly row: SignedOutProvider }
    | { readonly kind: "link"; readonly row: LinkWait }
    | { readonly kind: "device"; readonly row: ApprovalWait }
    | { readonly kind: "update"; readonly row: ServerUpdateRow }
  );
export type QuestionItem = Extract<WaitingItem, { kind: "question" }>;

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
/** The listed revision each detail was last read again for, by whichever view saw it first. */
const checked = new WeakMap<object, string>();

/** A question answered here leaves before the tracker's lists say so. */
export function questionAnswered(issue: OwnerQuestionEntry) {
  const next = new Map(appAtomRegistry.get(verdicts));
  next.delete(verdictKey(issue));
  next.set(verdictKey(issue), "posted");
  appAtomRegistry.set(verdicts, saveVerdicts(next));
}

export interface ListProblems {
  /** What the issue listing said, as the tracker or the connection words it. */
  readonly messages: ReadonlyArray<string>;
  readonly cut: ReadonlyArray<CutScope>;
  readonly staleAnswers: boolean;
  readonly hiddenQuestions: boolean;
  /** Machines something could not be read from. */
  readonly machines: ReadonlyArray<string>;
}

export type WaitingList = ReturnType<typeof useWaitingList>;

export function useWaitingList(view: "page" | "sidebar") {
  const { environments } = useEnvironments();
  const connected = useConnectedEnvironmentIds();
  const labelOf = (id: EnvironmentId) =>
    environments.find((environment) => environment.environmentId === id)?.label ?? id;

  const steps = useNeedsYouSteps();
  const guards = useGuardApprovals(connected);
  const pairing = usePairingWaits();
  const updates = useServerUpdatesNeedingYou(environments);
  const index = usePromptIndexRows(REQUESTS_EVERY_MS[view]);
  const factRows = waitingFacts.useRows(connected, FACTS_EVERY_MS);
  const facts = connected.map((id) => factRows.get(id));
  const providersByEnvironment = useEnvironmentProviders();
  const catalog = useAtomValue(environmentCatalog.catalogValueAtom);
  const onMachines = needsYou(
    needsYouMachines(environments, enabledEnvironmentIds(catalog)),
    (environmentId) => providersByEnvironment.get(environmentId),
  );

  const targets = ownerQuestionTargets(
    environments
      .filter(
        (environment) =>
          connected.includes(environment.environmentId) &&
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
  // Check each machine independently. Mount already revalidates stale list atoms.
  const reload = (mode: "manual" | "background") => {
    for (const target of [...targets.all, ...labelled]) {
      const current = appAtomRegistry.get(issueEnvironment.list(target));
      if (current.waiting) continue;
      if (
        mode === "background" &&
        current._tag === "Success" &&
        Date.now() - current.timestamp < LIST_FRESH_MS[view]
      )
        continue;
      issueEnvironment.refreshList(appAtomRegistry, target, mode);
    }
  };
  useLiveRefresh(() => reload("background"), { key: `${view}:${JSON.stringify(targets.all)}` });
  const refresh = () => {
    reload("manual");
    refreshPromptIndex(connected);
    if (steps.environmentId && connected.includes(steps.environmentId))
      refreshNeedsYouSteps(steps.environmentId);
    guards.refresh();
    for (const id of connected) void waitingFacts.refresh(id);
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
  // oxlint-disable-next-line t3code/no-unreasoned-state-sync -- a new search result may overtake an older detail read
  useEffect(() => {
    for (const [index, row] of candidates.entries()) {
      const current = reads[index]!;
      if (current.waiting || current._tag !== "Success") continue;
      const atom = detailOf(row);
      const version = issueVersion(row);
      if (needsDetailRead(row, current.value) && checked.get(atom) !== version) {
        checked.set(atom, version);
        issueEnvironment.oweDetailRefresh(appAtomRegistry, atom);
        appAtomRegistry.refresh(atom);
      }
    }
  }, [candidates, reads]);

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
      const detail = Option.getOrNull(AsyncResult.value(result)) ?? null;
      const verdict = decisions.get(verdictKey(candidate));
      const read = readOfDetail(result, verdict);
      const hidden = hideAnswered(verdict, candidate, detail);
      const missing = !hidden && read === "unavailable";
      const stale = (hidden && !detail) || (read !== "unavailable" && read?.stale === true);
      return [
        candidate,
        { detail, read: read === "unavailable" ? null : read, hidden, missing, stale },
      ] as const;
    }),
  );
  const missingDetails = [...readOf.values()].some((row) => row.missing);
  const staleDetails = [...readOf.values()].some((row) => row.stale);
  const questions = waitingOnYou(
    candidates.filter((candidate) => {
      const row = readOf.get(candidate);
      return !row?.hidden && !row?.missing;
    }),
    (candidate) => readOf.get(candidate)?.read ?? undefined,
    RULE,
  );
  const { checks, unreadable: checksUnreadable } = questionChecksOf(facts);

  const primary = steps.environmentId;
  const prompts = pagePromptIndex(index);
  const items: WaitingItem[] = [
    ...questions.waiting.map((entry): WaitingItem => {
      const question = waitingQuestion(entry, readOf.get(entry)?.detail ?? null, checks, RULE);
      const key = `question\u0000${entry.url}`;
      return { kind: "question", key, stops: false, since: question.askedAt, question };
    }),
    ...prompts.entries.flatMap(({ entry }): WaitingItem[] => {
      const answer =
        primary &&
        answerHere(entry, { environmentId: primary, threadId: entry.childThreadId }, connected);
      if (!answer) return [];
      const { kind, promptId } = answer;
      const { environmentId } = answer.threadRef;
      return [
        {
          kind: "prompt",
          key: `prompt\u0000${environmentId}\u0000${entry.childThreadId}\u0000${promptId}`,
          stops: true,
          since: entry.since ?? null,
          prompt: { environmentId, entry, kind, promptId },
        },
      ];
    }),
    ...guards.rows.map((row): WaitingItem => ({
      kind: "guard",
      key: `guard\u0000${guardApprovalRowKey(row)}`,
      stops: true,
      since: row.approval.createdAt,
      row,
    })),
    ...(primary ? steps.rows : []).map((step): WaitingItem => ({
      kind: "step",
      key: `step\u0000${step.id}`,
      stops: true,
      since: step.createdAt,
      step: { ...step, environmentId: primary! },
    })),
    ...onMachines.signedOut.map((row): WaitingItem => ({
      kind: "signIn",
      key: `signIn\u0000${row.environmentId}\u0000${row.instanceId}`,
      stops: true,
      since: factRows.get(row.environmentId)?.signedOutSince[row.instanceId] ?? null,
      row,
    })),
    ...pairing.links.map((row): WaitingItem => ({
      kind: "link",
      key: `link\u0000${row.hostEnvironmentId}\u0000${row.linkedEnvironmentId}`,
      stops: row.expiresInDays === null,
      since: row.expiredAt,
      row,
    })),
    ...pairing.approvals.map((row): WaitingItem => ({
      kind: "device",
      key: `device\u0000${row.environmentId}`,
      stops: true,
      since: null,
      row,
    })),
    ...updates.rows.map((row): WaitingItem => ({
      kind: "update",
      key: `update\u0000${row.environmentId}`,
      stops: false,
      since: versionSince(row.targetVersion, facts),
      row,
    })),
  ];

  const requestsUnread =
    index.unavailable === true ||
    guards.problem !== null ||
    steps.unread ||
    onMachines.unread.length > 0 ||
    pairing.unreadHosts.length > 0 ||
    checksUnreadable;
  const problems: ListProblems = {
    messages: [
      ...new Set(
        [
          allList.error ?? labelledList.error,
          // Both listings read the same projects, so a project that failed fails in both.
          ...answers.flatMap(([, answer]) =>
            answer.errors.map((error) => `${error.projectTitle}: ${error.message}`),
          ),
          guards.problem,
        ].filter((message) => message !== null),
      ),
    ],
    cut: gaps.cut,
    staleAnswers: staleDetails,
    hiddenQuestions: missingDetails,
    machines: [
      ...new Set([
        ...onMachines.unread,
        ...pairing.unreadHosts,
        ...(steps.unread && primary ? [labelOf(primary)] : []),
        ...connected
          .filter((id) => factRows.get(id)?.questionChecks.state === "unreadable")
          .map(labelOf),
      ]),
    ].toSorted((a, b) => a.localeCompare(b)),
  };
  return {
    groups: waitingGroups(
      items,
      (item): item is QuestionItem => item.kind === "question" && item.question.quick,
    ),
    guards,
    environments,
    isPending,
    /** Something was not read yet, so more may come. */
    checking:
      guards.loading ||
      pairing.loading ||
      index.loading ||
      steps.loading ||
      questions.checking > 0 ||
      (isPending && answers.length === 0),
    /** Something could not be read: an empty list is then not "nothing waits". */
    incomplete:
      requestsUnread ||
      !readInFull(gaps) ||
      missingDetails ||
      staleDetails ||
      answers.some(([, answer]) => "saved" in answer),
    /** A connected machine's requests could not be read: the sidebar leads here even without rows. */
    requestsHidden: index.unavailable === true,
    problems,
    refresh,
  };
}
