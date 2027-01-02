"""labels.py: the general set and a project's labels section (every refusal), `sync` and `relabel` against a fake
`gh api` that holds a repository's labels and open issues and records every write, and the state question for both:
a second run changes nothing, a run stopped half-way is finished by the next, an existing label with another colour
is updated and never duplicated, an empty repository gets the full set.

  python3 -I -B fork-kit/labels/tests/labels.test.py
"""
import copy, json, os, subprocess, sys, tempfile, unittest, urllib.parse

sys.dont_write_bytecode = True   # the CI runner has no -B; keep the kit folder free of __pycache__

KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REPO = os.path.dirname(os.path.dirname(KIT))
sys.path.insert(0, KIT)
sys.path.insert(0, os.path.join(REPO, 'fork-ci', 'actions', 'owner-questions'))
import labels  # noqa: E402
import owner_questions  # noqa: E402

FORK_CONFIG = os.path.join(REPO, '.t3code', 'issues.json')
R = 'owner/repo'


def label(name, color='aaaaaa', description=''):
    return {'name': name, 'color': color, 'description': description}


class FakeGh:
    """One repository: `have` its labels, `issues` its open issues and pull requests ({number, title, pull, labels}).
    Writes change them, as GitHub would, and are recorded. `fail` makes one kind of write fail: (method, path part,
    stderr), or `stop after <n>` makes every write after the n-th fail (a run stopped half-way)."""

    def __init__(self, have=(), issues=(), fail=None):
        self.have, self.issues, self.fail, self.writes = [dict(l) for l in have], copy.deepcopy(list(issues)), fail, []

    def __call__(self, *args, input=None):
        args = list(args)
        done = lambda out='', code=0, err='': subprocess.CompletedProcess(args, code, out, err)   # noqa: E731
        if '-X' in args:
            method, path = args[args.index('-X') + 1], args[args.index('-X') + 2]
            body = json.loads(input) if input else None
            if isinstance(self.fail, str) and self.fail.startswith('stop after ') and \
                    len(self.writes) >= int(self.fail.split()[-1]):
                return done(code=1, err='gh: stopped (HTTP 502)')
            self.writes.append((method, path, body))
            if isinstance(self.fail, tuple) and self.fail[0] == method and self.fail[1] in path:
                return done(code=1, err=self.fail[2])
            return self.write(method, path.split('/')[3:], body, done)
        path = args[args.index('--paginate') + 1].split('?')[0].split('/')[3:]
        if path == ['labels']:
            return done(''.join(json.dumps(l) + '\n' for l in self.have))
        if path == ['issues']:
            return done(''.join(json.dumps(i) + '\n' for i in self.issues))
        raise AssertionError(f'unexpected read {args}')

    def find(self, name):
        return next((l for l in self.have if l['name'].lower() == name.lower()), None)

    def write(self, method, parts, body, done):
        if parts == ['labels'] and method == 'POST':
            if self.find(body['name']):
                return done(code=1, err='gh: Validation Failed (HTTP 422)\n{"code":"already_exists"}')
            self.have.append(dict(body))
            return done()
        if parts[0] == 'labels' and method == 'PATCH':
            old = self.find(urllib.parse.unquote(parts[1]))
            if old is None:
                return done(code=1, err='gh: Not Found (HTTP 404)')
            old.update(name=body['new_name'], color=body['color'], description=body['description'])
            return done()
        issue = next(i for i in self.issues if i['number'] == int(parts[1]))
        if method == 'PATCH':
            issue['title'] = body['title']
        elif method == 'POST':
            issue['labels'] += [n for n in body['labels'] if n not in issue['labels']]
        elif method == 'DELETE':
            name = urllib.parse.unquote(parts[3])
            if name not in issue['labels']:
                return done(code=1, err='gh: Label does not exist (HTTP 404)')
            issue['labels'].remove(name)
        else:
            raise AssertionError(f'unexpected write {method} {parts}')
        return done()


