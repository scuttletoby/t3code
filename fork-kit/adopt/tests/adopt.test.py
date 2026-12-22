"""adopt.py github: the template check (every refusal), `show` and `plan` against a fake `gh api` that holds one
repository's rulesets, Actions settings and secret names and fails on any write, and the state question: plan writes
nothing, a repository that matches has nothing to change (GitHub's added fields are not differences), show's output
with each "why" filled in plans to nothing, a refused read stops the run with nothing guessed. The fork's label set:
created when missing, kept when it differs unless --update-labels, never made twice. `project`: the starter files, the
offered secret scan (every push, a required check), the local copy it replaces (a real gitleaks run, never a mention),
an old pin refused while the index names secretScan, pin updates that keep keys they do not know and move the
pinFiles references, `check` naming each file whose pin disagrees with the index, and the starter policy files
(each read by its own kit's parser, never written over the project's). PinRelease: a hold keeps the pin
through its end date (also over a half-done --write), extra pin configs and workflow sha lines move with the pin, the
pin PR's labels, and `pin --json`.

  python3 -I -B fork-kit/adopt/tests/adopt.test.py
"""
import contextlib, copy, io, json, os, subprocess, sys, tempfile, textwrap, unittest, urllib.parse
from pathlib import Path
from unittest.mock import patch

sys.dont_write_bytecode = True   # the CI runner has no -B; keep the kit folder free of __pycache__

KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, KIT)
import adopt  # noqa: E402
import project  # noqa: E402

EXAMPLE = os.path.join(KIT, 'github.example.json')
R = 'owner/repo'
GENERAL = adopt.general_labels()   # the fork kit's one list (fork-kit/labels/general.json)


def gh_labels(drop=(), change=None, extra=()):
    """The repository's labels as the read returns them: the general set but `drop`, with `change` {name: fields}
    applied, and `extra` labels the set does not know."""
    out = [{**l, **(change or {}).get(l['name'], {})} for l in GENERAL if l['name'] not in drop]
    return out + [{'name': n, 'color': 'ededed', 'description': ''} for n in extra]


def gh_ruleset(rid, name, target, include, rules, enforcement='active', exclude=(), bypass=()):
    """A ruleset as GitHub returns it to an admin: with the fields GitHub adds, every rule parameter filled in and
    `bypass_actors` (empty when nobody may bypass; `bypass=None` leaves it out, as GitHub does for a non-admin)."""
    out = {'id': rid, 'name': name, 'target': target, 'source_type': 'Repository', 'source': R,
           'enforcement': enforcement, 'node_id': f'RRS_{rid}', 'created_at': '2026-11-01T00:00:00Z',
           'current_user_can_bypass': 'never', '_links': {'self': {'href': f'https://api.github.com/x/{rid}'}},
           'conditions': {'ref_name': {'include': list(include), 'exclude': list(exclude)}}, 'rules': rules}
    if bypass is not None:
        out['bypass_actors'] = list(bypass)
    return out


def checks_rule(*contexts, strict=False):
    return {'type': 'required_status_checks',
            'parameters': {'strict_required_status_checks_policy': strict, 'do_not_enforce_on_create': False,
                           'required_status_checks': [{'context': c, 'integration_id': 15368} for c in contexts]}}


def matching_rulesets():
    """The example template's rulesets, as GitHub would hold them, listed in another order."""
    return [
        gh_ruleset(3, 'tags', 'tag', ['~ALL'], [{'type': 'update'}, {'type': 'deletion'},
                                                {'type': 'non_fast_forward'}]),
        gh_ruleset(1, 'main needs CI', 'branch', ['~DEFAULT_BRANCH'],
                   [checks_rule('CI'), {'type': 'deletion'}, {'type': 'non_fast_forward'}]),
        gh_ruleset(2, 'release branches', 'branch', ['refs/heads/release/*'],
                   [{'type': 'non_fast_forward'}, {'type': 'deletion'}]),
    ]


class FakeGh:
    """One repository. `rulesets` as GitHub returns them, `permissions` and `workflow` the two Actions endpoints,
    `secrets` the names. `refuse` makes reads of a path part fail as gh does. Any write fails the test."""

    def __init__(self, rulesets=(), permissions=None, workflow=None, secrets=(), refuse=None, labels=None):
        self.rulesets = copy.deepcopy(list(rulesets))
        self.labels = copy.deepcopy(gh_labels() if labels is None else list(labels))
        self.permissions = permissions if permissions is not None else \
            {'enabled': True, 'allowed_actions': 'all', 'selected_actions_url': 'https://x', 'sha_pinning_required': False}
        self.workflow = workflow if workflow is not None else \
            {'default_workflow_permissions': 'read', 'can_approve_pull_request_reviews': False}
        self.secrets, self.refuse, self.reads = list(secrets), refuse, []

    def __call__(self, *args):
        args = list(args)
        done = lambda out='', code=0, err='': subprocess.CompletedProcess(args, code, out, err)   # noqa: E731
        if '-X' in args or '--input' in args or '-f' in args or '-F' in args:
            raise AssertionError(f'a write: {args}')
        assert args[0] == 'api', args
        path = next(a for a in args[1:] if a.startswith('repos/'))
        self.reads.append(path)
        if self.refuse and self.refuse in path:
            return done(code=1, err='gh: Resource not accessible by integration (HTTP 403)')
        base, _, _ = path.partition('?')
        parts = base.split('/')[3:]
        if parts == ['rulesets']:
            assert 'includes_parents=false' in path and '--paginate' in args
            return done(''.join(f'{r["id"]}\n' for r in self.rulesets))
        if parts[0] == 'rulesets':
            return done(json.dumps(next(r for r in self.rulesets if str(r['id']) == parts[1])))
        if parts == ['actions', 'permissions']:
            return done(json.dumps(self.permissions))
        if parts == ['actions', 'permissions', 'workflow']:
            return done(json.dumps(self.workflow))
        if parts == ['actions', 'secrets']:
            assert '--paginate' in args
            return done(''.join(json.dumps(n) + '\n' for n in self.secrets))
        if parts == ['labels']:
            assert '--paginate' in args
            return done(''.join(json.dumps(l) + '\n' for l in self.labels))
        raise AssertionError(f'unexpected read {args}')


def run(argv, gh=None):
    out, err = [], []
    code = adopt.cli(argv, gh=gh or FakeGh(), out=out.append, err=err.append)
    return code, out, err


def template_file(d, raw):
    path = os.path.join(d, 't.json')
    with open(path, 'w') as f:
        json.dump(raw, f)
    return path


def weakened_main(rulesets):
    """Admins, organisation admins and an App may always bypass "main needs CI", and its CI check is not enforced
    when a branch is created."""
    main = next(r for r in rulesets if r['name'] == 'main needs CI')
    main['bypass_actors'] = [{'actor_id': None, 'actor_type': 'OrganizationAdmin', 'bypass_mode': 'always'},
                             {'actor_id': 5, 'actor_type': 'RepositoryRole', 'bypass_mode': 'always'},
                             {'actor_id': 77, 'actor_type': 'Integration', 'bypass_mode': 'always'}]
    next(r for r in main['rules'] if r['type'] == 'required_status_checks')['parameters'][
        'do_not_enforce_on_create'] = True
    return rulesets


BYPASS_LINE = ('ruleset "main needs CI": bypass_actors [{"actor_id":null,"actor_type":"OrganizationAdmin",'
               '"bypass_mode":"always"},{"actor_id":5,"actor_type":"RepositoryRole","bypass_mode":"always"},'
               '{"actor_id":77,"actor_type":"Integration","bypass_mode":"always"}] -> []')
CREATE_LINE = 'ruleset "main needs CI": rule required_status_checks do_not_enforce_on_create true -> false'


def example():
    with open(EXAMPLE, encoding='utf-8') as f:
        return json.load(f)


