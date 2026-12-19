"""The queue's fast lane (config `fast`, README.md "Fast lane"): every ready pull request whose required checks pass
merges at once, in one sweep. Nothing is brought up to date, nothing is re-run, and there is no merge train: the
pull request's own checks are the proof, and the project's nightly suites check how the merges go together on the
base branch.

One sweep (FastLane.sweep), oldest pull request first:
  - left alone: a draft, one that is not ready (`ready`: auto-merge armed, a label, or every open one), one with a
    `hold_labels` label, one by an author not in `authors` (when set: a public repository's owner-only lane).
  - a merge conflict (DIRTY, CONFLICTING): told once per head (notify_command too); its author resolves it. GitHub
    cannot update a branch that conflicts, so nothing else can move it.
  - every required check's newest run passed: merged now, `--match-head-commit` the head the checks ran on.
  - a required check running or never reported: left for the next run (an event starts it).
  - a required check red: each red one is judged (unrelated()). Every one of them shown by evidence not to be caused by
    the change, and every other required check passed: the OWNER BYPASS. One follow-up issue per check and PR (label
    `issue_label`), one comment on the PR, then an admin merge of that same head. Anything unsure is related: the
    pull request is told once per head and waits for a fix.
The evidence for "not caused by this change" (config `unrelated`), each enough on its own:
  - `known`: the check is listed as a known flaky or infrastructure check;
  - `paths`: the check is mapped to paths and the pull request changes none of them (the complete file list);
  - `base_red`: the same check's newest finished result on the base branch, at most BASE_DEPTH commits back, failed.
  `never` lists checks that are never bypassed (a secret scan). A read that fails decides nothing.
State question: run again = every pull request judged anew from GitHub (a merged one is gone from the list; an issue
with the same title is reused, the PR comment is said once per head). Stopped half-way: issues filed but no merge =
the next run finds them and merges; merged but no comment = nothing lost but the comment (the issue names the PR).
Old or empty state: nothing is kept between runs but GitHub itself; a plan an older (train) run left in STATE is
finished first (pr_queue.Queue.main).
"""
import json, re, urllib.parse

import lens
import review_glob

BASE_DEPTH = 5   # base commits read back for the newest finished result of a check (base_red)
RED = ('FAILURE', 'ERROR', 'TIMED_OUT', 'STARTUP_FAILURE', 'ACTION_REQUIRED')
FIELDS = ('number,title,isDraft,autoMergeRequest,mergeStateStatus,createdAt,statusCheckRollup,headRefOid,'
          'baseRefName,labels,author,url')
FILES_MAX = 3000   # GitHub lists at most this many files of a pull request: more and the list is not complete
BYPASS_MARK = 'pr_queue fast lane: owner bypass'


def login_of(author):
    """A comparable login: gh prints an App as "app/<slug>", the REST API as "<slug>[bot]"."""
    login = ((author or {}).get('login') or '').casefold()
    if login.startswith('app/'):
        login = login[4:]
    if login.endswith('[bot]'):
        login = login[:-5]
    return login


def issue_title(check, n):
    return f'CI: required check {check} failed on #{n} without being caused by it'


