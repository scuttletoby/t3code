/**
 * Fork: which accounts the Fork page lists one by one. T3 knows nine agents before any is installed,
 * so a new computer would show a row for each; only those set up there, and those with a saved value,
 * get one.
 */

export interface AccountsInUse<Row> {
  readonly rows: ReadonlyArray<Row>;
  /** What to say about the accounts left out; `null` when none is. */
  readonly note: string | null;
}

export function accountsInUse<Row extends { readonly instanceId: string }>(
  rows: ReadonlyArray<Row>,
  providers: ReadonlyArray<{
    readonly instanceId: string;
    readonly installed?: boolean | undefined;
  }>,
  hasSavedValue: (row: Row) => boolean,
): AccountsInUse<Row> {
  // The same account can be on several selected computers: one that has it installed is enough.
  const installed = new Map<string, boolean>();
  for (const provider of providers) {
    installed.set(
      provider.instanceId,
      installed.get(provider.instanceId) === true || provider.installed !== false,
    );
  }
  const shown = rows.filter((row) => hasSavedValue(row) || installed.get(row.instanceId) !== false);
  if (shown.length === rows.length) return { rows: shown, note: null };
  return {
    rows: shown,
    note:
      shown.length === 0
        ? "No agent is set up yet. Set one up in Settings → Providers, and it shows here."
        : "Only agents that are set up show here. Add more in Settings → Providers.",
  };
}
