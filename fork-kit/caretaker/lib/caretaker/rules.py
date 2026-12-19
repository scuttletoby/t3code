"""The caretaker's decisions, pure: what GitHub and the queue say now in, actions and findings out. No I/O here, so
every rule has a test (tests/caretaker.test.py).

An action is a dict with `type` and `key` (stable across runs: the same situation plans the same key) and what the
writer must find again right before it writes (`from`, `head`, `sha`, ...). A finding is what the caretaker does
not fix: `{kind, ref, text, next, handled}`; `handled` ones (somebody works on it, a writer is queued) are only
counted in the report."""
import datetime, json, re

UNCHECKED = re.compile(r'^\s*[-*] \[ \] ', re.M)
STATE_BLOCK = re.compile(r'<!-- issue-state -->(.*?)<!-- /issue-state -->', re.S)
PART_OF = re.compile(r'^\W*part of #(\d+)\s*:\s*done\b', re.I | re.M)
LINK_LINE = re.compile(r'(?im)^\W*(?:part of|fixes|fixed|fix|closes|closed|close|resolves|resolved|resolve|refs?)\s+'
                       r'(?:[\w.-]+/[\w.-]+)?#\d+|^\W*no issue\s*:')


def ts(text):
    if not text:
        return None
    try:
        return datetime.datetime.fromisoformat(text.replace('Z', '+00:00')).timestamp()
    except ValueError:
        return None


def ago(seconds):
    h = seconds / 3600
    return f'{int(seconds // 60)} min' if h < 2 else (f'{h:.0f} h' if h < 48 else f'{h / 24:.0f} days')


def finding(kind, ref, text, next_step='', handled=False):
    return {'kind': kind, 'ref': ref, 'text': text, 'next': next_step, 'handled': handled}


def _skip(labels, skip):
    return any(l in skip for l in labels)


# ------------------------------------------------------------------------------------------------- open PRs

def pr_problem(pr, now, st):
    """('conflict' | 'red' | 'green' | 'idle' | None, words). Conflict and red count at once; a green or otherwise
    open PR counts once nobody has pushed or commented for the grace (stuck kind "queue": in the daytime fast lane
    every PR that is not waiting on the owner should land or be worked on) or for idleHours (kind "report")."""
    if pr['mergeable'] == 'CONFLICTING':
        return 'conflict', f'conflicts with {pr["base"]}'
    if pr['checks'] in ('FAILURE', 'ERROR'):
        return 'red', 'checks failed on its head'
    if pr['checks'] in ('PENDING', 'EXPECTED'):
        return None, ''                                    # its checks still run: something works on it
    last = max(ts(pr['committedAt']) or 0, ts(pr['updatedAt']) or 0)
    if not last:
        return None, ''
    quiet = now - last
    green = not pr['draft'] and pr['checks'] == 'SUCCESS' and pr['mergeable'] == 'MERGEABLE'
    kind = 'green' if green else 'idle'
    limit = st['graceMinutes'] * 60 if st.get(kind) == 'queue' else st['idleHours'] * 3600
    if quiet < limit:
        return None, ''
    if green:
        return 'green', f'green and mergeable, but not merged; quiet for {ago(quiet)}'
    return 'idle', f'{"draft, " if pr["draft"] else ""}no push or comment for {ago(quiet)}'


# ---------------------------------------------------------------------------------- red before the tests ran

FAILED = ('failure', 'timed_out')
INFRA_STEPS = (r'(?i)^(set up job|set up runner|initialize containers|complete runner|.*\bcheck ?out\b.*|'
               r'.*\bgit (clone|fetch)\b.*)$')


def job_cause(job, infra_steps=INFRA_STEPS, flaky=(), log=None):
    """Why one job failed: None (it did not), 'infra' (no step failed, or the first failed step is a checkout or
    runner step: it failed before its tests ran), 'flaky' (its log names a known flaky test), or 'real'."""
    if job['conclusion'] not in FAILED:
        return None
    failed = [s for s in job['steps'] if s[1] in FAILED]
    if not failed or re.search(infra_steps, failed[0][0]):
        return 'infra'
    if log and any(re.search(p, log) for p in flaky):
        return 'flaky'
    return 'real'


