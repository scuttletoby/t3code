# Capacity rule: one source, shared vectors

How many agents and jobs a machine runs is not a setting: it falls out of one rule. Every number of that rule is
in [capacity-rule.json](capacity-rule.json). [capacity-vectors.json](capacity-vectors.json) holds the cases
every evaluator must answer the same way (each incident that led to today's fixed limits is one of them).
[capacity-format.json](capacity-format.json) is the shape of both files. Evaluators today: TypeScript
([../capacityRule.ts](../capacityRule.ts), format check [../capacityFormat.ts](../capacityFormat.ts), vector
runner [../capacityVectors.ts](../capacityVectors.ts)) and the host kit's Python one
(`fork-kit/heavy/lib/capacity_rule.py`), which runs the same vectors from this folder (its installer copies the
three files).

[agent-units.json](agent-units.json) names the agents whose scope units carry their capacity kind
(`t3code-claude-writer-<8 hex>.scope`): the units both the server's slot gate and the host kit learn agent costs
from (dynamic slots D5; heavy-install copies it). [agent-learning.json](agent-learning.json) holds the cases both
sides answer the same way (learned costs, unit names). Tests only. A learned agent cost is the p95 of its kind's
runs that ended in the last 24 hours (the highest 5 % left out, at least one) x 1.15, rounded up to 128 MB, within
`learnedBounds`; below 10 runs in that window only above the start cost; no run in it: the start cost. Each run
keeps when it ended (`{mb, atMs}`); a run with no time (an older file's bare MB) counts as old.

[free-fixtures.json](free-fixtures.json) holds the cases every free/v1 reader (`fork-kit/common/FREE.md`, the answer
of `heavy facts`) must judge the same way: the kit's `fork-kit/common/free_contract.py` and the server's
`apps/server/src/slots/freeAnswer.ts` both run them. Tests only: no installer copies it.

## The rule

```
margin   = max(margin.minMb, totalPercent of total)    x noSwapOrNoCapsPercent without swap or per-piece caps
debt     = max(0, cost(kind) - demand)                  of each live piece; a job with owesMb: at most owesMb
owed     = sum over jobs: debt
         + sum over agents: min(debt, max(0, usual(kind) - demand))
         + the K largest rests (debt - what that agent owed above) of the agents
K        = max(growthRoom.keptGrowths, ceil(agents / growthRoom.agentsPerKeptGrowth))
reserved = sum over reservations: max(0, mb - use - owedMb)
free     = available - margin - owed - reserved
```

One budget, one number (#882 S7): `free` is what every asker gets, an agent of each kind, a build, a test, a
server. A job owes all it may still grow to its cost. An agent owes what it lacks to its kind's usual use
(`usualMb`: what that kind was measured to use, tool children included; without it `learnedBounds.minPercent` of
its start cost), and only `K` agents are owed a whole growth to their cost at the same time: not all agents peak at
once (measured 12-19..12-22, 334 runs: a writer's p75 peak is 384 MB, its cost up to 1.9 GB). That is the bounded
overspend: one whole growth kept per `agentsPerKeptGrowth` agents, at least `keptGrowths`. If more do grow in full
they grow into the margin and then swap, and the pressure level refuses the next start. An agent's age does not
count (`runSeconds` is not read).

The optional `growthBlocks` trial caps only the sum of the K largest rests at `growthRoom.trialCapMb`
(two 2560 MB blocks). It never increases that sum. The kit reads the switch from `heavy.capacity` on
each check. The server observer uses the default off. The first-job allowance still uses whole debts.

**One amount for all agents (`agentGrowth`, #2850).** With measured points `[{agents, mb}]` (both rising) the two
agent lines of `owed` become one:

```
owed     = sum over jobs and over agents with no reading yet: debt
         + min(sum of the other agents' debts, amount(agents))
amount(n) = mb of the first point with agents >= n; above the last point: ceil(last.mb x n / last.agents)
```

Ten idle agents hold one amount, not ten. The points are measured on the machine (the host kit: p99 of how much
all agents together grew in 10 minutes, each counted up to its cost). An agent with no reading yet (`demandMb`
null: just started) still owes its whole debt, so starts in a row never share one room. An agent marked `starting`
(#2523) does too, less what it uses, in both forms: its reader marks it for its first 10 minutes (`AGENT_SETTLE_MS`,
`AGENT_SETTLE_SECONDS`). That is the time the points cover: they say what agents at any moment grow in the next 10
minutes, which agents that all just started do not follow. Half of the writers measured peak within that time; a
shorter window lets waves in before they grow, a longer one keeps memory free that agents do not use.

**The same while agents start (`startGrowth`, #2523).** New agents hardly ever all grow to their cost either, and a
machine where each run starts a new agent always has new ones: on the always-on host six new agents that used 1.2 GB
held 13.5 GB, and nothing else could start. So the machine measures this too: points `[{agents, mb}]` by the number
of `starting` agents, the p99 of how much all agents together (new and older) grew in the next 10 minutes while at
least that many were new. With them, in the `agentGrowth` form:

```
joined   = the starting agents that were read
amount   = max(amount(n), min(startAmount(joined), amount(n) + debts of joined))
owed     = sum over jobs and agents with no reading yet: debt
         + min(debts of the settled and the joined, amount)
```

Above the last point `startAmount` is its amount in proportion to the count, as `amount(n)` is, but never more than the
last amount plus the whole debts of the agents beyond it (the largest ones). Until #3427 each of those owed its whole
debt: with five measured at 3.7 GB and eight new, the other three held 8.3 GB more, while all agents of that host never
grew by more than 3.7 GB in any 10 minutes with six or more new. No points: every new agent owes its whole debt.

The rule file has no points of either kind: the kit passes them in its mode `real` (`heavy.capacity.mode`,
fork-kit/heavy/README.md), the server takes them from the kit's answer, and without them the rule is today's. Margin, costs, the severe line, pressure and the
first-job allowance do not change.

**What a running job can still grow (`owesMb`, #2850).** A job's reader may say how much the job can still grow
at its age (the host kit: from the measured runs of its step or kind, in its mode `real`, fork-kit/heavy/README.md
"Giving back"). The job then owes at most that, never more than its debt. Absent, negative, above the machine's
total or not a number: its whole debt, as before. Agents do not read it.

A piece is admitted, in this order:

1. **Refused at once:** unreadable readings; its group's ceiling reached; level `severe`.
2. **Admitted (`fits`)** when the level is `ok`, a job's cores fit (`sum of live job cores + its cores <=
   jobCoresPercent of cores`) and `cost <= free`. At `elevated`, jobs above a positive job floor can also pass these same
   checks if raw machine PSI some is below its calm threshold (full must be no higher than some),
   raw slice PSI is calm, available memory meets the calm threshold, swap is readable or absent and
   the OS reports no pressure. This includes a small machine full stall while the job slice is quiet.
   The level stays elevated. Every start must fit the remaining budget and cores.
3. **Else admitted under the floor (`floor`)** when fewer than `floors[group]` pieces of its group run and
   `available - owed - min(cost, start cost) >= severe line` (`margin x severe.availableBelowMarginPercent`).
   The floor passes the budget, the elevated brake, reservations and a bad learned cost; never a ceiling,
   `severe` or the severe line, so on a machine smaller than the floor physical memory wins.
4. **Else the first job (#1762)**: a job while no other job runs and `floors.job` is above 0, refused by `budget`
   alone, is admitted (`floor`) when `cost <= available - margin - unused reservations - the keptGrowths largest
   debts`: it does not pay the agents' usual use one by one, only room for the largest that may grow. Unused is
   `mb - useMb`, without `owedMb` taken off.
5. **Else refused** with the first failed check: `elevated`, `cores`, `budget`.

**Ceilings** are a safety stop for a broken reading (agents not seen, a demand read as 0), not a limit: memory and
pressure decide. The shipped ones (`ceilings`) sit above what a 32 GB machine runs; a machine may set its own
(the kit's `heavy.capacity.ceilings` in machine.json). T3's slot gate counts agents against a fixed ten
(`UNREAD_AGENT_CEILING`) only where it has no trusted reading (its fallback, the basic tier, readings that fail).
No kind has a count of its own: a second type-check or a fifth writer waits for memory alone.

Kinds: unknown names are expensive, never cheap: a name starting with `unknownKinds.jobPrefix` counts as
`unknownKinds.job`, anything else as `unknownKinds.other` (a writer). A `plusDeclared` kind costs `startMb` plus
the size the piece declares (`declaredFallbackMb` when missing or impossible). Learned costs are clamped to
`learnedBounds` percent of the start cost; a broken one is the start cost. Any other kind's cost is at least the
size the piece declares (a floor, not clamped by `learnedBounds`; a missing or impossible one is no floor), so a
job whose own tool reserved more than its kind's cost (heavy's `--mb` or learned peak) owes that. A piece
marked `unlearned: true` (another user's agent) costs as if nothing were learned: the start cost.

**Pressure level.** `severe` or `elevated` when any of its limits is met (PSI, available against the margin,
swap under `swapFreeBelowPercent` free that is also filling where the machine has no PSI; the OS level where there
is no PSI). Swap counts by its trend, not its level: it is filling when its free MB fell by more than
`swapFillingMb` since the last read, and swap full of old cold pages is no signal. Where PSI is read the swap trend
does not count: when a swapped-out process ends, the kernel refills its slots with other cold pages, and free swap
falls at 13 MB/s with PSI under 1 % (12-22); PSI sees real swap traffic as stalls.

**A cgroup at its own limit (#2188).** `capPsi` is the memory PSI of the worst cgroup that sits at its own
`memory.high` or `memory.max` (the kit reads it; T3's reader does not yet). Such a cgroup stalls only itself, but
its stalls show in the machine's PSI. For the `elevated` and `calm` tests the machine PSI counts less that cgroup's
(`max(0, psi - capPsi)`, some and full apart); the `severe` line keeps the raw machine PSI. A missing or broken
`capPsi` takes nothing off.

**A capped job inside a slice with room (#2850).** The kit sets `boxCapAtMs` for jobs only when the
capped cgroup is strictly below their slice and the slice is below 90% of both its own limits. Unlimited
limits count as room. Both limits must be readable. When that timestamp matches the sample, machine PSI
is readable and available memory meets the elevated threshold, subtract the same stall from slice PSI
for all three tests. Machine severe still uses the full reading. An expired sample, a vanished child or
a cap elsewhere gives no slice discount.

`calm` needs no stall, available memory at
`availableAtLeastMarginPercent` of the margin and swap that is not filling. A read with no swap trend yet (the
first after a start) may start the calm wait but never ends it: the step down waits for a read that sees the
trend. PSI is the worst of the machine's (`psi`) and the box's the piece
goes into (`boxPsi`): a box can stall at its cap while the machine has free memory, and the machine can stall
while one box is calm. An unreadable PSI, box PSI, swap or OS level is `elevated`. Up to `severe` at once. From
`ok` up to `elevated` only on the second elevated read in a row, at least `elevatedConfirmSeconds` after the first
(PSI avg10 decays to 1/e in 10 s, so one burst under the severe line falls under the elevated lines in about 23 s),
so one spike is no trend: the first keeps `ok` and notes its time in `elevatedSeenMs`; reads closer to it than
`elevatedConfirmSeconds` (a burst of asks, a cached read), elevated or not, are the same sample and keep it; a later
read that is not elevated clears it, and a later elevated one, however long after, confirms. Still at once: a part that could not be read, no clock, a clock that went back
before `elevatedSeenMs`, and no previous state. `severe` steps
down to `elevated` after `severeClearSeconds` without severe readings. An empty job slice can take
that step after `elevatedConfirmSeconds` of consecutive calm readings. This requires raw machine PSI
below both calm thresholds, enough available memory for calm, no running jobs and a kernel reading
that confirms the slice is empty. The separate `idleSinceMs` timer resets on any other reading.
The first job can then use its existing floor. All groups step from `elevated` to `ok` after
`elevatedClearSeconds` of readings under the `calm` limits. One short stall does not restart that wait (#2778):
avg10 keeps 300 ms of stall above the calm lines for about 10 s, so a machine with one a minute and plenty of memory
stayed `elevated` for good. The first reading in a running wait that is not calm because of PSI alone (under the
severe line, available memory and swap calm), at most half of `elevatedConfirmSeconds` after the reading before it
(`waitReadMs`; readings further apart cannot tell one stall from many), is noted in `elevatedSeenMs`; readings within `elevatedConfirmSeconds`
of it are the same sample. The step to `ok` then also needs `elevatedConfirmSeconds` of calm after it
(`stallOverMs`: its first calm reading). A later stall in the same wait, or any other reason, restarts the wait at
once, so steady or frequent stalls keep the level. The caller keeps `{level, calmSinceMs, swapFreeMb,
elevatedSeenMs, stallOverMs, waitReadMs, idleSinceMs}` between reads, one per box it asks for (the level includes that box's PSI); a kept state without
`elevatedSeenMs` (an older caller's) has none pending; no previous state means the raw level; no
clock means no step down; a clock that went back restarts the wait.

**CPU brake (`cpu`, optional).** `pressureSomeAvg10Pct`, `pressureSomeAvg60Pct` and `loadPerCorePercent`: one
more start of any kind (#882 S7: CPU is its own signal) is refused while the CPU pressure (`some avg10`) reaches
the first or its `avg60` still stands at the second (the hold-down: a short calm second does not release it), or,
where no pressure is read, the 1-minute load per CPU reaches the third. Only the host kit reads it
for now (`fork-kit/heavy`, README "CPU brake"); this evaluator and its vectors do not, so no vector holds its
numbers. A rule without it has no brake.

## Units and rounding (every evaluator does exactly this)

- Memory is whole MB (1 MB = 1048576 bytes) in every key ending in `Mb`; CPU is hundredths of a core in keys
  ending in `CentiCores`, and `cpuCores` is read as `floor(cpuCores x 100)`.
- Readings round toward safety: total, available, demand, use and swap round down; reservation sizes,
  declared sizes and learned costs round up; the margin is an integer ceiling division
  (`ceil(max(minMb x 100, total x totalPercent) x percent / 10000)`). Percent comparisons multiply, never divide
  (`available x 100 < margin x 50`).
- Unit mix-ups are caught by bounds: a total outside `readingBounds` is unreadable. `maxTotalMb` is 1048575 (just
  under 1 TiB), so any machine of 1 GB or more read in kB or bytes (`/proc/meminfo` is in kB) is above it;
  `minTotalMb` is 1024, so GB given as MB is below it. The cost: a machine with 1 TiB of RAM or more reads as
  unreadable (nothing admitted) until its rule file raises `maxTotalMb`; the rule cannot tell it from a 1 GB
  machine read in kB, so it takes the safe side. A machine under 1 GB could not run anything anyway (the
  minimum margin is 1024 MB).
- Available above total, `cpuCores` outside `(0, maxCpuCores]` (1024: catches centi-cores given as cores on
  machines with more than 10 cores; on smaller ones the memory budget still holds) or a swap total above
  `maxTotalMb` is unreadable. A demand or use above the total or below 0 is not trusted: the piece owes in full,
  the reservation holds in full. A reservation size above `maxTotalMb` counts as `maxTotalMb`, so every sum
  stays a whole number below 2^53 in every language.
- A boolean is never a number: `cpuCores: true` is unreadable, `demandMb: true` owes in full (Python's `bool`
  is an `int`; check for it first). `2048.0` is `2048`. The `agreement:` vectors hold every evaluator to this.

## Facts (the evaluator's input)

| Key                                  | Value                                                                                                | Missing or broken                              |
| ------------------------------------ | ---------------------------------------------------------------------------------------------------- | ---------------------------------------------- |
| `totalMb`, `availableMb`, `cpuCores` | numbers                                                                                              | unreadable: nothing admitted                   |
| `pieceCaps`                          | each piece runs under its own memory cap                                                             | `false`: wider margin                          |
| `pieces`                             | `[{kind, demandMb, declaredMb?, unlearned?, runSeconds?, owesMb?}]`, `demandMb` `null`: not measured | unreadable                                     |
| `capPsi`                             | the PSI of the worst cgroup at its own memory limit `{someAvg10Pct, fullAvg10Pct}`                   | absent, `null` or broken: nothing taken off    |
| `reservations`                       | `[{mb, useMb, owedMb?}]`, `owedMb`: what live pieces working in it still owe, not held twice         | absent or `null`: none; not a list: unreadable |
| `swap`                               | `{totalMb, freeMb}`; `null` or `totalMb` 0: no swap                                                  | `"unreadable"`: elevated + wider margin        |
| `psi`                                | the machine's memory PSI `{someAvg10Pct, fullAvg10Pct}` (0-100); `null`: the OS has none             | `"unreadable"`: elevated                       |
| `boxPsi`                             | the same for the box (cgroup, slice) the asked piece goes into; absent or `null`: no box             | `"unreadable"`: elevated                       |
| `boxCapAtMs`                         | time of the sample that verified the capped descendant and slice room, in ms                         | absent or mismatched: use raw slice PSI        |
| `idleJobBox`                         | the kit verified the job slice is empty and no job is running                                        | absent or false: normal severe recovery        |
| `osLevel`                            | `ok`, `elevated`, `severe`; `null`: none                                                             | anything else: elevated                        |

## Readings (where the facts come from)

[../capacityReadings.ts](../capacityReadings.ts) reads the machine through a small host (files,
commands, Node's numbers) that tests replace with the fixtures in
[capacity-readings.json](capacity-readings.json); the kit's Python reader (`fork-kit/heavy/lib/capacity_readings.py`)
runs the same cases and must give the same answers. It
keeps nothing: no timer, no cache, no file written. `readMachine` gives `totalMb`, `availableMb`,
`cpuCores`, `swap`, `psi`, `osLevel` (total and available from one read, total never kept);
`readBoxPsi` a box's PSI; `readPieceDemand` one piece's demand (`gone` when its cgroup ended between
the list and the read: drop it). `capacityFactsOf` joins them with what the caller knows (pieces,
`pieceCaps`); `capacityLevel` gives the level alone, with the caller's `{level, calmSinceMs}`.

A missing, unreadable, empty, cut-short, impossible (available above total, swap free above swap total,
PSI above 100) or wrongly-unitted value is `null` (total, available, cores, demand) or `"unreadable"`
(swap, PSI, OS level): the rule then admits nothing or brakes, never more. Only a file that does not
exist where the OS simply has no such signal means "none": `/proc/pressure/memory` (kernel without PSI;
also when it exists but PSI is turned off, EOPNOTSUPP) and a v1 box's PSI. A failed read is never
"missing": the real host sorts only ENOENT/ENOTDIR as missing and EOPNOTSUPP as turned off; EACCES,
EIO and the rest are unreadable. When `cgroup.controllers` or the v1 root `memory.stat` (how the
cgroup version is found) cannot be read, `cgroup` is `"unreadable"`: a container cap is unknown, so
available and cores are `null`. Fixture cases marked `failed` must never give more room than their
healthy host.

| Reading           | Linux, cgroup v2                                                                                                                                                                                                                                                          | Linux, cgroup v1                                                               | macOS                                                                                                         | Windows (and the rest)                                |
| ----------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------ | ------------------------------------------------------------------------------------------------------------- | ----------------------------------------------------- |
| total, available  | `/proc/meminfo` MemTotal, MemAvailable (kB); in a container capped by the root's `memory.max` and `memory.max - (memory.current - inactive_file)`                                                                                                                         | same; capped by the root `memory.limit_in_bytes` when below the total          | Node's total; `vm_stat` free + inactive + speculative pages. If that fails: Node's free pages (an under-read) | Node's `totalmem`, `freemem` (with standby)           |
| cores             | Node's, capped by the root's `cpu.max`                                                                                                                                                                                                                                    | Node's (`cpu.cfs_quota_us` not read)                                           | Node's                                                                                                        | Node's                                                |
| swap              | SwapTotal, SwapFree; total 0 = none                                                                                                                                                                                                                                       | same                                                                           | none: swap files grow on demand (wider margin; the OS level covers it)                                        | none: Node does not give the page file (wider margin) |
| PSI               | `/proc/pressure/memory`; missing = none (margin only)                                                                                                                                                                                                                     | same                                                                           | none: the OS level `kern.memorystatus_vm_pressure_level` (1 ok, 2 elevated, 4 severe; else unreadable)        | none, no OS level: available against the margin only  |
| box PSI           | `<box>/memory.pressure`; missing = unreadable                                                                                                                                                                                                                             | none                                                                           | none                                                                                                          | none                                                  |
| box limits        | `withBoxLimits` (T3's gate, box = the agents slice): total and available held to the smallest `memory.high`/`memory.max` from the root down to the box, and the room left under each (`current - inactive_file`); `max` or missing = none, unreadable = available unknown | none                                                                           | none                                                                                                          | none                                                  |
| demand of a piece | `memory.stat` anon + shmem + `memory.swap.current` (missing swap part = 0: owes more); `current`, `peak` kept for cost learning                                                                                                                                           | `total_rss + total_shmem + total_swap`; `usage_in_bytes`, `max_usage_in_bytes` | `null`: owes its full cost                                                                                    | `null`: owes its full cost                            |

The cgroup v2 root's `memory.max` and `cpu.max` are read whenever they exist: a real host's root has
none (the kernel gives the root no limit files), so a host service's own unit limit is never taken,
and a container's namespace root has them wherever this process sits inside it (systemd inside the
container puts it in `/init.scope`, not at `0::/`); `/proc/self/cgroup` is not read.

Not read yet (stated limits): a cgroup v1 container's CPU quota and a container's `memory.swap.max`; a
cgroup v2 box with PSI turned off by `cgroup.pressure` reads as unreadable (elevated). A container
started with `--cgroupns=host` finds no limit of its own and uses the host's numbers (as upstream's
reader does). Inside a container the machine PSI (`/proc/pressure/memory`) is the host's, not the
container's. Process-tree demand for macOS and Windows comes with the basic tier.

## Vector file

```json
{
  "format": "capacity-vectors/1",
  "factSets": { "<name>": { ...facts } },
  "vectors": [ { "name", "why", "facts": "<name>" | { ...facts }, "patch"?, "ask" | "fill",
                 "previous"?, "nowMs"?, "learned"?, "floors"?, "ceilings"?, "expect" } ]
}
```

- Facts: the named set (or the object), then `patch` replaces whole top-level keys.
- `floors` / `ceilings` replace the rule's for this vector. The file's `growthRoom` replaces the rule's for every
  vector: the growth room the cases were worked with, so tuning the shipped one does not change them. A vector with
  `shippedGrowthRoom: true` runs with the rule's own instead: those few hold the shipped value, so a change to it
  still turns a vector red. Set `growthBlocks: true` on a vector to exercise the trial, and `agentGrowth`
  (`[{agents, mb}]`) to run it with one amount for all agents.
- `ask: {kind, declaredMb?}` runs one decision. `expect` may hold `admit`, `reason`, `level`, `calmSinceMs`,
  `elevatedSeenMs`, `freeMb`, `marginMb`, `owedMb`, `reservedMb`, `costMb` (`null` for the numbers when unreadable); only the keys
  given are compared.
- `fill: [{kind, count, declaredMb?}]` asks again and again, as at second zero: each admitted piece joins the
  live pieces with `demandMb: null`; a step stops at its first refusal. `expect` holds `admitted` (per step)
  and `stoppedBy` (the first refusal's reason per step, `null` when all were admitted). `previous` and `nowMs`
  stay the same for every ask.
- Expected values are worked by hand from the rule, and each `why` says how; never paste an evaluator's output.

Not a vector: the incident where an unguarded delete waited for an approval nobody could give. It is not about
capacity.

## The format language

`capacity-format.json` names types under `types`; a file is checked as type `rule` or `vectors`. A spec is:

- a string of alternatives split by `|`: `any`, `null`, `bool`, `string`, `number` (finite), `number>=0`,
  `uint` (whole number, 0 to 2^53-1), `=text` (exactly that string), `@type` (another named type);
- `{"object": {key: spec}}`: a key ending in `?` is optional; any other key not listed is refused;
- `{"map": spec}`: any keys, each value a spec; `{"array": spec, "minItems"?: n}`.

**Agreement rules** (so a Python checker and the TypeScript one never differ):

- A boolean is never a number: `true` is not a `uint` or a `number`, and `1` is not a `bool`.
- `uint` is a finite number with no fraction from 0 to 9007199254740991 (2^53-1). `2048.0` and `1e3` are
  uints (JavaScript cannot tell `2048.0` from `2048`; Python parses it as a float, so check the value, not the
  type). Above 2^53-1 is refused.
- `NaN`, `Infinity` and `-Infinity` are not JSON and are refused when parsing (in Python pass a
  `parse_constant` that raises to `json.loads`). A number too large for a double (`1e400`) parses as infinity
  and is refused as not finite.

`cases` in the format file are `{spec, json, ok, why}`: parse `json` (a parse refusal is `ok: false`), check it
against `spec`, compare with `ok`. Every checker runs them.

After the format, the rule is cross-checked: the kinds `unknownKinds` names exist in the right
group; every kind's `startMb` is at least 1; `learnedBounds.minPercent <= maxPercent`; `minTotalMb <=
maxTotalMb`. Notes inside `kinds` are dropped, never kinds.

Keys starting with `//` are notes and skipped everywhere. The check is strict on purpose: a file from an older
build (a key missing) or a newer one (another `format` or an unknown key) is refused by name, never half-read.
A caller that gets a refusal keeps today's fixed limits.
