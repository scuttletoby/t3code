"""The queue's fast lane (config `fast`, README.md "Fast lane"): every ready pull request whose required checks pass
merges at once, in one sweep. Nothing is brought up to date, nothing is re-run, and there is no merge train: the
pull request's own checks are the proof, and the project's nightly suites check how the merges go together on the
base branch.

One sweep (FastLane.sweep), oldest pull request first:
  - left alone: a draft, one that is not ready (`ready`: auto-merge armed, a label, or every open one), one with a
    `hold_labels` label, one by an author not in `authors` (when set: a public repository's owner-only lane). A label
    readies only a pull request of the same repository, and only when its newest putting-on was by a writer.
  - a merge conflict (DIRTY, CONFLICTING): told once per head (notify_command too); its author resolves it. GitHub
    cannot update a branch that conflicts, so nothing else can move it.
  - every required check's newest run passed, counted as the base's rules count them (as_ruled: a check they pin to
    an App only by that App's runs), nothing of them still running, and no rule the queue does not judge: merged now
    by GitHub's REST merge pinned to the head the checks ran on (merge()).
  - a required check running or never reported: left for the next run (an event starts it).
  - a required check red: each red one is judged (unrelated()). Every one of them shown by evidence not to be caused by
    the change, and every other required check passed: the OWNER BYPASS. One follow-up issue per check and PR (label
    `issue_label`), one comment on the PR, then an admin merge of that same head. Anything unsure is related: the
    pull request is told once per head and waits for a fix.
The evidence for "not caused by this change" (config `unrelated`), each enough on its own:
  - `paths`: the check is mapped to paths and the pull request changes none of them (the complete file list) and
    none of the `shared` paths (required with `paths`: the workflow files at least, which can break any check);
  - `base_red` (red_as_on_base): every red run of the check is a job failure on a known tested base, the base's
    newest finished run of it from that base up (same workflow, a push or schedule run of the base branch) failed,
    and the PR's failed steps and failing tests (failure annotations) all fail there too. A run still going or
    queued there decides nothing; a commit status or a run of no workflow never counts.
  `never` lists checks that are never bypassed (a secret scan); head_check (the lens gate) never is either. A read
  that fails decides nothing.
The admin merge skips every branch rule, so the bypass first reads the base branch's rules (rulesets and classic
protection) and refuses when GitHub requires anything the queue does not judge: a required check that is not in
required_checks, a review the PR does not have (reviewDecision APPROVED), a requested change, any other rule kind or
setting (signatures, deployments, ...), classic protection that binds admins, or a ruleset the token may bypass
other than for pull requests only. A cross-repository pull request is never bypassed. Right before the admin merge the
pull request is read again: same head, still ready, the same red checks and nothing else red or running. Before
the bypass a required check the rules pin to one App counts only that App's runs (one in fast.workflows only that
workflow file's), and any run of a required check that still goes (an older one too) waits.
A run whose event names open pull requests judges only those (sweep_scope), unless the run before it did not succeed.
GitHub's rate limit (#2654): a green pull request whose rules read, check runs read or merge call between "every check
passed" and "merged" GitHub refused for its rate limit (the hourly one or a secondary one) is no skip and is told
nothing. The sweep says in one line which ones wait and until when (the refusal's own Retry-After or X-RateLimit-Reset,
read by one probe per token and API; never GET /rate_limit, whose count can be wrong), waits in this run until then
(at most LIMIT_WAIT_MAX: the hour resets by then) and sweeps those pull requests once more. One follow-up only: refused
again, it says so and the next event judges them. The wait holds the queue job, while the write token, which every
merge needs, could merge nothing anyway (README.md, "Fast lane").
State question: run again = every pull request judged anew from GitHub (a merged one is gone from the list; an issue
with the same title is reused, the PR comment is said once per head). Stopped half-way: issues filed but no merge =
the next run finds them and merges; merged but no comment = nothing lost but the comment (the issue names the PR).
Old or empty state: nothing is kept between runs but GitHub itself; a plan an older (train) run left in STATE is
finished first (pr_queue.Queue.main).
"""
import json, os, re, time, urllib.parse

import lens
import review_glob

BASE_EVENTS = ('push', 'schedule')   # the runs of a base commit that are the base's own result (base_red)
BASE_DEPTH = 5   # base commits read back for the newest finished result of a check (base_red)
JOB_RE = re.compile(r'/actions/runs/\d+/job/(\d+)')
EXIT_RE = re.compile(r'Process completed with exit code \d+\.')   # the runner's annotation of any failed step
ANNOTATIONS_CUT = 10   # GitHub keeps at most 10 error annotations of a step: with that many, a failure may be missing
ACTIONS_APP = 15368   # GitHub Actions' App id: the App of every workflow's check run (fast.workflows)
# Events that name the pull requests they can change (sweep_scope): a run on one of them sweeps only those.
SCOPED_EVENTS = ('pull_request_target', 'workflow_run', 'check_suite', 'status')
RED = ('FAILURE', 'ERROR', 'TIMED_OUT', 'STARTUP_FAILURE', 'ACTION_REQUIRED')
FIELDS = ('number,title,isDraft,autoMergeRequest,mergeStateStatus,createdAt,statusCheckRollup,headRefOid,'
          'baseRefName,labels,author,url,isCrossRepository,reviewDecision')