NEEDS_OWNER = (r'(?i)[^\n]*(services are paused|spend(ing)?[- ]limit|billing|payment (method|required)|'
               r'account (is|has been) (locked|suspended))[^\n]*')
SUMMARY_JOBS = r'(?i)(^|[-_ ])(result|results|summary|required|all[-_ ]jobs)$'


def drop_summaries(jobs, causes, summary=SUMMARY_JOBS):
    """A job that only sums up others (fork-ci-result: "require every job to pass") fails because they did: its
    cause is left out while another job of the run failed. Alone it stays what job_cause said."""
    other = any(c for j, c in zip(jobs, causes) if not re.search(summary, j['name']))
    return [None if other and c and re.search(summary, j['name']) else c for j, c in zip(jobs, causes)]


def plan_ci(runs, causes):
    """A red head's finished failed runs, read with their jobs' causes ({run id: [cause, ...]}): (rerun, again) or
    None when any failed job failed for real (then it is an ordinary red PR). `rerun` are first attempts whose every
    failed job failed before its tests ran or in a known flaky test: their failed jobs are rerun ONCE. `again` are
    later attempts that failed so again: no second rerun, the owner-bypass writer instead."""
    failed = [r for r in runs if r['status'] == 'completed' and r['conclusion'] in FAILED]
    if not failed or any(r['id'] not in causes for r in failed):
        return None
    if any(c == 'real' for r in failed for c in causes[r['id']] if c):
        return None
    if not all(any(causes[r['id']]) for r in failed):
        return None                                     # a failed run with no failed job: not this rule
    return [r for r in failed if r['attempt'] < 2], [r for r in failed if r['attempt'] >= 2]


def plan_runners(events, now, hours=6, alert=3):
    """Runners that failed `alert` or more jobs before their tests ran within `hours`: [(runner, count, refs)]."""
    by = {}
    for e in events:
        if e.get('runner') and now - e['t'] < hours * 3600:
            by.setdefault(e['runner'], []).append(e)
    return sorted(((r, len(es), sorted({f'{x["repo"]}#{x["pr"]}' for x in es}))
                   for r, es in by.items() if len(es) >= alert), key=lambda x: -x[1])