class FastLane:
    """One fast-lane sweep over the repository's open pull requests, with the queue's own gh reads and writes."""

    def __init__(self, q):
        self.q, self.cfg, self.fast, self.repo = q, q.cfg, q.cfg.fast, q.repo
        self.base_cache, self.label_ready = {}, False

    # --- which pull requests ----------------------------------------------------------------------------------------
    def ready(self, p):
        labels = {(x.get('name') or '').casefold() for x in p.get('labels') or [] if isinstance(x, dict)}
        if labels & {h.casefold() for h in self.fast.hold_labels}:
            return False, 'a hold label'
        if self.fast.authors and login_of(p.get('author')) not in {a.casefold() for a in self.fast.authors}:
            return False, 'its author is not in fast.authors'
        mode = self.fast.ready
        if mode == 'auto-merge' and not p.get('autoMergeRequest'):
            return False, 'auto-merge is off'
        if mode.startswith('label:') and mode[6:].casefold() not in labels:
            return False, f'no {mode[6:]} label'
        return True, ''

    # --- the checks -------------------------------------------------------------------------------------------------
    def verdict(self, p):
        """('green'|'wait'|'red', {check: item} of the red ones, [names still running or never reported])."""
        rollup = p.get('statusCheckRollup') or []
        states = self.q.required_now(rollup)
        reds = self.q.red_checks(p)
        waiting = sorted(c for c in self.cfg.required_checks if c not in reds and states.get(c) != 'ok')
        if reds:
            return 'red', reds, waiting
        return ('wait' if waiting else 'green'), {}, waiting

    def files(self, n):
        """Every path the pull request changes (both names of a renamed file), or None when the list could not be read
        whole."""
        r = self.q.gh('api', '--paginate', f'repos/{self.repo}/pulls/{n}/files?per_page=100', '--jq', '.[] | .filename, (.previous_filename // empty)')
        if r.returncode != 0:
            print(f'#{n}: its changed files could not be read: {r.stderr.strip()[:200]}')
            return None
        names = [x for x in r.stdout.split('\n') if x]
        if len(names) >= FILES_MAX:
            print(f'#{n}: {len(names)} changed files, the most GitHub lists: the list may not be complete')
            return None
        return names

    def base_result(self, base, check):
        """(conclusion, link, sha) of `check`'s newest finished result on base branch `base`, at most BASE_DEPTH
        commits back, or None (none finished, or a read failed). Read once per run and check."""
        key = (base, check)
        if key in self.base_cache:
            return self.base_cache[key]
        self.base_cache[key] = None
        r = self.q.gh('api', f'repos/{self.repo}/commits?sha={urllib.parse.quote(base, safe="")}&per_page={BASE_DEPTH}',
                      '--jq', '.[].sha')
        shas = [s for s in r.stdout.split() if re.fullmatch(r'[0-9a-f]{40}', s)] if r.returncode == 0 else []
        for sha in shas:
            q = urllib.parse.urlencode({'check_name': check, 'filter': 'latest', 'per_page': 100})
            runs = self.q.gh('api', f'repos/{self.repo}/commits/{sha}/check-runs?{q}')
            st = self.q.gh('api', f'repos/{self.repo}/commits/{sha}/status')
            try:
                found = [c for c in json.loads(runs.stdout)['check_runs'] if c.get('name') == check]
                found = [((c.get('conclusion') or '').upper(), c.get('completed_at') or '', c.get('html_url'))
                         for c in found if c.get('status') == 'completed']
                found += [((s.get('state') or '').upper(), s.get('updated_at') or '', s.get('target_url'))
                          for s in json.loads(st.stdout)['statuses']
                          if s.get('context') == check and s.get('state') in ('success', 'failure', 'error')]
            except (ValueError, KeyError, TypeError):
                print(f'{base} {sha[:12]}: the results of {check} could not be read: a failed read decides nothing')
                return None
            if found:
                concl, _, link = max(found, key=lambda f: f[1])
                self.base_cache[key] = (concl, link, sha)
                return self.base_cache[key]
        return None

    def unrelated(self, p, check, files):
        """(True, evidence) when the change did not cause `check`'s red, else (False, why not). Fail closed."""
        u = self.fast.unrelated
        if u is None:
            return False, 'the config has no fast.unrelated rules'
        if check in u.never:
            return False, f'{check} is never bypassed (fast.unrelated.never)'
        if check in u.known:
            return True, f'{check} is a known flaky or infrastructure check (fast.unrelated.known)'
        globs = u.paths.get(check)
        if globs and files is not None and not any(review_glob.matches_any(globs, f) for f in files):
            return True, (f'{check} tests only {", ".join(globs)} (fast.unrelated.paths), and this pull request '
                          f'changes none of them ({len(files)} files)')
        if u.base_red:
            base = p.get('baseRefName') or ''
            got = self.base_result(base, check) if base else None
            if got and got[0] in RED:
                return True, f'{check} failed on {base} too (commit {got[2][:12]}: {got[1] or "no link"})'
        return False, 'no evidence that this change did not cause it'

    # --- writes -----------------------------------------------------------------------------------------------------
    def merge(self, n, head, admin=False):
        """Merge PR n at `head`; True when it is merged (this call or already). A failed call is read back."""
        a = ['pr', 'merge', str(n), '--repo', self.repo, f'--{self.cfg.merge_method}', '--match-head-commit', head]
        r = self.q.gh_write(*a, *(['--admin'] if admin else []))
        if r.returncode == 0:
            return True
        pr = self.q.view(n)
        if pr and pr.get('state') == 'MERGED':
            return True
        print(f'#{n}: the merge was refused: {r.stderr.strip()[:300]}')
        return False

    def ensure_label(self):
        if self.label_ready:
            return True
        u = self.fast.unrelated
        r = self.q.gh_write('label', 'create', u.issue_label, '--repo', self.repo, '--color', 'd93f0b', '--description',
                            'A required check failed that the pull request did not cause (merged with the owner bypass)')
        self.label_ready = r.returncode == 0 or 'already exists' in (r.stderr or '')
        if not self.label_ready:
            print(f'the label {u.issue_label} could not be made: {r.stderr.strip()[:200]}')
        return self.label_ready

    def follow_up(self, p, check, item, evidence):
        """One issue per check and pull request (the same title is reused, open or closed); its number, or None."""
        n, label = p['number'], self.fast.unrelated.issue_label
        title = issue_title(check, n)
        r = self.q.gh('issue', 'list', '--repo', self.repo, '--label', label, '--state', 'all', '--limit', '200',
                      '--json', 'number,title')
        try:
            have = [i['number'] for i in json.loads(r.stdout) if i.get('title') == title] if r.returncode == 0 else None
        except (ValueError, KeyError, TypeError):
            have = None
        if have is None:
            print(f'#{n}: the {label} issues could not be read: no issue filed twice, so no bypass this run')
            return None
        if have:
            return min(have)
        link = item.get('detailsUrl') or item.get('targetUrl') or 'no link'
        body = (f'Required check `{check}` failed on #{n} (head {p.get("headRefOid", "")[:12]}): {link}\n\n'
                f'Evidence that #{n} did not cause it: {evidence}.\n\n'
                f'The merge queue\'s fast lane merged #{n} with the owner bypass (pr-queue README, "Fast lane"). '
                'Fix the cause of this red here.')
        r = self.q.gh_write('issue', 'create', '--repo', self.repo, '--title', title, '--label', label, '--body', body)
        m = re.search(r'/issues/(\d+)', r.stdout or '')
        if r.returncode != 0 or not m:
            print(f'#{n}: the follow-up issue for {check} could not be filed: {r.stderr.strip()[:200]}')
            return None
        return int(m.group(1))

    def say_bypass(self, n, head, lines):
        """The PR comment, once per head (a comment of the queue's own login starting with the mark)."""
        pr = self.q.view(n, gh=self.q.gh_write)
        if not pr or (pr.get('headRefOid') or '').lower() != head.lower():
            print(f'#{n}: could not read it at {head[:12]} to comment: no bypass this run')
            return False
        told = f'{BYPASS_MARK} on {head[:12]}'
        if any(c.get('viewerDidAuthor') is True and (c.get('body') or '').startswith(told)
               for c in pr.get('comments') or []):
            return True
        body = told + ': every red required check is shown not to be caused by this change, so it merges.\n\n' + \
            '\n'.join(lines)
        r = self.q.gh_write('pr', 'comment', str(n), '--repo', self.repo, '--body', body)
        if r.returncode != 0:
            print(f'#{n}: could not comment: {r.stderr.strip()[:200]}')
            return False
        return True

    def bypass(self, p, reds, judged):
        n, head = p['number'], p['headRefOid']
        if not self.ensure_label():
            return False
        lines = []
        for check in sorted(reds):
            num = self.follow_up(p, check, reds[check], judged[check])
            if num is None:
                return False
            lines.append(f'- `{check}`: {judged[check]}. Follow-up: #{num}')
        if not self.say_bypass(n, head, lines):
            return False
        if self.merge(n, head, admin=True):
            print(f'#{n}: merged with the owner bypass ({", ".join(sorted(reds))} unrelated)')
            return True
        self.q.tell(n, head, 'owner bypass refused by GitHub',
                    'The fast lane found every red required check unrelated, but GitHub refused the admin merge: '
                    'the queue\'s token must be the repository owner\'s, and the branch rules must allow admins to '
                    'bypass them.', kind='bypass-refused')
        return False

    # --- the sweep --------------------------------------------------------------------------------------------------
    def sweep(self, dry=False):
        r = self.q.gh('pr', 'list', '--repo', self.repo, '--state', 'open', '--limit', str(self.cfg.list_limit),
                      '--json', FIELDS)
        try:
            prs = json.loads(r.stdout) if r.returncode == 0 else None
        except ValueError:
            prs = None
        if not isinstance(prs, list):
            print(f'gh pr list failed: {r.stderr.strip()[:300] or "no JSON list"}')
            return 1
        merged = 0
        for p in sorted(prs, key=lambda p: p.get('createdAt') or ''):
            n, head = p.get('number'), (p.get('headRefOid') or '').lower()
            if p.get('isDraft') or not re.fullmatch(r'[0-9a-f]{40}', head):
                continue
            ok, why = self.ready(p)
            if not ok:
                continue
            if p.get('mergeStateStatus') == 'DIRTY':
                base = p.get('baseRefName') or 'its base'
                print(f'skip #{n}: merge conflict with {base}')
                if not dry:
                    self.q.tell(n, head, f'merge conflict with {base}',
                                f'Merge {base} into it, resolve the conflict and push (`{self.cfg.push_command}`): '
                                'the fast lane merges it once its checks pass.',
                                still=lambda pr: pr.get('mergeStateStatus') == 'DIRTY', kind='conflict')
                continue
            kind, reds, waiting = self.verdict(p)
            if kind == 'wait':
                print(f'#{n}: waiting for {", ".join(waiting)}')
                continue
            if kind == 'green':
                print(f'merge #{n} {(p.get("title") or "")[:70]}: every required check passed')
                if not dry and self.merge(n, head):
                    merged += 1
                continue
            if waiting:   # a red one, and others not finished: nothing to bypass yet
                print(f'#{n}: {", ".join(sorted(reds))} red, still waiting for {", ".join(waiting)}')
                continue
            files = self.files(n) if self.fast.unrelated and any(c in self.fast.unrelated.paths for c in reds) else None
            judged, related = {}, []
            for check in sorted(reds):
                ok, why = self.unrelated(p, check, files)
                (judged.__setitem__(check, why) if ok else related.append(f'{check} ({why})'))
            if related:
                print(f'skip #{n}: required check {"; ".join(related)}')
                if not dry:
                    check = sorted(reds)[0]
                    self.q.tell_red(n, head, check, link=self.q.red_link(p, check))
                continue
            print(f'bypass #{n}: ' + '; '.join(f'{c}: {w}' for c, w in sorted(judged.items())))
            if not dry and self.bypass(p, reds, judged):
                merged += 1
        print(f'fast lane: {merged} merged')
        return 0
