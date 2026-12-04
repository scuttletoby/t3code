/**
 * Fork (account failover, fork issue 881): the "Per-thread account rules" row under the account
 * order. It lists the threads that are pinned to their account or paused instead of moving, lets
 * the person add one of this environment's threads, change its rule, or remove it (the thread then
 * follows the order). Server settings only: a rule names one thread, which lives on one server.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: this panel is the fork's own and its text is English only; upstream's translation catalogs hold no fork keys. */
import { useState } from "react";

import { useThreadShells } from "../../../state/entities";
import { Button } from "../../ui/button";
import { Select, SelectItem, SelectPopup, SelectTrigger, SelectValue } from "../../ui/select";
import { useSettingsScope } from "../SettingsScopeContext";
import { useSearchableSetting } from "../settingsSearch";
import { targetsDiffer } from "../waitsAndSlotsSettings.logic";
import { useScopedSettings, useUpdateScopedSettings } from "../useScopedSettings";
import {
  ACCOUNT_THREAD_RULE_OPTIONS,
  type StoredAccountThreadRule,
  accountThreadRuleAddProblem,
  accountThreadRuleCandidates,
  accountThreadRulePatch,
  accountThreadRuleRows,
  accountThreadRulesSummary,
  ruleLabel,
} from "./accountThreadRulesSettings.logic";
import { defaultIs } from "./forkDefaultText.logic";
import { ForkRow } from "./ForkRow";

const MIXED = "The selected environments have different values. Select one environment to edit it.";
const ONE_SERVER =
  "A rule names one thread, which lives on one server. Select one environment to edit its rules.";

function RuleSelect({
  value,
  label,
  onChange,
}: {
  readonly value: StoredAccountThreadRule;
  readonly label: string;
  readonly onChange: (rule: StoredAccountThreadRule) => void;
}) {
  return (
    <Select
      value={value}
      onValueChange={(next) => {
        if (next !== null && next !== value) onChange(next as StoredAccountThreadRule);
      }}
    >
      <SelectTrigger size="sm" className="w-full sm:w-52" aria-label={label}>
        <SelectValue>{ruleLabel(value)}</SelectValue>
      </SelectTrigger>
      <SelectPopup align="end" alignItemWithTrigger={false}>
        {ACCOUNT_THREAD_RULE_OPTIONS.map((option) => (
          <SelectItem hideIndicator key={option.value} value={option.value}>
            {option.label}
          </SelectItem>
        ))}
      </SelectPopup>
    </Select>
  );
}

