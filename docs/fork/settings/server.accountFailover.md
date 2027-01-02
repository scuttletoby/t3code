# `server.accountFailover`

Default: `true`, which differs from upstream's. Decided in [#3249](https://github.com/scuttletoby/t3code/issues/3249).

Automatically moves work to another account of the same provider when the current account reaches
its usage limit and no hand-written [`server.accountOrder`](server.accountOrder.md) is set.

- Does nothing while only one account of a provider exists (or when multiple instances share the
  same login).
- Once a second account of the same provider with room exists, delegated tasks, agent-launched
  threads, handoffs, usage-limit resumes, and new-thread drafts move automatically without needing
  a hand-written order.
- Never moves subscription work automatically onto an account marked `noLimits` (such as a
  pay-per-use API key); list it in `accountOrder` explicitly if you want that.
- A hand-written server or project `accountOrder` (including an explicit empty `[]` on a project to
  disable failover there) always takes precedence.
- Existing installs upgraded from before #3249 keep `false` unless turned on.

Change it in **Settings → Fork → Switch accounts automatically** or in `settings.json`: `"accountFailover": true` or `"accountFailover": false`.