RECHECK = 'state,headRefOid,isDraft,autoMergeRequest,mergeStateStatus,statusCheckRollup,labels,author,reviewDecision'
# A failed merge call that is no refusal: the head or the base moved (HTTP 409, or 405 "Base branch was modified"),
# GitHub failed, the call gave no answer (pr_queue.run_gh's "(stuck)"), or GitHub's rate limit (LIMIT_RE).
NOT_REFUSED_RE = re.compile(r'branch was modified|HTTP (409|5[0-9][0-9])|\(stuck\)|rate limit|HTTP 429', re.I)
# GitHub's refusal for its rate limit, the hourly one or a secondary one (gh prints GitHub's message, HTTP 403 or 429)
LIMIT_RE = re.compile(r'rate limit|HTTP 429', re.I)
LIMIT_PAUSE = 60   # the wait when no refusal names a later time: a secondary limit, or the limit is over already
LIMIT_WAIT_MAX = 3660   # the hourly limit resets within the hour; a later time is not waited for (the job's timeout)
GRAPHQL_PROBE = 'query={viewer{login}}'
BYPASS_STATES = ('BLOCKED', 'UNSTABLE')   # GitHub refuses a plain merge for a red check; anything else is not ours
# Rule kinds an admin merge may pass: the checks and the review are judged below, the rest do not stop a merge.
RULES_OK = {'required_status_checks', 'pull_request', 'deletion', 'non_fast_forward', 'creation',
            'required_linear_history'}
# Settings of a ruleset's pull_request rule the queue judges (reviewDecision) or that do not stop a merge; any other one
# that is on (required_review_thread_resolution, require_last_push_approval, required_reviewers, a new one) stops the
# bypass. allowed_merge_methods is checked against merge_method.
PULL_REQUEST_OK = {'required_approving_review_count', 'require_code_owner_review', 'dismiss_stale_reviews_on_push',
                   'allowed_merge_methods', 'automatic_copilot_code_review_enabled'}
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


def now():
    return time.time()


def limit_wait(answer):
    """Seconds until GitHub takes calls again, from one `gh api -i` answer (its headers come first on stdout): 0 when
    it was taken, Retry-After or the X-RateLimit-Reset of a used-up limit when it was refused, None when it says
    neither."""
    head = (answer.stdout or '').replace('\r', '').split('\n\n', 1)[0].split('\n')
    status = head[0].split()[1] if head[0].startswith('HTTP/') and len(head[0].split()) > 1 else ''
    if answer.returncode == 0 and status.startswith('2'):
        return 0
    h = {k.strip().lower(): v.strip() for k, _, v in (x.partition(':') for x in head[1:]) if v}
    if h.get('retry-after', '').isdigit():
        return int(h['retry-after'])
    if h.get('x-ratelimit-remaining') == '0' and h.get('x-ratelimit-reset', '').isdigit():
        return max(0, int(h['x-ratelimit-reset']) - int(now()) + 1)
    return None


def issue_title(check, n):
    return f'CI: required check {check} failed on #{n} without being caused by it'


