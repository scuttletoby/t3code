import type { ProtectedOutcome, ProtectedPlace, ProtectedPlan } from "@t3tools/contracts";
import {
  choicesWithQuestions,
  firstChoices,
  linkTargets,
  missingAnswers,
  placeOf,
  planWithQuestions,
  protectedAnswers,
  type ProtectedChoices,
  type ProtectedLine,
  provenProviders,
  sendReason,
} from "@t3tools/shared/forkProtected";
import { protectedReasonCopy, protectedWordCopy } from "@t3tools/shared/forkProtectedCopy";
import { T, useGT, useMessages } from "gt-react";
import { type ReactNode, useId, useState } from "react";

import { useNowSecond } from "../../../hooks/useNowSecond";
import { Button } from "../../ui/button";
import { Checkbox } from "../../ui/checkbox";
import { Dialog } from "../../ui/dialog";
import { Radio, RadioGroup } from "../../ui/radio-group";
import { Select, SelectItem, SelectPopup, SelectTrigger, SelectValue } from "../../ui/select";
import { Spinner } from "../../ui/spinner";
import { WizardFooter, WizardHeader, WizardPanel, WizardPopup } from "../../ui/wizard";
import { OutcomeText } from "./OutcomeText";
import { ProtectedDevices } from "./ProtectedDevices";
import { ProtectedLineIcon, ProtectedLineText } from "./ProtectedLineText";
import type { ProtectedAct } from "./ProtectedMachines";
import { useProtectedReading } from "./useProtectedReading";

const PLACES: ReadonlyArray<ProtectedPlace> = ["free-time", "no-agents"];

type Step = "questions" | "devices" | "running" | "ended";