class Template(unittest.TestCase):
    def refused(self, raw, text):
        with self.assertRaises(adopt.TemplateError) as e:
            adopt.parse_template(raw)
        self.assertIn(text, str(e.exception))

    def test_the_example_template_passes(self):
        t = adopt.load_template(EXAMPLE)
        self.assertEqual([r['name'] for r in t['rulesets']], ['main needs CI', 'release branches', 'tags'])
        code, out, _ = run(['github', 'check', '--template', EXAMPLE])
        self.assertEqual(code, 0)
        self.assertIn('3 rulesets, 3 Actions settings, 0 secrets', out[0])
        raw = example()   # what weakens a rule is named, not left to a default
        self.assertTrue(all(r['bypass_actors'] == [] for r in raw['rulesets']))
        self.assertEqual(raw['rulesets'][0]['rules'][2]['parameters']['do_not_enforce_on_create'], False)

    def test_an_empty_template_is_allowed(self):
        self.assertEqual(adopt.parse_template({}), {'rulesets': [], 'actions': {}, 'secrets': [], 'labels': False})

    def test_every_refusal(self):
        good = example()['rulesets'][0]

        def ruleset(**change):
            r = copy.deepcopy(good)
            for k, v in change.items():
                if v is None:
                    r.pop(k)
                else:
                    r[k] = v
            return {'rulesets': [r]}

        self.refused([], 'template: must be an object')
        self.refused({'branches': []}, "unknown key 'branches'")
        self.refused({'labels': 'general'}, '"labels" must be true')
        self.refused({'rulesets': {}}, '"rulesets" must be a list')
        self.refused(ruleset(source='x'), "unknown key 'source'")
        self.refused(ruleset(rules=None), "missing 'rules'")
        self.refused(ruleset(name=' '), '"name" must be a non-empty string')
        self.refused(ruleset(target='file'), '"target" must be one of branch, tag')
        self.refused(ruleset(enforcement='on'), '"enforcement" must be one of')
        self.refused(ruleset(conditions={'ref_name': {'include': ['']}}), 'list of non-empty strings')
        self.refused(ruleset(conditions={'ref_name': {'include': ['x'], 'exclude': 'y'}}), 'list of non-empty strings')
        self.refused(ruleset(conditions={'repository_name': {}}), "unknown key 'repository_name'")
        self.refused(ruleset(rules=[]), '"rules" must be a non-empty list')
        self.refused(ruleset(rules=[{'type': 'deletion'}, {'type': 'deletion'}]), 'rule deletion is named twice')
        self.refused(ruleset(rules=[{'type': 'deletion', 'parameters': []}]), '"parameters" must be an object')
        self.refused(ruleset(rules=[{'type': 'deletion', 'params': {}}]), "unknown key 'params'")
        self.refused(ruleset(rules=[{'type': 'non_fast_foward'}]),
                     "rules[0]: unknown rule type 'non_fast_foward' (did you mean non_fast_forward?")
        self.refused(ruleset(rules=[{'type': 'Deletion'}]), "unknown rule type 'Deletion'")
        self.refused(ruleset(rules=[{'type': 'max_file_size'}]),
                     'rule max_file_size is for push rulesets, which adopt does not handle yet')
        self.refused(ruleset(target='push'), 'push rulesets are not handled yet')
        self.refused(ruleset(bypass_actors={}), '"bypass_actors" must be a list of objects')
        # A bypass actor that leaves out who or how would match any actor, so it must name all three.
        self.refused(ruleset(bypass_actors=[{}]), "bypass_actors[0]: missing 'actor_id'")
        self.refused(ruleset(bypass_actors=[{'actor_type': 'Integration', 'bypass_mode': 'always'}]),
                     "bypass_actors[0]: missing 'actor_id'")
        self.refused(ruleset(bypass_actors=[{'actor_id': 5, 'actor_type': 'RepositoryRole'}]),
                     "bypass_actors[0]: missing 'bypass_mode'")
        self.refused(ruleset(bypass_actors=[{'actor_id': '5', 'actor_type': 'RepositoryRole',
                                             'bypass_mode': 'always'}]),
                     'bypass_actors[0]: "actor_id" must be a number or null')
        self.refused(ruleset(bypass_actors=[{'actor_id': 5, 'actor_type': '', 'bypass_mode': 'always'}]),
                     'bypass_actors[0]: "actor_type" must be a non-empty string')
        self.refused(ruleset(bypass_actors=[{'actor_id': 5, 'actor_type': 'RepositoryRole', 'bypass_mode': ''}]),
                     'bypass_actors[0]: "bypass_mode" must be a non-empty string')
        # A pull_request rule that leaves the approval count out would match a ruleset that needs no approval.
        self.refused(ruleset(rules=[{'type': 'pull_request'}]),
                     'rule pull_request: "parameters" must name required_approving_review_count')
        self.refused(ruleset(rules=[{'type': 'pull_request', 'parameters': {'dismiss_stale_reviews_on_push': True}}]),
                     'rule pull_request: "parameters" must name required_approving_review_count')
        self.refused({'rulesets': [good, good]}, 'ruleset "main needs CI" is named twice')
        self.refused({'actions': {'enabled': 1}}, 'actions.enabled: must be one of true, false')
        self.refused({'actions': {'default_workflow_permissions': 'admin'}}, 'must be one of "read", "write"')
        self.refused({'actions': {'fork_pr_approval': 'all'}}, "unknown key 'fork_pr_approval'")
        self.refused({'secrets': [{'name': 'A-B', 'why': 'x'}]}, "name 'A-B' is not a secret name")
        self.refused({'secrets': [{'name': 'TOKEN' + chr(10), 'why': 'x'}]}, 'is not a secret name')
        self.refused({'secrets': [{'name': 'TOKEN', 'why': ' '}]}, 'secret TOKEN: "why" is empty')
        self.refused({'secrets': [{'name': 'TOKEN'}]}, "missing 'why'")
        self.refused({'secrets': [{'name': 'TOKEN', 'why': 'a'}, {'name': 'token', 'why': 'b'}]}, 'named twice')

    def test_named_weakening_settings_pass(self):
        raw = example()
        raw['rulesets'][0]['rules'].append({'type': 'pull_request',
                                            'parameters': {'required_approving_review_count': 0}})
        raw['rulesets'][0]['bypass_actors'] = [{'actor_id': None, 'actor_type': 'OrganizationAdmin',
                                                'bypass_mode': 'pull_request'}]
        raw['rulesets'][1]['conditions']['ref_name']['include'] = []   # GitHub allows a ruleset that targets nothing
        t = adopt.parse_template(raw)
        self.assertEqual(t['rulesets'][1]['conditions']['ref_name']['include'], [])
        self.assertIn('include (none);', adopt._ruleset_summary(t['rulesets'][1]))

    def test_unreadable_files_are_refused_plainly(self):
        with tempfile.TemporaryDirectory() as d:
            for name, text, message in (('empty.json', '  \n', 'the file is empty'),
                                        ('broken.json', '{"rulesets": [', 'not JSON')):
                path = os.path.join(d, name)
                with open(path, 'w') as f:
                    f.write(text)
                code, out, err = run(['github', 'plan', '--repo', R, '--template', path])
                self.assertEqual((code, out), (1, []))
                self.assertIn(message, err[0])
            code, _, err = run(['github', 'check', '--template', os.path.join(d, 'missing.json')])
            self.assertEqual(code, 1)
            self.assertIn('cannot read it', err[0])


class Plan(unittest.TestCase):
    def test_a_matching_repository_has_nothing_to_change(self):
        gh = FakeGh(matching_rulesets())
        code, out, err = run(['github', 'plan', '--repo', R, '--template', EXAMPLE], gh)
        self.assertEqual((code, err), (0, []))
        self.assertEqual(out, [f'plan for {R} from {EXAMPLE}: nothing to change'])
        self.assertEqual(sorted(gh.reads), sorted([
            f'repos/{R}/rulesets?includes_parents=false&per_page=100', f'repos/{R}/rulesets/1',
            f'repos/{R}/rulesets/2', f'repos/{R}/rulesets/3', f'repos/{R}/actions/permissions',
            f'repos/{R}/actions/permissions/workflow', f'repos/{R}/actions/secrets?per_page=100',
            f'repos/{R}/labels?per_page=100']))

    def test_an_empty_repository_gets_every_ruleset_and_setting(self):
        gh = FakeGh(workflow={'default_workflow_permissions': 'write', 'can_approve_pull_request_reviews': True})
        code, out, _ = run(['github', 'plan', '--repo', R, '--template', EXAMPLE], gh)
        self.assertEqual(code, 2)
        self.assertEqual(out, [
            f'plan for {R} from {EXAMPLE}: 5 to change',
            '1. ruleset "main needs CI": create (branch, active, include ~DEFAULT_BRANCH;'
            ' rules deletion, non_fast_forward, required_status_checks)',
            '2. ruleset "release branches": create (branch, active, include refs/heads/release/*;'
            ' rules deletion, non_fast_forward)',
            '3. ruleset "tags": create (tag, active, include ~ALL; rules deletion, non_fast_forward, update)',
            '4. Actions default_workflow_permissions: "write" -> "read"',
            '5. Actions can_approve_pull_request_reviews: true -> false',
        ])

    def test_each_difference_is_one_numbered_line(self):
        rulesets = matching_rulesets()
        main, release, tags = rulesets[1], rulesets[2], rulesets[0]
        main['enforcement'] = 'evaluate'
        main['rules'][0] = checks_rule('CI', 'lint')
        release['conditions']['ref_name']['include'] = ['refs/heads/rel/*']
        release['rules'].append({'type': 'required_linear_history'})
        tags['rules'] = [r for r in tags['rules'] if r['type'] != 'update']
        rulesets.append(gh_ruleset(9, 'old experiment', 'branch', ['refs/heads/x'], [{'type': 'deletion'}]))
        gh = FakeGh(rulesets, permissions={'enabled': False, 'allowed_actions': 'all'}, secrets=['OLD_TOKEN'])
        raw = example()
        raw['secrets'] = [{'name': 'RELEASE_TOKEN', 'why': 'the release job pushes tags'}]
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, 't.json')
            with open(path, 'w') as f:
                json.dump(raw, f)
            code, out, _ = run(['github', 'plan', '--repo', R, '--template', path], gh)
        self.assertEqual(code, 2)
        self.assertEqual(out[1:], [
            '1. ruleset "main needs CI": enforcement evaluate -> active',
            '2. ruleset "main needs CI": rule required_status_checks required_status_checks '
            '[{"context":"CI","integration_id":15368},{"context":"lint","integration_id":15368}] -> [{"context":"CI"}]',
            '3. ruleset "release branches": include refs/heads/rel/* -> refs/heads/release/*',
            '4. ruleset "release branches": remove rule required_linear_history',
            '5. ruleset "tags": add rule update',
            '6. Actions enabled: false -> true',
            '7. secret RELEASE_TOKEN: add it by hand (Settings > Secrets and variables > Actions):'
            ' the release job pushes tags',
            'left alone (not in the template): ruleset "old experiment"; secret OLD_TOKEN',
        ])
        self.assertEqual(out[0], f'plan for {R} from {path}: 7 to change')

    def test_what_the_template_leaves_out_is_left_alone_and_is_no_change(self):
        rulesets = matching_rulesets() + [gh_ruleset(9, 'other', 'branch', ['refs/heads/x'], [{'type': 'deletion'}])]
        code, out, _ = run(['github', 'plan', '--repo', R, '--template', EXAMPLE], FakeGh(rulesets, secrets=['A']))
        self.assertEqual(code, 0)
        self.assertEqual(out[1], 'left alone (not in the template): ruleset "other"; secret A')

    def test_secret_names_match_without_regard_to_case(self):
        changes, left = adopt.plan(adopt.parse_template({'secrets': [{'name': 'release_token', 'why': 'x'}]}),
                                   {'rulesets': [], 'actions': {}, 'secrets': ['RELEASE_TOKEN']})
        self.assertEqual((changes, left), ([], []))

    def test_a_repository_that_lets_admins_bypass_is_a_change(self):
        gh = FakeGh(weakened_main(matching_rulesets()))
        code, out, _ = run(['github', 'plan', '--repo', R, '--template', EXAMPLE], gh)
        self.assertEqual(code, 2)
        self.assertEqual(out, [f'plan for {R} from {EXAMPLE}: 2 to change', f'1. {CREATE_LINE}', f'2. {BYPASS_LINE}'])

    def test_a_template_that_leaves_them_out_means_nobody_bypasses_and_checks_hold_on_create(self):
        raw = example()
        for r in raw['rulesets']:
            del r['bypass_actors']
        del raw['rulesets'][0]['rules'][2]['parameters']['do_not_enforce_on_create']
        with tempfile.TemporaryDirectory() as d:
            path = template_file(d, raw)
            code, out, _ = run(['github', 'plan', '--repo', R, '--template', path],
                               FakeGh(weakened_main(matching_rulesets())))
            self.assertEqual(out[1:], [f'1. {CREATE_LINE}', f'2. {BYPASS_LINE}'])
            self.assertEqual(code, 2)
            code, out, _ = run(['github', 'plan', '--repo', R, '--template', path], FakeGh(matching_rulesets()))
            self.assertEqual((code, out), (0, [f'plan for {R} from {path}: nothing to change']))

    def test_named_bypass_actors_must_match(self):
        rulesets = matching_rulesets()
        rulesets[1]['bypass_actors'] = [{'actor_id': 5, 'actor_type': 'RepositoryRole', 'bypass_mode': 'pull_request'}]
        raw = example()
        raw['rulesets'][0]['bypass_actors'] = [{'actor_id': 5, 'actor_type': 'RepositoryRole',
                                                'bypass_mode': 'pull_request'}]
        with tempfile.TemporaryDirectory() as d:
            code, out, _ = run(['github', 'plan', '--repo', R, '--template', template_file(d, raw)],
                               FakeGh(rulesets))
        self.assertEqual(code, 0, out)

    def test_fewer_approvals_than_the_template_asks_is_a_change(self):
        rulesets = matching_rulesets()
        rulesets[1]['rules'].append({'type': 'pull_request', 'parameters': {
            'required_approving_review_count': 0, 'dismiss_stale_reviews_on_push': False,
            'require_code_owner_review': False, 'require_last_push_approval': False,
            'required_review_thread_resolution': False}})
        raw = example()
        raw['rulesets'][0]['rules'].append({'type': 'pull_request',
                                            'parameters': {'required_approving_review_count': 1}})
        changes, _ = adopt.plan(adopt.parse_template(raw), adopt.read_repo(FakeGh(rulesets), R))
        self.assertEqual(changes, ['ruleset "main needs CI": rule pull_request required_approving_review_count 0 -> 1'])

    def test_a_ruleset_read_without_its_bypass_actors_stops_the_run(self):
        rulesets = matching_rulesets()
        del rulesets[1]['bypass_actors']   # GitHub leaves them out for a caller who cannot edit the ruleset
        code, out, err = run(['github', 'plan', '--repo', R, '--template', EXAMPLE], FakeGh(rulesets))
        self.assertEqual((code, out), (1, []))
        self.assertIn('ruleset "main needs CI": GitHub did not say who may bypass it', err[0])

    def test_a_refused_read_stops_the_run_with_nothing_guessed(self):
        for part in ('rulesets', 'actions/permissions', 'actions/secrets'):
            code, out, err = run(['github', 'plan', '--repo', R, '--template', EXAMPLE],
                                 FakeGh(matching_rulesets(), refuse=part))
            self.assertEqual((code, out), (1, []), part)
            self.assertIn(f'reading repos/{R}/{part}', err[0])
            self.assertIn('HTTP 403', err[0])

    def test_a_bad_repo_name_is_refused_before_any_read(self):
        gh = FakeGh()
        code, _, err = run(['github', 'show', '--repo', 'owner'], gh)
        self.assertEqual((code, gh.reads), (1, []))
        self.assertIn("--repo 'owner' is not owner/name", err[0])
        for bad in ('../..', 'owner/..', 'owner/.', './repo', 'owner/repo/x', 'owner/re po', 'owner/repo\n'):
            code, _, err = run(['github', 'show', '--repo', bad], gh)
            self.assertEqual((code, gh.reads), (1, []), bad)
            self.assertIn('is not owner/name', err[0])

    def test_a_usage_error_exits_1_not_2(self):
        for argv in (['github', 'plan', '--repo', R], ['github'], ['github', 'check'], ['nope']):
            with contextlib.redirect_stderr(io.StringIO()) as usage:
                code, out, _ = run(argv)
            self.assertEqual((code, out), (1, []), argv)
            self.assertIn('usage:', usage.getvalue())
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(run(['github', 'plan', '--help'])[0], 0)

    def test_no_gh_on_path_is_one_line_and_exit_1(self):
        with tempfile.TemporaryDirectory() as d:
            r = subprocess.run([sys.executable, '-I', '-B', os.path.join(KIT, 'adopt.py'), 'github', 'show',
                                '--repo', R], capture_output=True, text=True, env={'PATH': d})
        self.assertEqual((r.returncode, r.stdout), (1, ''))
        self.assertEqual(r.stderr.splitlines(), ['adopt: gh (the GitHub CLI) is not on PATH: install it from'
                                                 ' https://cli.github.com and sign in with gh auth login'])