class Files:
    """A temporary folder with an issues config (and optionally a general set and a TSV)."""

    def __init__(self, config, general=None, tsv=None, raw=False):
        self.tmp = tempfile.TemporaryDirectory()
        self.config = os.path.join(self.tmp.name, 'issues.json')
        if config is not None:
            with open(self.config, 'w', encoding='utf-8') as f:
                f.write(config if raw else json.dumps(config))
        self.general = labels.GENERAL
        if general is not None:
            self.general = os.path.join(self.tmp.name, 'general.json')
            with open(self.general, 'w', encoding='utf-8') as f:
                f.write(json.dumps(general))
        self.tsv = os.path.join(self.tmp.name, 'list.tsv')
        if tsv is not None:
            with open(self.tsv, 'w', encoding='utf-8') as f:
                f.write(tsv)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.tmp.cleanup()


def run(argv, gh, files):
    lines = []
    code = labels.cli(['--config', files.config, '--general', files.general, *argv], gh=gh, out=lines.append)
    return code, lines


SECTION = {'required': ['type', 'size', 'area'], 'groups': {'area': {'prefixes': ['area:']}},
           'project': [label('area:ui', 'bfdadc', 'Pages'), label('area:ci', 'bfdadc', 'CI')],
           'unset': {'prio': 'prio:medium'}}


def config_error(config, general=None, raw=False):
    """The refusal of a config (and optionally a general set), as text; a config that loads fails the test."""
    with Files(config, general, raw=raw) as files:
        try:
            labels.load_config(files.config, files.general)
        except labels.ConfigError as e:
            return str(e)
    raise AssertionError(f'not refused: {config}')


class GeneralSet(unittest.TestCase):
    def test_the_kit_set_is_valid_and_has_21_labels(self):
        found, groups = labels.load_general()
        self.assertEqual(len(found), 21)
        self.assertEqual(set(groups), {'type', 'size', 'prio', 'status'})
        self.assertEqual([groups[g]['max'] for g in ('type', 'size', 'prio')], [1, 1, 1])

    def test_it_keeps_every_label_tools_already_check(self):
        names = {l['name'] for l in labels.load_general()[0]}
        # The merge conveyor's three, the owner-question rule's default (the action and T3's pages) and the
        # label lint's own, and the visual owner question's (agent-guards' issues-named-guard).
        for name in ('fork:merge-ready', 'fork:merge-blocked', 'fork:merge-first',
                     owner_questions.DEFAULT_RULE['label'], 'status:needs-labels', 'prio:high',
                     'question:visual'):
            self.assertIn(name, names)

    def test_it_matches_the_existing_names_and_colours_of_the_conveyor(self):
        # The fork's conveyor labels as they are on GitHub: a sync changes only their description.
        have = [label('fork:merge-ready', '0E8A16', 'Merge conveyor: lenses done, merge when green'),
                label('fork:merge-blocked', 'B60205', 'Merge conveyor: did not merge, needs a look')]
        want = labels.load_general()[0]
        creates, updates, _ = labels.plan_sync(have, want)
        self.assertEqual([(o['name'], n['name'], o['color'].lower() == n['color'].lower()) for o, n in updates],
                         [('fork:merge-ready', 'fork:merge-ready', True), ('fork:merge-blocked', 'fork:merge-blocked', True)])

    def test_a_label_defined_twice_in_the_general_set_is_refused(self):
        msg = config_error({'labels': {}}, {'labels': [label('a'), label('A')]})
        self.assertIn('defined twice', msg)

    def test_an_unknown_key_of_the_general_set_is_refused(self):
        self.assertIn('not a key', config_error({'labels': {}}, {'labels': [label('a')], 'extra': 1}))


class ForkConfig(unittest.TestCase):
    def test_the_forks_config_loads_with_the_decided_areas_and_rules(self):
        config = labels.load_config(FORK_CONFIG)
        names = [l['name'] for l in config['labels']]
        self.assertEqual([n for n in names if n.startswith('area:')],
                         ['area:agents', 'area:machines', 'area:guards', 'area:ci', 'area:release', 'area:ui',
                          'area:process'])
        self.assertEqual(config['required'], ['type', 'size', 'area'])   # D2: prio optional in the fork
        self.assertEqual(config['unset'], {'prio': 'prio:medium'})       # ... and unset counts as medium

    def test_the_forks_config_is_still_one_the_owner_questions_action_reads(self):
        repos, rule = owner_questions.load_config(FORK_CONFIG, 'scuttletoby/t3code')
        self.assertEqual((repos, rule), (['scuttletoby/t3code'], owner_questions.DEFAULT_RULE))