def plan_prs(cfg, prs, work, seen, queued, now, ci=None, failing=None, running=None):
    """Open pull requests: stuck ones get a writer through the slot filler (cfg.stuck.<kind> == 'queue') once per
    head, or a finding. `seen` {key: first seen} is updated in place (keys not seen this run are dropped by the
    caller). `ci` {PR number: (rerun runs, again runs)} are red heads that failed before their tests ran (plan_ci):
    a first failure is rerun at once, a repeat becomes kind 'infra' (a writer for the owner-bypass path).
    `failing` {PR number: [failed run names]}: a red writer starts once per (PR, head, failing checks); a check that
    newly fails at the same head starts one more, nothing else does (see `covered`). `running` {PR number: [names of
    its runs not finished]}: a red writer waits until every run at the head has finished, so a slow check that fails
    later is in the first writer's checks, not a reason for a second one."""
    ci, failing, running = ci or {}, failing or {}, running or {}
    repo, st = cfg['repo'], cfg['stuck']
    skip = set(cfg['skipLabels'])
    actions, findings, keys = [], [], set()
    for pr in prs:
        n, ref = pr['number'], f'#{pr["number"]}'
        if cfg.get('linkLines') and not pr['draft'] and not LINK_LINE.search(pr['body']) and not pr['closes']:
            findings.append(finding('pr.no-issue-line', ref, 'no issue line (`Part of #N: ...`, `Fixes #N` or '
                                    '`No issue: why`) in its body', 'add one to the body'))
        if _skip(pr['labels'], skip):
            continue
        if cfg['ownerLabel'] in pr['labels']:
            findings.append(finding('pr.owner', ref, 'waits on the owner (owner label)', 'the owner decides'))
            continue
        why = parked(pr, cfg.get('parkedLabels') or ())
        if why:
            f = finding('pr.parked', ref, why, '', True)
            f['parked'] = True
            findings.append(f)
            continue
        kind, words = pr_problem(pr, now, st)
        if not kind:
            continue
        if kind == 'red' and n in ci and not pr['fork'] and isinstance(ci[n], dict):
            findings.append(finding('ci.owner', ref, f'CI cannot run: {ci[n]["stop"]}', 'the owner lifts it (spend '
                                    'limit or billing of the runners); no writer can'))
            continue
        if kind == 'red' and n in ci and not pr['fork']:
            rerun, again = ci[n]
            if rerun:
                for r in rerun:
                    actions.append({'type': 'ci.rerun', 'key': f'rerun:{r["id"]}:{r["attempt"]}', 'pr': n,
                                    'head': pr['head'], 'run': r['id'], 'attempt': r['attempt'], 'name': r['name']})
                findings.append(finding('pr.infra', ref, 'failed before its tests ran (checkout, network or a known '
                                        'flaky test): failed jobs rerun once', '', True))
                continue
            kind = 'infra'
            words = ('failed again after one rerun, before its tests ran (checkout, network or a known flaky '
                     'test): ' + ', '.join(f'{r["name"]} run {r["id"]}' for r in again))
        key = f'{kind}:{n}:{pr["head"][:12]}'
        checks = [c for c in failing.get(n) or [] if isinstance(c, str)] if kind == 'red' else []
        if checks:
            words = f'{words} ({", ".join(checks)})'
        keys.add(key)
        first = seen.setdefault(key, now)
        quiet = now - max(ts(pr['committedAt']) or now, ts(pr['updatedAt']) or now)
        grace = st['graceMinutes'] * 60
        who = work.names(repo, n)
        mode = st.get('red' if kind == 'infra' else kind, 'report')
        if key in queued and covered(queued[key], checks):
            q = queued[key]
            if q.get('id') == 'comment':
                findings.append(finding(f'pr.{kind}', ref, f'{words}; its cause is in a PR comment at this head '
                                        f'({q.get("url") or "?"}): no second writer', 'act on that comment'))
            elif who and not who[0].startswith('unknown'):
                findings.append(finding(f'pr.{kind}', ref, f'{words}; writer `{q["id"]}` queued', '', True))
            elif now - q['at'] < st['writerHours'] * 3600:
                findings.append(finding(f'pr.{kind}', ref, f'{words}; writer `{q["id"]}` queued {ago(now - q["at"])}'
                                        ' ago', 'wait for it', True))
            else:
                findings.append(finding(f'pr.{kind}', ref, f'{words}; writer `{q["id"]}` ran and the head is the '
                                        'same', 'look at the writer\'s result; one writer per head'))
            continue
        if who and who[0].startswith('unknown'):
            findings.append(finding(f'pr.{kind}', ref, f'{words}; who works on it is unknown (T3 not readable)',
                                    'the next run tries again'))
            continue
        if who:
            findings.append(finding(f'pr.{kind}', ref, f'{words}; in hand ({who[0]})', '', True))
            continue
        if pr['fork']:
            findings.append(finding(f'pr.{kind}', ref, f'{words} (from another repository)', 'its author'))
            continue
        if kind == 'infra':
            grace = 0                                      # CI ran twice and nobody pushed: nothing to wait for
        busy = running.get(n) if kind == 'red' else None
        if mode == 'queue' and busy:
            late = quiet >= st['writerHours'] * 3600       # a run that never finishes must not hide the red PR
            findings.append(finding(f'pr.{kind}', ref, f'{words}; a writer is queued once its running checks '
                                    f'finish ({", ".join(busy)})', 'look at those runs (a runner stuck?)' if late
                                    else '', not late))
            continue
        if mode == 'queue' and now - first >= grace and quiet >= grace:
            actions.append({'type': 'queue.writer', 'key': key, 'kind': kind, 'pr': n, 'head': pr['head'],
                            'branch': pr['branch'], 'base': pr['base'], 'title': pr['title'], 'words': words,
                            'checks': checks})
            continue
        if mode == 'queue':
            findings.append(finding(f'pr.{kind}', ref, f'{words}; a writer is queued once it is '
                                    f'quiet for {st["graceMinutes"]} min with nobody on it', '', True))
        else:
            findings.append(finding(f'pr.{kind}', ref, f'{words}; nobody works on it', _next(kind)))
    return actions, findings, keys


