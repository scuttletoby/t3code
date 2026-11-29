"""adopt.py github: the template check (every refusal), `show` and `plan` against a fake `gh api` that holds one
repository's rulesets, Actions settings and secret names and fails on any write, and the state question: plan writes
nothing, a repository that matches has nothing to change (GitHub's added fields are not differences), show's output
with each "why" filled in plans to nothing, a refused read stops the run with nothing guessed.

  python3 -I -B fork-kit/adopt/tests/adopt.test.py
"""
import copy, json, os, subprocess, sys, tempfile, unittest

sys.dont_write_bytecode = True   # the CI runner has no -B; keep the kit folder free of __pycache__

KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, KIT)
import adopt  # noqa: E402

EXAMPLE = os.path.join(KIT, 'github.example.json')
R = 'owner/repo'


def gh_ruleset(rid, name, target, include, rules, enforcement='active', exclude=(), bypass=None):
    """A ruleset as GitHub returns it: with the fields GitHub adds and every rule parameter filled in."""
    out = {'id': rid, 'name': name, 'target': target, 'source_type': 'Repository', 'source': R,
           'enforcement': enforcement, 'node_id': f'RRS_{rid}', 'created_at': '2026-11-01T00:00:00Z',
           'current_user_can_bypass': 'never', '_links': {'self': {'href': f'https://api.github.com/x/{rid}'}},
           'conditions': {'ref_name': {'include': list(include), 'exclude': list(exclude)}}, 'rules': rules}
    if bypass is not None:
        out['bypass_actors'] = bypass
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

    def __init__(self, rulesets=(), permissions=None, workflow=None, secrets=(), refuse=None):
        self.rulesets = copy.deepcopy(list(rulesets))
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
        raise AssertionError(f'unexpected read {args}')


def run(argv, gh=None):
    out, err = [], []
    code = adopt.cli(argv, gh=gh or FakeGh(), out=out.append, err=err.append)
    return code, out, err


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

    def test_an_empty_template_is_allowed(self):
        self.assertEqual(adopt.parse_template({}), {'rulesets': [], 'actions': {}, 'secrets': []})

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
        self.refused({'rulesets': {}}, '"rulesets" must be a list')
        self.refused(ruleset(source='x'), "unknown key 'source'")
        self.refused(ruleset(rules=None), "missing 'rules'")
        self.refused(ruleset(name=' '), '"name" must be a non-empty string')
        self.refused(ruleset(target='push'), '"target" must be one of branch, tag')
        self.refused(ruleset(enforcement='on'), '"enforcement" must be one of')
        self.refused(ruleset(conditions={'ref_name': {'include': []}}), 'must name at least one')
        self.refused(ruleset(conditions={'ref_name': {'include': ['x'], 'exclude': 'y'}}), 'list of non-empty strings')
        self.refused(ruleset(conditions={'repository_name': {}}), "unknown key 'repository_name'")
        self.refused(ruleset(rules=[]), '"rules" must be a non-empty list')
        self.refused(ruleset(rules=[{'type': 'deletion'}, {'type': 'deletion'}]), 'rule deletion is named twice')
        self.refused(ruleset(rules=[{'type': 'deletion', 'parameters': []}]), '"parameters" must be an object')
        self.refused(ruleset(rules=[{'type': 'deletion', 'params': {}}]), "unknown key 'params'")
        self.refused(ruleset(bypass_actors={}), '"bypass_actors" must be a list of objects')
        self.refused({'rulesets': [good, good]}, 'ruleset "main needs CI" is named twice')
        self.refused({'actions': {'enabled': 1}}, 'actions.enabled: must be one of true, false')
        self.refused({'actions': {'default_workflow_permissions': 'admin'}}, 'must be one of "read", "write"')
        self.refused({'actions': {'fork_pr_approval': 'all'}}, "unknown key 'fork_pr_approval'")
        self.refused({'secrets': [{'name': 'A-B', 'why': 'x'}]}, "name 'A-B' is not a secret name")
        self.refused({'secrets': [{'name': 'TOKEN', 'why': ' '}]}, 'secret TOKEN: "why" is empty')
        self.refused({'secrets': [{'name': 'TOKEN'}]}, "missing 'why'")
        self.refused({'secrets': [{'name': 'TOKEN', 'why': 'a'}, {'name': 'token', 'why': 'b'}]}, 'named twice')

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
            f'repos/{R}/actions/permissions/workflow', f'repos/{R}/actions/secrets?per_page=100']))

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

    def test_bypass_actors_count_only_when_the_template_names_them(self):
        rulesets = matching_rulesets()
        rulesets[1]['bypass_actors'] = [{'actor_id': 5, 'actor_type': 'RepositoryRole', 'bypass_mode': 'always'}]
        state = {'rulesets': [adopt._repo_ruleset(r) for r in rulesets], 'actions': {}, 'secrets': []}
        raw = example()
        raw['actions'] = {}
        self.assertEqual(adopt.plan(adopt.parse_template(raw), state), ([], []))
        raw['rulesets'][0]['bypass_actors'] = []
        changes, _ = adopt.plan(adopt.parse_template(raw), state)
        self.assertEqual(changes, ['ruleset "main needs CI": bypass_actors '
                                   '[{"actor_id":5,"actor_type":"RepositoryRole","bypass_mode":"always"}] -> []'])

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


if __name__ == '__main__':
    unittest.main()
