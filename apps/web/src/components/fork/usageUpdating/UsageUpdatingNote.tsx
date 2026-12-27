import type { UsageProviderKind } from "@t3tools/contracts/usage";
import { withoutUsageProviders } from "@t3tools/client-runtime/state/usage";
import { usageProgress } from "@t3tools/client-runtime/state/usage-progress";
import type { EnvironmentUsageStatus } from "@t3tools/client-runtime/state/usage-selection";
import { T, useMessages } from "gt-react";

import { PROVIDER_PRESENTATION } from "../../usage/usageProviders";

/** Says which computers or agents are still being read. Sits in the page's top margin: no jump. */
export function UsageUpdatingNote({
  selectedEnvironments: environments,
  hiddenProviders,
  refreshingUsage: refreshing,
}: {
  readonly selectedEnvironments: readonly EnvironmentUsageStatus[];
  readonly hiddenProviders: ReadonlySet<UsageProviderKind>;
  readonly refreshingUsage: boolean;
}) {
  const m = useMessages();
  const { label } = usageProgress(
    withoutUsageProviders(environments, hiddenProviders),
    { refreshing, providerLabel: (provider) => PROVIDER_PRESENTATION[provider].label },
    m,
  );
  const missing = environments.some(
    (environment) =>
      environment.isConnected && environment.summary === null && environment.error === null,
  );
  return (
    <div role="status" className="relative -mb-6 h-0 text-xs text-muted-foreground">
      {label === null ? null : (
        <p className="absolute right-0 bottom-1 max-w-full truncate opacity-100 transition-opacity delay-150 starting:opacity-0">
          {label}
          {missing ? (
            <>
              {" "}
              <T>Totals are partial while selected environments scan.</T>
            </>
          ) : null}
        </p>
      )}
    </div>
  );
}