# only "(parked for ...)", "(parked until ...)", "[parked]" or a title that starts with "parked:": a title that only
# mentions parking ("Show parked PRs", "(parked PRs listed apart)") or a commit scope ("feat(parked): ...") is not
PARKED_TITLE = re.compile(r'\(\s*(parked\s+(?:for|until)\b[^)]*)|\[\s*(parked)\s*\]|^\s*(parked\s*:.*)', re.I)


def parked(pr, labels):
    """Why a PR is parked on purpose (red or idle by design, e.g. waiting for an upstream change), or None: a
    parked label, or "(parked for|until ...)" / "[parked]" in its title or a title that starts with "parked:" (those
    words are the reason). No writer then."""
    hit = next((x for x in pr['labels'] if x in labels), None)
    if hit:
        return f'label {hit}'
    m = PARKED_TITLE.search(pr.get('title') or '')
    return next(g for g in m.groups() if g).strip() if m else None


def covered(q, checks):
    """Whether a queued entry already covers these failing checks at its head. An entry that names no checks (old
    state, or the checks were not readable when it was queued) covers every check: unknown never starts a second
    writer. Only a check that newly fails at the same head is not covered."""
    qc = q.get('checks') if isinstance(q, dict) else None
    if not isinstance(qc, list) or not qc or not checks:
        return True
    return set(checks) <= set(qc)


RED_MARK = re.compile(r'<!-- caretaker-red head=([0-9a-f]{40}) checks=(\[[^\n]*?\]) -->')


def red_mark(head, checks):
    """The line a red writer ends its PR comment with when it stops without a push: the cause is told, so no other
    writer starts for this head and these checks."""
    return f'<!-- caretaker-red head={head} checks={json.dumps(sorted(checks))} -->'


TOLD_BY = ('OWNER', 'MEMBER', 'COLLABORATOR')


def red_told(comments, head, checks):
    """The URL of a PR comment that already tells the cause of these failing checks at this head, or None. Only a
    comment by someone with write access counts (anyone else could stop a writer), and only a mark whose checks are a
    list of names (a typo is skipped, never a crash)."""
    for c in comments:
        if c.get('association') not in TOLD_BY:
            continue
        for m in RED_MARK.finditer(c.get('body') or ''):
            try:
                told = json.loads(m.group(2))
            except ValueError:
                continue
            if (m.group(1) == head and isinstance(told, list) and all(isinstance(x, str) for x in told)
                    and set(checks) <= set(told)):
                return c.get('url') or '?'
    return None


def _next(kind):
    return {'conflict': 'queue a resolver (rebase onto the base)', 'red': 'queue a fixer or re-run',
            'infra': 'owner bypass after the changed code\'s tests pass, plus a follow-up issue',
            'green': 'land it through the merge lane', 'idle': 'finish, hand over or close it'}[kind]


# -------------------------------------------------------------------------------------------- merged PRs

GAP_MIN_S, GAP_MAX_S = 2 * 3600, 7 * 86400