/** Every question of a setup, in two steps, then how it ended. */
export function ProtectProjectDialog({
  plan,
  line,
  protect,
  onClose,
}: {
  readonly plan: ProtectedPlan;
  /** What this machine says now, for the last step: an ended setup alone proves nothing. */
  readonly line: ProtectedLine;
  readonly protect: ProtectedAct<[answers: NonNullable<ReturnType<typeof protectedAnswers>>]>;
  readonly onClose: () => void;
}) {
  const gt = useGT();
  const m = useMessages();
  const now = useNowSecond();
  const [asked, setAsked] = useState(plan);
  const [choices, setChoices] = useState<ProtectedChoices>(() => firstChoices(plan));
  const [step, setStep] = useState<Step>("questions");
  const [outcome, setOutcome] = useState<ProtectedOutcome | undefined>(undefined);
  const missing = missingAnswers(asked, choices);
  const title = plan.project.title;

  const start = async () => {
    const answers = protectedAnswers(asked, choices);
    if (answers === undefined) return setStep("questions");
    setStep("running");
    const next = await protect(answers).catch(() => undefined);
    setOutcome(next);
    if (next?.result === "questions") {
      setAsked(planWithQuestions(asked, next));
      setChoices((all) => choicesWithQuestions(all, next));
      return setStep("questions");
    }
    return setStep("ended");
  };

  return (
    <Dialog
      open
      onOpenChange={(open) => {
        // A running setup goes on without this window, so the window stays and tells how it ends.
        if (!open && step !== "running") onClose();
      }}
    >
      <WizardPopup showCloseButton={step !== "running"}>
        <WizardHeader
          title={
            // The close button is beside it.
            <span className="wrap-anywhere block pr-6">
              {step === "questions" && plan.setup === "screen"
                ? gt`Protect ${{ title }} (1 of 2)`
                : step === "devices"
                  ? gt`Protect ${{ title }} (2 of 2)`
                  : gt`Protect ${{ title }}`}
            </span>
          }
          description={gt`On ${{ machine: plan.machine }}`}
        />
        <WizardPanel>
          <div className="space-y-5">
            {plan.setup === "command" ? (
              <p className="text-sm text-foreground">
                {protectedWordCopy("use-command", m, { command: "t3 protect" })}
              </p>
            ) : step === "questions" ? (
              <>
                {outcome?.result === "questions" ? (
                  <p className="text-sm font-medium text-foreground" role="alert">
                    {protectedWordCopy("more-questions", m)}
                  </p>
                ) : null}
                <Questions plan={asked} choices={choices} onChange={setChoices} />
              </>
            ) : step === "devices" ? (
              <>
                <Group title={protectedWordCopy("ask-devices", m)}>
                  {asked.devices.length === 0 ? (
                    <p className="text-xs text-muted-foreground">
                      {protectedWordCopy("no-devices", m)}
                    </p>
                  ) : (
                    <ProtectedDevices
                      devices={asked.devices}
                      answers={choices.devices}
                      onAnswer={(id, answer) =>
                        setChoices((all) => ({
                          ...all,
                          devices: new Map([...all.devices, [id, answer]]),
                        }))
                      }
                    />
                  )}
                </Group>
                <p className="text-xs text-muted-foreground">
                  {protectedWordCopy("not-certified", m)}
                </p>
              </>
            ) : step === "running" ? (
              <p className="flex items-start gap-2.5 text-sm text-foreground" role="status">
                <Spinner size="md" className="mt-0.5 shrink-0" />
                <span>{protectedWordCopy("setting-up", m)}</span>
              </p>
            ) : (
              <div className="space-y-3 text-sm text-muted-foreground" role="status">
                {outcome?.result === "done" ? (
                  <>
                    <div className="flex gap-2.5">
                      <span className="flex h-5 shrink-0 items-center">
                        <ProtectedLineIcon line={line} />
                      </span>
                      <p className="wrap-anywhere">
                        <ProtectedLineText machine={plan.machine} line={line} now={now} />
                      </p>
                    </div>
                    {line.state === "protected" ? (
                      <ul className="list-disc space-y-1.5 ps-5">
                        <li>{protectedWordCopy("may-system", m)}</li>
                        <li>{protectedWordCopy("may-account", m)}</li>
                        <li>{protectedWordCopy("may-open", m)}</li>
                      </ul>
                    ) : null}
                  </>
                ) : (
                  <p className="wrap-anywhere">
                    <OutcomeText outcome={outcome} now={now} />
                  </p>
                )}
              </div>
            )}
          </div>
        </WizardPanel>
        {plan.setup === "command" || step === "running" || step === "ended" ? (
          <WizardFooter>
            <Button disabled={step === "running"} onClick={onClose}>{gt({
              context: "button, closes the dialog",
            })`Close`}</Button>
          </WizardFooter>
        ) : step === "questions" ? (
          <WizardFooter
            leading={
              missing.length > 0 ? (
                <p className="min-w-0 text-xs text-muted-foreground sm:flex-1 sm:self-center">
                  {protectedWordCopy("answer-missing", m)}
                </p>
              ) : undefined
            }
          >
            <Button disabled={missing.length > 0} onClick={() => setStep("devices")}>
              <T>Next</T>
            </Button>
          </WizardFooter>
        ) : (
          <WizardFooter
            leading={
              <p className="min-w-0 text-xs text-muted-foreground sm:flex-1 sm:self-center">
                {protectedWordCopy("asks-once", m)}
              </p>
            }
          >
            <Button variant="outline" onClick={() => setStep("questions")}>
              <T>Back</T>
            </Button>
            <Button onClick={() => void start()}>{protectedWordCopy("button-protect", m)}</Button>
          </WizardFooter>
        )}
      </WizardPopup>
    </Dialog>
  );
}

function Group({ title, children }: { readonly title: string; readonly children: ReactNode }) {
  const id = useId();
  return (
    <section aria-labelledby={id} className="space-y-2">
      <h3 id={id} className="wrap-anywhere text-sm font-medium text-foreground">
        {title}
      </h3>
      {children}
    </section>
  );
}

