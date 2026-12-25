/**
 * Fork (fleet usage, fork issues 1146, 1553, 2099 & 2315): fold linked-machine usage readings into the
 * original Usage tab's per-provider pooled bars (one deduped list, no separate card), one bar per
 * window for a provider's accounts. The fold is inert while the server has no linked machine.
 */
import { useAtomValue } from "@effect/atom-react";
import { toServerClock } from "@t3tools/client-runtime/clock";
import type { LimitPool, LimitPresentations } from "@t3tools/shared/usageLimits";
import { formatResetsIn } from "@t3tools/shared/usageLimitsCopy";
import { useMessages } from "gt-react";
import type { ReactNode } from "react";

import { environmentPresentations } from "../../../state/presentation";
import { readUsagePagePreferences } from "../../usage/usagePagePreferences";
import { ResetCredits } from "../../usage/UsageLimits";
import { PROVIDER_PRESENTATION } from "../../usage/usageProviders";
import { accountLabel, combinedResetCountdowns } from "./combinedUsage.logic";
import { mergeFleetPresentations, type MergedFleetUsage } from "./fleetUsage.logic";
import { useForkFleetUsage } from "./fleetUsageAtom";
import { useFleetUsageNow } from "./fleetUsageClock";
import { ForkUsageLimitsView } from "./ForkUsageLimitsView";

export { combinePoolAccounts, withoutCoveredNotices } from "./combinedUsage.logic";

/** Renders the redesigned unified Usage · Limits view (fork issue 2748). */
export function renderLimits(presentations: LimitPresentations, now: number): ReactNode | null {
  return <ForkUsageLimitsView presentations={presentations} now={now} />;
}

/**
 * Merge linked-machine usage readings into `presentations` (freshest reading wins, deduped,
 * honoring the Usage page's environment and provider filters). Returns `presentations` untouched
 * when no linked machine exists.
 */
export function useFleetUsage(presentations: LimitPresentations, now: number): MergedFleetUsage {
  const fleet = useForkFleetUsage();
  // The page's `now` moves only on a limits refresh; this one ticks so a kept answer ages.
  const fleetNow = useFleetUsageNow(now);
  const allPresentations = useAtomValue(environmentPresentations.presentationsWithProvidersAtom);
  const selectedEnvironmentIds =
    allPresentations.size > 0 && presentations.size < allPresentations.size
      ? new Set(presentations.keys())
      : null;
  const hiddenDrivers = new Set(
    (readUsagePagePreferences().hiddenProviders ?? []).map(
      (provider) => PROVIDER_PRESENTATION[provider].driverKind,
    ),
  );
  return mergeFleetPresentations(presentations, fleet, fleetNow, {
    selectedEnvironmentIds,
    hiddenDrivers,
    serverNow: toServerClock,
  });
}

/**
 * Under a combined bar (`combinePoolAccounts`): each account's reset where the accounts reset at
 * different times (fork issue 2315), and the real accounts' reset credits, which the combined
 * segment cannot redeem for one account.
 */
export function CombinedResetCredits({
  pool,
  now,
}: {
  readonly pool: LimitPool;
  readonly now: number;
}) {
  const m = useMessages();
  if (pool.accounts.length < 2) return null;
  const countdowns = combinedResetCountdowns(pool, now, (window) =>
    formatResetsIn(window, now, m, "refill"),
  );
  const items = pool.accounts.flatMap((account) =>
    account.redeem && account.limits.resetCredits?.availableCount
      ? [{ account, redeem: account.redeem, credits: account.limits.resetCredits }]
      : [],
  );
  if (items.length === 0 && countdowns.length === 0) return null;
  return (
    <div className="-mt-5 flex flex-col gap-2">
      {countdowns.length > 0 ? (
        <ul
          className="flex flex-col gap-1 text-xs text-muted-foreground tabular-nums"
          data-testid="fork-combined-reset-countdowns"
        >
          {countdowns.map((window) => (
            <li key={window.id} className="flex flex-wrap items-baseline gap-x-3 gap-y-0.5">
              <span className="font-medium text-foreground/80">{window.label}</span>
              {window.countdowns.map((countdown) => (
                <span key={countdown.key}>
                  {countdown.name} <span className="text-foreground">{countdown.text}</span>
                </span>
              ))}
            </li>
          ))}
        </ul>
      ) : null}
      {items.length > 0 ? (
        <ul className="flex flex-col gap-2" data-testid="fork-combined-reset-credits">
          {items.map(({ account, redeem, credits }) => (
            <li key={account.key} className="flex flex-col gap-1">
              <span className="text-xs font-medium text-foreground/80">
                {accountLabel(account)}
              </span>
              <ResetCredits
                environmentId={redeem.environmentId}
                input={redeem.input}
                credits={credits}
                now={now}
              />
            </li>
          ))}
        </ul>
      ) : null}
    </div>
  );
}
