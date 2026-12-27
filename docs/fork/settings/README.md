# Fork settings

Fork only. One page per fork setting, named by the setting: `server.<key>.md` (the server's
`settings.json`), `projectOverride.<key>.md` (one project's overrides) and `client.<key>.md` (one
client). Where settings live and how to check what a machine has on: [the fork's README](../README.md#where-settings-live).

Each page starts with its setting as the title and one line of facts, then says what it does and how to
switch it on:

```markdown
# `server.<key>`

Default: `<the default as settings.json writes it>`, which leaves the machine as upstream's. Decided in [#123](https://github.com/scuttletoby/t3code/issues/123).
```

The default, "leaves the machine as upstream's" (or "differs from upstream's") and "decided in" come
from one table in the code, [`packages/contracts/src/forkDefaults.ts`](../../../packages/contracts/src/forkDefaults.ts).
A test (`packages/shared/src/forkDocs.test.ts`) fails when a page's line and that table differ, a
setting has no page, or a page names no setting. A setting whose default is "not set" is absent by
default.

For `waitFor`, `agentSlots`, `playtest`, `stopFinishedChildren` and `lanes` only the `enabled` switch
is pinned, and for `placement` and `armedSweep` only `mode`; their other fields are tuning
that does nothing while the switch is off. Handoff pins `mode`, `roles` and `source`.

A pull request that adds a fork setting adds its page here; one that changes a setting edits that
setting's page. The folder has no shared list to append to, so two pull requests that add settings
never touch the same lines.

## An open pull request that still edits the old README sections

Until [#1390](https://github.com/scuttletoby/t3code/issues/1390) the settings were one table and one
section each in `docs/fork/README.md`. A pull request made before that which adds or edits a row or a
section there conflicts with `main` in that file. Merge `main`, keep `main`'s README, and move what the
pull request wrote into the setting's page here: a new setting gets a new page that starts as above, an
edited section's text goes into its page (`###` headings become `#`, `####` become `##`, and a relative
link gains a `../`). The table row needs nothing: the page's facts line replaces it. `forkDocs.test.ts`
fails while a setting's row or section is left in the README, and names this folder.

## A setting the fork removed

An early draft had a client setting for one "anchor machine" for new work. It was removed before it
shipped: upstream's load balancing does the same. Settings saved with it still load. See
[anchor-machine.md](../anchor-machine.md).

The work panel's switch, `client.workPanelEnabled` (an orchestrator's side panel showed "fleet
activity": each machine's agent slots and free memory, the gardener's last run and the slot
filler's queue), was removed in [#2167](https://github.com/scuttletoby/t3code/issues/2167) with the
panel and its `fork.workPanel` call. A client settings file that still has it loads as before; the
key is dropped on read. Memory per machine and in total moved to the sidebar's Memory section
([`client.sidebarMemoryEnabled`](client.sidebarMemoryEnabled.md)); the side panel shows the Lineage
list again, with the sub-orchestrators and the gardener pinned on top.
