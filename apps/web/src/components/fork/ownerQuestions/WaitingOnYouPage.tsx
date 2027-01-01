/**
 * Fork: "Waiting on you", one list of everything that needs the owner (issue 3290): what stops
 * work first, then the longest waiting, and apart from that the questions a yes settles.
 */
import { OWNER_QUESTION_LIST_LIMIT, type OwnerQuestionEntry } from "@t3tools/contracts";
import { part, plural, T, useGT } from "gt-react";
import { CircleCheckIcon } from "lucide-react";
import { type ReactNode, useState } from "react";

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
import { isElectron } from "~/env";

import { GuardRow } from "../guardApprovals/GuardApprovals";
import { AcceptAllDialog } from "./AcceptAll";
import { SignInRow } from "./NeedsYouOnMachines";
import { DeviceRow, LinkRow } from "./NeedsYouPairing";
import { PromptRow } from "./NeedsYouPrompts";
import { UpdateRow } from "./NeedsYouServerUpdates";
import { StepRow } from "./NeedsYouSteps";
import { QuestionRow } from "./OwnerQuestionAnswer";
import {
  type ListProblems,
  questionAnswered,
  type QuestionItem,
  useWaitingList,
  type WaitingItem,
  type WaitingList,
} from "./useWaitingList";
import type { WaitingQuestion } from "./waitingList.logic";

export function WaitingOnYouPage() {
  const gt = useGT();
  const list = useWaitingList("page");
  return (
    <SidebarInset className="h-dvh min-h-0 overflow-hidden overscroll-y-none">
      <div className="flex min-h-0 min-w-0 flex-1 flex-col overflow-x-hidden bg-background">
        <WorkspacePageHeader electron={isElectron} className="relative bg-background">
          <WorkspaceBreadcrumb ariaLabel={gt`Waiting on you breadcrumb`}>
            <WorkspaceBreadcrumbItem current>
              <h1 className="truncate">
                <T>Waiting on you</T>
              </h1>
            </WorkspaceBreadcrumbItem>
          </WorkspaceBreadcrumb>
          <div className="min-w-0 flex-1" />
        </WorkspacePageHeader>
        <div className="topbar-scroll-fade scrollbar-gutter-both min-h-0 flex-1 overflow-y-auto">
          <WorkspacePageContainer width="expanded" className="min-h-full gap-4">
            <WaitingOnYouList list={list} />
          </WorkspacePageContainer>
        </div>
      </div>
    </SidebarInset>
  );
}

