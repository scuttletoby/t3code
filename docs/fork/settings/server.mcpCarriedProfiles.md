# `server.mcpCarriedProfiles`

Default: `"apply"`, which leaves the machine as upstream's. Decided in [#640](https://github.com/scuttletoby/t3code/issues/640).

Whether this machine takes tasks that another machine delegated with a profile narrower than `all`
([#640](https://github.com/scuttletoby/t3code/issues/640)). `apply` (the default) cuts such a task
down to the carried profile, as `server.mcpProfiles` says. `refuse` takes no part in carrying: the
features route answers `mcpProfileCarry: false`, so a narrower-profile thread on another machine is
refused before it sends. A task that arrives with one anyway (sent before the setting changed), or
with a profile this machine cannot read, does not start its turn, nor do its sub-agents, and says
why (a sub-agent's refusal gives the reason at the top of the chain). Whichever value is set, a
narrower task on a Codex or other non-Claude instance here does not start its turn, as only Claude
threads apply profiles (see `server.mcpProfiles`), and a sender of this version does not send one. Neither value is an
"ignore the carried profile" value, as a thread could then get more tools by delegating to this
machine. A task that carries `all`, or nothing (from an older T3), runs as before, and the owner's
pick for a task here (`mcpThreadProfiles`) still stands. It is read again for each turn and each
ask, so a change counts from the next one. Only `apply` (in any case, with spaces around it), or
`null`, reads as `apply`; any other value, such as a typo of `refuse` or an empty one, reads as `refuse`, and the
file's other settings keep their values.

`settings.json` is checked on each read too, the same way for a Claude turn, for a delegation's
check of its own thread's profile, and for the features route's answer. When it does not decode
(also when it already did not decode when the server loaded it, which gives every setting its
default), this setting reads as `refuse`, as the file may say so: a narrower carried task is
refused, and the route answers `false`. A managed policy that locks this setting wins over that.
This machine's own threads do not get a wider profile from a broken file
([#681](https://github.com/scuttletoby/t3code/issues/681)). The MCP profile keys (`mcpProfiles`,
`mcpProfile`, `mcpSubagentProfile`, `mcpThreadProfiles` and each project's `mcpProfile` and
`mcpSubagentProfile`) are read from the file on each read, over the settings the server holds
(which can still be an earlier load's, such as a broken file's defaults until it reloads). A file
that is a JSON object but does not decode (a wrong value in another setting) gives the keys its text
holds, read the way a full decode reads them; a valid file that names none of them sets none, so
`all`. A whole file with a JSON syntax typo (a missing comma, a stray quote) whose text names none
of them sets none too, so `all`, and T3 keeps working as upstream does, also after a restart.
"Whole" means its braces, outside strings and comments, close back to the start exactly at its
last character, a `}`. Text that is not a JSON object, names none of them and is not whole (empty,
cut off before its MCP keys, garbage, a list) cannot say, so the server keeps the MCP profile keys
it last read in this run; a server started on such a file has none, and refuses every turn,
delegation and launch until the file is fixed. A missing file is a fresh install (the settings
the server holds, `all` by default) only while the server has read no file's keys since it started;
once it has, a missing file (an editor that saves by renaming the old file away, or a delete) keeps
the keys last read too, until the file is back or the server restarts. Kept keys read carried MCP profiles as `refuse`, and a managed
policy's locks stay over them. Text that names one of them but cannot be read as a JSON object
(cut off half-way through a write, a whole file with a typo, a list, a project map that is not a
map), or a file that cannot be read from disk at all, refuses the same way, saying why. The next
turn reads the file again. When the settings cannot be read in full (they read provider secrets too), the MCP
profile settings come from `settings.json` alone; when that cannot be read either, a turn or a
delegation is refused and the route answers `false`, never anything wider. Only the person can
change it; agents cannot.

```json
{ "mcpCarriedProfiles": "refuse" }
```
