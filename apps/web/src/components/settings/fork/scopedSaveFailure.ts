/** Fork: where a save failed and where it saved; absent when nothing was sent. */
export interface ScopedSaveFailure {
  readonly failed: readonly string[];
  readonly saved: readonly string[];
}

/**
 * Fork: runs when a scoped save fails: where it failed and saved (absent when nothing was sent),
 * then the reason each failed server gave, in `failed`'s order.
 */
export type OnScopedSaveFailed = (
  failure?: ScopedSaveFailure,
  reasons?: readonly string[],
) => void;

/** The arguments `OnScopedSaveFailed` gets for a save that reached the servers. */
export function scopedSaveFailureArgs(
  failedEnvironments: readonly { readonly label: string; readonly message: string }[],
  savedEnvironments: readonly { readonly label: string }[],
): [ScopedSaveFailure, readonly string[]] {
  return [
    {
      failed: failedEnvironments.map(({ label }) => label),
      saved: savedEnvironments.map(({ label }) => label),
    },
    failedEnvironments.map(({ message }) => message),
  ];
}