class ProjectSection(unittest.TestCase):
    def test_a_missing_file_is_refused(self):
        with Files(None) as files:
            with self.assertRaises(labels.ConfigError) as ctx:
                labels.load_config(files.config)
        self.assertIn('no such file', str(ctx.exception))

    def test_an_empty_file_is_refused(self):
        self.assertIn('could not be read', config_error('', raw=True))

    def test_a_file_that_is_not_an_object_is_refused(self):
        self.assertIn('one JSON object', config_error([]))

    def test_an_old_config_with_no_labels_section_is_refused(self):
        # The owner-questions action's file from before the label set: nothing to sync, so nothing is guessed.
        self.assertIn('not adopted', config_error({'repositories': ['a/b']}))

    def test_an_empty_section_is_the_general_set_alone(self):
        with Files({'labels': {}}) as files:
            config = labels.load_config(files.config)
        self.assertEqual(len(config['labels']), 21)
        self.assertEqual(config['required'], [])

    def test_unknown_keys_are_refused(self):
        self.assertIn('labels.areas is not a key', config_error({'labels': {'areas': []}}))
        self.assertIn('size is not a label key',
                      config_error({'labels': {'project': [dict(label('area:x'), size=1)]}}))
        self.assertIn('min is not a group key',
                      config_error({'labels': {'groups': {'area': {'prefixes': ['area:'], 'min': 1}}}}))

    def test_wrong_types_are_refused(self):
        for section, words in [
            ({'project': {}}, 'must be a list of labels'),
            ({'project': [label('area:x', '#bfdadc')]}, 'six hex digits'),
            ({'project': [label('area:x', 'bfdadc', 7)]}, 'description must be text'),
            ({'project': [label(' area:x')]}, 'name must be a label name'),
            ({'project': [label('a,b')]}, 'name must be a label name'),
            ({'project': ['area:x']}, 'must be an object'),
            ({'groups': []}, 'groups must be an object'),
            ({'groups': {'area': {'prefixes': 'area:'}}}, 'prefixes must be a list'),
            ({'groups': {'area': {'prefixes': ['area:'], 'max': 0}}}, 'max must be'),
            ({'groups': {'area': {'prefixes': ['area:'], 'max': True}}}, 'max must be'),
            ({'required': 'type'}, 'required must be a list'),
            ({'unset': []}, 'unset must be an object'),
        ]:
            with self.subTest(section=section):
                self.assertIn(words, config_error({'labels': section}))

    def test_a_project_label_that_is_a_general_one_is_refused(self):
        # Case does not matter: GitHub's names do not tell it apart.
        self.assertIn('label of the general set', config_error({'labels': {'project': [label('Type:Bug')]}}))
        self.assertIn('defined twice', config_error({'labels': {'project': [label('area:x'), label('AREA:X')]}}))

    def test_a_group_clash_or_unknown_group_is_refused(self):
        self.assertIn('a group of the general set',
                      config_error({'labels': {'groups': {'type': {'prefixes': ['kind:']}}}}))
        self.assertIn('names area, which is no group', config_error({'labels': {'required': ['area']}}))
        self.assertIn('unset.kind is no group', config_error({'labels': {'unset': {'kind': 'prio:low'}}}))

    def test_unset_must_name_a_label_of_its_optional_group(self):
        self.assertIn('must name one of', config_error({'labels': {'unset': {'prio': 'size:small'}}}))
        self.assertIn('must name one of', config_error({'labels': {'unset': {'prio': 'prio:urgent'}}}))
        self.assertIn('never unset', config_error({'labels': {'required': ['prio'], 'unset': {'prio': 'prio:low'}}}))


