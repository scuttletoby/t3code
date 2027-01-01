/**
 * Fork (issue 3290): "Accept all" shows the exact answer for every "Quick yes" question, each of
 * which can be unticked, then posts the ticked ones one after the other. What was posted leaves;
 * what was not stays with the reason, here and on its row.
 */
import { DEFAULT_OWNER_QUESTION_RULE, type OwnerQuestionEntry } from "@t3tools/contracts";
import { part, plural, T, useGT, useMessages } from "gt-react";
import { useEffect, useRef, useState } from "react";

import { Button } from "~/components/ui/button";
import { Checkbox } from "~/components/ui/checkbox";
import {
  Dialog,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogPanel,
  DialogPopup,
  DialogTitle,
} from "~/components/ui/dialog";
import { refreshIssueLists } from "~/state/issues";

import { answerEach, ownerDecisionBody } from "./ownerAnswer.logic";
import { answerProblem, postAnswer, warnLabelLeft } from "./postAnswer";
import type { WaitingQuestion } from "./waitingList.logic";

const idOf = ({ entry }: WaitingQuestion) => entry.url;

export function AcceptAllDialog({
  questions,
  onAnswered,
  onProblem,
  onClose,
}: {
  /** As they read when the dialog opened: what is posted is what was shown. */
  readonly questions: ReadonlyArray<WaitingQuestion>;
  readonly onAnswered: (entry: OwnerQuestionEntry) => void;
  /** Why a question was not answered, or null once it is tried again. */
  readonly onProblem: (entry: OwnerQuestionEntry, problem: string | null) => void;
  readonly onClose: () => void;
}) {
  const gt = useGT();
  const m = useMessages();
  const [left, setLeft] = useState(questions);
  const [unticked, setUnticked] = useState<ReadonlySet<string>>(() => new Set());
  const [problems, setProblems] = useState<ReadonlyMap<string, string>>(() => new Map());
  /** No longer the question shown here: another try cannot post it. */
  const [settled, setSettled] = useState<ReadonlySet<string>>(() => new Set());
  const [posting, setPosting] = useState(false);
  const [stopping, setStopping] = useState(false);
  const stop = useRef(false);
  // oxlint-disable-next-line t3code/no-unreasoned-state-sync -- leaving the page stops before the next answer
  useEffect(() => {
    stop.current = false;
    return () => {
      stop.current = true;
    };
  }, []);

  const ticked = left.filter((question) => {
    const id = idOf(question);
    return !unticked.has(id) && !settled.has(id);
  });
  const count = ticked.length;

  const post = async () => {
    if (posting || count === 0) return;
    setPosting(true);
    const touched = new Set<OwnerQuestionEntry["environmentId"]>();
    let failed = 0;
    await answerEach(ticked, {
      stopped: () => stop.current,
      answer: ({ entry, shown, answer }) => {
        onProblem(entry, null);
        return postAnswer(entry, shown!, ownerDecisionBody(answer, DEFAULT_OWNER_QUESTION_RULE)!);
      },
      ended: (question, end) => {
        const { entry } = question;
        const id = idOf(question);
        touched.add(entry.environmentId);
        if (end.kind === "posted") {
          warnLabelLeft(end, entry.displayKey, m);
          onAnswered(entry);
          setLeft((current) => current.filter((other) => idOf(other) !== id));
          return;
        }
        failed += 1;
        const problem = answerProblem(end, m);
        onProblem(entry, problem);
        setProblems((current) => new Map(current).set(id, problem));
        if (end.why === "answered" || end.why === "closed" || end.why === "changed")
          setSettled((current) => new Set(current).add(id));
      },
    });
    for (const environmentId of touched) refreshIssueLists(environmentId);
    setPosting(false);
    // Stopped, or all of it posted. Otherwise the reasons stay to read.
    if (stop.current || failed === 0) onClose();
  };
  const close = () => {
    if (!posting) return onClose();
    stop.current = true;
    setStopping(true);
  };

  return (
    <Dialog open onOpenChange={(open) => (open ? undefined : close())}>
      <DialogPopup>
        <DialogHeader>
          <DialogTitle>
            {gt`${plural(
              { count: left.length },
              {
                one: part`Accept ${{ count: left.length }} recommendation`,
                other: part`Accept ${{ count: left.length }} recommendations`,
              },
            )}`}
          </DialogTitle>
          <DialogDescription>
            <T>Each ticked answer is posted on its own issue.</T>
          </DialogDescription>
        </DialogHeader>
        <DialogPanel>
          <div className="flex flex-col gap-3">
            {left.map((question) => {
              const id = idOf(question);
              const problem = problems.get(id);
              return (
                <label key={id} className="flex items-start gap-3">
                  <Checkbox
                    className="mt-0.5"
                    checked={!unticked.has(id) && !settled.has(id)}
                    disabled={posting || settled.has(id)}
                    onCheckedChange={(checked) =>
                      setUnticked((current) => {
                        const next = new Set(current);
                        if (checked) next.delete(id);
                        else next.add(id);
                        return next;
                      })
                    }
                  />
                  <span className="flex min-w-0 flex-col gap-0.5">
                    <span className="text-sm wrap-anywhere">{question.text}</span>
                    <span className="text-xs text-muted-foreground wrap-anywhere">
                      {question.entry.projectTitle} {question.entry.displayKey}
                      {" · "}
                      {gt`Your answer: ${{ answer: question.answer }}`}
                    </span>
                    {problem ? (
                      <span role="alert" className="text-xs text-destructive">
                        {problem}
                      </span>
                    ) : null}
                  </span>
                </label>
              );
            })}
          </div>
        </DialogPanel>
        <DialogFooter>
          <Button variant="outline" disabled={stopping} onClick={close}>
            {posting ? <T context="verb, stops posting">Stop</T> : <T>Cancel</T>}
          </Button>
          <Button disabled={posting || count === 0} onClick={() => void post()}>
            {posting ? (
              <T>Posting…</T>
            ) : (
              gt`${plural(
                { count },
                {
                  one: part`Post ${{ count }} answer`,
                  other: part`Post ${{ count }} answers`,
                },
              )}`
            )}
          </Button>
        </DialogFooter>
      </DialogPopup>
    </Dialog>
  );
}