class Show(unittest.TestCase):
    def test_show_then_fill_each_why_plans_to_nothing(self):
        gh = FakeGh(matching_rulesets(), secrets=['RELEASE_TOKEN', 'DEPLOY_KEY'])
        code, out, _ = run(['github', 'show', '--repo', R], gh)
        self.assertEqual(code, 0)
        shown = json.loads('\n'.join(out))
        self.assertEqual(shown['secrets'], [{'name': 'DEPLOY_KEY', 'why': ''}, {'name': 'RELEASE_TOKEN', 'why': ''}])
        self.assertEqual(shown['actions'], {'enabled': True, 'allowed_actions': 'all',
                                            'default_workflow_permissions': 'read',
                                            'can_approve_pull_request_reviews': False})
        self.assertNotIn('id', shown['rulesets'][0])
        code, out, _ = run(['github', 'show', '--repo', R], FakeGh(permissions={'enabled': False}))
        self.assertEqual(json.loads('\n'.join(out))['actions'], {'enabled': False, 'default_workflow_permissions':
                                                                  'read', 'can_approve_pull_request_reviews': False})
        with self.assertRaises(adopt.TemplateError):   # an empty why must be filled in first
            adopt.parse_template(shown)
        for secret in shown['secrets']:
            secret['why'] = 'needed'
        changes, left = adopt.plan(adopt.parse_template(shown), adopt.read_repo(gh, R))
        self.assertEqual((changes, left), ([], []))

    def test_show_leaves_out_a_push_ruleset_so_check_and_plan_take_its_output(self):
        push = gh_ruleset(8, 'no big files', 'push', [],
                          [{'type': 'max_file_size', 'parameters': {'max_file_size': 10}}])
        del push['conditions']   # a push ruleset has no ref_name condition
        gh = FakeGh(weakened_main(matching_rulesets()) + [push])
        code, out, err = run(['github', 'show', '--repo', R], gh)
        self.assertEqual(code, 0)
        self.assertEqual(err, ['adopt: ruleset "no big files" left out: push rulesets are not handled yet'
                               ' (plan lists it as left alone)'])
        shown = json.loads('\n'.join(out))
        self.assertEqual([r['name'] for r in shown['rulesets']], ['tags', 'main needs CI', 'release branches'])
        self.assertEqual(len(shown['rulesets'][1]['bypass_actors']), 3)   # who may bypass is shown, to trim
        with tempfile.TemporaryDirectory() as d:
            path = template_file(d, shown)
            code, out, _ = run(['github', 'check', '--template', path])
            self.assertEqual(code, 0, out)
            code, out, _ = run(['github', 'plan', '--repo', R, '--template', path], gh)
        self.assertEqual(code, 0, out)
        self.assertEqual(out[1], 'left alone (not in the template): ruleset "no big files"')


    def test_show_then_check_and_plan_take_a_ruleset_that_targets_nothing(self):
        rulesets = matching_rulesets()
        rulesets[2]['conditions']['ref_name']['include'] = []   # GitHub allows it: the ruleset applies to no branch
        gh = FakeGh(rulesets)
        code, out, _ = run(['github', 'show', '--repo', R], gh)
        self.assertEqual(code, 0)
        shown = json.loads('\n'.join(out))
        self.assertEqual(shown['rulesets'][2]['conditions']['ref_name']['include'], [])
        with tempfile.TemporaryDirectory() as d:
            path = template_file(d, shown)
            code, out, err = run(['github', 'check', '--template', path])
            self.assertEqual((code, err), (0, []), out)
            self.assertIn('ruleset "release branches": branch, active, include (none); rules', out[3])
            code, out, _ = run(['github', 'plan', '--repo', R, '--template', path], gh)
        self.assertEqual((code, out), (0, [f'plan for {R} from {path}: nothing to change']))


class ApplyingGh(FakeGh):
    def __init__(self, *args, fail_method=None, made_meanwhile=(), **kwargs):
        super().__init__(*args, **kwargs)
        self.writes = []
        self.fail_method = fail_method
        self.made_meanwhile = set(made_meanwhile)   # labels someone makes between the read and the write

    def __call__(self, *args, input=None):
        if input is None:
            return super().__call__(*args)
        _, _, method, endpoint, _, stdin = args
        assert stdin == '-'
        self.writes.append((method, endpoint, json.loads(input)))
        result = subprocess.CompletedProcess(args, 0, '', '')
        if method == self.fail_method:
            return subprocess.CompletedProcess(args, 1, '', 'temporary failure')
        body = json.loads(input)
        if endpoint.endswith('/labels') and body['name'] in self.made_meanwhile:
            self.labels.append({'name': body['name'], 'color': '123456', 'description': 'a person made it'})
            return subprocess.CompletedProcess(args, 1, '', 'gh: Validation Failed (HTTP 422) already_exists')
        if endpoint.endswith('/labels'):
            self.labels.append(body)
        elif '/labels/' in endpoint:
            row = next(l for l in self.labels if l['name'] == urllib.parse.unquote(endpoint.split('/')[-1]))
            row.update(name=body['new_name'], color=body['color'], description=body['description'])
        elif endpoint.endswith('/actions/permissions/workflow'):
            self.workflow.update(body)
        elif endpoint.endswith('/actions/permissions'):
            self.permissions.update(body)
        elif method == 'POST':
            rid = max([row['id'] for row in self.rulesets] or [0]) + 1
            self.rulesets.append({'id': rid, **body})
        else:
            rid = int(endpoint.split('/')[-1])
            row = next(row for row in self.rulesets if row['id'] == rid)
            row.update(body)
        return result


class ApplyTests(unittest.TestCase):
    def test_apply_preserves_unnamed_permissions_and_check_integration_on_rerun(self):
        gh = ApplyingGh(weakened_main(matching_rulesets()),
                        permissions={'enabled': False, 'allowed_actions': 'selected', 'sha_pinning_required': True})
        argv = ['github', 'apply', '--repo', R, '--template', EXAMPLE]
        code, out, err = run(argv, gh)
        self.assertEqual((code, err), (0, []))
        self.assertTrue(out[0].startswith('plan for '))
        self.assertEqual(len(gh.writes), 2)
        payload = gh.writes[0][2]
        self.assertEqual(payload['bypass_actors'], [])
        self.assertEqual(payload['rules'][2]['parameters']['required_status_checks'],
                         [{'context': 'CI', 'integration_id': 15368}])
        self.assertEqual(gh.permissions, {'enabled': True, 'allowed_actions': 'selected', 'sha_pinning_required': True})
        self.assertEqual(run(argv, gh)[0], 0)
        self.assertEqual(len(gh.writes), 2)

    def test_apply_after_partial_write_does_not_create_the_ruleset_again(self):
        gh = ApplyingGh(matching_rulesets()[1:], permissions={'enabled': False}, fail_method='PUT')
        argv = ['github', 'apply', '--repo', R, '--template', EXAMPLE]
        code, _, err = run(argv, gh)
        self.assertEqual(code, 1)
        self.assertIn('Rerun plan', err[0])
        gh.fail_method = None
        self.assertEqual(run(argv, gh)[0], 0)
        self.assertEqual([method for method, _, _ in gh.writes], ['POST', 'PUT', 'PUT'])

    def test_conflicting_target_refuses_all_writes(self):
        old = matching_rulesets()[0]
        old['target'] = 'push'
        gh = ApplyingGh([old])
        code, _, err = run(['github', 'apply', '--repo', R, '--template', EXAMPLE], gh)
        self.assertEqual(code, 1)
        self.assertIn('target differs', err[0])
        self.assertEqual(gh.writes, [])


