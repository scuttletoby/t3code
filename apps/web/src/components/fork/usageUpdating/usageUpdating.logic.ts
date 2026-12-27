import type { UsageBucket, UsageProviderKind } from "@t3tools/contracts/usage";

interface AnsweringEnvironment {
  readonly summary: {
    readonly buckets: readonly Pick<UsageBucket, "provider" | "records">[];
  } | null;
}

/**
 * Which Usage figures to fade once there is an answer, or null for upstream's rule. Upstream fades
 * every figure until the slowest computer has read its history again, so one slow or silent computer
 * leaves a whole page of good answers unreadable. Here only agents with nothing to show yet stay
 * marked; `UsageUpdatingNote` says what is still being read.
 */
export function fadeOnlyUnanswered(
  readingProviders: ReadonlySet<UsageProviderKind>,
  environments: readonly AnsweringEnvironment[],
  hiddenProviders: ReadonlySet<UsageProviderKind>,
) {
  const answered = new Set<UsageProviderKind>();
  for (const { summary } of environments) {
    for (const bucket of summary?.buckets ?? []) {
      if (bucket.records > 0 && !hiddenProviders.has(bucket.provider))
        answered.add(bucket.provider);
    }
  }
  if (answered.size === 0) return null;
  const providers = new Set([...readingProviders].filter((provider) => !answered.has(provider)));
  return { partial: false, everyProvider: false, providers };
}
