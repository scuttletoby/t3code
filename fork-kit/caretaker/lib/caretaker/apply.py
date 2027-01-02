"""The writes. Each one first reads again what it is about to change and goes on only when that is still what the
plan saw (a person's edit in between wins), then writes, then records it in the journal (journal.jsonl: one JSON
line per write, with what was there before, so a write can be undone by hand and the caretaker only ever moves back
what it set itself).

In shadow mode nothing is written: each action is recorded as `would` and the run's plan is kept for a look
(`caretaker run --dry-run` does the same once)."""
import hashlib, json, os, re, subprocess, time, urllib.parse
try:
    import fcntl
except ImportError:      # Windows runs only `caretaker worktrees` / `report`, which never lock
    fcntl = None

from . import rules, snapshot
from .gh import GhError

SET_STATUS = '''mutation($p: ID!, $i: ID!, $f: ID!, $o: String!) {
  updateProjectV2ItemFieldValue(input: {projectId: $p, itemId: $i, fieldId: $f, value: {singleSelectOptionId: $o}}) {
    projectV2Item { id }
  }
}'''

LOCK_WAIT_S = 30


def iso(t):
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(t))


class Journal:
    def __init__(self, path):
        self.path = path

    def add(self, rec):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        with open(self.path, 'a') as f:
            f.write(json.dumps(rec, sort_keys=True) + '\n')
            f.flush()
            os.fsync(f.fileno())

    def since(self, t):
        out = []
        try:
            with open(self.path) as f:
                for line in f:
                    try:
                        r = json.loads(line)
                    except ValueError:
                        continue          # a line cut by a stop half-way
                    if isinstance(r, dict) and (r.get('t') or 0) >= t:
                        out.append(r)
        except OSError:
            pass
        return out