export function AccountThreadRulesRow() {
  const searchableSetting = useSearchableSetting();
  const updateSettings = useUpdateScopedSettings();
  const rules = useScopedSettings((settings) => settings.accountThreadRules);
  const { targets, environment } = useSettingsScope();
  const mixed = targetsDiffer(targets, (settings) => settings.accountThreadRules);
  // Editing writes to every selected server, but the thread list is one server's: so only one.
  const editable = !mixed && targets.length === 1;
  const shells = useThreadShells().filter(
    (shell) => shell.environmentId === environment?.environmentId,
  );
  // The "Add thread" form: closed (null), or the thread chosen (none at first) and its rule.
  const [draft, setDraft] = useState<{
    readonly threadId: string | null;
    readonly rule: StoredAccountThreadRule;
  } | null>(null);
  const [problem, setProblem] = useState<string | null>(null);

  const rows = accountThreadRuleRows(rules, shells);
  const candidates = accountThreadRuleCandidates(rules, shells);
  const save = (
    threadId: string,
    rule: StoredAccountThreadRule | null,
    options?: Parameters<typeof updateSettings>[1],
  ) => updateSettings(accountThreadRulePatch(threadId, rule), options);
  const add = () => {
    if (draft?.threadId == null) {
      setProblem("Choose a thread first.");
      return;
    }
    const refused = accountThreadRuleAddProblem(rules, draft.threadId);
    setProblem(refused);
    if (refused === null)
      save(draft.threadId, draft.rule, {
        onSaved: () => setDraft(null),
        onFailed: (failure) =>
          setProblem(
            failure && failure.reasons.length > 0
              ? `Not saved: ${failure.reasons.join(" ")}`
              : "Not saved. Try again.",
          ),
      });
  };
  const draftTitle =
    draft?.threadId == null
      ? null
      : (candidates.find((candidate) => candidate.threadId === draft.threadId)?.title ?? null);

  return (
    <ForkRow
      serverScoped
      {...searchableSetting("usage-pacing-account-thread-rules")}
      settingKeys={["accountThreadRules"]}
      lockPaths={["accountThreadRules"]}
      mixed={mixed}
      status={mixed ? undefined : accountThreadRulesSummary(rows)}
      description={
        mixed
          ? MIXED
          : !editable
            ? ONE_SERVER
            : `A thread follows the account order unless it has a rule here. A pinned or paused thread is never moved off its account by the order, so its handoff starts the new session on the same account. New work (sub-agents, threads an agent creates) starts on a new thread, so a parent's rule does not reach it. ${defaultIs("accountThreadRules")}`
      }
    >
      {!editable ? null : (
        <div className="grid gap-2 pb-2 text-xs">
          {rows.length === 0 ? null : (
            <ul aria-label="Per-thread account rules" className="grid gap-1">
              {rows.map((row) => (
                <li key={row.threadId} className="flex flex-wrap items-center gap-2">
                  <span className="flex min-w-0 flex-1 items-baseline gap-1.5">
                    <span className={row.title ? "truncate" : "truncate text-muted-foreground"}>
                      {row.title ?? "Unknown thread"}
                    </span>
                    {row.archived ? (
                      <span className="shrink-0 text-muted-foreground">(archived)</span>
                    ) : null}
                    <span className="shrink-0 text-muted-foreground">{row.threadId}</span>
                  </span>
                  <RuleSelect
                    value={row.rule}
                    label={`Account rule for thread ${row.title ?? row.threadId}`}
                    onChange={(rule) => save(row.threadId, rule)}
                  />
                  <Button
                    size="xs"
                    variant="destructive-outline"
                    aria-label={`Remove the account rule of thread ${row.title ?? row.threadId}`}
                    onClick={() => save(row.threadId, null)}
                  >
                    Remove
                  </Button>
                </li>
              ))}
            </ul>
          )}
          {draft === null ? (
            <div>
              <Button
                size="xs"
                variant="outline"
                disabled={candidates.length === 0}
                onClick={() => {
                  setProblem(null);
                  setDraft({ threadId: null, rule: "pin" });
                }}
              >
                Add thread
              </Button>
            </div>
          ) : (
            <div className="grid gap-2 rounded-lg border border-border/60 p-3">
              <div className="flex flex-wrap items-center gap-2">
                <Select
                  value={draft.threadId}
                  onValueChange={(threadId) => {
                    setProblem(null);
                    if (threadId !== null) setDraft({ ...draft, threadId: threadId as string });
                  }}
                >
                  <SelectTrigger
                    size="sm"
                    className="min-w-0 flex-1"
                    aria-label="Thread for a new account rule"
                  >
                    <SelectValue>{draftTitle ?? "Choose a thread"}</SelectValue>
                  </SelectTrigger>
                  <SelectPopup align="start" alignItemWithTrigger={false}>
                    {candidates.map((candidate) => (
                      <SelectItem hideIndicator key={candidate.threadId} value={candidate.threadId}>
                        {candidate.title}
                      </SelectItem>
                    ))}
                  </SelectPopup>
                </Select>
                <RuleSelect
                  value={draft.rule}
                  label="Account rule for the new thread"
                  onChange={(rule) => setDraft({ ...draft, rule })}
                />
              </div>
              <p className="text-muted-foreground">
                {ACCOUNT_THREAD_RULE_OPTIONS.find((option) => option.value === draft.rule)
                  ?.description ?? ""}
              </p>
              {problem !== null ? (
                <p role="alert" className="text-destructive-foreground">
                  {problem}
                </p>
              ) : null}
              <div className="flex gap-2">
                <Button size="xs" onClick={add}>
                  Save rule
                </Button>
                <Button
                  size="xs"
                  variant="outline"
                  onClick={() => {
                    setProblem(null);
                    setDraft(null);
                  }}
                >
                  Cancel
                </Button>
              </div>
            </div>
          )}
        </div>
      )}
    </ForkRow>
  );
}