class Labels(unittest.TestCase):
    """The fork's label set: plan names what it creates, apply creates only that, a second run changes nothing."""
    ARGV = ['--repo', R, '--template', EXAMPLE]
    SOME = dict(drop=('fork:merge-ready', 'status:needs-owner-decision'),
                change={'prio:low': {'color': 'FFFFFF', 'description': 'later'}}, extra=('bug',))

    def test_a_repository_with_some_labels_gets_the_missing_ones_and_keeps_the_rest(self):
        code, out, _ = run(['github', 'plan', *self.ARGV], FakeGh(matching_rulesets(), labels=gh_labels(**self.SOME)))
        self.assertEqual(code, 2)
        self.assertEqual(out[1:3], [
            '1. label "status:needs-owner-decision": create (#e99695, "Waits on the owner\'s answer")',
            '2. label "fork:merge-ready": create (#0E8A16, "Merge conveyor: lenses done, merge when green (PRs)")'])
        self.assertEqual(out[3], 'left alone (not in the template): label "prio:low" (colour #FFFFFF -> #fef2c0;'
                                 ' description "later" -> "When convenient"; --update-labels changes it);'
                                 ' 1 label not in the fork\'s set')

    def test_update_labels_makes_a_differing_label_a_change(self):
        gh = FakeGh(matching_rulesets(), labels=gh_labels(change={'prio:low': {'color': 'FFFFFF'}}))
        code, out, _ = run(['github', 'plan', *self.ARGV, '--update-labels'], gh)
        self.assertEqual((code, out[1]), (2, '1. label "prio:low": colour #FFFFFF -> #fef2c0'))

    def test_apply_twice_creates_once_and_changes_no_existing_label_without_the_flag(self):
        gh = ApplyingGh(matching_rulesets(), labels=gh_labels(**self.SOME))
        argv = ['github', 'apply', *self.ARGV]
        self.assertEqual(run(argv, gh)[0], 0)
        self.assertEqual([(m, e.rsplit('/', 1)[1], b['name']) for m, e, b in gh.writes],
                         [('POST', 'labels', 'status:needs-owner-decision'), ('POST', 'labels', 'fork:merge-ready')])
        self.assertEqual(next(l for l in gh.labels if l['name'] == 'prio:low')['color'], 'FFFFFF')
        self.assertEqual(run(argv, gh)[0], 0)
        self.assertEqual(len(gh.writes), 2)

    def test_apply_with_the_flag_updates_the_differing_label(self):
        gh = ApplyingGh(matching_rulesets(), labels=gh_labels(change={'prio:low': {'color': 'FFFFFF'}}))
        self.assertEqual(run(['github', 'apply', *self.ARGV, '--update-labels'], gh)[0], 0)
        self.assertEqual([(m, e.rsplit('/', 1)[1]) for m, e, _ in gh.writes], [('PATCH', 'prio%3Alow')])
        self.assertEqual(next(l for l in gh.labels if l['name'] == 'prio:low')['color'], 'fef2c0')

    def test_a_label_made_meanwhile_is_kept_not_made_twice(self):
        gh = ApplyingGh(matching_rulesets(), labels=gh_labels(drop=('fork:merge-ready',)),
                        made_meanwhile=('fork:merge-ready',))
        code, out, err = run(['github', 'apply', *self.ARGV], gh)
        self.assertEqual((code, err), (0, []))
        self.assertIn('label "fork:merge-ready" exists already: kept', out)
        self.assertEqual([l['name'] for l in gh.labels].count('fork:merge-ready'), 1)

    def test_a_template_without_labels_reads_and_plans_none(self):
        with tempfile.TemporaryDirectory() as d:
            raw = example()
            del raw['labels']
            gh = FakeGh(matching_rulesets(), labels=[])
            code, out, _ = run(['github', 'plan', '--repo', R, '--template', template_file(d, raw)], gh)
        self.assertEqual(code, 0, out)
        self.assertNotIn(f'repos/{R}/labels?per_page=100', gh.reads)


class ProjectTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.index = project.parse_index({'version': 1, 'repository': R, 'commands': {'test': ['make', 'test']},
                                          'forkCi': {'repo': 'owner/fork', 'sha': 'a' * 40, 'tag': 'ci/v2'}})

    def test_setup_fresh_rerun_and_drift(self):
        files, conflicts = project.setup_plan(self.root, self.index)
        self.assertEqual(set(files), {project.INDEX, project.STARTER, project.PIN_WORKFLOW, project.SECRET_SCAN})
        self.assertEqual(conflicts, [])
        project.write_files(self.root, files, create=True)
        self.assertEqual(project.setup_plan(self.root, self.index), ({}, []))
        path = self.root / project.STARTER
        path.write_text('custom CI\n')
        self.assertEqual(project.setup_plan(self.root, self.index), ({}, [project.STARTER]))
        self.assertEqual(path.read_text(), 'custom CI\n')

    def test_init_names_a_policy_file_for_each_kit(self):
        def gh(*args):
            path = next(x for x in args if x.startswith('repos/'))
            if '/matching-refs/' in path:
                output = '"refs/tags/ci/v2"\n'
            elif '/ref/tags/' in path:
                output = json.dumps({'object': {'type': 'commit', 'sha': 'a' * 40}})
            else:
                output = json.dumps({'status': 'ahead'})
            return subprocess.CompletedProcess(args, 0, output, '')

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = project.main(['init', '--repo', R, '--fork', 'owner/fork', '--test-json', '["make","test"]',
                                 '--root', str(self.root)], gh=gh)
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out.getvalue())['policies'], {
            'review': '.github/review-kit.json', 'capacity': '.t3code/capacity-kinds.json',
            'models': '.t3code/model-policy.json'})

    def test_setup_writes_a_starter_policy_its_kit_reads_and_keeps_the_project_one(self):
        fork = Path(KIT).parent
        sys.path[:0] = [str(fork / 'review' / 'lib'), str(fork / 'heavy' / 'lib'), str(fork / 'model-guard' / 'lib')]
        import heavy_measure, model_guard, review_kit  # noqa: E401
        policies = {'review': 'review.json', 'capacity': 'ops/capacity.json', 'models': 'ops/models.json'}
        index = project.parse_index({**self.index, 'policies': policies})
        files, conflicts = project.setup_plan(self.root, index)
        self.assertEqual((set(files) & set(policies.values()), conflicts), (set(policies.values()), []))
        project.write_files(self.root, files, create=True)
        review_kit.parse_settings((self.root / 'review.json').read_text())
        heavy_measure.load_kinds(str(self.root / 'ops/capacity.json'))
        model_guard.parse_policy((self.root / 'ops/models.json').read_text(), 'ops/models.json')
        own = self.root / 'review.json'
        own.write_text('{"version": 1, "lens_rounds": 3}\n')
        self.assertEqual(project.setup_plan(self.root, index), ({}, []))
        self.assertEqual(own.read_text(), '{"version": 1, "lens_rounds": 3}\n')
        own.unlink()
        own.mkdir()
        with self.assertRaisesRegex(adopt.TemplateError, 'policies.review: review.json is not a file'):
            project.setup_plan(self.root, index)

    def test_policies_refuse_a_shared_path_or_a_file_adopt_writes(self):
        for policies in ({'review': 'p.json', 'capacity': 'p.json'}, {'capacity': project.INDEX},
                         {'models': project.PIN_WORKFLOW}):
            with self.subTest(policies), self.assertRaisesRegex(adopt.TemplateError, 'policies'):
                project.parse_index({**self.index, 'policies': policies})
        with self.assertRaisesRegex(adopt.TemplateError, 'policies'):
            project.parse_index({**self.index, 'workflow': '.github/workflows/ci.yml',
                                 'policies': {'review': '.github/workflows/ci.yml'}})

    def test_setup_keeps_old_workflow_and_refuses_symlink(self):
        workflow = '.github/workflows/ci.yml'
        path = self.root / workflow
        path.parent.mkdir(parents=True)
        path.write_text('existing CI\n')
        index = {**self.index, 'workflow': workflow}
        self.assertNotIn(workflow, project.setup_plan(self.root, index)[0])
        (self.root / '.t3code').symlink_to(path.parent, target_is_directory=True)
        with self.assertRaisesRegex(adopt.TemplateError, 'symbolic link'):
            project.setup_plan(self.root, index)

    def test_pin_workflow_runs_on_the_index_runner_labels(self):
        def runner(index):
            return [line.strip() for line in project.setup_plan(self.root, index)[0][project.PIN_WORKFLOW].splitlines()
                    if line.strip().startswith('runs-on:')]
        self.assertEqual(runner(self.index), ["runs-on: ['ubuntu-latest']"])
        light = project.parse_index({**self.index, 'pinRunsOn': ['self-hosted', 'light']})
        self.assertEqual(runner(light), ["runs-on: ['self-hosted', 'light']"])
        for bad in ('', [], ['light', 'light'], 'light runner', ['light', 1], "x'y", 'x\n'):
            with self.subTest(bad=bad), self.assertRaisesRegex(adopt.TemplateError, 'pinRunsOn'):
                project.parse_index({**self.index, 'pinRunsOn': bad})

    def test_pin_workflow_git_credentials_stay_in_its_step(self):
        # A self-hosted runner keeps its git config between jobs: the step's git must get GH_TOKEN from gh, skip
        # a helper the runner already has, and write nothing.
        text = project.pin_workflow(self.index['forkCi'])
        self.assertNotIn('setup-git', text)
        env = {key: value.strip("'") for key, value in
               (line.strip().split(': ', 1) for line in text.splitlines() if line.strip().startswith('GIT_CONFIG_'))}
        bin_dir, home = self.root / 'bin', self.root / 'home'
        bin_dir.mkdir()
        home.mkdir()
        gh = bin_dir / 'gh'
        gh.write_text('#!/bin/sh\n[ "$*" = "auth git-credential get" ] && printf "username=x\\npassword=%s\\n" "$GH_TOKEN"\n')
        gh.chmod(0o755)
        runner_config = home / 'runner.gitconfig'
        runner_config.write_text('[credential]\n\thelper = "!printf password=leftover\\\\n #"\n')
        before = runner_config.read_text()
        result = subprocess.run(['git', 'credential', 'fill'], input='protocol=https\nhost=github.com\n\n', text=True,
                                capture_output=True, env={**env, 'PATH': f'{bin_dir}{os.pathsep}{os.environ["PATH"]}',
                                                          'HOME': str(home), 'GIT_CONFIG_GLOBAL': str(runner_config),
                                                          'GIT_CONFIG_NOSYSTEM': '1', 'GIT_TERMINAL_PROMPT': '0',
                                                          'GH_TOKEN': 'step-token'})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('password=step-token\n', result.stdout)
        self.assertEqual((runner_config.read_text(), sorted(path.name for path in home.iterdir())),
                         (before, ['runner.gitconfig']))

    def run_pin_step(self, cases):
        # Runs the generated step's script with bash, as its `shell: bash` says, and a stand-in for the updater.
        text = project.pin_workflow(self.index['forkCi'])
        self.assertIn('        shell: bash\n        run: |\n', text)
        script = textwrap.dedent(text.rsplit('run: |\n', 1)[1])
        bin_dir, config = self.root / 'bin', self.root / 'runner.gitconfig'
        bin_dir.mkdir()
        (bin_dir / 'python3').write_text('#!/bin/sh\necho updated\n')
        (bin_dir / 'python3').chmod(0o755)
        config.write_text('[credential "https://github.com"]\n\thelper = !/usr/bin/gh auth git-credential\n')
        step = {key: value.strip("'") for key, value in
                (line.strip().split(': ', 1) for line in text.splitlines() if line.strip().startswith('GIT_CONFIG_'))}
        base = {**step, 'PATH': f'{bin_dir}{os.pathsep}{os.environ["PATH"]}', 'HOME': str(self.root),
                'GIT_CONFIG_GLOBAL': str(config), 'GIT_CONFIG_NOSYSTEM': '1', 'GH_TOKEN': 'step-token'}
        for name, change, code, output in cases:
            with self.subTest(name):
                settings = {key: value for key, value in {**base, **change}.items() if value is not None}
                result = subprocess.run(['bash', '-e', '-c', script], cwd=self.root, env=settings, text=True,
                                        capture_output=True)
                self.assertEqual(result.returncode, code, result.stderr)
                self.assertIn(output, result.stdout)
                self.assertEqual('updated' in result.stdout, code == 0)

    def test_pin_workflow_stops_when_git_ignores_its_credential_settings(self):
        # git before 2.31 does not read GIT_CONFIG_COUNT: leaving it out gives this git the same view.
        self.run_pin_step((('read', {}, 0, 'updated'), ('ignored', {'GIT_CONFIG_COUNT': None}, 1, 'git 2.31 or newer')))

    def test_pin_workflow_stops_without_its_token(self):
        # GitHub passes a missing secret as '', which gh reads as not set: it would use the runner's own login.
        self.run_pin_step((('empty', {'GH_TOKEN': ''}, 1, 'FORK_ADOPT_TOKEN'),
                           ('unset', {'GH_TOKEN': None}, 1, 'FORK_ADOPT_TOKEN')))

    def test_pin_upgrade_preserves_unrelated_pins_and_updates_blob_ids(self):
        new = {**self.index['forkCi'], 'tag': 'ci/v20', 'sha': 'b' * 40}   # the old tag is a prefix of the new one
        pin_file = self.root / project.PIN_FILE
        old_pin = self.index['forkCi']
        def schedule(pin):
            step = f'      - uses: owner/fork/fork-ci/actions/doc-check@{pin["sha"]} # {pin["tag"]}\n'
            return project.pin_workflow(pin).replace('41 5 * * 2', '45 6 * * 3') + step
        project.write_files(self.root, {project.PIN_FILE: project.file_text({**old_pin,
                            'files': {'pinned/pinned.py': 'c' * 40}}),
                            project.PIN_WORKFLOW: schedule(old_pin)})
        custom = self.root / '.github/workflows/custom.yml'
        line = f'- uses: owner/fork/fork-ci/actions/doc-check@{old_pin["sha"]} # ci/v2\n'
        unrelated = f'- uses: different/fork/fork-ci/actions/doc-check@{old_pin["sha"]} # ci/v2\n'
        moved = f'- uses: owner/fork/fork-ci/actions/lens@{new["sha"]} # ci/v20\n'   # left by a half-done run
        custom.write_text(line + unrelated + moved)

        def gh(*args):
            self.assertIn('contents/fork-ci/actions/pinned/pinned.py?ref=' + new['sha'], args[1])
            return subprocess.CompletedProcess(args, 0, json.dumps({'type': 'file', 'sha': 'd' * 40}), '')

        updates = project.upgrade_files(self.root, self.index, new, gh)
        self.assertEqual(updates[project.PIN_WORKFLOW], schedule(new))
        self.assertEqual(updates[custom.relative_to(self.root).as_posix()],
                         line.replace(old_pin['sha'], new['sha']).replace('ci/v2', 'ci/v20') + unrelated + moved)
        self.assertEqual(json.loads(updates[project.PIN_FILE])['files'], {'pinned/pinned.py': 'd' * 40})
        self.assertEqual(json.loads(pin_file.read_text())['sha'], old_pin['sha'])

    def pinned_files(self, pin):
        """Fork references at `pin` in the forms the review kit documents (a checkout-state entry on one JSON line
        beside other repositories' entries, sha and tag links, a short sha, CRLF line ends), beside text that stays."""
        sha, tag = pin['sha'], pin['tag']
        return {
            '.github/checkout-state.json': json.dumps({'checks': [
                {'uses': f'owner/fork/fork-ci/actions/checkout-state@{sha} # {tag}'},
                {'uses': f'owner/fork-other/x@{"e" * 40} # ci/v2'}, {'uses': f'xowner/fork/x@{"e" * 40}'}]}) + '\n',
            '.github/lenses/a.md': f'Since ci/v1: read https://github.com/owner/fork/blob/{sha}/fork-kit/review/'
                                   f'SKILL.md ({tag}, not ci/v20).\nNotes since ci/v2 and ci/v20 stay.\n',
            '.github/lenses/b.md': f'[kit](https://github.com/owner/fork/tree/{sha}/fork-kit)\r\n'
                                   f'[kit at **{tag}** ({sha[:8]})](https://github.com/owner/fork/blob/{sha}/x.md)\r\n',
            '.github/lenses/c.md': f'Format: https://github.com/owner/fork/blob/{tag}/fork-kit/review/COMMENTS.md\n',
        }

    def test_pin_upgrade_moves_every_pin_file_and_refuses_one_it_cannot_read(self):
        old, new = self.index['forkCi'], {**self.index['forkCi'], 'tag': 'ci/v4', 'sha': 'b' * 40}
        index = {**self.index, 'pinFiles': ['.github/checkout-state.json', '.github/lenses/*.md']}
        project.write_files(self.root, self.pinned_files(old))
        updates = project.upgrade_files(self.root, index, new, None)
        moved = self.pinned_files(new)
        self.assertEqual({name: updates[name] for name in moved}, moved)
        self.assertEqual(set(updates), {*moved, project.INDEX})
        project.write_files(self.root, moved)   # a run after a partial write moves nothing twice
        self.assertEqual(set(project.upgrade_files(self.root, index, new, None)), {project.INDEX})
        for name, text, patterns, refusal in (
                ('.github/lenses/d.md', f'owner/fork/blob/{"c" * 40}/x', None, 'different fork CI pin'),
                ('.github/lenses/d.md', 'owner/fork/blob/ci/v3/x', None, 'different fork CI pin'),
                ('.github/lenses/d.md', 'no link here', None, 'holds no owner/fork pin'),
                ('.github/lenses/d.md', b'\xff', None, 'd.md .* not UTF-8'),
                (None, None, ['docs/*.md'], 'names no file')):
            with self.subTest(refusal):
                if name:
                    (self.root / name).write_bytes(text if isinstance(text, bytes) else text.encode())
                with self.assertRaisesRegex(adopt.TemplateError, refusal):
                    project.upgrade_files(self.root, {**index, 'pinFiles': patterns or index['pinFiles']}, new, None)
                if name:
                    (self.root / name).unlink()
        for patterns in ([project.PIN_FILE], ['.github/workflows/ci.yml'], ['.github/Workflows/ci.yml'],
                         ['.GIT/config'], ['../x'], [['a']], ['a.md', 'a.md']):
            with self.subTest(patterns), self.assertRaisesRegex(adopt.TemplateError, 'pinFiles|project-relative'):
                project.parse_index({**self.index, 'pinFiles': patterns})

    def test_check_names_each_file_whose_pin_disagrees_with_the_index(self):
        old = self.index['forkCi']
        index = {**self.index, 'pinFiles': ['.github/**/*.*']}   # also matches the pin file and the workflows
        project.write_files(self.root, {project.INDEX: project.file_text(index), **self.pinned_files(old),
                                        project.PIN_WORKFLOW: project.pin_workflow(old),
                                        project.PIN_FILE: project.file_text({**old, 'files': {}})})
        check = ['check', '--root', str(self.root)]
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(project.main(check), 0, err.getvalue())
        stale = {**old, 'tag': 'ci/v1', 'sha': 'f' * 40}
        half_moved = self.pinned_files(old)['.github/lenses/b.md'].replace('(aaaaaaaa)', '(ffffffff)')
        project.write_files(self.root, {
            project.PIN_FILE: project.file_text({**stale, 'files': {}}),
            project.PIN_WORKFLOW: project.pin_workflow(stale),
            '.github/workflows/custom.yml': f'- uses: owner/fork/fork-ci/actions/doc-check@{"f" * 40} # ci/v1\n',
            '.github/lenses/b.md': half_moved, '.github/lenses/c.md': self.pinned_files(stale)['.github/lenses/c.md'],
            '.github/lenses/e.md': 'no link here\n'})
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(project.main(check), 1)
        self.assertEqual(sorted(err.getvalue().splitlines()), sorted([
            f'adopt: {project.PIN_FILE} has {"f" * 40}, the project index has {"a" * 40}',
            f'adopt: {project.PIN_FILE} has ci/v1, the project index has ci/v2',
            f'adopt: {project.PIN_WORKFLOW} has {"f" * 40}, the project index has {"a" * 40}',
            f'adopt: {project.PIN_WORKFLOW} has ci/v1, the project index has ci/v2',
            f'adopt: .github/workflows/custom.yml has {"f" * 40}, the project index has {"a" * 40}',
            'adopt: .github/workflows/custom.yml has ci/v1, the project index has ci/v2',
            f'adopt: .github/lenses/b.md has ffffffff, the project index has {"a" * 40}',
            'adopt: .github/lenses/c.md has ci/v1, the project index has ci/v2',
            f'adopt: .github/lenses/e.md has no owner/fork pin, the project index has {"a" * 40}']))
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(project.main([*check, '--template', str(self.root / project.INDEX)]), 0)

    def test_check_names_a_pin_file_that_pin_would_refuse(self):
        old = self.index['forkCi']
        project.write_files(self.root, {project.INDEX: project.file_text(self.index)})
        for cfg, said in (({}, 'no repo'), ([], 'no JSON object'), ({**old, 'repo': 'other/fork'}, 'other/fork'),
                          ({**old, 'sha': ['a']}, 'sha ["a"]')):
            with self.subTest(cfg):
                project.write_files(self.root, {project.PIN_FILE: project.file_text(cfg)})
                with contextlib.redirect_stderr(io.StringIO()) as err:
                    self.assertEqual(project.main(['check', '--root', str(self.root)]), 1)
                self.assertIn(f'{project.PIN_FILE} has {said}', err.getvalue())

    def test_check_leaves_the_runtime_checkout_alone_while_the_pin_is_not_scheduled(self):
        index = {**self.index, 'forkCi': {**self.index['forkCi'], 'scheduled': False}}
        stale = {**self.index['forkCi'], 'tag': 'ci/v1', 'sha': 'f' * 40}
        project.write_files(self.root, {project.INDEX: project.file_text(index),
                                        project.PIN_WORKFLOW: project.pin_workflow(stale)})
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(project.main(['check', '--root', str(self.root)]), 0, err.getvalue())

    def test_app_check_distinguishes_wrong_token_from_missing_installation(self):
        index = {**self.index, 'apps': ['build-app']}
        requests = []

        def request(method, path, *, headers):
            self.assertEqual(method, 'GET')
            self.assertEqual(headers['Authorization'], 'Bearer test.jwt.signature')
            requests.append(path)

        app = io.StringIO('{"slug":"build-app"}')
        app.status = 200
        installation = io.StringIO('')
        installation.status = 404
        with patch.dict(os.environ, {'GH_TOKEN': 'test.jwt.signature'}), \
                patch.object(project, 'HTTPSConnection') as connect, contextlib.redirect_stdout(io.StringIO()) as out:
            connect.return_value.request.side_effect = request
            connect.return_value.getresponse.side_effect = [app, installation]
            self.assertEqual(project.apps(index, 'build-app'), 2)
            connect.assert_called_with('api.github.com', timeout=20)
        self.assertIn('https://github.com/apps/build-app/installations/new', out.getvalue())
        self.assertEqual(requests, ['/app', f'/repos/{R}/installation'])
        with patch.object(project, 'app_api', return_value={'slug': 'other'}):
            with self.assertRaisesRegex(adopt.ReadError, 'not the JWT'):
                project.apps(index, 'build-app')

    def test_interrupted_local_pin_retries_the_same_release(self):
        project.git(self.root, 'init')
        old = self.index['forkCi']
        new = {**old, 'tag': 'ci/v4', 'sha': 'b' * 40}
        legacy = {**old, 'files': {}}
        project.write_files(self.root, {
            project.INDEX: project.file_text(self.index),
            project.PIN_WORKFLOW: project.pin_workflow(old),
            project.PIN_FILE: project.file_text(legacy),
        })
        write = project.write_files

        def interrupted(root, files, **kwargs):
            if project.INDEX in files:
                self.assertEqual(list(files)[-1], project.INDEX)
                write(root, {name: value for name, value in files.items() if name != project.INDEX})
                raise OSError('interrupted before updating the index')
            write(root, files, **kwargs)

        with patch.object(project, 'find_upgrade', return_value=(new, 2)) as find, \
                patch.object(project, 'verified_release', return_value=new['sha']), \
                contextlib.redirect_stdout(io.StringIO()):
            with patch.object(project, 'write_files', side_effect=interrupted):
                with self.assertRaisesRegex(OSError, 'interrupted'):
                    project.local_pin_update(self.root, None)
            self.assertEqual(project.load_json(self.root / project.INDEX)['forkCi'], old)
            self.assertEqual(project.local_pin_update(self.root, None), 0)
            find.assert_called_once()
        self.assertEqual(project.load_json(self.root / project.INDEX)['forkCi'], new)
        self.assertEqual(project.load_json(self.root / project.PIN_FILE)['tag'], new['tag'])
        self.assertEqual((self.root / project.PIN_WORKFLOW).read_text(), project.pin_workflow(new))
        self.assertFalse((self.root / '.git/fork-adopt-pin.json').exists())

    def test_verify_app_flag_cannot_start_a_pin_write(self):
        with patch.object(project, 'local_pin_update') as write, contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(project.main(['pin', '--write', '--verify-app', 'build-app']), 1)
            write.assert_not_called()

    def test_generated_github_template_reads_check_and_secret_requirements_from_index(self):
        index = project.parse_index({**self.index, 'workflow': '.github/workflows/ci.yml',
                                     'requiredChecks': ['Integration', 'Build']})
        template = adopt.parse_template(project.github_template(index))
        params = template['rulesets'][0]['rules'][2]['parameters']
        # The secret scan's check is required too, so a pull request with a finding cannot merge; not when declined.
        self.assertEqual(params['required_status_checks'],
                         [{'context': 'Integration'}, {'context': 'Build'}, {'context': 'Secret scan'}])
        self.assertEqual([secret['name'] for secret in template['secrets']], ['FORK_ADOPT_TOKEN'])
        self.assertIs(template['labels'], True)
        declined = adopt.parse_template(project.github_template({**index, 'secretScan': False}))
        self.assertEqual(declined['rulesets'][0]['rules'][2]['parameters']['required_status_checks'],
                         [{'context': 'Integration'}, {'context': 'Build'}])

    def plan(self, index, command='plan', gh=None):
        path = self.root / 'index.json'
        path.write_text(project.file_text(index))
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = project.main([command, '--root', str(self.root), '--template', str(path)], gh=gh or FakeGh())
        return code, out.getvalue() + err.getvalue()

    def test_the_secret_scan_is_offered_pinned_to_the_index_release_and_can_be_declined(self):
        text = project.setup_plan(self.root, self.index)[0][project.SECRET_SCAN]
        self.assertIn(f'- uses: owner/fork/{project.SECRET_SCAN_ACTION}@{"a" * 40} # ci/v2\n', text)
        self.assertIn('fetch-depth: 0', text)
        # Every push, to any branch or tag (only a deletion is skipped), and the checkout keeps no token.
        self.assertIn('  push:\n  schedule:', text)
        self.assertIn('    if: ${{ !github.event.deleted }}\n', text)
        self.assertNotIn('default_branch', text)
        self.assertIn('          persist-credentials: false\n', text)
        index = project.parse_index({**self.index, 'secretScan': False})
        self.assertNotIn(project.SECRET_SCAN, project.setup_plan(self.root, index)[0])

    def test_plan_says_replace_local_copy_until_the_local_gitleaks_job_is_gone(self):
        ci = self.root / '.github/workflows/ci.yml'
        ci.parent.mkdir(parents=True)
        ci.write_text('jobs:\n  secrets:\n    steps:\n      - run: ./gitleaks git --redact\n')
        project.write_files(self.root, project.setup_plan(self.root, self.index)[0], create=True)
        code, out = self.plan(self.index)
        self.assertEqual(code, 2)
        self.assertIn('replace local copy: .github/workflows/ci.yml runs gitleaks itself', out)
        self.assertNotIn('secretScan', out)   # never pointed at turning the generated scan off
        self.assertNotIn(project.SECRET_SCAN + ' runs', out)   # the generated scan is no local copy
        self.assertEqual(project.local_secret_scans(self.root, {**self.index, 'secretScan': False}), [])
        # A gitleaks action is a local copy; a mention in a comment, a .gitleaks.toml lint or a name is not.
        ci.write_text('jobs:\n  s:\n    steps:\n'
                      '      - uses: gitleaks/gitleaks-action@ff98106e4c7b2bc287b24eaf42907196329070c7\n')
        self.assertEqual(project.local_secret_scans(self.root, self.index), ['.github/workflows/ci.yml'])
        ci.write_text('# gitleaks git runs in fork-secret-scan.yml now\njobs:\n  s:\n    steps:\n'
                      '      - run: taplo check .gitleaks.toml  # gitleaks detect is gone\n'
                      '      - name: gitleaks settings\n        run: echo ok\n')
        self.assertEqual(self.plan(self.index), (0, ''))
        # Only what a step runs is read: a step or job title naming a gitleaks command is no local copy; the same
        # command in a multi-line run: block is.
        ci.write_text('jobs:\n  s:\n    name: gitleaks detect (moved)\n    steps:\n'
                      '      - name: gitleaks detect --redact\n        run: echo ok\n')
        self.assertEqual(self.plan(self.index), (0, ''))
        ci.write_text('jobs:\n  s:\n    steps:\n      - name: scan\n        run: |\n          set -e\n'
                      '          ./gitleaks detect --redact\n')
        self.assertEqual(project.local_secret_scans(self.root, self.index), ['.github/workflows/ci.yml'])

    def test_apply_refuses_a_pin_without_the_secret_scan_action_and_writes_nothing(self):
        def gh(*args):
            path = next(x for x in args if x.startswith('repos/'))
            if '/git/ref/tags/' in path:
                return subprocess.CompletedProcess(args, 0, json.dumps({'object': {'type': 'commit', 'sha': 'a' * 40}}), '')
            if '/compare/' in path:
                return subprocess.CompletedProcess(args, 0, json.dumps({'status': 'ahead'}), '')
            return subprocess.CompletedProcess(args, 1, '', 'gh: Not Found (HTTP 404)')
        code, out = self.plan(self.index, 'apply', gh)
        self.assertEqual(code, 1)
        self.assertIn(f'ci/v2 has no {project.SECRET_SCAN_ACTION}', out)
        self.assertIn('Update the pin first: project pin --write', out)
        self.assertNotIn('false', out)   # turning the scan off is no way past an old pin
        self.assertFalse((self.root / project.SECRET_SCAN).exists())

    def test_an_old_pin_with_secret_scan_in_the_index_is_refused_and_a_pin_update_still_moves_it(self):
        # A release without the action refuses the key (its parse_index), and the scheduled pin update runs that
        # release's project.py: with the key in the index it could never move the pin. So plan and apply refuse the
        # key on such a pin, whatever its value, and point only at a pin update.
        def gh(*args, has_action):
            path = next(x for x in args if x.startswith('repos/'))
            if has_action and '/contents/fork-ci/actions/secret-scan/action.yml' in path:
                return subprocess.CompletedProcess(args, 0, json.dumps({'type': 'file'}), '')
            return subprocess.CompletedProcess(args, 1, '', 'gh: Not Found (HTTP 404)')
        index = {**self.index, 'secretScan': False}
        for command in ('plan', 'apply'):
            code, out = self.plan(index, command, lambda *a: gh(*a, has_action=False))
            self.assertEqual(code, 1, out)
            self.assertIn('does not know the secretScan key. Update the pin first: project pin --write', out)
            self.assertNotIn('set secretScan', out)
            # Offline or not signed in: the read error itself, first, never the old-pin advice.
            offline = subprocess.CompletedProcess([], 1, '', 'error connecting to api.github.com')
            code, out = self.plan(index, command, lambda *a: offline)
            self.assertEqual(code, 1, out)
            self.assertTrue(out.startswith('adopt: cannot check the pin ci/v2 for fork-ci/actions/secret-scan'
                                           ' (read from GitHub whenever the index names secretScan): error connecting'),
                            out)
            self.assertNotIn('Update the pin first', out)
        # The old release's own check, reproduced: its parse_index has no secretScan, and refuses the key.
        old_keys = tuple(k for k in project.INDEX_KEYS if k != 'secretScan')
        with patch.object(project, 'INDEX_KEYS', old_keys):
            with self.assertRaisesRegex(adopt.TemplateError, "unknown key 'secretScan'"):
                project.parse_index(dict(index))
            # A pin update from this release on keeps a key it does not know, so it moves the pin past it.
            project.git(self.root, 'init')
            project.write_files(self.root, {project.INDEX: project.file_text({**index, 'futureKey': [1]})})
            new = {**self.index['forkCi'], 'tag': 'ci/v4', 'sha': 'b' * 40}
            with patch.object(project, 'find_upgrade', return_value=(new, 2)), \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(project.local_pin_update(self.root, None), 0)
        moved = project.load_json(self.root / project.INDEX)
        self.assertEqual((moved['forkCi'], moved['secretScan'], moved['futureKey']), (new, False, [1]))
        del moved['futureKey']   # plan checks every key
        self.assertEqual(self.plan(moved, 'plan', lambda *a: gh(*a, has_action=True))[0], 2)   # files to create

    def test_a_pin_update_moves_the_secret_scan_pin_too(self):
        project.write_files(self.root, {project.SECRET_SCAN: project.secret_scan_workflow(self.index['forkCi'])})
        new = {**self.index['forkCi'], 'tag': 'ci/v4', 'sha': 'b' * 40}
        updates = project.upgrade_files(self.root, self.index, new, None)
        self.assertEqual(updates[project.SECRET_SCAN], project.secret_scan_workflow(new))

    def test_pin_pr_recovers_after_push_without_creating_a_second_branch(self):
        files = {project.INDEX: 'planned index\n'}
        git_calls = []
        gh_calls = []

        def git(_root, *args):
            git_calls.append(args)
            outputs = {
                ('remote', 'get-url', 'origin'): f'https://github.com/{R}\n',
                ('rev-parse', 'HEAD'): 'base\n', ('rev-parse', 'FETCH_HEAD'): 'base\n',
                ('rev-parse', '--is-shallow-repository'): 'true\n',
                ('ls-remote', '--heads', 'origin', 'refs/heads/fork-ci/pin-v4'): 'branch\n',
                ('diff', '--name-only', 'FETCH_HEAD^', 'FETCH_HEAD'): project.INDEX + '\n',
                ('show', f'FETCH_HEAD:{project.INDEX}'): files[project.INDEX],
            }
            return subprocess.CompletedProcess(args, 0, outputs.get(args, ''), '')

        def gh(*args):
            gh_calls.append(args)
            if args[:2] == ('api', f'repos/{R}'):
                output = '{"default_branch":"main"}'
            elif args[:2] == ('pr', 'list'):
                output = '[{"url":"https://github.com/other/project/pull/1","isCrossRepository":true}]'
            else:
                self.assertEqual(args[:2], ('pr', 'create'))
                output = f'https://github.com/{R}/pull/2'
            return subprocess.CompletedProcess(args, 0, output, '')

        with patch.object(project, 'git', git), contextlib.redirect_stdout(io.StringIO()) as out:
            project.open_pin_pr(self.root, self.index, 'ci/v4', files, gh)
        self.assertIn(f'https://github.com/{R}/pull/2', out.getvalue())
        self.assertNotIn('push', [args[0] for args in git_calls])
        self.assertIn(('fetch', '--unshallow', '--no-tags', 'origin', 'refs/heads/main',
                       'refs/heads/fork-ci/pin-v4'), git_calls)
        self.assertEqual(gh_calls[-1][:2], ('pr', 'create'))

    def test_verified_upgrade_skips_unprotected_tag(self):
        old, good, stray = 'a' * 40, 'b' * 40, 'c' * 40

        def gh(*args):
            path = next(x for x in args if x.startswith('repos/'))
            if '/matching-refs/' in path:
                output = '"refs/tags/ci/v2"\n"refs/tags/ci/v4"\n"refs/tags/ci/v99"\n'
            elif '/ref/tags/' in path:
                sha = {'v2': old, 'v4': good, 'v99': stray}[path.split('/')[-1]]
                output = json.dumps({'object': {'type': 'commit', 'sha': sha}})
            else:
                output = json.dumps({'status': 'diverged' if stray in path else 'ahead'})
            return subprocess.CompletedProcess(args, 0, output, '')

        latest, versions = project.find_upgrade(gh, self.index['forkCi'])
        self.assertEqual((latest['tag'], latest['sha'], versions), ('ci/v4', good, 2))