def plan_merged(cfg, merged, issues, open_prs, default_branch, now, leave=()):
    """Merged pull requests: their head branches left behind, and issues they close that are still open."""
    repo = cfg['repo']
    actions, findings, gaps = [], [], {}
    busy_branches = {p['branch'] for p in open_prs if not p['fork']} | {p['base'] for p in open_prs}
    protected = set(cfg['protectedBranches']) | {default_branch}
    for pr in merged:
        n = pr['number']
        h = pr.get('headRef')
        if cfg['deleteMergedBranches'] and not pr['fork'] and isinstance(h, dict) and h.get('name'):
            b = h['name']
            if b in protected or b in busy_branches:
                pass
            elif h.get('oid') == pr['head']:
                actions.append({'type': 'branch.delete', 'key': f'branch:{b}:{pr["head"][:12]}', 'branch': b,
                                'sha': pr['head'], 'pr': n})
            else:
                findings.append(finding('branch.moved', f'#{n}', f'branch `{b}` got commits after the merge',
                                        'open a PR for them or delete the branch'))
        for r, i in pr['closes']:
            if r.lower() != repo.lower():
                continue
            iss = issues.get(i)
            if not iss or iss['closed'] or iss['kind'] != 'issue':
                continue
            ref = f'#{i}'
            merged_at = ts(pr['mergedAt']) or now
            closed_at = ts(iss.get('closedAt'))
            if closed_at is not None and closed_at >= merged_at:
                continue      # closed after the merge and opened again: a person's call, left alone
            if pr['base'] != default_branch:
                findings.append(finding('issue.delivered-open', ref, f'#{n} closes it but merged into '
                                        f'`{pr["base"]}`, not `{default_branch}`', 'close it once that lands'))
            elif cfg['ownerLabel'] in iss['labels']:
                findings.append(finding('issue.delivered-open', ref, f'#{n} closes it; it waits for an owner '
                                        'decision', 'the owner closes it'))
            elif cfg['issueState']:
                findings.append(finding('issue.delivered-open', ref, f'#{n} closes it; issue-state did not',
                                        'run the issue-state job, or close it'))
            elif _open_steps(iss['body']):
                findings.append(finding('issue.delivered-open', ref, f'#{n} closes it but its state block has '
                                        'open steps', 'tick or move the steps, then close'))
            elif f'close:{i}:{n}' in leave:
                continue      # opened again after this merge (found on an earlier run): a person's call
            elif cfg['closeDelivered']:
                actions.append({'type': 'issue.close', 'key': f'close:{i}:{n}', 'issue': i, 'pr': n,
                                'mergedAt': pr['mergedAt'], 'closedAt': iss.get('closedAt')})
            else:
                findings.append(finding('issue.delivered-open', ref, f'#{n} (merged) closes it', 'close it'))
        if cfg['issueState']:
            merged_at = ts(pr['mergedAt']) or now
            if not GAP_MIN_S <= now - merged_at <= GAP_MAX_S or pr['base'] != default_branch:
                continue      # issue-state's merge job looks back 7 days; older ones are its own report's business
            for m in PART_OF.finditer(pr['body']):
                i = int(m.group(1))
                iss = issues.get(i)
                if not iss or iss['closed'] or iss['kind'] != 'issue':
                    continue
                block = STATE_BLOCK.search(iss['body'])
                if block and not re.search(r'<!-- applied:[^>]*#%d\b' % n, block.group(1)):
                    gaps.setdefault(i, []).append(n)
    for i, prs in sorted(gaps.items()):
        findings.append(finding('issue-state.gap', f'#{i}', 'merged ' + ', '.join(f'#{p}' for p in sorted(prs))
                                + ' say "done" here, but its state block does not list them', 'run issue-state merge'))
    return actions, findings


def _open_steps(body):
    block = STATE_BLOCK.search(body or '')
    return bool(block and UNCHECKED.search(block.group(1)))


def issue_numbers(cfg, merged):
    out = set()
    for pr in merged:
        out |= {i for r, i in pr['closes'] if r.lower() == cfg['repo'].lower()}
        if cfg['issueState']:
            out |= {int(m.group(1)) for m in PART_OF.finditer(pr['body'])}
    return out


# ------------------------------------------------------------------------------------------------ board