class Applier:
    """apply(action, ctx) -> ('done' | 'would' | 'skip', words). ctx carries the repo's config and state."""

    def __init__(self, gh, journal, write, filler=None, state_dir=None, now=time.time, run=subprocess.run):
        self.gh = gh
        self.journal = journal
        self.write = write
        self.filler = filler or {}
        self.state_dir = state_dir
        self.now = now
        self.run = run

    def apply(self, a, ctx):
        fn = getattr(self, '_' + a['type'].replace('.', '_'))
        try:
            state, words, rec = fn(a, ctx)
        except GhError as e:
            return 'skip', f'GitHub: {e}'
        except OSError as e:
            return 'skip', f'{e}'
        if state == 'done':        # what shadow mode would do goes to plan.json (cli), not the journal
            self.journal.add(dict(rec or {}, t=self.now(), at=iso(self.now()), type=a['type'], key=a['key'],
                                  repo=ctx.get('repo')))
        return state, words

    # ---------------------------------------------------------------------------------------------- board

    def _board_status(self, a, ctx):
        b = ctx['board']
        now = snapshot.board_item(self.gh, a['item'], b['cfg']['status']['field'])
        if now['archived'] or now['project'] != b['id']:
            return 'skip', 'archived or moved', None
        if now['status'] != a['from']:
            return 'skip', f'its status is now {now["status"]!r} (changed since the read)', None
        c = now['content'] or {}
        if bool(c.get('closed')) != bool(a['closed']):
            return 'skip', 'opened or closed since the read', None
        opt = b['field']['options'].get(a['to'])
        if not opt:
            return 'skip', f'the board has no status {a["to"]!r}', None
        rec = {'item': a['item'], 'from': a['from'], 'to': a['to'], 'ref': f'{a["repo"]}#{a["number"]}',
               'why': a.get('why')}
        if not self.write:
            return 'would', f'{a["from"] or "(none)"} -> {a["to"]}', rec
        self.gh.graphql(SET_STATUS, {'p': b['id'], 'i': a['item'], 'f': b['field']['id'], 'o': opt}, write=True)
        owned = ctx['owned']
        if a['to'] == b['cfg']['status']['inProgress']:
            owned[a['item']] = a['to']
        else:
            owned.pop(a['item'], None)
        return 'done', f'{a["from"] or "(none)"} -> {a["to"]}', rec

    # ---------------------------------------------------------------------------------------------- issues

    def _issue_close(self, a, ctx):
        cfg, repo = ctx['cfg'], ctx['repo']
        got = snapshot.items(self.gh, repo, [a['issue']]).get(a['issue'])
        if not got or got['kind'] != 'issue':
            return 'skip', 'not readable', None
        if got['closed']:
            return 'skip', 'closed already', None
        if got.get('closedAt') != a.get('closedAt'):
            return 'skip', 'closed and opened again since the read', None
        if cfg['ownerLabel'] in got['labels']:
            return 'skip', 'it waits for an owner decision', None
        if rules._open_steps(got['body']):
            return 'skip', 'its state block has open steps', None
        if self._reopened_since(repo, a['issue'], a['mergedAt']):
            ctx['leave'][a['key']] = self.now()
            return 'skip', 'opened again after the merge: a person\'s call, left alone', None
        pr = snapshot.one_pr(self.gh, repo, a['pr'])
        if not pr['merged'] or (repo.lower(), a['issue']) not in {(r.lower(), i) for r, i in pr['closes']}:
            return 'skip', f'#{a["pr"]} no longer closes it', None
        rec = {'issue': a['issue'], 'pr': a['pr'], 'from': 'open', 'to': 'closed'}
        if not self.write:
            return 'would', f'close #{a["issue"]} (delivered by #{a["pr"]})', rec
        self.gh.rest('PATCH', f'repos/{repo}/issues/{a["issue"]}', {'state': 'closed', 'state_reason': 'completed'})
        self.gh.rest('POST', f'repos/{repo}/issues/{a["issue"]}/comments',
                     {'body': f'Closed by the caretaker: #{a["pr"]} closes this issue and was merged. Open it again '
                              'if work is left; the caretaker does not close an issue that was opened again after '
                              'the merge.'})
        return 'done', f'closed #{a["issue"]} (delivered by #{a["pr"]})', rec

    def _reopened_since(self, repo, issue, merged_at):
        """True when the issue was opened again at or after the merge (GitHub's closedAt is empty again once an
        issue is reopened, so only its timeline tells), or the timeline could not be read whole."""
        since = rules.ts(merged_at) or 0
        for page in range(1, 11):
            got = self.gh.rest('GET', f'repos/{repo}/issues/{issue}/timeline?per_page=100&page={page}')
            if not isinstance(got, list):
                return True
            for e in got:
                if isinstance(e, dict) and e.get('event') == 'reopened' and (rules.ts(e.get('created_at')) or 0) \
                        >= since - 60:
                    return True
            if len(got) < 100:
                return False
        return True

    # ---------------------------------------------------------------------------------------------- branches

    def _branch_delete(self, a, ctx):
        repo, b = ctx['repo'], a['branch']
        sha = snapshot.branch_sha(self.gh, repo, b)
        if sha is None:
            return 'skip', 'gone already', None
        if sha != a['sha']:
            return 'skip', 'it has new commits', None
        owner = repo.split('/')[0]
        qh, qb = (urllib.parse.quote(x, safe='/') for x in (f'{owner}:{b}', b))
        users = self.gh.rest('GET', f'repos/{repo}/pulls?state=open&head={qh}&per_page=5')
        if not isinstance(users, list) or users:
            return 'skip', 'an open pull request uses it (or GitHub did not say)', None
        bases = self.gh.rest('GET', f'repos/{repo}/pulls?state=open&base={qb}&per_page=5')
        if not isinstance(bases, list) or bases:
            return 'skip', 'an open pull request merges into it (or GitHub did not say)', None
        rec = {'branch': b, 'sha': sha, 'pr': a['pr']}
        if not self.write:
            return 'would', f'delete branch of #{a["pr"]}', rec
        self.gh.rest('DELETE', f'repos/{repo}/git/refs/heads/{qb}')
        return 'done', f'deleted the branch of #{a["pr"]} (merged)', rec

    # ---------------------------------------------------------------------------------------------- queue

    def _queue_writer(self, a, ctx):
        cfg, repo = ctx['cfg'], ctx['repo']
        w = cfg.get('writer')
        if not w or not self.filler.get('command'):
            return 'skip', 'no writer configured for this repository', None
        pr = snapshot.one_pr(self.gh, repo, a['pr'])
        if pr['state'] != 'OPEN' or pr['head'] != a['head']:
            return 'skip', 'closed or pushed since the read', None
        if rules.parked(pr, cfg.get('parkedLabels') or ()):
            return 'skip', 'parked since the read', None
        kind, words = rules.pr_problem(pr, self.now(), cfg['stuck'])
        if a['kind'] == 'infra' and kind == 'red':
            kind, words = 'infra', a['words']              # still red at the head the runs failed on
        if kind != a['kind']:
            return 'skip', f'no longer {a["kind"]}', None
        checks = a.get('checks') or []
        iid = f'care-{cfg["name"]}-{a["kind"]}-{a["pr"]}-{a["head"][:7]}'
        if checks:              # one writer per (PR, head, failing checks): a new failing check is a new id
            iid += '-' + digest('\n'.join(sorted(checks)))[:6]
        rec = {'id': iid, 'pr': a['pr'], 'head': a['head'], 'kind': a['kind'], 'checks': checks}
        if not self.write:
            return 'would', f'queue writer {iid}', rec
        if checks:
            url = rules.red_told(snapshot.pr_comments(self.gh, repo, a['pr'], pr.get('committedAt')), a['head'],
                                 checks)
            if url:             # told already (by a writer whose state was lost, or a person): no second writer
                ctx['queued'][a['key']] = {'id': 'comment', 'at': self.now(), 'checks': checks, 'url': url}
                return 'skip', f'its cause is already in a PR comment at this head ({url})', None
        # Only a writer we would really submit needs a new T3 and queue read. This also sees earlier
        # adds in this cycle. Read briefs only for this repo, then let add recheck under its own lock.
        work = ctx['work'].refresh()
        if work.names(repo, a['pr']):
            return 'skip', 'another writer may already have this PR', None
        brief = self._brief(iid, w, self._task(a, repo, words, cfg['ownerLabel']))
        item = {'id': iid, 'title': f'{a["kind"]} #{a["pr"]}: {a["title"]}'[:120], 'kind': 'writer',
                'brief': brief, 'repo': repo, 'pr': a['pr'], 'head': a['head'],
                'priority': w.get('priority', 5), 'parentThreadId': w['parentThreadId']}
        for k in ('model', 'effort', 'machines', 'account', 'capacityMb'):
            if w.get(k) is not None:
                item[k] = w[k]
        st, why = self._add(iid, item, work.writer_condition())
        if st != 'ok':
            return 'skip', f'slot filler: {why}', None
        old = ctx['queued'].get(a['key'])
        had = old.get('checks') if isinstance(old, dict) and isinstance(old.get('checks'), list) else []
        ctx['queued'][a['key']] = {'id': iid, 'at': self.now(), 'checks': sorted(set(had) | set(checks))}
        return 'done', f'queued writer {iid}', rec

    def _ci_rerun(self, a, ctx):
        """Rerun a finished run's failed jobs once: only while the PR is open at the same head and the run is still
        the finished, failed attempt the plan saw (a rerun already made, by anyone, makes a new attempt)."""
        repo = ctx['repo']
        pr = snapshot.one_pr(self.gh, repo, a['pr'])
        if pr['state'] != 'OPEN' or pr['head'] != a['head']:
            return 'skip', 'closed or pushed since the read', None
        run = snapshot.run(self.gh, repo, a['run'])
        if (run['status'] != 'completed' or run['conclusion'] not in rules.FAILED or run['attempt'] != a['attempt']
                or run['head'] != a['head']):
            return 'skip', f'run {a["run"]} changed since the read (rerun already, or running)', None
        rec = {'pr': a['pr'], 'head': a['head'], 'run': a['run'], 'attempt': a['attempt']}
        if not self.write:
            return 'would', f'rerun the failed jobs of {a["name"]} (#{a["pr"]})', rec
        self.gh.rest('POST', f'repos/{repo}/actions/runs/{int(a["run"])}/rerun-failed-jobs')
        return 'done', f'reran the failed jobs of {a["name"]} (#{a["pr"]}): they failed before their tests ran', rec

    def _queue_doc(self, a, ctx):
        """A tidy writer for one handoff, state or doc file with stale lines (docs[].fix == 'queue')."""
        w = ctx['cfg'].get('writer')
        if not w or not self.filler.get('command'):
            return 'skip', 'no writer configured', None
        iid = f'care-{ctx["cfg"]["name"]}-tidy-{a["fileKey"]}-{a["digest"][:7]}'
        rec = {'id': iid, 'file': a['name'], 'lines': len(a['lines'])}
        if not self.write:
            return 'would', f'queue tidy writer {iid}', rec
        task = (f'TASK: tidy {a["path"]}. These lines speak of work as still going on, but everything they name is '
                'closed or merged now. Read the file whole, then for each line either remove it, move it to a '
                'short "done" note, or rewrite it to what is true now (check with gh). Keep every other line and '
                'every edit a person made. Change only this file, then stop. The lines:\n')
        for ln in a['lines'][:40]:
            task += f'- line {ln["line"]} ({", ".join(ln["refs"])}): {ln["text"][:200]}\n'
        brief = self._brief(iid, {}, task)       # no PR here: the repository's writer header does not apply
        item = {'id': iid, 'title': f'tidy {a["name"]}', 'kind': 'writer', 'brief': brief,
                'repo': ctx['repo'], 'priority': w.get('priority', 5) - 1, 'parentThreadId': w['parentThreadId']}
        for k in ('model', 'effort', 'account'):
            if w.get(k) is not None:
                item[k] = w[k]
        if self.filler.get('localMachine'):
            item['machines'] = [self.filler['localMachine']]    # the file is on this machine
        st, why = self._add(iid, item)
        if st != 'ok':
            return 'skip', f'slot filler: {why}', None
        ctx['docQueued'][a['name']] = {'id': iid, 'at': self.now(), 'digest': a['digest']}
        return 'done', f'queued tidy writer {iid}', rec

    def _queue_cancel(self, a, ctx):
        path = a['path']
        rec = {'id': a['id'], 'pr': a['pr'], 'why': a['why']}
        if not self.write:
            return 'would', f'cancel queued {a["id"]} ({a["why"]})', rec
        lock = os.path.join(self.filler['stateDir'], 'filler.lock')
        fd = os.open(lock, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            end = time.monotonic() + LOCK_WAIT_S
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except OSError:
                    if time.monotonic() > end:
                        return 'skip', 'the slot filler is running; next time', None
                    time.sleep(0.5)
            try:
                if os.path.getmtime(path) != a['mtime']:
                    return 'skip', 'the queue file changed since the read', None
                with open(path) as f:
                    it = json.load(f)
            except (OSError, ValueError):
                return 'skip', 'gone from the queue', None
            d = os.path.join(os.path.dirname(self.filler['queueDir'].rstrip('/')), 'cancelled')
            os.makedirs(d, exist_ok=True)
            out = os.path.join(d, os.path.basename(path))
            _write_json(out, dict(it, cancelled={'by': 'caretaker', 'why': a['why'], 'at': iso(self.now())}))
            os.remove(path)
        finally:
            os.close(fd)
        return 'done', f'cancelled queued {a["id"]} ({a["why"]})', rec

    # ---------------------------------------------------------------------------------------------- helpers

    def _task(self, a, repo, words, owner_label='status:needs-owner-decision'):
        url = f'https://github.com/{repo}/pull/{a["pr"]}'
        head = (f'TASK: PR {url} (branch {a["branch"]}, head {a["head"]}) is stuck: {words}. Nobody has worked on '
                'it for a while (no push, no comment). First check it is still open at this head (`gh pr view '
                f'{a["pr"]} -R {repo} --json state,headRefOid,mergeable`); moved, closed or green: stop and say so. '
                'If a live agent or a comment of the last hour shows someone works on it, stop and say so.\n')
        if a['kind'] == 'green':
            return head.replace('green: stop', 'merged: stop') + (
                'It is green and mergeable but nobody merged it. Find what holds it (a required check that runs '
                'only at night, a missing label, the merge queue, a review label) and land it through this '
                'repository\'s merge lane as its AGENTS.md says; never merge around the lane or its guards. A check '
                'that runs only at night does not hold a daytime PR. If it really waits on the owner, add the label '
                f'`{owner_label}` with a one-line reason in a comment, then stop.\n')
        if a['kind'] == 'idle':
            return head.replace('green: stop', 'merged: stop') + (
                'Nobody works on it. Read its body, linked issue and last comments, then bring it to merge-ready: '
                'finish what is left, make it ready for review if it is a draft and done, and put it on the merge '
                'lane as this repository\'s AGENTS.md says. Superseded or no longer wanted: say so with the PR '
                'that replaces it in a comment and add the owner label instead of closing it. Push, then stop.\n')
        if a['kind'] == 'infra':
            return head + (
                'Its checks failed twice before their tests ran: at checkout, on the network or the runner, or in '
                'a known flaky test; one rerun did not help. Read the failed jobs\' logs (`gh run view <run> '
                f'--log-failed -R {repo}`). If they show a real failure of this change, fix it at the root and push. '
                'If they show the network, the runner or the known flaky test: run the tests of the changed code '
                'yourself; when they pass, land it through this repository\'s owner-bypass path as its AGENTS.md '
                'says and log the bypass in the PR body (which check, the error line, why). Then open ONE follow-up '
                'issue for the infra failure or flaky test, naming the runner and the step (search open issues '
                'first; add a comment to one that exists). Never leave it parked. Then stop.\n')
        if a['kind'] == 'conflict':
            return head + (f'Bring it onto origin/{a["base"]} by replaying ONLY its own changes (cherry-pick, or one '
                           'new commit); never merge the base into the branch. Keep both sides\' intent, run the tests '
                           'the change touches, push with --force-with-lease=<branch>:<head above>, then stop.\n')
        told = ''
        if a.get('checks'):
            told = ('If you stop without a push (the red is not this PR\'s code, or it waits on something else), '
                    'post ONE PR comment with the cause and end it with this exact line, so no second writer starts '
                    f'for this head and these checks:\n{rules.red_mark(a["head"], a["checks"])}\n')
        return head + ('Make its failing checks green at the root: no reruns as the fix, no skips, no weakened '
                       'asserts. Read the rules and config that decide a check from the current '
                       f'{a["base"]}, not from the merge the check ran on (an old base can carry old config). A '
                       'check that is red for something this PR does not touch: show that (the same check red on '
                       f'{a["base"]}, or a stale base) in a PR comment instead of changing unrelated code. Push, '
                       'then stop.\n' + told)

    def _brief(self, iid, w, task):
        header = ''
        if w.get('briefHeader'):
            with open(os.path.expanduser(w['briefHeader'])) as f:
                header = f.read().rstrip() + '\n-----\n\n'
        d = os.path.join(self.state_dir, 'briefs')
        os.makedirs(d, exist_ok=True)
        path = os.path.join(d, iid + '.md')
        tmp = path + '.part'
        with open(tmp, 'w') as f:
            f.write(header + task + '\nQueued once for this head by the caretaker. Report: what you did, the new '
                    'head sha, the tests you ran.\n')
        os.replace(tmp, path)
        return path

    def _add(self, iid, item, condition=None):
        d = os.path.join(self.state_dir, 'items')
        os.makedirs(d, exist_ok=True)
        path = os.path.join(d, iid + '.json')
        item['ownerChoices'] = {'type': 'none', 'reason': 'Routine maintenance of existing work.'}
        _write_json(path, item)
        cmd = [os.path.expanduser(c) for c in self.filler['command']] + ['--json']
        args = {'stdin': subprocess.DEVNULL}
        if condition is not None:
            cmd.append('--if-unchanged')
            args = {'input': json.dumps(condition)}
        cmd.extend(['add', path])  # options first: argparse ends at the file
        try:
            p = self.run(cmd, capture_output=True, text=True, timeout=180, **args)
        except (OSError, subprocess.TimeoutExpired) as e:
            return 'error', str(e)
        try:
            ans = json.loads((p.stdout or '').strip().splitlines()[-1])
        except (ValueError, IndexError):
            ans = {}
        if p.returncode == 0:
            return 'ok', ans.get('state') or 'queued'
        return 'error', (ans.get('why') or (p.stderr or '').strip()[-300:] or f'exit {p.returncode}')


def _write_json(path, data):
    tmp = path + '.part'
    with open(tmp, 'w') as f:
        json.dump(data, f, indent=1, sort_keys=True)
        f.write('\n')
    os.replace(tmp, path)


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def file_key(path):
    return re.sub(r'[^A-Za-z0-9]+', '-', os.path.basename(path)).strip('-')[:40] or 'file'
