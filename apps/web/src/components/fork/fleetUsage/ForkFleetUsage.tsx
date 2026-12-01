/**
 * Fork (fleet usage, fork issues 1146 & 1553): fold linked-machine usage readings into the
 * original Usage tab's per-provider pooled bars (one deduped list, no separate card) and render
 * each account's quiet "read on <machine>" note beneath its provider section. Inert while the
 * server has no linked machine.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
import { useAtomValue } from "@effect/atom-react";
import { toServerClock } from "@t3tools/client-runtime/clock";
import type { LimitAccount, LimitPool, LimitPresentations } from "@t3tools/shared/usageLimits";

import { environmentPresentations } from "../../../state/presentation";
import { providerClients } from "../../settings/providerDriverMeta";
import { readUsagePagePreferences } from "../../usage/usagePagePreferences";
import { PROVIDER_PRESENTATION } from "../../usage/usageProviders";
import { mergeFleetPresentations, type MergedFleetUsage } from "./fleetUsage.logic";
import { useForkFleetUsage } from "./fleetUsageAtom";
import { useFleetUsageNow } from "./fleetUsageClock";

function accountInitials(email: string): string {
  const [local = "", domain = ""] = email.split("@");
  return `${local[0] ?? ""}${domain[0] ?? ""}`.toUpperCase() || "?";
}

function accountLabel(account: LimitAccount): string {
  if (account.displayName) return account.displayName;
  if (account.email) return accountInitials(account.email);
  return providerClients.get(account.driver)?.label ?? String(account.driver);
}

/**
 * Merge linked-machine usage readings into `presentations` (freshest reading wins, deduped,
 * honoring the Usage page's environment and provider filters). Returns `presentations` untouched
 * and an empty `notes` map when no linked machine exists.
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

/** Quiet per-account reading note ("Read on <machine>, 9 min ago") beneath a provider's bars. */
export function ReadingNotes({
  pool,
  notes,
}: {
  readonly pool: LimitPool;
  readonly notes: ReadonlyMap<string, string>;
}) {
  const items = pool.accounts.flatMap((account) => {
    const note = notes.get(account.key);
    return note ? [{ account, note }] : [];
  });
  if (items.length === 0) return null;
  const multi = pool.accounts.length > 1;
  return (
    <ul
      className="-mt-5 flex flex-col gap-1 text-xs text-muted-foreground"
      data-testid="fork-fleet-usage-notes"
    >
      {items.map(({ account, note }) => (
        <li
          key={account.key}
          className="flex min-w-0 flex-wrap items-baseline gap-x-1.5"
          data-testid="fork-fleet-usage-note"
        >
          {multi ? (
            <>
              <span className="font-medium text-foreground/80">{accountLabel(account)}</span>
              <span aria-hidden>·</span>
              <span>read {note}</span>
            </>
          ) : (
            <span>Read {note}</span>
          )}
        </li>
      ))}
    </ul>
  );
}