class FastLane:
    """One fast-lane sweep over the repository's open pull requests, with the queue's own gh reads and writes."""

    def __init__(self, q):
        self.q, self.cfg, self.fast, self.repo = q, q.cfg, q.cfg.fast, q.repo
        self.base_cache, self.rules_cache, self.wf_cache, self.label_ready = {}, {}, {}, False
        self.labellers, self.writers, self.failure_cache = {}, {}, {}
        self.limited_bases = set()   # bases whose rules read GitHub refused for its rate limit (rules_cache keeps it)
        self.hits = getattr(q, 'limit_hits', None)   # (token, call) of each call GitHub refused for its rate limit
        if self.hits is None:   # once per queue: every gh call of the run, the queue's own reads too, is counted
            q.limit_hits = self.hits = []
            q.gh, q.gh_write = self.counted(q.gh, 'read'), self.counted(q.gh_write, 'write')

    def counted(self, call, token):
        hits = self.hits

        def gh(*a):
            r = call(*a)
            if r.returncode != 0 and LIMIT_RE.search(r.stderr or ''):
                hits.append((token, ' '.join(map(str, a[:2])), (r.stderr or '').strip()[:150]))
            return r
        return gh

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
        if mode.startswith('label:'):
            if mode[6:].casefold() not in labels:
                return False, f'no {mode[6:]} label'
            # Anyone with triage can label, and a push to a fork's branch can follow the label unseen (GitHub turns
            # auto-merge off then, never a label); a branch of this repository only a writer can push.
            if p.get('isCrossRepository'):
                return False, 'a label never readies a pull request from another repository'
            n = p.get('number')
            if n not in self.labellers:
                self.labellers[n] = self.labelled_by_writer(n, mode[6:])
                if not self.labellers[n][0]:
                    print(f'skip #{n}: {self.labellers[n][1]}')
            return self.labellers[n]
        return True, ''

    def labelled_by_writer(self, n, label):
        """(True, '') when the newest time `label` was put on PR n, someone with write access did it; else (False, why).
        A failed read is a no."""
        r = self.q.gh('api', '--paginate', f'repos/{self.repo}/issues/{n}/events?per_page=100', '--jq',
                      '.[]|select(.event=="labeled")|{a: .actor.login, l: .label.name}|tojson')
        try:
            events = [json.loads(x) for x in r.stdout.splitlines() if x.strip()] if r.returncode == 0 else None
            who = [e['a'] for e in events if (e['l'] or '').casefold() == label.casefold()][-1:] if events is not None \
                else None
        except (ValueError, KeyError, TypeError, AttributeError):
            who = None
        if not who or not isinstance(who[0], str):
            return False, f'who put the {label} label on could not be read'
        login = who[0]
        if login not in self.writers:   # the write token: GitHub shows a user's permission to a writer
            r = self.q.gh_write('api', f'repos/{self.repo}/collaborators/{urllib.parse.quote(login, safe="")}/permission',
                                '--jq', '.permission')
            self.writers[login] = r.returncode == 0 and r.stdout.strip() in ('admin', 'write')
        if not self.writers[login]:
            return False, f'the {label} label was put on by {login}, who has no write access'
        return True, ''

    # --- the checks -------------------------------------------------------------------------------------------------
    def verdict(self, p):
        """('green'|'wait'|'red', {check: item} of the red ones, [names still running or never reported]). p's rollup
        has been through Queue.gate_rollup (only the gate App's head_check counts)."""
        rollup = p.get('statusCheckRollup') or []
        states = self.q.required_now(rollup)
        reds = self.q.red_checks(p)
        waiting = sorted(c for c in self.cfg.required_checks if c not in reds and states.get(c) != 'ok')
        if reds:
            return 'red', reds, waiting
        return ('wait' if waiting else 'green'), {}, waiting

    def red_anywhere(self, p):
        """Required check names with ANY red item on the head, whichever run or workflow posted it. The plain merge
        has GitHub's rules as a second gate; the admin merge does not, so a job named like a required check that
        passes later must not hide a real red from the bypass."""
        name = lambda c: c.get('name') or c.get('context')
        return {name(c) for c in p.get('statusCheckRollup') or []
                if name(c) in self.cfg.required_checks and (c.get('conclusion') or c.get('state') or '').upper() in RED}

    def unfinished_anywhere(self, p):
        """Required check names with ANY item not finished on the head (a check run not completed, a commit status
        pending), whichever run or workflow posted it: the newest item of a name may have passed while an older run of
        it still goes, and the admin merge would not wait for it."""
        name = lambda c: c.get('name') or c.get('context')
        return {name(c) for c in p.get('statusCheckRollup') or [] if name(c) in self.cfg.required_checks and
                ((c.get('__typename') == 'StatusContext' and (c.get('state') or '').upper() in ('PENDING', 'EXPECTED'))
                 or (c.get('__typename') != 'StatusContext' and (c.get('status') or '').upper() != 'COMPLETED'))}

    def rules(self, base):
        if base not in self.rules_cache:
            mark = len(self.hits)
            self.rules_cache[base] = self.read_rules(base)
            if isinstance(self.rules_cache[base], str) and len(self.hits) > mark:
                self.limited_bases.add(base)
        return self.rules_cache[base]

    def limited(self, p, mark):
        """Whether GitHub refused a call of p's judging since `mark` (len(self.hits)) for its rate limit, or its base's
        rules read."""
        return len(self.hits) > mark or (p.get('baseRefName') or '') in self.limited_bases

    def as_ruled(self, p):
        """p with the rollup the base's rules count: for a required check they pin to one App (a ruleset's
        integration_id, a classic rule's app_id), only that App's runs, and for one in fast.workflows only the runs of
        that workflow file, read by app id (GitHub's rollup names no App nor workflow file,
        so a job or a commit status of that name from anyone else would count by name; the plain merge has GitHub's
        rules behind it, the admin merge has not). None when a read failed (printed). Rules that cannot be read pin
        nothing here: rules_problem refuses the bypass then."""
        got = self.rules(p.get('baseRefName') or '')
        pins, paths = {} if isinstance(got, str) else got[3], self.fast.workflows or {}
        rollup, n, head = list(p.get('statusCheckRollup') or []), p.get('number'), p.get('headRefOid') or ''
        for name in sorted(set(pins) | set(paths)):
            if name not in self.cfg.required_checks or (name == self.cfg.head_check and self.cfg.head_check_app):
                continue   # not judged by the queue (rules_problem), or gate_rollup read it by its App already
            mine = self.q.app_runs(head, name, pins.get(name, ACTIONS_APP), n)
            if mine is None:
                return None
            try:   # fast.workflows: a pull request can add a workflow with a job of any name
                mine = [c for c in mine if name not in paths or self.suite_run(c).get('path') == paths[name]]
                for c in mine:
                    c['workflowName'] = self.workflow_of(c, None) or ''
            except LookupError:
                print(f'#{n}: the workflow of a {name} run could not be read')
                return None
            rollup = [c for c in rollup if (c.get('name') or c.get('context')) != name] + mine
        return {**p, 'statusCheckRollup': rollup}

    def rules_problem(self, p):
        """Why GitHub's rules for p's base require something the queue does not judge (so no admin merge), or None.
        A failed read is a problem."""
        base = p.get('baseRefName') or ''
        got = self.rules(base)
        if isinstance(got, str):
            return got
        checks, review, other, _ = got
        if checks - self.cfg.required_checks:
            return f'{base} requires {", ".join(sorted(checks - self.cfg.required_checks))}, not in required_checks'
        if other:
            return f'{base} has rules the queue does not judge: {", ".join(sorted(other))}'
        decision = p.get('reviewDecision') or ''
        if decision == 'CHANGES_REQUESTED':
            return 'a review requests changes'
        if review and decision != 'APPROVED':
            return f'{base} requires an approving review and the pull request has none'
        return None

    def read_rules(self, base):
        """(required check names, review needed, {other rule kinds}, {check: the App id a rule pins it to}) for
        `base` from its rulesets and its classic rules (read with the write token: the classic ones need admin, and a
        ruleset says whether THAT token may bypass it), or a string saying why they could not be read."""
        if not re.fullmatch(r'[\w./-]+', base):
            return 'no base branch to read the rules of'
        b = urllib.parse.quote(base, safe='')
        r = self.q.gh_write('api', '--paginate', f'repos/{self.repo}/rules/branches/{b}', '--jq', '.[]|tojson')
        if r.returncode != 0:
            return f'the rules of {base} could not be read: {r.stderr.strip()[:150]}'
        checks, review, other, pins, blocking = set(), False, set(), {}, set()
        try:
            for rule in (json.loads(x) for x in r.stdout.split('\n') if x.strip()):
                kind, par = rule.get('type'), rule.get('parameters') or {}
                if kind == 'required_status_checks':
                    for c in par.get('required_status_checks') or []:
                        checks.add(c['context'])
                        if c.get('integration_id'):
                            if pins.get(c['context'], int(c['integration_id'])) != int(c['integration_id']):
                                other.add(f'{c["context"]} pinned to two Apps')
                            pins[c['context']] = int(c['integration_id'])
                    blocking.add(int(rule['ruleset_id']))
                elif kind == 'pull_request':
                    review |= bool(par.get('required_approving_review_count') or par.get('require_code_owner_review'))
                    other |= {f'pull_request {k}' for k, v in par.items() if v and k not in PULL_REQUEST_OK}
                    if par.get('allowed_merge_methods') and self.cfg.merge_method not in par['allowed_merge_methods']:
                        other.add(f'pull_request allowed_merge_methods without {self.cfg.merge_method}')
                    blocking.add(int(rule['ruleset_id']))
                elif kind == 'required_linear_history' and self.cfg.merge_method == 'merge':
                    other.add(kind)
                elif kind not in RULES_OK:
                    other.add(str(kind))
        except (ValueError, KeyError, TypeError, AttributeError):
            return f'the rules of {base} could not be read: not the JSON GitHub sends'
        for rid in sorted(blocking):   # the admin merge passes a ruleset only when this token may bypass it
            r = self.q.gh_write('api', f'repos/{self.repo}/rulesets/{rid}', '--jq', '.current_user_can_bypass')
            can = (r.stdout or '').strip() if r.returncode == 0 else None
            if can is None:
                return f'ruleset {rid} of {base} could not be read: {r.stderr.strip()[:150]}'
            if can != 'pull_requests_only':   # `always` lets the token push to the base past every rule
                other.add(f'ruleset {rid} (the queue\'s token must bypass it for pull requests only, not '
                          f'{can or "not said"})')
        r = self.q.gh_write('api', f'repos/{self.repo}/branches/{b}/protection')
        if r.returncode != 0:
            if 'Branch not protected' in (r.stdout or '') + (r.stderr or ''):
                return checks, review, other, pins
            return f'the classic rules of {base} could not be read: {r.stderr.strip()[:150]}'
        try:
            got = json.loads(r.stdout)
            rsc = got.get('required_status_checks') or {}
            checks |= set(rsc.get('contexts') or [])
            for c in rsc.get('checks') or []:
                checks.add(c['context'])
                if (c.get('app_id') or -1) > 0:   # -1 or none: any source
                    if pins.get(c['context'], c['app_id']) != c['app_id']:
                        other.add(f'{c["context"]} pinned to two Apps')
                    pins[c['context']] = c['app_id']
            rev = got.get('required_pull_request_reviews') or {}
            review |= bool(rev.get('required_approving_review_count') or rev.get('require_code_owner_reviews'))
            if rev.get('require_last_push_approval'):
                other.add('required_pull_request_reviews require_last_push_approval')
            # enforce_admins: the admin merge is refused (and would be told only after the issues were filed)
            for key in ('required_signatures', 'required_conversation_resolution', 'lock_branch', 'enforce_admins'):
                if (got.get(key) or {}).get('enabled'):
                    other.add(key)
            if (got.get('required_linear_history') or {}).get('enabled') and self.cfg.merge_method == 'merge':
                other.add('required_linear_history')
        except (ValueError, KeyError, TypeError, AttributeError):
            return f'the classic rules of {base} could not be read: not the JSON GitHub sends'
        return checks, review, other, pins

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

    def base_result(self, base, check, workflow, tested):
        """(conclusion, link, sha, job id) of `check`'s run on the newest commit of base branch `base`, from commit
        `tested` (the base the pull request's run tested) up to at most BASE_DEPTH back from the tip, that has a run of
        it from workflow `workflow` (check runs only: a commit status can be posted by anyone with write access), or
        None: none, still running or queued there (a fix may be on its way), `tested` not that near the tip, or a read
        failed. Read once per run, check, workflow and tested base."""
        key = (base, check, workflow, tested)
        if not workflow:   # a run of no workflow (an App's): which branch it ran for cannot be told
            return None
        if key in self.base_cache:
            return self.base_cache[key]
        self.base_cache[key] = None
        r = self.q.gh('api', f'repos/{self.repo}/commits?sha={urllib.parse.quote(base, safe="")}&per_page={BASE_DEPTH}',
                      '--jq', '.[].sha')
        shas = [s for s in r.stdout.split() if re.fullmatch(r'[0-9a-f]{40}', s)] if r.returncode == 0 else []
        if tested not in shas:
            print(f'{base}: the base {check} tested ({tested[:12]}) is not among its newest {BASE_DEPTH} commits')
            return None
        for sha in shas[:shas.index(tested) + 1]:
            q = urllib.parse.urlencode({'check_name': check, 'filter': 'latest', 'per_page': 100})
            runs = self.q.gh('api', f'repos/{self.repo}/commits/{sha}/check-runs?{q}')
            try:
                found = [c for c in json.loads(runs.stdout)['check_runs'] if c.get('name') == check]
                found = [c for c in found if self.workflow_of(c, base) == workflow]
            except (ValueError, KeyError, TypeError, LookupError):
                print(f'{base} {sha[:12]}: the runs of {check} could not be read: a failed read decides nothing')
                return None
            going = self.base_going(base, sha, workflow) if not found else any(c.get('status') != 'completed'
                                                                               for c in found)
            if going:
                return None   # a fix may be running or queued there: unsure
            if found:
                c = max(found, key=lambda c: c.get('completed_at') or '')
                self.base_cache[key] = ((c.get('conclusion') or '').upper(), c.get('html_url'), sha, c.get('id'))
                return self.base_cache[key]
        return None

    def base_going(self, base, sha, workflow):
        """Whether a run of `workflow` for base commit `sha` has not finished (queued: no check run yet), or that could
        not be read."""
        r = self.q.gh('api', f'repos/{self.repo}/actions/runs?head_sha={sha}&per_page=100', '--jq',
                      '[.workflow_runs[] | {name, event, head_branch, status}]')
        try:
            runs = json.loads(r.stdout) if r.returncode == 0 else None
            return not isinstance(runs, list) or len(runs) >= 100 or any(
                x['name'] == workflow and x['event'] in BASE_EVENTS and x['head_branch'] == base
                and x['status'] != 'completed' for x in runs)
        except (ValueError, KeyError, TypeError):
            return True

    def suite_run(self, run):
        """{name, event, head_branch, path} of the workflow run of a check run (through its check suite); {} for a run
        of no workflow. LookupError when it could not be read."""
        suite = (run.get('check_suite') or {}).get('id')
        if not suite:
            return {}
        if suite not in self.wf_cache:
            r = self.q.gh('api', f'repos/{self.repo}/actions/runs?check_suite_id={suite}', '--jq',
                          '[.workflow_runs[] | {name, event, head_branch, path}]')
            try:
                runs = json.loads(r.stdout) if r.returncode == 0 else None
                if not isinstance(runs, list) or not all(isinstance(x, dict) for x in runs):
                    raise ValueError
            except ValueError:
                raise LookupError(suite) from None
            self.wf_cache[suite] = runs[0] if runs else {}
        return self.wf_cache[suite]

    def workflow_of(self, run, base):
        """The workflow name of a check run; '' for a run of no workflow. With `base`: None unless that workflow run ran
        for a push to (or on the schedule of) branch `base`: a commit of the base's history may be a merged pull
        request's head, whose own (pull_request) runs are that pull request's result, not the base's. LookupError when
        it could not be read."""
        got = self.suite_run(run)
        if not got:
            return '' if base is None else None
        if base is not None and (got.get('event') not in BASE_EVENTS or got.get('head_branch') != base):
            return None
        return got.get('name') or ''

    def failures(self, job):
        """(failed step names, failure annotations but the runner's exit code: (path, title, message)) of Actions job
        `job`, or None when they could not be read whole. Read once per run and job."""
        if job not in self.failure_cache:
            steps = self.q.gh('api', f'repos/{self.repo}/actions/jobs/{job}', '--jq',
                              '[.steps[] | select(.conclusion == "failure") | .name]')
            notes = self.q.gh('api', f'repos/{self.repo}/check-runs/{job}/annotations?per_page=100')
            try:
                failed = json.loads(steps.stdout) if steps.returncode == 0 else None
                got = json.loads(notes.stdout) if notes.returncode == 0 else None
                tests = {(a.get('path') or '', a.get('title') or '', a.get('message') or '') for a in got
                         if a.get('annotation_level') == 'failure' and not EXIT_RE.fullmatch(a.get('message') or '')}
                whole = all(isinstance(x, str) for x in failed) and len(tests) < ANNOTATIONS_CUT
                self.failure_cache[job] = (frozenset(failed), frozenset(tests)) if whole else None
            except (ValueError, TypeError, AttributeError):
                self.failure_cache[job] = None
        return self.failure_cache[job]

    def red_as_on_base(self, p, check):
        """(True, evidence) when every red run of `check` on p's head failed as its base does: a job failure, the base's
        newest finished run of it from the same workflow (on the base the run tested or newer) failed too, and the run's
        failed steps and its failing tests (failure annotations) are among the base run's. Else (False, why not)."""
        base, how = p.get('baseRefName') or '', []
        for c in [c for c in p.get('statusCheckRollup') or [] if (c.get('name') or c.get('context')) == check
                  and (c.get('conclusion') or c.get('state') or '').upper() in RED]:
            if c.get('__typename') != 'CheckRun' or (c.get('conclusion') or '').upper() != 'FAILURE':
                return False, f'{check} ended {(c.get("conclusion") or c.get("state") or "").lower()}, not as a failure'
            job = JOB_RE.search(c.get('detailsUrl') or '')
            tested = self.q.tested_base(c)
            if not job or not tested:
                return False, f'the base commit its {check} run tested is unknown (the tested-base action\'s note)'
            got = self.base_result(base, check, c.get('workflowName') or '', tested)
            if not got or got[0] != 'FAILURE':
                return False, (f'{check} did not fail on {base} at {tested[:12]} or newer'
                               + (f' ({got[0].lower()} at {got[2][:12]})' if got else ''))
            mine, theirs = self.failures(int(job[1])), self.failures(got[3])
            if mine is None or theirs is None:
                return False, f'the failed steps or tests of {check} could not be read whole'
            if not mine[0] or not mine[1]:
                return False, f'{check} names no failed step or no failing test (an error annotation)'
            if not (mine[0] <= theirs[0] and mine[1] <= theirs[1]):
                return False, f'{check} fails in steps or tests that do not fail on {base} ({got[2][:12]})'
            how.append(f'commit {got[2][:12]}: {got[1] or "no link"}')
        if not how:
            return False, f'no red run of {check} to compare'
        return True, (f'{check} failed on {base} too, in the same steps and tests ({"; ".join(sorted(set(how)))})')

    def unrelated(self, p, check, files):
        """(True, evidence) when the change did not cause `check`'s red, else (False, why not). Fail closed."""
        u = self.fast.unrelated
        if u is None:
            return False, 'the config has no fast.unrelated rules'
        if check in u.never or check == self.cfg.head_check:
            return False, f'{check} is never bypassed (fast.unrelated.never, or head_check)'
        globs = u.paths.get(check)
        if globs and files is not None and not any(review_glob.matches_any(globs, f) for f in files) \
                and not any(review_glob.matches_any(u.shared, f) for f in files):
            return True, (f'{check} tests only {", ".join(globs)} (fast.unrelated.paths), and this pull request '
                          f'changes none of them, nor {", ".join(u.shared) or "a shared path"} ({len(files)} files)')
        if u.base_red:
            return self.red_as_on_base(p, check)
        return False, 'no evidence that this change did not cause it'

    # --- writes -----------------------------------------------------------------------------------------------------
    def merge(self, n, head, admin=False):
        """Merge PR n at `head`: True when it is merged (this call or before), False when GitHub refused it, None when
        nothing shows a refusal (the head or the base moved, the PR closed, no answer, GitHub failed, or it could not be
        read back): nobody is told and the next run judges it anew. The plain merge is GitHub's REST merge pinned to the
        head, so GitHub judges its rules at that moment; `gh pr merge` would first stop on its own read of
        mergeStateStatus, which GitHub can leave BLOCKED after the last required check passed. The token is the
        owner's and the rules may let it pass them, so the sweep judges what the rules count before either merge."""
        if admin:
            r = self.q.gh_write('pr', 'merge', str(n), '--repo', self.repo, f'--{self.cfg.merge_method}',
                                '--match-head-commit', head, '--admin')
        else:
            r = self.q.gh_write('api', '-X', 'PUT', f'repos/{self.repo}/pulls/{n}/merge', '-f', f'sha={head}',
                                '-f', f'merge_method={self.cfg.merge_method}', '--silent')
        if r.returncode == 0:
            return True
        pr = self.q.view(n)   # the call may have merged it and lost the answer
        if pr and pr.get('state') == 'MERGED':
            return True
        err = (r.stderr or '').strip()[:300]
        if (not pr or pr.get('state') != 'OPEN' or (pr.get('headRefOid') or '').lower() != head.lower()
                or NOT_REFUSED_RE.search(err)):
            print(f'#{n}: not merged this run, the next run judges it again: {err or "no answer"}')
            return None
        print(f'#{n}: the merge was refused: {err}')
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
        """One issue per check and pull request (the same title is reused, open or closed); its number, or None. Search
        finds the title among any number of issues but lists a new one only a moment later: the newest 100 cover that."""
        n, label = p['number'], self.fast.unrelated.issue_label
        title = issue_title(check, n)
        have = set()
        for how in (('--search', f'in:title "failed on #{n} without"'), ()):
            r = self.q.gh('issue', 'list', '--repo', self.repo, '--label', label, '--state', 'all', *how,
                          '--limit', '100', '--json', 'number,title,state')
            try:
                got = json.loads(r.stdout) if r.returncode == 0 else None
                if not isinstance(got, list) or (how and len(got) >= 100):   # a cut-off search may miss it
                    have = None
                    break
                have |= {(i['number'], i.get('state')) for i in got if i.get('title') == title}
            except (ValueError, KeyError, TypeError, AttributeError):
                have = None
                break
        if have is None:
            print(f'#{n}: the {label} issues could not be read: no issue filed twice, so no bypass this run')
            return None
        if have:
            num, state = min(have)
            if state != 'OPEN':   # it failed this way again: open it again, so it is seen
                self.q.gh_write('issue', 'reopen', str(num), '--repo', self.repo)
            return num
        link = item.get('detailsUrl') or item.get('targetUrl') or 'no link'
        body = (f'Required check `{check}` failed on #{n} (head {p.get("headRefOid", "")[:12]}): {link}\n\n'
                f'Evidence that #{n} did not cause it: {evidence}.\n\n'
                f'The merge queue\'s fast lane is merging #{n} with the owner bypass (pr-queue README, "Fast lane"). '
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
        body = told + (': every red required check is shown not to be caused by this change, so it merges with the '
                       'owner bypass unless its head or its checks change first.\n\n') + \
            '\n'.join(lines)
        r = self.q.gh_write('pr', 'comment', str(n), '--repo', self.repo, '--body', body)
        if r.returncode != 0:
            print(f'#{n}: could not comment: {r.stderr.strip()[:200]}')
            return False
        return True

    def still(self, p, judged):
        """Read p again right before an admin step: None when it is as judged (same head, still ready, the same red
        checks and nothing else red, running or missing, a merge state GitHub refuses only for the red), else why not."""
        n, head = p['number'], (p.get('headRefOid') or '').lower()
        r = self.q.gh('pr', 'view', str(n), '--repo', self.repo, '--json', RECHECK)   # the read token: a fine-grained
        # write token may not read check runs (README.md, "Use it")
        try:
            now = json.loads(r.stdout) if r.returncode == 0 else None
        except ValueError:
            now = None
        if not isinstance(now, dict):
            return 'it could not be read again'
        if now.get('state') != 'OPEN' or (now.get('headRefOid') or '').lower() != head or now.get('isDraft'):
            return 'it changed (closed, a new head or a draft)'
        now = {**p, **now, 'number': n}
        rollup = self.q.gate_rollup(now.get('statusCheckRollup'), head, n)
        if rollup is None:
            return f'its {self.cfg.head_check} check could not be read'
        self.labellers.pop(n, None)   # the label may have been put on again since
        now = self.as_ruled({**now, 'statusCheckRollup': rollup})
        if now is None:
            return 'its checks could not be read again'
        ok, why = self.ready(now)
        if not ok:
            return why
        kind, reds, waiting = self.verdict(now)
        if kind != 'red' or waiting or set(reds) | self.red_anywhere(now) != set(judged):
            return 'its checks changed'
        if self.unfinished_anywhere(now):
            return f'a run of {", ".join(sorted(self.unfinished_anywhere(now)))} still goes'
        if now.get('mergeStateStatus') not in BYPASS_STATES:
            return f'merge state {now.get("mergeStateStatus")}'
        return self.rules_problem(now)

    def bypass(self, p, reds, judged):
        n, head = p['number'], p['headRefOid']
        why = self.still(p, judged)
        if why:
            print(f'#{n}: no bypass this run: {why}')
            return False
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
        why = self.still(p, judged)   # the issues and the comment took a while: judge once more
        if why:
            print(f'#{n}: no bypass this run: {why}')
            return False
        got = self.merge(n, head, admin=True)
        if got:
            print(f'#{n}: merged with the owner bypass ({", ".join(sorted(reds))} unrelated)')
            return True
        if got is None:
            return False
        self.q.tell(n, head, 'owner bypass refused by GitHub',
                    'The fast lane found every red required check unrelated, but GitHub refused the admin merge '
                    '(the queue\'s log has GitHub\'s answer). When it names permissions: the queue\'s token must be '
                    'the repository owner\'s, and the branch rules must let admins bypass them.', kind='bypass-refused')
        return False

    # --- the sweep --------------------------------------------------------------------------------------------------
    def sweep_scope(self, prs, env):
        """{numbers} of the open pull requests this run's event names (SCOPED_EVENTS: the pull request, or the head
        commit a run or a status is for), or None: sweep them all. All of them when the event names none of them (a
        base commit's run can be another one's base_red evidence), or when this run may stand for others: the
        concurrency group keeps one run waiting and cancels the one it replaces, whose event this run then never
        sees, so only a run whose previous run (by number, of the same workflow) ended in success sweeps less."""
        name = env.get('GITHUB_EVENT_NAME')
        if name not in SCOPED_EVENTS:
            return None
        try:
            with open(env.get('GITHUB_EVENT_PATH') or '') as f:
                event = json.load(f)
            if name == 'pull_request_target':
                named = {p.get('number') for p in prs if p.get('number') == event['pull_request']['number']}
            else:
                sha = (event[name]['head_sha'] if name != 'status' else event['sha']).lower()
                named = {p.get('number') for p in prs if (p.get('headRefOid') or '').lower() == sha}
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return None
        return named if named and self.after_success(env) else None

    def after_success(self, env):
        """Whether the run before this one (its workflow's run number less one) completed in success."""
        run = env.get('GITHUB_RUN_ID') or ''
        if not run.isdigit():
            return False
        r = self.q.gh('api', f'repos/{self.repo}/actions/runs/{run}', '--jq', '[.workflow_id, .run_number, .created_at]')
        try:
            wid, number, created = json.loads(r.stdout)
            q = urllib.parse.urlencode({'per_page': 10, 'created': f'<={created}'})
            r = self.q.gh('api', f'repos/{self.repo}/actions/workflows/{int(wid)}/runs?{q}', '--jq',
                          '.workflow_runs[] | [.run_number, .status, .conclusion] | tojson')
            runs = [json.loads(x) for x in r.stdout.splitlines() if x.strip()] if r.returncode == 0 else []
            return [int(number) - 1, 'completed', 'success'] in runs
        except (ValueError, TypeError):
            return False

    def sweep(self, dry=False, env=None, only=None):
        """One sweep; only: the pull requests the rate limit left waiting in this run's sweep before (its one
        follow-up)."""
        self.q.dry = dry   # as Queue.run: only a real run writes the NOTES cache (rejudge's job notes and marks)
        r = self.q.gh('pr', 'list', '--repo', self.repo, '--state', 'open', '--limit', str(self.cfg.list_limit),
                      '--json', FIELDS)
        try:
            prs = json.loads(r.stdout) if r.returncode == 0 else None
        except ValueError:
            prs = None
        if not isinstance(prs, list):
            print(f'gh pr list failed: {r.stderr.strip()[:300] or "no JSON list"}')
            return 1
        if len(prs) >= self.cfg.list_limit:
            print(f'WARNING: gh listed {len(prs)} open PRs, the list_limit: GitHub lists the newest first, so the '
                  'oldest ones may be missing. Raise list_limit (at most 100) or close old PRs')
        elif not dry:   # every open PR is listed: rejudge's records of heads none has any more go (prune_records)
            self.q.prune_records(prs)
        scope = self.sweep_scope(prs, os.environ if env is None else env) if only is None else set(only)
        if only is not None:
            print(f'fast lane: after the rate limit\'s reset, #{", #".join(map(str, sorted(only)))} once more')
        elif scope is not None:
            print(f'fast lane: the event names #{", #".join(map(str, sorted(scope)))}: only those are judged')
            prs = [p for p in prs if p.get('number') in scope]
        # README.md, "Config changes": a head check judged under an older config is judged again before any merge
        verdicts, rollups = self.q.rejudge_all(prs, lambda p: self.ready(p)[0], dry)
        merged, waits = 0, {}   # waits: {n: the refusal} of the green PRs GitHub's rate limit kept from merging
        for p in sorted(prs, key=lambda p: p.get('createdAt') or ''):
            n, head = p.get('number'), (p.get('headRefOid') or '').lower()
            if p.get('isDraft') or not re.fullmatch(r'[0-9a-f]{40}', head):
                continue
            ok, why = self.ready(p)
            if not ok:
                continue
            rollup = rollups[n] if n in rollups else self.q.gate_rollup(p.get('statusCheckRollup'), head, n)
            if rollup is None:
                print(f'skip #{n}: its {self.cfg.head_check} check from the gate App is unknown (see above)')
                continue
            p = {**p, 'statusCheckRollup': rollup}
            if p.get('mergeStateStatus') == 'DIRTY':
                base = p.get('baseRefName') or 'its base'
                print(f'skip #{n}: merge conflict with {base}')
                if not dry:
                    self.q.tell(n, head, f'merge conflict with {base}',
                                f'Merge {base} into it, resolve the conflict and push (`{self.cfg.push_command}`): '
                                'the fast lane merges it once its checks pass.',
                                still=lambda pr: pr.get('mergeStateStatus') == 'DIRTY', kind='conflict')
                continue
            rejudge = verdicts.get(n)
            if rejudge:   # its head check is the older config's: never merged (nor bypassed) on that judgement
                print(f'skip #{n}: its {self.cfg.head_check} was judged under an older config ('
                      + {'asked': 'judged again now', 'wait': 'judged again once its run has ended',
                         'stale': 'not judged again by the queue'}[rejudge] + ')')
                if rejudge == 'stale' and not dry:
                    self.q.tell_stale(p, n, head)
                continue
            kind, reds, waiting = self.verdict(p)
            if kind == 'wait':
                print(f'#{n}: waiting for {", ".join(waiting)}')
                stuck = self.q.stuck(p) if not dry else None
                if stuck:   # nothing runs on the head any more and a check ended without passing or never came
                    self.q.tell_red(n, head, stuck[0], stuck[1],
                                    self.q.stuck_fix(stuck[1], p.get('baseRefName') or 'its base'), kind='stuck',
                                    link=self.q.check_link(p, stuck[0]))
                continue
            if waiting:   # a red one, and others not finished: nothing to bypass yet
                print(f'#{n}: {", ".join(sorted(reds))} red, still waiting for {", ".join(waiting)}')
                continue
            green, mark = kind == 'green', len(self.hits)
            ruled = self.as_ruled(p)   # any merge may follow (the owner's token may pass the rules): what they count
            if ruled is None:
                if green and self.limited(p, mark):
                    waits[n] = self.hits[-1][2] if len(self.hits) > mark else 'the rules read'
                    print(f'#{n}: every check passed, but the rate limit refused reading the runs its rules count')
                    continue
                print(f'skip #{n}: the runs its branch rules count could not be read')
                continue
            p = ruled
            kind, reds, waiting = self.verdict(p)
            running = self.unfinished_anywhere(p) | set(waiting)
            if kind == 'green' and not running:
                why = self.rules_problem(p)   # the owner's token may pass the rules: no merge past one not judged here
                if why and isinstance(self.rules(p.get('baseRefName') or ''), str) and self.limited(p, mark):
                    waits[n] = why   # a read refused for the rate limit is no skip: tried again after the reset
                    print(f'#{n}: every check passed, but {why}')
                    continue
                if why:
                    print(f'skip #{n}: every check passed, but {why}')
                    if not dry and not isinstance(self.rules(p.get('baseRefName') or ''), str):   # a failed read: next run
                        self.q.tell(n, head, 'not merged by the fast lane',
                                    f'Every required check passed, but the fast lane does not merge it: {why[:200]}. '
                                    'GitHub merges it once its rules are met (auto-merge), or change the rule.',
                                    kind='refused')
                    continue
                print(f'merge #{n} {(p.get("title") or "")[:70]}: every run its branch rules count passed')
                got = None if dry else self.merge(n, head)
                if got:
                    merged += 1
                elif got is None and len(self.hits) > mark:   # the merge call refused for the rate limit (merge())
                    waits[n] = self.hits[-1][2]
                elif got is False:
                    self.q.tell(n, head, f'merge refused by GitHub (merge state {p.get("mergeStateStatus")})',
                                'Every required check passed but GitHub refused the merge (the queue\'s log has its '
                                'answer): when it names permissions, the queue\'s token must be the repository '
                                'owner\'s; "up to date" required: the fast lane brings nothing up to date, turn that '
                                'rule off.', kind='refused')
                continue
            if kind != 'red' or running:
                print(f'#{n}: still waiting for {", ".join(sorted(running)) or "the runs its rules count"}')
                continue
            red_all = set(reds) | self.red_anywhere(p)
            u = self.fast.unrelated
            files = self.files(n) if u and any(c in u.paths for c in red_all) else None
            judged, related = {}, []
            for check in sorted(red_all):
                ok, why = self.unrelated(p, check, files)
                (judged.__setitem__(check, why) if ok else related.append((check, why)))
            if not related and p.get('isCrossRepository'):
                related.append((sorted(red_all)[0], 'a pull request from another repository is never bypassed'))
            if not related and p.get('mergeStateStatus') not in BYPASS_STATES:
                print(f'skip #{n}: red, merge state {p.get("mergeStateStatus")}: no bypass')
                continue
            if not related and (why := self.rules_problem(p)):
                related.append((sorted(red_all)[0], f'no admin merge: {why}'))
            if related:
                print(f'skip #{n}: required check {"; ".join(f"{c} ({w})" for c, w in related)}')
                if not dry:   # the first check the change may have caused, not the first red by name
                    check, why = related[0]
                    self.q.tell_red(n, head, check, link=self.q.red_link(p, check),
                                    fix=f'The fast lane cannot merge it past this red ({why[:200]}). Fix the cause '
                                        'and push')
                continue
            reds = {c: reds.get(c) or next((x for x in p['statusCheckRollup'] if (x.get('name') or x.get('context')) == c
                                            and (x.get('conclusion') or x.get('state') or '').upper() in RED), {})
                    for c in red_all}
            print(f'bypass #{n}: ' + '; '.join(f'{c}: {w}' for c, w in sorted(judged.items())))
            if not dry and self.bypass(p, reds, judged):
                merged += 1
        print(f'fast lane: {merged} merged')
        if waits:
            return self.after_limit(waits, dry, env, only is not None)
        return 0

    def after_limit(self, waits, dry, env, follow_up):
        """The green pull requests GitHub's rate limit kept from merging (waits): one line saying which and until when,
        then one wait in this run until GitHub takes calls again and one more sweep of them (no timer, no event
        needed). A follow-up that meets the limit again says so and leaves them to the next event: never a loop."""
        names = '#' + ', #'.join(map(str, sorted(waits)))
        first = next(iter(waits.values()))[:150]
        if follow_up:
            print(f'::warning::fast lane: {names} still wait for GitHub\'s rate limit after the one follow-up '
                  f'({first}): the next event judges them')
            return 0
        if dry:
            print(f'fast lane: {names} wait for GitHub\'s rate limit ({first}): a real run waits for the reset and '
                  'judges them once more')
            return 0
        wait = self.limit_seconds()
        if wait > LIMIT_WAIT_MAX:
            print(f'::warning::fast lane: {names} wait for GitHub\'s rate limit ({first}) for {wait} s, longer than '
                  f'{LIMIT_WAIT_MAX} s: the next event judges them')
            return 0
        until = time.strftime('%Y-%m-%d %H:%M:%SZ', time.gmtime(now() + wait))
        print(f'fast lane: {names} wait for GitHub\'s rate limit ({first}) until {until}: this run waits {wait} s, '
              'then judges them once more')
        self.q.sleep(wait)
        return FastLane(self.q).sweep(False, env, only=set(waits))

    def limit_seconds(self):
        """Seconds to wait for every token and API GitHub refused this run for its rate limit: one probe each (a
        refused call costs nothing), whose answer names when (limit_wait); at least LIMIT_PAUSE."""
        waits = []
        for token in sorted({t for t, _, _ in self.hits}):
            call = self.q.gh if token == 'read' else self.q.gh_write
            for probe in (('api', '-i', f'repos/{self.repo}'), ('api', '-i', 'graphql', '-f', GRAPHQL_PROBE)):
                waits.append(limit_wait(call(*probe)))
        return max([w for w in waits if w] + [LIMIT_PAUSE])
