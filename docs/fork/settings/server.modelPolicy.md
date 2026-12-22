# `server.modelPolicy`

Default: `{"mode":"off","allow":[]}`, which leaves the machine as upstream's. Decided in [#268](https://github.com/scuttletoby/t3code/issues/268).

Which models (and efforts) agents may pick, per provider driver. `mode` is `off` (agents pick any
model, as upstream's do), `advise` (agents are only told) or `enforce` (a pick off the list is
refused). Each `allow` row names a `driver` and a `model`; `efforts` (non-empty) limits the efforts
for that model, and a row without it checks only the model. `defaultEffort` must be one of the
row's `efforts`; `useFor` is a short note shown to agents when they pick.

The server checks each agent pick (#731; agents only, #125): `delegate_task`, `create_threads`,
`t3_thread_launch` and `t3_thread_configure` from an agent's thread, here and before a call is sent
to a linked machine. The machine there checks an agent's launch or model change against its own
policy too (the link names the agent's thread; a call the owner's client sends there is not checked),
so each machine refuses an agent's pick outside its own rows, whatever the sending machine's policy
says. An agent is
a caller whose session is bound to a thread; the owner's client has none, and anything that reaches
the server without such a session counts as a person. Every other thread command an agent's call
dispatches with a model, and a thread fork (on its source thread's model), is checked by the
server's backstop (#876 M4; which part checks each route, and the way back:
[model-policy.md](../model-policy.md)).
Claude's own Agent tool (Task in older Claude Code) is checked too, as each call is made (#128): T3
gives every Claude session it opens one PreToolUse hook that reads the policy on each call. The call
must name a model and, for a row with `efforts`, its `effort`. The Agent tool names only aliases
(`sonnet`, `opus`, `haiku`, `fable`): the alias is read as the full id this machine's Claude model
list maps it to, the same id T3 shows for the sub-agent, and a row matches when it names either the
alias (as `delegate_task` reads a row saved as `opus`) or that full id. The refusal says which alias
and effort pass, or that none does and the row's model can still run through `delegate_task`. The
mapping is T3's list for Claude, shared by every Claude instance on the machine; a Claude Code whose
own mapping differs (an older binary, or an alias override in its environment) runs a model the
check did not read. A name the list does not map is read as given (so it matches no row). A
built-in sub-agent type that names no model (one that would run on its own, often smaller, model) is
refused in `enforce`. A `fork` call is read the same way, as the owner decided for every call and
as the model guard reads it, although Claude runs a fork on the session's own model and effort and
ignores the model and effort it names. A skill that starts a sub-agent is checked too, on Claude's
Skill tool: a skill whose frontmatter says `context: fork`, or names `model` or `effort`, must name a
model from the rows in `model` (and its effort in `effort`), read like an Agent call (an alias or a
full id); a skill that runs inline and names neither runs on the session's model and is not checked.
T3 finds the skill as it lists Claude's skills (managed, the config folder's, the project's, and
plugin skills; first name wins), else as a legacy command of that name (`<name>.md` or `<name>/SKILL.md` in
the managed folder's `.claude/commands`, the config folder's `commands` or the project's
`.claude/commands`, which Claude Code runs as a skill with the same frontmatter; one in a subfolder
is not read, nor are the `.claude/commands` folders above the project or in `--add-dir` folders, so
a same-name copy there is not compared, #987 item 2). A skill it cannot find or read (one bundled with
Claude Code, an MCP server's, one in another folder or with frontmatter it cannot parse) is refused in
`enforce` and runs with a note in `advise`. So is a name in more than one of the managed, config
and project skill or command folders unless every copy reads and runs the same model and effort
(#987): T3's list passes over a copy it cannot parse, and Claude Code may run another copy than the
first one T3 reads. A slash command that expands a skill (`/name` in a turn's
text, which a `$name` mention becomes) runs it without a Skill call, so its expansion
(`UserPromptExpansion`) is read the same way and refused before it runs (#987); a command T3 does not
find, such as a built-in prompt command (`/init`) or a bundled skill, is refused in `enforce` too.
Local commands (`/compact`, `/context`) do not expand and are not read, nor is an MCP server's prompt.
`enforce` refuses with the rows, `advise` runs it with a note to the agent, an inside pick gets its row's `useFor`, and each call is logged as "model policy
pick" with route `Agent` or `Skill`. A check that fails refuses the call; while a policy is on when
the process opens, so does a hook that times out (`onFailure: "block"`). So while a policy is on,
in `advise` too, Claude Code 2.1.295 or newer is required: an older one refuses to open every new
query, with an error that asks to remove `onFailure: "block"` from the hooks (a person cannot; turn
the policy off or update Claude Code). Settings (Models agents may use) names each enabled Claude
instance on the selected machines whose Claude Code, as its provider check read it, is older than
that while a policy is on. With the policy off it is left out. The hook is fixed
when the Claude process opens: a process started before this version runs without it until T3
opens a new one (a new profile, a restart). Workflow `agent()` calls are not read here (the script
is code); the model guard reads them. On the MCP routes, a pick is inside when it
names a model as a row names it (#128; an alias such as `opus` is not read as its model there, and
the refusal names the id to use) that a row of its provider's driver lists (#127) and, for a row with
`efforts`, names one of them (`ultracode` counts as its own effort; a row without `efforts` allows
none) under the option id that driver reads it from (#780): a built-in driver's own id (`effort` for
Claude and FX, `reasoningEffort` for Codex, Grok, Kiro and Muse, `variant` for OpenCode, `thinking`
for Pi), else the effort control the machine's own catalog marks for the model on that driver's
instances (an ACP agent's `thought_level`, a Cursor model's `effort`). Under another id the driver
ignores it and runs its default level, so such a pick is refused (`reasoning: high` alone for
Claude), and so is a pick for a driver whose id the catalog does not mark (not read from the agent
yet, or the model not listed there): the level it would run cannot be told; the refusal says to
start that agent on the machine once, or to pick a model whose driver has a fixed id. Every effort
option the pick names counts, and one that holds no effort name (`{effort: true}`, which runs the
driver's own default) is refused. Every other option must be one this machine's model list
describes for the model (the instance's list; for a call sent to a linked machine, any list here),
or `ultracode` (#793): a driver can still apply an option the policy does not read, after the
checked ones (Kiro's `effortLevel`, Grok's native `thought_level`, an ACP agent's `_t3/session-mode`
that the list hides because it repeats the thought levels, or a `model` option written after the
model). Such a pick is refused in `enforce` (pick the model in the model field; the option is not
allowed while the policy is on) and reported in `advise`, as the model guard does. An option that
picks an agent or a mode is refused even when the list describes it (#802), as the model guard's
`DRIVER_MODEL_OPTION_IDS` does: OpenCode's `agent` (an OpenCode agent can carry its own model),
Kiro's `mode`, and an ACP `_t3/session-mode` on any driver (each brings its own prompt, tools and
settings the policy cannot see); without a known driver each of them is refused. So a second
effort option cannot hide a higher effort, and an option cannot change the model. A pick that leaves the ultracode option out runs at the model's default for it, so a model
whose catalog default is ultracode reads as ultracode. Without a known driver (a call for a linked machine; a `driverKind` the agent names is its
own claim and is not read), every row naming the model must allow it (the refusal names the drivers
whose rows refuse it), and each row's driver needs the effort under its own id as above (so a pick
for an ACP model this machine's catalog does not describe is refused here), every built-in driver's
effort option and every control this machine's catalog marks for the model is read too (a decoy
cannot hide a higher effort), a model this machine's catalog turns ultracode on for by default is
read both with and without it, and an alias gets the same "name the full id" hint as here. This
machine knows only its own catalog (#802): the machine there may turn ultracode on by default for a
Claude model where this one does not, so on a Claude row a pick that leaves the ultracode option out
is read both ways too (name `ultracode: false` or `true`); a control only the agent there has is
refused here (this machine cannot tell whether it sets the effort; start that agent here once so its
list describes it). When several instances of one driver here name a model's effort control
differently (two ACP agents listing the same model), the pick must name the effort under each id,
as which instance runs it is not known; the refusal names every id and why. This fails closed: an
instance whose list does not describe one of them refuses it there in turn, so pick a model whose
driver has a fixed effort id, or start the task where one instance runs it. The
machine there checks the pick again with its own catalog (#780). In `enforce` a pick outside is refused with the rows; in
`advise` it runs, and `delegate_task`'s reply says what `enforce` would refuse (the other routes
only log it). A pick inside gets its row's `useFor` in `delegate_task`'s reply. Each checked pick is
logged as "model policy pick" with its model as asked, so one model's picks can be counted; the
target the usage pacer moves a task to is checked too and logged as "model policy paced pick", the
model it ran on. An effort the pacer lowers (`usagePacingLowerEffort`) to one the row does not allow
keeps the checked effort instead, with a warning in the server log naming both settings: the policy
wins over the pacer, as the agent cannot fix that pick. A retry of an accepted call is not checked again (it starts nothing new), except a
`t3_thread_launch` retry that names a model: that model wins over the first one, so it is checked
like a new launch. A call sent to a linked machine is checked each time it is sent, a retry too: after
a policy change a retry is refused even when the first call already started its task there (that
task runs on, with no record here). Not checked by the server: a project's default model (`t3_project_create`,
`t3_project_update`) and `schedule_task`'s model, which a later run uses; the model guard hook
(`fork-kit/model-guard`) refuses an agent's such call in `enforce`. The owner's own picks (in the app, or `t3_thread_launch` from the owner's client)
are never refused; Settings marks the server's model picks outside the rows ("outside policy"),
each read on the instance of the machine whose settings hold it (#802; the default `claudeAgent` is
on every machine, with its own catalog).

Left (#731): a `t3_thread_launch` retry with the same key that names no model is not checked again.
After a policy change, the retry of an idle launch (one without a message) that adds a message starts
its run on the model checked under the old policy; so does an agent's retry of an idle launch the
owner's client made with that key. A retry that names a model is checked again: in `advise` it is
logged a second time (that model's picks count twice), and if the policy got stricter in between it
is refused although the first call's thread exists. Each needs the key of an earlier launch.

While the policy is on, a child that `delegate_task` (here or on a linked machine) or
`create_threads` starts with a call that names its model also keeps only the options the call names,
none of its parent's others (an agent, a session mode, a service tier, an effort). With `off` it
keeps upstream's way: a call that names the parent's model takes the parent's options under its own.

Only the person can change it; agents cannot. A save must give both `mode` and `allow` (it replaces
the stored value whole) and is refused for a bad row, a `defaultEffort` not in its row's `efforts`,
or an unknown key such as a misspelt `effort`. A hand-edited value that is not valid, an unknown key
included, reads as `enforce` with nothing allowed (with a warning in the server log): every agent pick
is refused, unless the value's own text names the mode `advise`, which only warns. Settings that
cannot be read at all refuse every agent pick too, also with the mode `off` (the mode cannot be
seen). A settings.json that does not parse fails closed the same way (upstream then runs on its
defaults, where the policy would be off; the server log says the model policy cannot be read), and a
file that parses but fails on another key keeps its own policy. The value is kept as written, and
saves of other settings write it back unchanged until the person saves this setting.

In the app: **Settings → Fork**, section Models agents may use (server only; a project cannot override it): the
mode, and **Edit allowed models** for the `allow` rows as JSON, checked as a save is. An unreadable
value is shown with a warning and the kept text; a save there replaces it. **Edit allowed models**
then starts from the value's own rows and saves only once the person picks the mode, so a save never
turns it into the fail-closed Enforce. A row whose driver no provider here has is flagged, and so is
a row whose model is an alias in its driver's model lists on a selected machine (`opus`; each
machine is read on its own lists, as its server reads only its own, so a model's id on one machine
does not hide an alias on another), or a name Claude Code resolves by itself (`opus`, `sonnet`,
`haiku`, `fable`) that no list there holds as a model's id: the driver resolves an alias, so the row would follow it when a provider moves it to a new model (#127). With no
rows saved, **Edit allowed models** starts from the fork's start rows (#126: `claude-opus-5-5`,
`claude-opus-5-6` and `claude-fable-5-2`, each `high` or `xhigh` (never `medium`), default `high`, plus `gemini-4-neon` on
`antigravity`, `high`, default `high`), saved only when the person
saves them; they are not the setting's default, so a file without rows keeps meaning none.

```json
{
  "modelPolicy": {
    "mode": "enforce",
    "allow": [
      {
        "driver": "claudeAgent",
        "model": "claude-sonnet-5-5",
        "efforts": ["medium", "high"],
        "defaultEffort": "high",
        "useFor": "everyday coding"
      },
      { "driver": "codex", "model": "gpt-mini" }
    ]
  }
}
```