/** What the page says and lists, from what `useWaitingList` read. */
export function WaitingOnYouList({ list }: { readonly list: WaitingList }) {
  const gt = useGT();
  const { thought, quick, count, stopped } = list.groups;
  /** The questions "Accept all" opened with, or null while it is closed. */
  const [accepting, setAccepting] = useState<ReadonlyArray<WaitingQuestion> | null>(null);
  /** Why "Accept all" did not post an answer, by issue. */
  const [problems, setProblems] = useState<ReadonlyMap<string, string>>(() => new Map());
  const onProblem = (entry: OwnerQuestionEntry, problem: string | null) =>
    setProblems((current) => {
      const next = new Map(current);
      if (problem === null) next.delete(entry.url);
      else next.set(entry.url, problem);
      return next;
    });

  const status = list.checking
    ? gt`Checking what’s waiting on you…`
    : list.incomplete
      ? gt`Some requests couldn’t be checked.`
      : null;
  const summary =
    count === 0
      ? (status ?? gt`Nothing is waiting on you.`)
      : [
          gt`${plural(
            { count },
            {
              one: part`${{ count }} thing waits on you`,
              other: part`${{ count }} things wait on you`,
            },
          )}`,
          stopped > 0
            ? gt`${plural(
                { count: stopped },
                {
                  one: part`${{ count: stopped }} stops work now`,
                  other: part`${{ count: stopped }} stop work now`,
                },
              )}`
            : null,
          status,
        ]
          .filter(Boolean)
          .join(" · ");

  const row = (item: WaitingItem) => {
    switch (item.kind) {
      case "question":
        return (
          <QuestionRow
            key={item.key}
            place={item}
            question={item.question}
            problem={problems.get(item.question.entry.url)}
            onAnswered={questionAnswered}
          />
        );
      case "prompt":
        return <PromptRow key={item.key} place={item} prompt={item.prompt} />;
      case "guard":
        return <GuardRow key={item.key} place={item} row={item.row} approvals={list.guards} />;
      case "step":
        return <StepRow key={item.key} place={item} step={item.step} />;
      case "signIn":
        return <SignInRow key={item.key} place={item} row={item.row} />;
      case "link":
        return <LinkRow key={item.key} place={item} row={item.row} />;
      case "device":
        return <DeviceRow key={item.key} place={item} row={item.row} />;
      case "update":
        return (
          <UpdateRow
            key={item.key}
            place={item}
            row={item.row}
            serverConfig={
              list.environments.find(
                ({ environmentId }) => environmentId === item.row.environmentId,
              )?.serverConfig
            }
          />
        );
    }
  };

  return (
    <>
      <div className="flex items-center gap-2">
        <p role="status" className="min-w-0 flex-1 text-sm text-muted-foreground">
          {summary}
        </p>
        <Button
          size="icon"
          variant="outline"
          aria-label={gt`Refresh what waits on you`}
          onClick={list.refresh}
          disabled={list.isPending}
        >
          <RefreshIcon size="md" refreshing={list.isPending} />
        </Button>
      </div>
      <Problems problems={list.problems} />
      {count === 0 && status === null ? (
        <Empty>
          <EmptyMedia variant="icon">
            <CircleCheckIcon />
          </EmptyMedia>
          <EmptyHeader>
            <EmptyTitle>
              <T>Nothing is waiting on you</T>
            </EmptyTitle>
            <EmptyDescription>
              <T>When an agent needs your help, you’ll see the question or next step here.</T>
            </EmptyDescription>
          </EmptyHeader>
        </Empty>
      ) : null}
      {thought.length > 0 ? (
        <Group title={gt`Needs your thought`} count={thought.length}>
          {thought.map(row)}
        </Group>
      ) : null}
      {quick.length > 0 ? (
        <Group
          title={gt`Quick yes`}
          count={quick.length}
          action={
            <Button
              size="sm"
              variant="outline"
              onClick={() => setAccepting(quick.map((item) => (item as QuestionItem).question))}
            >
              {gt`Accept all ${{ count: quick.length }}…`}
            </Button>
          }
        >
          {quick.map(row)}
        </Group>
      ) : null}
      {accepting === null ? null : (
        <AcceptAllDialog
          questions={accepting}
          onAnswered={questionAnswered}
          onProblem={onProblem}
          onClose={() => setAccepting(null)}
        />
      )}
    </>
  );
}

function Group({
  title,
  count,
  action,
  children,
}: {
  readonly title: string;
  readonly count: number;
  readonly action?: ReactNode;
  readonly children: ReactNode;
}) {
  return (
    <section aria-label={title} className="flex flex-col gap-1">
      <div className="flex min-h-7 items-center gap-2 px-3">
        <h2 className="min-w-0 flex-1 text-xs font-medium text-muted-foreground">
          {title} · {count}
        </h2>
        {action}
      </div>
      {children}
    </section>
  );
}

/** What could not be read, and what that may hide. */
function Problems({ problems }: { readonly problems: ListProblems }) {
  const gt = useGT();
  const limit = OWNER_QUESTION_LIST_LIMIT;
  const lines = [
    ...problems.messages,
    ...problems.cut.map(({ host, scope, labelled }) => {
      const where = host === "" ? scope : `${scope} (${host})`;
      return labelled
        ? gt`${{ where }}: only the ${{ limit }} most recently updated open issues marked for your attention were checked. Older questions may be missing.`
        : gt`${{ where }}: only the ${{ limit }} most recently updated open issues were checked for questions. Older issues appear only if marked for your attention.`;
    }),
    problems.staleAnswers
      ? gt`Some answers couldn’t be checked again. Those questions use the last known answers.`
      : null,
    problems.hiddenQuestions
      ? gt`Some questions are hidden because their answers couldn’t be checked.`
      : null,
    problems.machines.length > 0
      ? gt`Not everything could be checked on ${{ machines: problems.machines.join(", ") }}.`
      : null,
  ].filter((line) => line !== null);
  return lines.map((line) => (
    <p key={line} className="text-xs whitespace-pre-line text-muted-foreground">
      {line}
    </p>
  ));
}
