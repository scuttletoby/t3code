# `server.usagePacing`

Default: `{}`, which leaves the machine as upstream's. Decided in [#52](https://github.com/scuttletoby/t3code/issues/52).

Per provider instance (account): `reservePercent` keeps that many points of each limit window free
for the person, released over the window's last 12 hours; `burnFirst` spends this account first;
`noLimits` says the account has no usage limits (an API key). An account without an entry has no
reserve. Only the pacing gate (`usagePacingGate`) acts on it.

Set in `settings.json`:

```json
{ "usagePacing": { "<instance id>": { "reservePercent": 20 } } }
```

The key is the provider instance id, for example `codex` or `codex_work`. In the app: **Settings →
Fork**, section Plan usage pacing, one row per account by its name (an entry for an account that is gone
is listed with **Remove**).

`burnFirstWindows` limits `burnFirst` to some window kinds (`session`, `weekly`, `monthly`,
`other`); the rest keep the even pace. An extra account that may spend its week fast but keeps its
5-hour windows paced:

```json
{
  "usagePacing": {
    "<instance id>": { "burnFirst": true, "burnFirstWindows": ["weekly", "monthly"] }
  }
}
```

Without the list, `burnFirst` spends every window first (as before the list existed). A name that is
not a window kind is ignored on load (that window keeps its pace; a warning is logged) and refused by
a save. In the app, an account with **Spend first** on shows one box per window kind; its summary
names the kinds it spends first. `__fork-report` shows them under `usagePacingBurnFirstWindows`.

A key an entry does not know (a typo such as `burnFirstWindow`) is ignored on load with a warning
that names it; with `burnFirst` on and the list lost that way, every window burns first. The next
settings save writes the entry back as it was read: unknown keys and names are gone from the file.