class PinRelease(unittest.TestCase):
    """What a machine-side timer needs to move every project's pin on each release: a hold with an end date, extra
    JSON pin files (pinConfigs), workflow lines that hold the sha outside a `uses:` step, labels on the pin PR and one
    JSON line to read the result from. The fake fork has ci/v2 (the index's pin) and ci/v4."""
    OLD = {'repo': 'owner/fork', 'tag': 'ci/v2', 'sha': 'a' * 40}
    NEW = {'repo': 'owner/fork', 'tag': 'ci/v4', 'sha': 'b' * 40}
    HOLD = {'until': '2026-12-31', 'why': 'waiting for the merge queue rework'}
    CONVEYOR = '.github/fork-ci-conveyor.json'

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.index = {'version': 1, 'repository': R, 'workflow': '.github/workflows/ci.yml', 'forkCi': dict(self.OLD)}
        self.calls = []
        self.prs = []

    def gh(self, *args):
        self.calls.append(args)
        out = ''
        if args[0] == 'api':
            path = next(x for x in args if x.startswith('repos/'))
            if '/matching-refs/' in path:
                out = '"refs/tags/ci/v2"\n"refs/tags/ci/v4"\n'
            elif '/git/ref/tags/' in path:
                sha = {'ci/v2': self.OLD['sha'], 'ci/v4': self.NEW['sha']}[path.split('/git/ref/tags/')[1]]
                out = json.dumps({'object': {'type': 'commit', 'sha': sha}})
            elif '/compare/' in path:
                out = json.dumps({'status': 'ahead'})
            elif '/contents/' in path:
                out = json.dumps({'type': 'file', 'sha': 'd' * 40})
            else:
                self.assertEqual(path, f'repos/{R}')
                out = json.dumps({'default_branch': 'main'})
        elif args[:2] == ('pr', 'list'):
            out = json.dumps(self.prs)
        elif args[:2] == ('pr', 'create'):
            out = f'https://github.com/{R}/pull/7\n'
        else:
            self.assertEqual(args[:2], ('pr', 'edit'))
        return subprocess.CompletedProcess(args, 0, out, '')

    def write_index(self, **fork_ci):
        index = {**self.index, 'forkCi': {**self.index['forkCi'], **fork_ci}}
        project.write_files(self.root, {project.INDEX: project.file_text(index)})
        return index

    def main(self, *argv, today='2026-12-18'):
        out, err = io.StringIO(), io.StringIO()
        with patch.object(project, 'today', return_value=project.date.fromisoformat(today)), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = project.main([*argv, '--root', str(self.root)], gh=self.gh)
        return code, out.getvalue() + err.getvalue()

    def pin_json(self, *argv, **kwargs):
        code, out = self.main('pin', '--json', *argv, **kwargs)
        return code, json.loads(out.splitlines()[-1]), out

    def fake_git(self):
        def git(_root, *args):
            outputs = {('remote', 'get-url', 'origin'): f'https://github.com/{R}\n',
                       ('rev-parse', 'HEAD'): 'base\n', ('rev-parse', 'FETCH_HEAD'): 'base\n'}
            return subprocess.CompletedProcess(args, 0, outputs.get(args, ''), '')
        return patch.object(project, 'git', git)

    def test_the_index_refuses_a_hold_without_an_end_date_and_malformed_new_keys(self):
        index = project.parse_index({**self.index, 'pinConfigs': [self.CONVEYOR],
                                     'forkCi': {**self.OLD, 'hold': self.HOLD, 'bumpLabels': ['fast-lane']}})
        self.assertEqual(index['forkCi']['hold'], self.HOLD)
        for hold, refusal in (({'why': 'later'}, 'needs until'),
                              ({'until': '2027-02-30', 'why': 'x'}, 'must be a date'),
                              ({'until': '27-01-01', 'why': 'x'}, 'must be a date'),
                              ({'until': 20270101, 'why': 'x'}, 'must be a date'),
                              ({'until': '2027-01-01', 'why': ' '}, 'why'),
                              ({'until': '2027-01-01'}, "missing 'why'"),
                              ({'until': '2027-01-01', 'why': 'x', 'by': 'me'}, "unknown key 'by'"),
                              ('2027-01-01', 'must be an object')):
            with self.subTest(hold), self.assertRaisesRegex(adopt.TemplateError, refusal):
                project.parse_index({**self.index, 'forkCi': {**self.OLD, 'hold': hold}})
        for labels in ('fast-lane', [''], ['a', 'a'], ['a' * 51], ['a\n']):
            with self.subTest(labels), self.assertRaisesRegex(adopt.TemplateError, 'bumpLabels'):
                project.parse_index({**self.index, 'forkCi': {**self.OLD, 'bumpLabels': labels}})
        for configs in ([project.INDEX], [project.PIN_FILE], ['.github/Workflows/x.json'], ['a.json', 'a.json'],
                        ['../a.json'], 'a.json'):
            with self.subTest(configs), self.assertRaisesRegex(adopt.TemplateError, 'pinConfigs|project-relative'):
                project.parse_index({**self.index, 'pinConfigs': configs})
        with self.assertRaisesRegex(adopt.TemplateError, 'pinFiles'):   # one file, one rule
            project.parse_index({**self.index, 'pinConfigs': [self.CONVEYOR], 'pinFiles': [self.CONVEYOR]})
        own = {'lint': [['npm', 'run', 'lint'], ['npx', 'tsc', '--noEmit']], 'test': []}   # fork-precheck's commands
        self.assertEqual(project.parse_index({**self.index, 'precheck': own})['precheck'], own)
        for bad in ([], {'fmt': []}, {'lint': ['npm']}, {'lint': [[]]}, {'test': [['']]}, {'test': [[1]]}):
            with self.subTest(bad), self.assertRaisesRegex(adopt.TemplateError, 'precheck'):
                project.parse_index({**self.index, 'precheck': bad})

    def test_a_hold_keeps_the_pin_through_its_end_date_then_the_update_keeps_the_hold(self):
        project.git(self.root, 'init')
        self.write_index(hold=self.HOLD)
        before = (self.root / project.INDEX).read_text()
        code, result, out = self.pin_json(today='2026-12-31')
        self.assertEqual((code, result), (0, {'status': 'held', 'from': 'ci/v2', 'to': None, 'pr': None,
                                              'hold': self.HOLD}))
        self.assertIn('held until 2026-12-31: waiting for the merge queue rework', out)
        self.assertEqual(self.main('pin', '--write', today='2026-12-31')[0], 0)
        # Nothing read from GitHub, nothing changed.
        self.assertEqual(((self.root / project.INDEX).read_text(), self.calls), (before, []))
        code, result, out = self.pin_json(today='2027-01-01')
        self.assertEqual((code, result['status'], result['to']), (2, 'planned', 'ci/v4'))
        self.assertIn('ran out', out)
        self.assertEqual(self.main('pin', '--write', today='2027-01-01')[0], 0)
        self.assertEqual(project.load_json(self.root / project.INDEX)['forkCi'], {**self.NEW, 'hold': self.HOLD})
        code, result, out = self.pin_json(today='2027-01-01')   # a run after the update: current, hold still there
        self.assertEqual((code, result), (0, {'status': 'current', 'from': 'ci/v4', 'to': 'ci/v4', 'pr': None,
                                              'hold': self.HOLD}))
        self.assertIn('Current: ci/v4', out)

    def test_an_interrupted_write_waits_out_a_hold_added_meanwhile_then_finishes_the_same_release(self):
        project.git(self.root, 'init')
        self.write_index()
        project.write_files(self.root, {project.PIN_FILE: project.file_text({**self.OLD, 'files': {}})})
        write = project.write_files

        def interrupted(root, files, **kwargs):
            if project.INDEX in files:
                write(root, {name: value for name, value in files.items() if name != project.INDEX})
                raise OSError('interrupted before updating the index')
            write(root, files, **kwargs)
        with patch.object(project, 'write_files', side_effect=interrupted):
            self.assertEqual(self.main('pin', '--write')[0], 1)
        state = self.root / '.git/fork-adopt-pin.json'
        self.assertTrue(state.exists())
        self.write_index(hold=self.HOLD)
        code, out = self.main('pin', '--write', today='2026-12-31')
        self.assertEqual(code, 0, out)
        self.assertIn('held until', out)
        self.assertTrue(state.exists())   # kept for the run after the hold
        self.assertEqual(project.load_json(self.root / project.INDEX)['forkCi']['tag'], 'ci/v2')
        self.calls.clear()
        self.assertEqual(self.main('pin', '--write', today='2027-01-01')[0], 0)
        self.assertNotIn('matching-refs', ' '.join(map(str, self.calls)))   # the pending release, not a new lookup
        self.assertEqual(project.load_json(self.root / project.INDEX)['forkCi'], {**self.NEW, 'hold': self.HOLD})
        self.assertFalse(state.exists())

    def test_pin_configs_move_like_the_pin_file_and_a_missing_one_is_named(self):
        index = project.parse_index({**self.index, 'pinConfigs': [self.CONVEYOR]})
        for name in (project.PIN_FILE, self.CONVEYOR):
            project.write_files(self.root, {name: project.file_text({**self.OLD,
                                                                      'files': {'pr-queue/config.py': 'c' * 40}})})
        updates = project.upgrade_files(self.root, index, self.NEW, self.gh)
        for name in (project.PIN_FILE, self.CONVEYOR):
            self.assertEqual(json.loads(updates[name]), {**self.NEW, 'files': {'pr-queue/config.py': 'd' * 40}})
        self.assertIn(f'contents/fork-ci/actions/pr-queue/config.py?ref={"b" * 40}', ' '.join(map(str, self.calls)))
        project.write_files(self.root, updates)   # a run after a partial write moves nothing twice
        self.assertEqual(set(project.upgrade_files(self.root, index, self.NEW, self.gh)), {project.INDEX})
        self.assertEqual(self.main('check')[0], 0)
        stale = {**self.OLD, 'tag': 'ci/v1', 'sha': 'f' * 40}
        project.write_files(self.root, {self.CONVEYOR: project.file_text({**stale, 'files': {}})})
        code, out = self.main('check')
        self.assertEqual(code, 1)
        self.assertIn(f'{self.CONVEYOR} has ci/v1, the project index has ci/v4', out)
        with self.assertRaisesRegex(adopt.TemplateError, f'{self.CONVEYOR} disagrees'):
            project.upgrade_files(self.root, {**index, 'forkCi': self.NEW}, {**self.NEW, 'tag': 'ci/v5'}, self.gh)
        (self.root / self.CONVEYOR).unlink()
        code, out = self.main('check')
        self.assertEqual(code, 1)
        self.assertIn(f'pinConfigs: {self.CONVEYOR} does not exist', out)
        with self.assertRaisesRegex(adopt.TemplateError, f'pinConfigs: {self.CONVEYOR} does not exist'):
            project.upgrade_files(self.root, index, self.NEW, self.gh)

    def test_a_workflow_line_moves_with_its_tag_comment_and_check_names_a_stale_one(self):
        old, new = self.OLD['sha'], self.NEW['sha']
        name = '.github/workflows/mutation.yml'
        text = (f'      KIT_TREE: "{old}:fork-kit/schedule-kick"   # ci/v2 on the fork\'s ci-release\n'
                f'      OTHER: "{old}"   # ci/v20 is another release\n'   # the old sha beside another tag: left
                f'      PLAIN: "{old}"\n'                                 # no tag comment: left
                f'      - uses: owner/fork/fork-ci/actions/nightly-lock@{old} # ci/v2\n')
        project.write_files(self.root, {name: text})
        moved = (f'      KIT_TREE: "{new}:fork-kit/schedule-kick"   # ci/v4 on the fork\'s ci-release\n'
                 f'      OTHER: "{old}"   # ci/v20 is another release\n      PLAIN: "{old}"\n'
                 f'      - uses: owner/fork/fork-ci/actions/nightly-lock@{new} # ci/v4\n')
        self.assertEqual(project.upgrade_files(self.root, self.index, self.NEW, None)[name], moved)
        project.write_files(self.root, {name: moved})   # a rerun after a partial write leaves the file as it is
        self.assertNotIn(name, project.upgrade_files(self.root, self.index, self.NEW, None))
        self.write_index(**self.NEW)
        code, out = self.main('check')
        self.assertEqual(code, 1)
        self.assertEqual(sorted(out.splitlines()), sorted([
            f'adopt: {name} has {old}, the project index has {new}',
            f'adopt: {name} has ci/v20, the project index has ci/v4']))

    def test_open_pr_labels_a_new_pr_and_adds_only_missing_labels_to_one_a_run_before_opened(self):
        index = project.parse_index({**self.index, 'forkCi': {**self.OLD, 'bumpLabels': ['fast-lane', 'fork-ci']}})
        files = {project.INDEX: 'planned index\n'}
        with self.fake_git(), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(project.open_pin_pr(self.root, index, 'ci/v4', files, self.gh),
                             ('opened', f'https://github.com/{R}/pull/7'))
            create = self.calls[-1]
            self.assertEqual(create[:2], ('pr', 'create'))
            self.assertEqual(create[-4:], ('--label', 'fast-lane', '--label', 'fork-ci'))
            url = f'https://github.com/{R}/pull/7'
            self.prs = [{'url': url, 'isCrossRepository': False, 'labels': [{'name': 'fast-lane'}]}]
            self.calls.clear()
            self.assertEqual(project.open_pin_pr(self.root, index, 'ci/v4', files, self.gh), ('exists', url))
            self.assertEqual(self.calls[-1], ('pr', 'edit', url, '--repo', R, '--add-label', 'fork-ci'))
            self.prs[0]['labels'].append({'name': 'fork-ci'})
            self.calls.clear()
            self.assertEqual(project.open_pin_pr(self.root, index, 'ci/v4', files, self.gh), ('exists', url))
            self.assertNotIn('edit', [args[1] for args in self.calls if args[0] == 'pr'])

    def test_open_pr_reports_json_and_runs_for_the_owning_service_when_not_scheduled(self):
        self.write_index(**self.NEW)   # an old index: none of the new keys
        code, result, out = self.pin_json('--open-pr')
        self.assertEqual((code, result), (0, {'status': 'current', 'from': 'ci/v4', 'to': 'ci/v4', 'pr': None,
                                              'hold': None}))
        self.assertIn('Current: ci/v4', out)
        self.write_index(scheduled=False)
        self.assertEqual(self.pin_json('--open-pr')[1]['status'], 'disabled')
        with self.fake_git():
            code, result, _ = self.pin_json('--open-pr', '--service')
        self.assertEqual((code, result), (0, {'status': 'opened', 'from': 'ci/v2', 'to': 'ci/v4',
                                              'pr': f'https://github.com/{R}/pull/7', 'hold': None}))
        self.assertEqual(self.main('pin', '--write', '--json')[0], 1)   # --json is for plan and --open-pr


if __name__ == '__main__':
    unittest.main()