class Rules(unittest.TestCase):
    def setUp(self):
        with Files({'labels': SECTION}) as files:
            self.config = labels.load_config(files.config)

    def test_a_complete_issue_has_no_problem(self):
        self.assertEqual(labels.problems(['type:bug', 'size:small', 'area:ui', 'area:ci'], self.config), [])

    def test_required_and_max(self):
        self.assertEqual(labels.problems(['Type:Bug', 'type:ops', 'prio:low', 'prio:high'], self.config),
                         ['more than 1 type label: Type:Bug, type:ops', 'no size label',
                          'more than 1 prio label: prio:high, prio:low', 'no area label'])

    def test_a_scope_group_of_two_prefixes_counts_either(self):
        with Files({'labels': {'groups': {'scope': {'prefixes': ['plugin:', 'area:']}}, 'required': ['scope']}}) as f:
            config = labels.load_config(f.config)
        self.assertEqual(labels.problems(['plugin:quests'], config), [])
        self.assertEqual(labels.problems(['type:bug'], config), ['no scope label'])


class Sync(unittest.TestCase):
    def sync(self, gh, apply=False, section=SECTION):
        with Files({'labels': section}) as files:
            return run(['sync', '--repo', R, *(['--apply'] if apply else [])], gh, files)

    def want(self):
        with Files({'labels': SECTION}) as files:
            return labels.load_config(files.config)['labels']

    def test_a_dry_run_writes_nothing(self):
        gh = FakeGh()
        code, lines = self.sync(gh)
        self.assertEqual((code, gh.writes), (0, []))
        self.assertIn('owner/repo: 23 to create, 0 to update, 0 not in the config; dry run', lines[-1])

    def test_an_empty_repository_gets_the_full_set_and_a_second_run_changes_nothing(self):
        gh = FakeGh()
        self.assertEqual(self.sync(gh, apply=True)[0], 0)
        self.assertEqual(len(gh.writes), 23)
        self.assertTrue(all(m == 'POST' for m, _, _ in gh.writes))
        self.assertEqual(sorted(l['name'] for l in gh.have), sorted(l['name'] for l in self.want()))
        gh.writes.clear()
        code, lines = self.sync(gh, apply=True)
        self.assertEqual((code, gh.writes), (0, []))
        self.assertIn('0 to create, 0 to update', lines[-1])

    def test_a_run_stopped_half_way_is_finished_by_the_next(self):
        gh = FakeGh(fail='stop after 5')
        code, lines = self.sync(gh, apply=True)
        self.assertEqual(code, 1)
        self.assertTrue(lines[-1].startswith('error: could not create'))
        self.assertEqual(len(gh.have), 5)
        gh.fail, gh.writes = None, []
        self.assertEqual(self.sync(gh, apply=True)[0], 0)
        self.assertEqual(len(gh.writes), 18)
        self.assertEqual(len(gh.have), 23)

    def test_another_colour_or_description_is_updated_not_duplicated(self):
        gh = FakeGh([label('type:bug', '000000', 'old'), label('TYPE:FEATURE', 'a2eeef', 'New behaviour or capability'),
                     label('size:small', 'C2E0C6', 'One place, about an hour, no design question')])
        code, lines = self.sync(gh, apply=True)
        self.assertEqual(code, 0)
        patches = [(p, b) for m, p, b in gh.writes if m == 'PATCH']
        self.assertEqual(patches, [
            ('repos/owner/repo/labels/type%3Abug',
             {'new_name': 'type:bug', 'color': 'd73a4a', 'description': 'Something is broken'}),
            ('repos/owner/repo/labels/TYPE%3AFEATURE',
             {'new_name': 'type:feature', 'color': 'a2eeef', 'description': 'New behaviour or capability'})])
        # A colour that differs only in case is the same colour: no write for size:small.
        self.assertEqual(len(gh.have), 23)
        self.assertIn('update type:bug: colour #000000 -> #d73a4a; description "old" -> "Something is broken"', lines)
        self.assertIn('update type:feature: name TYPE:FEATURE -> type:feature', lines)

    def test_a_label_made_since_the_read_is_updated_in_place(self):
        gh = FakeGh()
        real = gh.__call__

        def racing(*args, input=None):
            if '-X' in args and args[args.index('-X') + 1] == 'POST' and not gh.find('type:bug'):
                gh.have.append(label('type:bug', '111111', 'someone else'))   # made by someone between read and write
            return real(*args, input=input)
        code, _ = self.sync(racing, apply=True)
        self.assertEqual(code, 0)
        self.assertEqual([l for l in gh.have if l['name'] == 'type:bug'],
                         [label('type:bug', 'd73a4a', 'Something is broken')])

    def test_it_never_deletes_and_lists_the_labels_it_does_not_know(self):
        gh = FakeGh([label('needs-triage'), label('vouch:trusted'), label('size:XL')])
        code, lines = self.sync(gh, apply=True)
        self.assertEqual(code, 0)
        self.assertNotIn('DELETE', [m for m, _, _ in gh.writes])
        self.assertEqual([l for l in lines if l.startswith('not in the config')],
                         ['not in the config (left alone): needs-triage', 'not in the config (left alone): size:XL',
                          'not in the config (left alone): vouch:trusted'])

    def test_a_refused_write_fails_the_run(self):
        gh = FakeGh([label('type:bug', '000000')], fail=('PATCH', 'labels', 'gh: Forbidden (HTTP 403)'))
        code, lines = self.sync(gh, apply=True)
        self.assertEqual(code, 1)
        self.assertIn('could not update type:bug', lines[-1])

    def test_a_failed_read_fails_the_run_before_any_write(self):
        def broken(*args, input=None):
            return subprocess.CompletedProcess(args, 1, '', 'gh: Server Error (HTTP 502)')
        with Files({'labels': SECTION}) as files:
            code, lines = run(['sync', '--repo', R, '--apply'], broken, files)
        self.assertEqual(code, 1)
        self.assertIn('error: gh api repos/owner/repo/labels', lines[-1])

    def test_a_bad_repo_is_refused(self):
        with Files({'labels': SECTION}) as files:
            self.assertEqual(run(['sync', '--repo', 'nope'], FakeGh(), files)[0], 1)