def plan_board(bcfg, board, repos, open_prs_by_repo, work, owned, now):
    """Card status from the work's own state. Moves only: closed -> Done; Ready/empty -> In Progress while a PR or
    a live agent has it; In Progress -> Ready when nobody has it for claimHours and the caretaker itself set it
    (`owned` {item id: status it set}) or the board releases claims (`releaseClaims`: a dead agent's claim). Everything else a person set stays; an odd one is a finding."""
    s = bcfg['status']
    done, prog, ready = s['done'], s['inProgress'], s['ready']
    promote = set(s['promoteFrom'])
    allow = {r.lower() for r in repos}
    actions, findings, untriaged = [], [], 0
    if board['closed']:
        return [], [finding('board.closed', 'board', 'the board is closed', 'nothing synced')]
    for it in board['items']:
        c = it['content']
        if it['archived'] or not c or (c['repo'] or '').lower() not in allow:
            continue
        ref = f'{c["repo"]}#{c["number"]}'
        cur = it['status']
        base = {'type': 'board.status', 'item': it['id'], 'from': cur, 'repo': c['repo'], 'number': c['number'],
                'closed': c['closed']}
        if c['closed']:
            if cur != done and cur not in s['keepWhenClosed']:
                actions.append(dict(base, key=f'board:{it["id"]}:{done}', to=done,
                                    why=f'{"merged" if c["merged"] else "closed"}'))
            continue
        if not cur:
            untriaged += 1
        if cur == done:
            findings.append(finding('board.open-done', ref, 'open, but Done on the board (opened again?)',
                                    'set its status'))
            continue
        prs = open_prs_by_repo.get(c['repo'].lower())
        if c['kind'] == 'pr':
            if cur in promote and not c['draft']:
                actions.append(dict(base, key=f'board:{it["id"]}:{prog}', to=prog, why='open pull request'))
            continue
        if prs is None:
            continue           # that repository's PRs were not read this run
        has_pr = any(not p['draft'] and ((c['repo'], c['number']) in {(r, i) for r, i in p['closes']}
                                         or re.search(r'#%d\b' % c['number'], p['title']))
                     for p in prs)
        who = work.names(c['repo'], c['number'])
        unknown = bool(who) and who[0].startswith('unknown')
        live = bool(who) and not unknown
        if cur in promote and (has_pr or live):
            actions.append(dict(base, key=f'board:{it["id"]}:{prog}', to=prog,
                                why='an open pull request' if has_pr else 'an agent works on it'))
        elif cur == prog and not has_pr and not live and not unknown:
            quiet = now - max(ts(it['updatedAt']) or 0, ts(c['updatedAt']) or 0)
            if quiet < bcfg['claimHours'] * 3600:
                continue
            if owned.get(it['id']) == prog or bcfg.get('releaseClaims'):
                actions.append(dict(base, key=f'board:{it["id"]}:{ready}', to=ready,
                                    why=f'no open PR or live agent for {ago(quiet)}'))
            else:
                findings.append(finding('board.stale-claim', ref, f'In Progress, but no open PR or live agent '
                                        f'for {ago(quiet)}', 'resume it or set it back'))
    if untriaged:
        findings.append(finding('board.untriaged', 'board', f'{untriaged} open card(s) without a status',
                                'triage them'))
    return actions, findings


# ------------------------------------------------------------------------------------------- queue items

def plan_queue_cancel(entries, prs, mtimes):
    """Writer items still queued for a PR that was merged or closed before the item was written. entries: [(path,
    item, pr)]; prs: {n: item state}; mtimes: {path: mtime}."""
    out = []
    for path, it, n in entries:
        p = prs.get(n)
        if not p or not p['closed']:
            continue
        end = ts(p.get('mergedAt')) or ts(p.get('closedAt'))
        mt = mtimes.get(path)
        if end is None or mt is None or mt >= end:
            continue
        out.append({'type': 'queue.cancel', 'key': f'cancel:{it.get("id")}', 'path': path, 'id': it.get('id'),
                    'pr': n, 'mtime': mt, 'why': f'#{n} was {"merged" if p["merged"] else "closed"} before it '
                                                 'was queued'})
    return out


# ------------------------------------------------------------------------------------------------- bulk

CLOSING = {'issue.close': 5, 'branch.delete': 25, 'queue.cancel': 5}


def bulk_guard(actions, scale=1):
    """A run that plans more closing writes of one type (closes, deletes, cancels) for one repository than its
    limit (CLOSING times `scale`) does none of that type: an odd answer must not close many things at once. The
    other actions go on. Returns (kept, findings, held)."""
    kept, held, findings = [], [], []
    for t, limit in CLOSING.items():
        mine = [a for a in actions if a['type'] == t]
        if len(mine) > limit * scale:
            held += mine
            findings.append(finding('bulk-guard', 'run', f'{len(mine)} {t} writes planned (limit '
                                    f'{limit * scale}); none done', 'check them (`caretaker run --dry-run`, '
                                    'plan.json), or raise maxClosingScale'))
    kept = [a for a in actions if a not in held]
    return kept, findings, held