function Questions({
  plan,
  choices,
  onChange,
}: {
  readonly plan: ProtectedPlan;
  readonly choices: ProtectedChoices;
  readonly onChange: (change: (all: ProtectedChoices) => ProtectedChoices) => void;
}) {
  const m = useMessages();
  const read = useProtectedReading(0);
  const providers = provenProviders(plan);
  return (
    <>
      <Group title={protectedWordCopy("ask-account", m)}>
        {plan.accounts.some((account) => account.proven) ? null : (
          <p className="text-xs text-foreground">{protectedWordCopy("no-account", m)}</p>
        )}
        <RadioGroup
          aria-label={protectedWordCopy("ask-account", m)}
          value={choices.account ?? null}
          onValueChange={(value) => {
            if (typeof value === "string") onChange((all) => ({ ...all, account: value }));
          }}
        >
          {plan.accounts.map((account) => (
            <label key={account.instanceId} className="flex items-start gap-2.5">
              <Radio value={account.instanceId} disabled={!account.proven} />
              <span className="min-w-0">
                <span className="wrap-anywhere block text-sm text-foreground">
                  {`${account.provider} - ${account.name}`}
                </span>
                {account.proven ? null : (
                  <span className="block text-xs text-muted-foreground">
                    {providers === ""
                      ? protectedWordCopy("not-tested-provider", m, { provider: account.provider })
                      : protectedReasonCopy(
                          sendReason({
                            key: "provider-not-proven",
                            blanks: { provider: account.provider, providers },
                          }),
                          m,
                          read,
                        )}
                  </span>
                )}
              </span>
            </label>
          ))}
        </RadioGroup>
      </Group>
      {plan.otherProjects.length === 0 ? null : (
        <Group title={protectedWordCopy("ask-projects", m)}>
          <p className="text-xs text-muted-foreground">{protectedWordCopy("ask-places", m)}</p>
          <ul className="space-y-2">
            {plan.otherProjects.map((project) => (
              <li key={project.id} className="flex items-center gap-3">
                <span className="wrap-anywhere min-w-0 flex-1 text-sm text-foreground">
                  {project.title}
                </span>
                <Select
                  value={placeOf(choices, project.id)}
                  onValueChange={(value) => {
                    const place = PLACES.find((one) => one === value);
                    if (place !== undefined)
                      onChange((all) => ({
                        ...all,
                        places: new Map([...all.places, [project.id, place]]),
                      }));
                  }}
                >
                  <SelectTrigger size="sm" className="w-40 shrink-0" aria-label={project.title}>
                    <SelectValue>
                      {protectedWordCopy(`button-${placeOf(choices, project.id)}`, m)}
                    </SelectValue>
                  </SelectTrigger>
                  <SelectPopup align="end" alignItemWithTrigger={false}>
                    {PLACES.map((place) => (
                      <SelectItem key={place} value={place}>
                        {protectedWordCopy(`button-${place}`, m)}
                      </SelectItem>
                    ))}
                  </SelectPopup>
                </Select>
              </li>
            ))}
          </ul>
        </Group>
      )}
      {linkTargets(plan.links).map((folder) => {
        const answer = choices.links.get(folder);
        return (
          <Group key={folder} title={protectedWordCopy("ask-link", m, { folder })}>
            <RadioGroup
              aria-label={protectedWordCopy("ask-link", m, { folder })}
              value={answer === undefined ? null : answer ? "yes" : "no"}
              onValueChange={(value) =>
                onChange((all) => ({
                  ...all,
                  links: new Map([...all.links, [folder, value === "yes"]]),
                }))
              }
            >
              <label className="flex items-start gap-2.5">
                <Radio value="yes" />
                <span className="text-sm text-foreground">
                  {protectedWordCopy("button-link-yes", m)}
                </span>
              </label>
              <label className="flex items-start gap-2.5">
                <Radio value="no" />
                <span className="text-sm text-foreground">
                  {protectedWordCopy("button-link-no", m)}
                  <span className="block text-xs text-muted-foreground">
                    {protectedWordCopy("link-left-open", m)}
                  </span>
                </span>
              </label>
            </RadioGroup>
          </Group>
        );
      })}
      {plan.oldCopies ? (
        <label className="flex items-start gap-2.5">
          <Checkbox
            checked={choices.removeOldCopies}
            onCheckedChange={(checked) =>
              onChange((all) => ({ ...all, removeOldCopies: checked === true }))
            }
          />
          <span className="text-sm text-foreground">
            {protectedWordCopy(plan.host === "mac" ? "ask-old-copies-mac" : "ask-old-copies", m)}
          </span>
        </label>
      ) : null}
    </>
  );
}