def issue(number, title='t', labels=(), pull=False):
    return {'number': number, 'title': title, 'pull': pull, 'labels': list(labels)}


ALL = [label(n) for n in ('type:bug', 'type:feature', 'size:small', 'size:big', 'area:ui', 'area:ci', 'question')]


class Relabel(unittest.TestCase):
    def relabel(self, gh, tsv, apply=False):
        with Files({'labels': SECTION}, tsv=tsv) as files:
            return run(['relabel', '--repo', R, '--tsv', files.tsv, *(['--apply'] if apply else [])], gh, files)

    TSV = ('number\tadd\tremove\ttitle\n'
           '# a reviewed list\n'
           '1\ttype:bug, size:small, area:ui\tquestion\n'
           '#2\ttype:feature,size:big,area:ui,area:ci\t\tOwner question: which way?\n'
           '3\ttype:bug,size:small,area:ci\n')

    def issues(self):
        return [issue(1, labels=['question']), issue(2, 'which way?'), issue(3, labels=['type:bug']), issue(4),
                issue(5, pull=True)]

    def test_a_dry_run_lists_every_change_and_writes_nothing(self):
        gh = FakeGh(ALL, self.issues())
        code, lines = self.relabel(gh, self.TSV)
        self.assertEqual((code, gh.writes), (0, []))
        self.assertEqual(lines, [
            '#1: + type:bug, size:small, area:ui; - question',
            '#2: + type:feature, size:big, area:ui, area:ci; title -> "Owner question: which way?"',
            '#3: + size:small, area:ci',
            '#4: not in the list (no type label; no size label; no area label)',
            'owner/repo: 3 issues to change, 0 skipped, 1 open not in the list; dry run, nothing changed (--apply writes)'])

    def test_apply_then_a_second_run_changes_nothing(self):
        gh = FakeGh(ALL, self.issues())
        self.assertEqual(self.relabel(gh, self.TSV, apply=True)[0], 0)
        by = {i['number']: i for i in gh.issues}
        self.assertEqual(by[1]['labels'], ['type:bug', 'size:small', 'area:ui'])
        self.assertEqual(by[2]['title'], 'Owner question: which way?')
        self.assertEqual(by[3]['labels'], ['type:bug', 'size:small', 'area:ci'])
        self.assertEqual(by[4]['labels'], [])   # not in the list: untouched
        gh.writes.clear()
        code, lines = self.relabel(gh, self.TSV, apply=True)
        self.assertEqual((code, gh.writes), (0, []))
        self.assertIn('0 issues to change', lines[-1])

    def test_a_run_stopped_half_way_is_finished_by_the_next(self):
        gh = FakeGh(ALL, self.issues(), fail='stop after 2')
        self.assertEqual(self.relabel(gh, self.TSV, apply=True)[0], 1)
        gh.fail, gh.writes = None, []
        self.assertEqual(self.relabel(gh, self.TSV, apply=True)[0], 0)
        self.assertTrue(gh.writes)
        self.assertEqual([i['labels'] for i in gh.issues[:3]],
                         [['type:bug', 'size:small', 'area:ui'], ['type:feature', 'size:big', 'area:ui', 'area:ci'],
                          ['type:bug', 'size:small', 'area:ci']])

    def test_a_label_taken_off_since_the_read_is_no_error(self):
        gh = FakeGh(ALL, self.issues(), fail=('DELETE', 'question', 'gh: Label does not exist (HTTP 404)'))
        self.assertEqual(self.relabel(gh, self.TSV, apply=True)[0], 0)

    def test_an_issue_closed_since_the_review_is_skipped(self):
        gh = FakeGh(ALL, [issue(1, labels=['question'])])
        code, lines = self.relabel(gh, '1\ttype:bug,size:small,area:ui\tquestion\n9\ttype:bug\n', apply=True)
        self.assertEqual(code, 0)
        self.assertIn('#9: not an open issue now, skipped', lines)

    def test_every_problem_refuses_the_whole_list_before_any_write(self):
        gh = FakeGh(ALL + [label('type:ops')], self.issues())
        gh.issues += [issue(6, labels=['type:bug', 'size:small', 'area:ci']), issue(7)]
        tsv = ('1\ttype:bug,size:small,area:ui\n'          # keeps `question`: fine, it is in no group
               '2\ttype:bug\n'                             # no size, no area
               '3\ttype:feature,size:small,area:ci\n'      # two types: the old type:bug stays
               '4\ttype:nope,size:small,area:ci\n'         # not in the config
               '5\ttype:bug,size:small,area:ci\n'          # a pull request
               '6\n'                                       # nothing to do
               '7\ttype:bug\n'                             # no size, no area
               '8\ttype:ops,size:small,area:ci\n')         # closed since: skipped
        code, lines = self.relabel(gh, tsv, apply=True)
        self.assertEqual(code, 1)
        self.assertEqual(gh.writes, [])
        refused = [l for l in lines if l.startswith('refused')]
        self.assertEqual(refused, [
            'refused: #2: no size label', 'refused: #2: no area label',
            'refused: #3: more than 1 type label: type:bug, type:feature',
            'refused: #4: type:nope is not a label of the config',
            'refused: #5 is a pull request',
            'refused: #7: no size label', 'refused: #7: no area label'])
        self.assertIn('nothing changed', lines[-1])

    def test_a_label_not_in_the_repository_yet_is_refused(self):
        # One line for the whole list, however many rows add them.
        gh = FakeGh([label('type:bug')], [issue(1), issue(2)])
        code, lines = self.relabel(gh, '1\ttype:bug,size:small,area:ui\n2\ttype:bug,size:small,area:ci\n', apply=True)
        self.assertEqual((code, gh.writes), (1, []))
        self.assertEqual([l for l in lines if l.startswith('refused')],
                         ['refused: not in the repository yet (run sync --apply first): area:ci, area:ui, size:small'])

    def test_a_bad_list_is_refused(self):
        for tsv, words in [('', 'no rows'), ('x\ttype:bug\n', 'is not an issue number'),
                           ('1\ttype:bug\n1\tsize:small\n', 'listed twice'), ('1\ta\tb\tc\td\n', 'four columns'),
                           ('1\ttype:bug\ttype:bug\n', 'both adds and removes'), ('١\ttype:bug\n', 'not an issue number')]:
            with self.subTest(tsv=tsv):
                gh = FakeGh(ALL, self.issues())
                code, lines = self.relabel(gh, tsv)
                self.assertEqual((code, gh.writes), (1, []))
                self.assertIn(words, lines[-1])

    def test_a_missing_list_is_refused(self):
        with Files({'labels': SECTION}) as files:
            code, lines = run(['relabel', '--repo', R, '--tsv', files.tsv + '.gone'], FakeGh(), files)
        self.assertEqual(code, 1)
        self.assertIn('could not be read', lines[-1])


if __name__ == '__main__':
    unittest.main()
