---
name: toolfit
description: Audit how well agents can see and measure their own results on a project (build, tests, run, see, measure, reach real users or data), rate each loop with evidence, check existing tools first, and propose custom tools with cost and benefit so the owner decides only the real decisions. Use at project start, and again when work gets stuck.
---

# Tool fit

Agents are only as good as their feedback loops. A project often works well only after custom tools exist (a bridge
into the running product, test bots, a twin server), and those tend to come from the owner noticing the gap. This
skill finds the gap first. The result is one report file in the format of [README.md](README.md), checked by
`toolfit check`.

Run it at project start, and again when work gets stuck (the same failure over and over, a fix that waits on a
person to look, a change nobody can measure). A stuck run sets `"trigger": "stuck"` and says the signal in `stuck`.

## 1. List every loop

For each of the six loops, write down how agents do it on this project today, if at all:

| Loop      | The question                                                                       |
| --------- | ---------------------------------------------------------------------------------- |
| `build`   | Can an agent build it, in CI and in its own worktree?                              |
| `test`    | Can an agent run the tests, and do they cover what changes most?                   |
| `run`     | Can an agent start the product and drive it?                                       |
| `see`     | Can an agent see what the product shows (UI, game screen, output) without a human? |
| `measure` | Can an agent measure speed, memory and quality, and compare with before?           |
| `reach`   | Can an agent reach real users or data (logs, crash reports, feedback) safely?      |

A loop with two ways in gets two entries.

## 2. Rate each with evidence

`missing` (no way at all), `manual` (a person must do a step), `slow` (it works but takes long enough that agents
skip it), `good`. Every rating needs evidence a reader can check: a CI run and its time, a file, an issue where work
waited, a search that found nothing. "Probably fine" is not evidence.

## 3. Check what exists first

Before proposing anything, look for what already does the job: MCP servers the machine has, CLIs, the project's own
test harnesses, the upstream product's own tools (debug modes, profilers, headless runs), and the fork's kits. Write
each one you looked at into `checked` with a verdict: `fits` (use it, propose nothing), `partly` (say what it lacks),
`no`. A proposal names in `considered` what it was checked against; `toolfit check` refuses one that names nothing,
names a tool that fits or one checked for none of its loops, or (while undecided) targets a loop already rated
`good`.

## 4. Propose custom tools

For each loop that is not `good` and has no fitting tool, propose one: a `bridge` into the running product, a test
`bot`, a performance `probe`, a `visual-diff`, a `replay` of real sessions, or `other`. Give each a cost (`small`,
`medium`, `big`, with a line on what it takes) and the benefit in one line. `decision` says who decides: `owner` for
anything `medium` or `big` (the check enforces this) or anything that spends money, installs on a machine or touches
real users; `agent` only for a small tool inside the project. Leave `approved` at `null` until it is decided.

## 5. Check, show, file

```
python3 -I fork-kit/toolfit/toolfit.py check  report.json
python3 -I fork-kit/toolfit/toolfit.py render report.json   # the owner's short read
python3 -I fork-kit/toolfit/toolfit.py issues report.json   # drafts for approved proposals not filed yet
```

Fix every problem `check` names. Show the owner the rendered read, with the "Waiting on the owner" list as the
question; set `approved` from the answer. File each approved proposal from its `issues` draft: first look for an
issue with that title already (`gh issue list --state all --search 'in:title "..."'`; a run that stopped after
filing never wrote the number back) and use its number if there is one, else
`gh issue create --title ... --body-file ...`. Write the issue number into its `issue`, and run `check` again. Keep the report with the project's
other records (not in this repository); the next run starts from it: keep its decided proposals as they are, and when
a tool comes back, update its first proposal instead of adding one under a new id (`check` refuses a second title).
