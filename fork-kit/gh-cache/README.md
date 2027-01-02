# gh-cache: one cached GitHub reader per machine

Agents, timers and scripts on one machine ask GitHub the same things again and again (a pull request list, one
pull request's checks, a workflow run's jobs), and together they run out the account's hourly quota. `gh-cache` is
a `gh` wrapper that answers repeated reads without spending quota. No daemon and no service: it is a Python 3
script that runs instead of `gh` and calls GitHub's own `gh` for everything it does not answer. Linux and macOS.

| Call                                                                                                                                                                                                       | What the wrapper does                                                                                                                                                                                                                                                                                                                        |
| ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| REST GET: `gh api PATH` (`-H`, `--jq`, `-p`, `--hostname`, `-X GET` allowed)                                                                                                                               | asks with `If-None-Match: <stored ETag>`. A **304** prints the stored output: always fresh, and GitHub does not count an authorised 304 against the rate limit. A 200 stores the output and the ETag                                                                                                                                         |
| GraphQL reads: `gh pr view N`, `gh pr checks N`, `gh issue view N`, `gh pr list`, `gh issue list`, `gh api graphql` with no `mutation`                                                                     | answered from the cache for `ttl_seconds` (20). Concurrent identical calls wait for one request (a lock per call)                                                                                                                                                                                                                            |
| Board reads: `gh project item-list N --owner X`, `gh project field-list N --owner X` (`--limit`, `--format`, `--jq`, `--query`, `--field`)                                                                 | a probe reads the board's update times first (1 GraphQL point per 100 items; the real call costs 101 per 100, as gh reads every item's field values). The same board as when the stored output was fetched, and that output younger than `project_max_age_seconds` (600): the stored output. Concurrent identical calls wait for one request |
| `gh run watch`, `gh pr checks --watch`                                                                                                                                                                     | the real `gh`, polling no faster than `watch_min_interval_seconds` (60): a faster or missing `-i`/`--interval` becomes `--interval=60` (a floor below gh's own interval changes nothing). gh's own 3 s and 10 s cost about 2400 and 360 requests an hour per watcher, inside one process                                                     |
| every write (`pr merge/edit/create/comment`, `issue ...`, `api -X POST/PATCH/PUT/DELETE`, `-f`/`-F`/`--input` without `-X GET`, a GraphQL `mutation`, `run rerun`, ...) and anything it does not recognise | runs the real `gh`, and drops the cached GraphQL reads of that repository before and after it (all of them when the repository is not named), so the caller's next read is fresh                                                                                                                                                             |
| other reads (`--paginate`, `--template`, `--include`, `--silent`, `run view`, job logs, `auth`, a terminal on stdout, ...)                                                                                 | runs the real `gh` (see the bulk reserve below)                                                                                                                                                                                                                                                                                              |

**Exact or not at all.** What is stored is what the real `gh` printed (stdout and stderr, byte for byte) with exit
0 (and `pr checks`' own exit 1, a check failed, or 8, one pending: a list on stdout and nothing on stderr; the exit code is stored too), so `--jq` output is the real `gh`'s own. The key is a hash of the whole command line, the GH\_/GITHUB\_ variables
(a token only inside that hash), the gh login file and, when it decides the repository (`{owner}`/`{repo}`, or
`pr`/`issue` without `-R`), the folder. Not cached: `--template`, a `--jq` that reads more than the response
(`now`, `env`, `input`), `pr view`/`pr checks` without a number (the folder's branch decides), output to a terminal,
and `GH_FORCE_TTY`. A failed call is never stored. Tokens and headers are never stored (bodies, one ETag, times).

**Board reads.** The probe hashes the board, its fields (with options and iterations) and, for each listed item,
its id, `updatedAt` (it moves when one of the item's field values changes), archived flag, its issue's, pull
request's or draft's `updatedAt` (title, body, labels, assignees) and its linked pull requests (they do not move
the issue's `updatedAt`). Items added, removed or reordered change the list. An output is stored only when a probe
before and one after the real call agree (the board did not change while it was read). What it cannot see (a
label, milestone, user, team or repository renamed or edited elsewhere) lasts at most `project_max_age_seconds`. A
failed probe, more than 100 fields, a `--limit` above 2000 or no `--owner` or number: the real `gh`. Writes do not
drop board entries: the probe asks GitHub itself. `gh event ...` is a read (it changes nothing the cache holds).

**Failures.** Any cache error (disk, lock, a broken config) runs the real `gh`. A 5xx or rate-limit failure with an
answer younger than `stale_on_error_seconds` (120) prints that answer, exit 0, and a `gh-cache:` line on stderr; an
answer a write dropped is never served.

**State.** Entries are written to a temporary file and renamed: a half-written one is never read. An empty or
deleted cache only means plain calls. Entries and locks older than a day are pruned (about once per 100 calls).
Cache: `$XDG_CACHE_HOME/gh-cache` (`~/.cache/gh-cache`), mode 0700.

## Fresh reads where they matter

- `GH_CACHE=off gh ...`: the real `gh` for one call. Use it for a read a decision rests on right away (the
  `gh pr view` just before `gh pr merge`). REST reads need nothing: a 304 is as fresh as a 200.
- `"enabled": false` in the config: the real `gh` for every call.
- A merge with `--match-head-commit` is refused by GitHub when the head moved, whatever the read said.

## Settings

`~/.config/gh-cache/config.json` (`GH_CACHE_CONFIG` names another file). A missing file is the defaults.

| Key                          | Default | Meaning                                                                                      |
| ---------------------------- | ------- | -------------------------------------------------------------------------------------------- |
| `enabled`                    | `true`  | `false`: every call is the real `gh`                                                         |
| `real_gh`                    | `""`    | absolute path of GitHub's `gh`; empty or wrong: the first `gh` on PATH that is not a wrapper |
| `ttl_seconds`                | `20`    | how long a GraphQL read is served from the cache                                             |
| `stale_on_error_seconds`     | `120`   | how old an answer may be to cover a 5xx or rate-limit failure (`0`: never)                   |
| `lock_wait_seconds`          | `30`    | how long an identical call waits for the one in flight before it asks on its own             |
| `project_max_age_seconds`    | `600`   | the oldest stored board read the probe may confirm                                           |
| `bulk_reserve`               | `1500`  | core requests to leave for priority work                                                     |
| `stats`                      | `true`  | one line per call in `stats.jsonl` in the cache folder                                       |
| `watch_min_interval_seconds` | `60`    | the fastest `run watch` / `pr checks --watch` polls (`0`: gh's own interval)                 |

## Install (one user, no root)

```sh
fork-kit/gh-cache/bin/gh-cache-user-install [--real-gh /usr/bin/gh]
```

It copies the wrapper to `~/.local/share/fork-kit/gh-cache/`, links `~/.local/bin/gh` and `~/.local/bin/gh-cache`
to it, writes the config (an existing one keeps its settings) and, on Linux with systemd,
`~/.config/environment.d/995-gh-cache.conf` (`PATH=~/.local/bin:${PATH}`; numbered to come after `99-environment.conf`, which on Ubuntu sets PATH outright) so user units without their own PATH find
it too. The user manager reads that file on `systemctl --user daemon-reload` (safe for running units)
or the next login; a service gets it at its next start. Units with `Environment=PATH=` need `~/.local/bin` first in it. Run again to update (or list it in
[fork-align's `userKits`](../gardener/README.md#fork-align-every-repository-and-machine-on-the-latest-release)); it refuses
to replace a `~/.local/bin/gh` that is not its own. `--uninstall` removes the links, the copy and the drop-in, and
keeps the config and the cache.

**Rollback in one line:** `rm ~/.local/bin/gh ~/.config/environment.d/995-gh-cache.conf` (the next `gh` call is the
real one; no restart needed).

## Numbers

```sh
gh-cache stats [--minutes 60] [--json] [--by-caller]
                                         # per hour: rest/304, rest/miss, ttl/hit, ttl/miss, project/hit, writes, passes,
                                         # errors, watch/slowed; per systemd unit or scope; the last X-RateLimit-* headers
gh-cache where                           # the real gh, the config, the cache folder
gh-cache prune                           # entries and locks older than a day
```

`rest/304` and `ttl/hit` are requests that cost no quota; a `project/hit` costs only its probe; `rest/miss`, `ttl/miss`, `*/fail`, `read/pass` and
`write/pass` went to GitHub.

**The real REST budget.** Cached REST reads and ordinary single-page API reads and writes through pipes
record status, route class and rate headers alongside the caller in `stats.jsonl`. A token and login file hash
separates credentials. The quota endpoint can show a different counter. Its answers, custom hosts and explicit
authorization headers never update the bulk reserve. Set `GH_CACHE_CALLER` to a short service name where systemd
does not identify the caller. Keep the log private.

```sh
gh-cache callers --minutes 10 --ssh OTHER_HOST
gh-cache callers --archive --jsonl > responses.jsonl
```

The report combines recent local and named SSH hosts' records with T3 REST spans and service journal entries
tagged `fork-github`. Repeat `--ssh` for more hosts. An unavailable host, or one whose answer has no usable record,
gives a warning and a nonzero exit. A host that answers with nothing was idle and counts as complete. Clocks may
differ by a minute.
Use `--archive` for rotated T3 traces with zstdcat. Overlapping spans count once. Missing logs cannot be counted.
Successful responses and 304s are separate. A passed-through command without response headers, including
pagination, interactive writes or a run view, is one unknown command and may make many requests. Direct clients need their
own instrumentation. Older kits ignore the extra fields.

At or below `bulk_reserve` (default 1500 core requests; a token whose hourly budget is under 5000 keeps the same
share, so 300 of 1000), paginated REST reads, `run view`,
`run watch`, and REST, run, workflow or release reads marked `GH_CACHE_BULK=1` exit 75 with the reset time.
A sweep can also list one run's jobs at a time. At the same reserve, after five successful job lists
in the last minute, another list exits 75. The wrapper checks the last 64 KiB of each stats file for
the same systemd scope or explicit `GH_CACHE_CALLER`, login and reset. Free 304s do not count. Missing
stats, unlabelled services and unidentified shells cannot trigger this rule.
Use `GH_CACHE_PRIORITY=1` for a critical start or deployment that needs a bulk read.
The decision uses a real response for this login before its reset. A missing, old or broken record does not
block a call. A call in progress finishes. Writes and ordinary single reads continue.

## Tests

```sh
python3 -I -B fork-kit/gh-cache/tests/cache.test.py     # against tests/fake_gh.py: counts calls, 200/304 with ETags
python3 -I -B fork-kit/gh-cache/tests/install.test.py   # the installer in a temporary home
```

## Not in v1

`--paginate` and `--template` caching; webhooks; the T3 server's own GitHub client (it does not call `gh`).
