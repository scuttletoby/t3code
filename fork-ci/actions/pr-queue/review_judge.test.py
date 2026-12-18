"""Tests of review_judge.py (run: python3 fork-ci/actions/pr-queue/review_judge.test.py).

Which lens reads a change needs by the `review` block's path rules, the findings a lens report says, and the rounds.
The shared vectors (review.vectors.json: `cases`, `findings`, `scans`, `rounds`) are the contract both sides test; the
rest here: reading git's name-status output, and that a rule set the parser
would refuse, or a diff line nobody knows, never judges.
"""
import bisect, dataclasses, html, json, os, re, subprocess, sys, tempfile, time, types, unittest, unittest.mock
from pathlib import Path


sys.dont_write_bytecode = True   # no __pycache__ next to the scripts

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import config  # noqa: E402
import daytime  # noqa: E402
import lens  # noqa: E402
import review_config as rc  # noqa: E402
import review_judge as rj  # noqa: E402
sys.path.insert(0, os.path.join(HERE, '..', 'head-check'))
import head_check  # noqa: E402  (the `reads` vectors: lens_reads, review_rounds and verdict, as the gate runs them)

with open(os.path.join(HERE, 'review.vectors.json'), encoding='utf-8') as _f:
    VECTORS = json.load(_f)
CONFIG_PATH = VECTORS['config_path']
CONFIGS = {name: rc.parse_review(block) for name, block in VECTORS['configs'].items()}


def name_status(changes):
    """git diff --name-status -z output for the vector's changes."""
    return ''.join(f + '\0' for change in changes for f in change)


def judged(case):
    return rj.judge(CONFIGS[case['config']], rj.parse_name_status(name_status(case['changes'])), CONFIG_PATH,
                    lines=case.get('lines'))


class Vectors(unittest.TestCase):
    def test_every_shared_case(self):
        self.assertGreaterEqual(len(VECTORS['cases']), 20)
        for case in VECTORS['cases']:
            with self.subTest(case['name']):
                j = judged(case)
                self.assertEqual(j.weight, case['weight'])
                self.assertEqual(list(j.lenses), case['lenses'])
                self.assertEqual([h.rule for h in j.hits], case['hits'])
                self.assertEqual(list(j.protected), case['protected'])

    def test_the_vectors_cover_the_cases_the_brief_names(self):
        cases = VECTORS['cases']
        statuses = {c[0][0] for case in cases for c in case['changes']}
        self.assertLessEqual({'A', 'C', 'D', 'M', 'R', 'T'}, statuses)
        self.assertTrue(any(case['weight'] == 'light' for case in cases), 'a light-only change')
        self.assertTrue(any(case['changes'] == [] for case in cases), 'an empty diff')
        protected = {p for case in cases for p in case['protected']}
        self.assertIn(CONFIG_PATH, protected)
        self.assertTrue(any(p.startswith('.github/workflows/') for p in protected))
        prompts = {x.prompt for r in CONFIGS.values() for x in r.lenses}
        self.assertTrue(protected & prompts, 'a lens prompt file')
        self.assertTrue(all(rj.catch_all(r) for r in CONFIGS.values()), 'no path can match no rule')

    def test_every_config_is_a_whole_valid_review_block(self):   # the TypeScript parser reads the same blocks
        for name, block in VECTORS['configs'].items():
            with self.subTest(name):
                base = {'required_checks': ['t'], 'merge_method': 'squash', 'bot_logins': [],
                        'lens_author_associations': ['OWNER'],
                        'override': {'prefix': 'ok', 'author_association': 'OWNER'}, 'ready_command': 'r {pr}',
                        'push_command': 'p', 'lens_format_doc': 'd', 'head_check': 't', 'review': block}
                self.assertEqual(config.parse(json.dumps(base)).review, CONFIGS[name])

    def test_the_same_input_gives_the_same_judgement(self):   # runs again: nothing stored, nothing read but the input
        for case in VECTORS['cases']:
            self.assertEqual(judged(case), judged(case))

    def test_the_summary_line_names_weight_lenses_and_why(self):
        case = next(c for c in VECTORS['cases'] if c['name'] == 'the config file itself is critical')
        text = judged(case).text()
        self.assertTrue(text.startswith('critical, lenses data-1, data-2, code (1 changed path; '), text)
        self.assertIn('protected: .github/pr-queue.json', text)
        empty = next(c for c in VECTORS['cases'] if c['changes'] == [] and c['config'] == 'basic')
        self.assertIn('code (normal): no changed path', judged(empty).text())
        light = next(c for c in VECTORS['cases'] if c['weight'] == 'light')
        self.assertTrue(judged(light).text().startswith('light, lenses none'))

    def test_a_long_list_of_paths_is_cut_in_the_summary(self):
        changes = [('M', (f'src/app/f{i}.py',)) for i in range(5000)]
        j = rj.judge(CONFIGS['basic'], changes, CONFIG_PATH)
        self.assertEqual((j.weight, j.paths), ('normal', 5000))
        self.assertIn('and 4995 more', j.text())
        self.assertLess(len(j.text()), 400)

    def test_a_config_path_written_with_dot_slash_is_the_same_file(self):
        j = rj.judge(CONFIGS['basic'], [('M', (CONFIG_PATH,))], './' + CONFIG_PATH)
        self.assertEqual((j.weight, j.protected), ('critical', (CONFIG_PATH,)))

    def test_a_config_path_git_reads_but_the_protected_set_would_miss_is_refused(self):   # #348 item 2
        # git show base:<path> reads all of these, but a changed path is never spelled so: the config would be
        # unprotected. Refused with the rule the lens prompt paths follow (after one leading ./).
        for spelled in ('././' + CONFIG_PATH, './.github//pr-queue.json', '.github//pr-queue.json',
                        '.github/./pr-queue.json', '/' + CONFIG_PATH, '.github/x/../pr-queue.json'):
            with self.subTest(spelled):
                with self.assertRaises(rj.JudgeError) as e:
                    rj.judge(CONFIGS['basic'], [('M', ('docs/a.md',))], spelled)
                self.assertIn(f'the config path {spelled!r}', str(e.exception))

    def test_a_config_name_with_glob_characters_is_its_exact_name(self):   # #374 item 4: git reads such names
        # The protected set is compared exactly, never as a glob: `queue[main].json` protects that file and no other.
        for name in ('.github/queue[main].json', '.github/q*.json', '.github/q?.json', '.github/{a,b}.json',
                     '.github/!q.json', '.github/q\\x.json'):
            with self.subTest(name):
                j = rj.judge(CONFIGS['basic'], [('M', ('docs/a.md',)), ('M', (name,))], './' + name)
                self.assertEqual((j.weight, j.protected), ('critical', (name,)))
                j = rj.judge(CONFIGS['basic'], [('M', ('docs/a.md',)), ('M', ('.github/qx.json',))], name)
                self.assertEqual((j.weight, j.protected), ('normal', ()))   # another file the glob would match

    def test_a_path_that_is_not_utf8_is_judged_and_shown_escaped(self):   # #348 item 1: git -z, surrogateescape
        bad = b'src/storage/bad\xff.py'.decode('utf-8', 'surrogateescape')
        j = rj.judge(CONFIGS['basic'], rj.parse_name_status(f'A\0{bad}\0'), CONFIG_PATH)
        self.assertEqual((j.weight, j.lenses), ('critical', ('data-1', 'data-2')))
        self.assertIn('src/storage/bad\\xff.py', j.text())
        j.text().encode('utf-8')   # the summary is written as UTF-8: no lone surrogate may reach it


class SmallChange(unittest.TestCase):   # issue #1966 A; the shared `cases` with `lines` hold T3 to the same
    def test_numstat_counts_added_and_deleted_lines_and_what_it_cannot_read_is_unknown(self):
        self.assertEqual(rj.numstat_lines('3\t2\ta.py\x0010\t0\tb\tc.py\x00'), 15)
        self.assertEqual(rj.numstat_lines(''), 0)
        for name, text in (('binary', '-\t-\tlogo.png\x001\t0\ta.py\x00'), ('cut short', '3\t2\ta.py\x001\t0\tb.p'),
                           ('a rename: git counts a moved file as 0', '0\t0\t\x00old.py\x00new.py\x00'),
                           ('no count', 'a.py\x00')):
            with self.subTest(name):
                self.assertIsNone(rj.numstat_lines(text))

    def test_the_summary_says_small_and_what_the_paths_alone_need(self):
        j = rj.judge(CONFIGS['small'], [('M', ('src/app/main.py',))], CONFIG_PATH, lines=7)
        self.assertEqual((j.lenses, j.small, j.by_path), ((), '', ('code',)))
        self.assertIn('small, lenses none (7 changed lines', j.text())
        j = rj.judge(CONFIGS['small'], [('M', ('src/storage/db.py',))], CONFIG_PATH, lines=1)
        self.assertIn('not small: it changes paths of the critical rule data', j.text())


class NameStatus(unittest.TestCase):
    def test_reads_every_status_git_prints_for_two_trees(self):
        text = 'M\0a\0A\0b c\0D\0d\0T\0t\0R100\0old\0new\0C075\0src\0dst\0'
        self.assertEqual(rj.parse_name_status(text), [('M', ('a',)), ('A', ('b c',)), ('D', ('d',)), ('T', ('t',)),
                                                      ('R', ('old', 'new')), ('C', ('src', 'dst'))])

    def test_no_change_is_an_empty_list(self):
        self.assertEqual(rj.parse_name_status(''), [])

    def test_a_path_with_a_tab_newline_or_quote_is_read_whole(self):   # -z: git does not quote
        self.assertEqual(rj.parse_name_status('M\0a\tb\nc"d\0'), [('M', ('a\tb\nc"d',))])

    def test_anything_else_is_refused(self):
        for text in ('M\0a', 'X\0a\0', 'U\0a\0', 'B\0a\0', 'R\0a\0b\0', 'Rxx\0a\0b\0', 'R100\0a\0', 'M\0\0',
                     'M100\0a\0', 'MM\0a\0', '\0', 'R10000\0a\0b\0'):
            with self.subTest(text=text):
                with self.assertRaises(rj.JudgeError):
                    rj.parse_name_status(text)


class Refusals(unittest.TestCase):
    """A rule set the parser refuses never reaches the judge; if one is built by hand, the judge refuses too."""
    def test_a_path_no_rule_matches_is_refused(self):
        rules = CONFIGS['basic']
        no_catch_all = dataclasses.replace(rules, rules=rules.rules[:2])
        with self.assertRaises(rj.JudgeError) as e:
            rj.judge(no_catch_all, [('M', ('src/app/a.py',))], CONFIG_PATH)
        self.assertIn("no rule matches the changed path 'src/app/a.py'", str(e.exception))
        with self.assertRaises(rj.JudgeError):
            rj.judge(no_catch_all, [], CONFIG_PATH)   # an empty change with no catch-all rule

    def test_a_protected_path_with_no_critical_rule_is_refused(self):
        rules = CONFIGS['basic']
        no_critical = dataclasses.replace(rules, rules=rules.rules[1:])
        self.assertEqual(rj.judge(no_critical, [('M', ('src/a.py',))], CONFIG_PATH).weight, 'normal')
        for path in (CONFIG_PATH, '.github/lenses/code.md', '.github/workflows/x.yml'):
            with self.subTest(path):
                with self.assertRaises(rj.JudgeError) as e:
                    rj.judge(no_critical, [('M', (path,))], CONFIG_PATH)
                self.assertIn('no critical rule', str(e.exception))

    def test_the_parser_refuses_those_rule_sets_first(self):
        block = VECTORS['configs']['basic']
        for rules in (block['rules'][:2], block['rules'][1:]):
            with self.assertRaises(config.ConfigError):
                rc.parse_review({**block, 'rules': rules})


# --- the pin-only class (issue #1714): a pull request that only moves the fork CI pin -------------------------------
FORK = 'owner/fork-ci'
OLD, NEW, THIRD = 'a1b2' * 10, 'c3d4' * 10, 'e5f6' * 10
BLOB_OLD, BLOB_NEW = '0789' * 10, '9870' * 10   # a pinned file's blob id at each release


def pin_tree(sha, tag, blob):
    """A consumer's files that hold the fork CI pin, as fork-kit's `project pin --open-pr` moves them
    (fork-kit/adopt/project.py, upgrade_files): workflows that call the fork at one sha (twice in one file), the
    scheduled pin workflow (fork-kit's pin_workflow, its runtime checkout included), the pin file with its blob ids, and
    the project index."""
    return {
        '.github/workflows/ci.yml': (
            'name: CI\non: [pull_request]\njobs:\n'
            f'  project:\n    uses: {FORK}/.github/workflows/fork-project-ci.yml@{sha} # {tag}\n'
            '  scope:\n    runs-on: ubuntu-latest\n    steps:\n'
            f'      - uses: {FORK}/fork-ci/actions/docs-scope@{sha} # {tag}\n'
            '      - run: echo done\n'),
        '.github/workflows/gate.yml': (
            'name: Gate\non: [pull_request_target]\njobs:\n'
            f'  gate:\n    uses: "{FORK}/.github/workflows/fork-head-gate.yml@{sha}" # {tag}\n'),
        '.github/workflows/fork-pin-bump.yml': (
            '# Generated by fork-adopt. This workflow only runs from the default branch.\n'
            "name: Update fork CI pin\non:\n  schedule:\n    - cron: '41 5 * * 2'\n  workflow_dispatch:\n"
            'permissions:\n  contents: read\nconcurrency:\n  group: fork-ci-pin-bump\n  cancel-in-progress: false\n'
            'jobs:\n  pin:\n    if: github.ref_name == github.event.repository.default_branch\n'
            f'    runs-on: ubuntu-latest\n    steps:\n      - uses: {CHECKOUT}\n        with:\n'
            f'          persist-credentials: false\n      - uses: {CHECKOUT}\n        with:\n'
            f'          repository: {FORK}\n          ref: \'{sha}\' # {tag}\n          path: .fork-adopt-runtime\n'
            '          sparse-checkout: fork-kit/adopt\n          persist-credentials: false\n'
            '      - name: Plan upgrade and open a pull request if needed\n        env:\n'
            '          GH_TOKEN: ${{ secrets.FORK_ADOPT_TOKEN }}\n        run: |\n          gh auth setup-git\n'
            '          python3 -I .fork-adopt-runtime/fork-kit/adopt/project.py pin --open-pr\n'),
        '.github/fork-ci.json': json.dumps({'repo': FORK, 'sha': sha, 'tag': tag,
                                            'files': {'pinned/pinned.py': blob}}, indent=2) + '\n',
        '.t3code/project.json': json.dumps({'version': 1, 'repository': 'owner/proj',
                                            'forkCi': {'repo': FORK, 'tag': tag, 'sha': sha}}, indent=2) + '\n',
        '.github/checkout-state.json': state_config(sha),
    }


def state_config(sha, why='its checkouts go to path: caller, a nested repository of its own'):
    """The checkout-state lint's config (fork-ci/actions/checkout-state) as a consumer keeps it (issue #1719): reviewed
    entries for the fork's reusable workflow and action at the pin sha (no tag in that file), and one entry of another
    repository that a pin bump leaves alone."""
    return json.dumps({
        'workflows': ['ci/workflows/*.yml'],
        'reusable': [{'workflow': '.github/workflows/ci.yml', 'job': 'project',
                      'uses': f'{FORK}/.github/workflows/fork-project-ci.yml@{sha}', 'why': why,
                      'runner-input': 'runs-on'}],
        'actions': [{'uses': f'{FORK}/fork-ci/actions/docs-scope@{sha}', 'why': 'one bash step; its git calls only read'},
                    {'uses': f'third/party/act@{"77" * 20}', 'why': 'reads only'}],
    }, indent=2) + '\n'


CHECKOUT = 'actions/checkout@' + 'd2' * 20 + '  # v6'
PIN_BASE, PIN_HEAD = pin_tree(OLD, 'ci/v40', BLOB_OLD), pin_tree(NEW, 'ci/v49', BLOB_NEW)
PIN_ONLY = rc.parse_review({**VECTORS['configs']['basic'], 'pin_only': {'lenses': ['code']}})
CI, GATE, BUMP = '.github/workflows/ci.yml', '.github/workflows/gate.yml', '.github/workflows/fork-pin-bump.yml'
PINFILE, INDEX, STATE = '.github/fork-ci.json', '.t3code/project.json', '.github/checkout-state.json'


def raw(text):
    return text if isinstance(text, bytes) else text.encode()


def bump(old=PIN_BASE, new=PIN_HEAD, modes=('100644', '100644')):
    """(changes, PinSides) of a pull request from the `old` files to the `new` ones (text or bytes), as
    head_check.pin_sides reads them: `old` is the merge base and the base tip both."""
    changes, sides = [], []
    for p in sorted(set(old) | set(new)):
        if old.get(p) != new.get(p):
            changes.append(('A' if p not in old else 'D' if p not in new else 'M', (p,)))
            if p in old and p in new:
                sides.append(rj.Sides(p, *modes, raw(old[p]), raw(new[p])))
    return changes, rj.PinSides(tuple(sides), tuple((p, raw(old[p])) for p in (PINFILE, INDEX) if p in old))


def edited(path, old, new, tree=PIN_HEAD):
    assert old in tree[path], (path, old)
    return {**tree, path: tree[path].replace(old, new)}


def both(path, old, new):
    """bump() with the same edit on both sides (a layout the base already has)."""
    return bump(edited(path, old.format(sha=OLD, tag='ci/v40'), new.format(sha=OLD, tag='ci/v40'), PIN_BASE),
                edited(path, old.format(sha=NEW, tag='ci/v49'), new.format(sha=NEW, tag='ci/v49')))


def pin_judged(review, old, new):
    changes, sides = bump(old, new)
    return rj.judge(review, changes, CONFIG_PATH, sides)


def without(tree, *paths):
    return {p: t for p, t in tree.items() if p not in paths}


class PinOnly(unittest.TestCase):
    """judge with the two sides of every changed file: a change whose every changed line moves the fork CI pin takes
    the consumer's `pin_only` lenses; anything else, or no key, is judged by path as before."""
    def test_a_fork_kit_pin_bump_takes_the_pin_only_lenses(self):
        changes, sides = bump()
        j = rj.judge(PIN_ONLY, changes, CONFIG_PATH, sides)
        self.assertEqual((j.lenses, j.paths, j.pin_only), (('code',), 6, ''))
        self.assertTrue(j.text().startswith('pin-only, lenses code (every changed line moves the fork CI pin from '
                                            'ci/v40 to ci/v49; by path: critical, lenses data-1, data-2, code'),
                        j.text())
        changes, sides = bump(without(PIN_BASE, PINFILE, STATE), without(PIN_HEAD, PINFILE, STATE))   # the index alone
        self.assertEqual(rj.judge(PIN_ONLY, changes, CONFIG_PATH, sides).pin_only, '')
        # #1746: a step input or env written as a one-line flow mapping with quoted values is read
        flow = '      - run: echo done\n        env: { GH_TOKEN: "${{ github.token }}" }\n'
        changes, sides = bump(edited(CI, '      - run: echo done\n', flow, PIN_BASE),
                              edited(CI, '      - run: echo done\n', flow))
        self.assertEqual(rj.judge(PIN_ONLY, changes, CONFIG_PATH, sides).pin_only, '')

    def test_without_the_key_a_pin_bump_stays_critical(self):   # old config: no behaviour change
        changes, sides = bump()
        j = rj.judge(CONFIGS['basic'], changes, CONFIG_PATH, sides)
        self.assertEqual((j.weight, j.lenses, j.pin_only), ('critical', ('data-1', 'data-2', 'code'), None))
        self.assertEqual(j, rj.judge(CONFIGS['basic'], changes, CONFIG_PATH))
        self.assertNotIn('pin-only', j.text())

    def test_a_deeply_nested_checkout_state_config_is_judged_by_path_not_a_crash(self):
        deep = json.dumps({'about': json.loads('[' * 600 + ']' * 600)}).encode()
        self.assertEqual(rj.state_pins(STATE, deep, deep), (None, f'{STATE} is nested too deeply to compare'))

    def test_the_checkout_state_config_moves_with_the_pin_file(self):   # issue #1719, one row per case
        def state(new, old=PIN_BASE):   # (changes, sides) of the pin bump with the head's checkout-state replaced
            return bump(old, {**PIN_HEAD, STATE: new})

        swap = 'is no fork CI pin swap'
        added = json.loads(PIN_HEAD[STATE])
        added['actions'].append({'uses': f'{FORK}/fork-ci/actions/pinned@{NEW}', 'why': 'reads only'})
        cases = {
            'the real shape': (bump(), None),
            'the config alone beside the pin file': (
                bump({p: PIN_BASE[p] for p in (PINFILE, STATE)}, {p: PIN_HEAD[p] for p in (PINFILE, STATE)}), None),
            'a changed why': (state(state_config(NEW, why='reviewed again')), f'line 10 of {STATE} {swap}'),
            'an added entry': (state(json.dumps(added, indent=2) + '\n'), f'{STATE} adds or removes lines'),
            'a removed entry': (bump({**PIN_BASE, STATE: json.dumps(added, indent=2).replace(NEW, OLD) + '\n'}),
                                f'{STATE} adds or removes lines'),
            'a renamed key': (state(PIN_HEAD[STATE].replace('"runner-input"', '"runner_input"')),
                              f'line 11 of {STATE} {swap}'),
            'another repository': (
                both(STATE, f'"uses": "{FORK}/fork-ci/actions/docs-scope@{{sha}}"',
                     '"uses": "other/fork-ci/fork-ci/actions/docs-scope@{sha}"'),
                'the pins name more than one repository (other/fork-ci, owner/fork-ci)'),
            'a moved uses of another repository': (
                state(PIN_HEAD[STATE].replace('77' * 20, '88' * 20)), f'line 20 of {STATE} {swap}'),
            'a sha other than the pin': (state(state_config(THIRD)),
                                         f'{STATE} moves a uses to a sha other than the new pin sha of {PINFILE}'),
            'a sha moved back': (state(state_config(OLD), {**PIN_BASE, STATE: state_config(NEW)}),
                                 f'{STATE} moves a uses to a sha other than the new pin sha of {PINFILE}'),
            'a changed action path': (state(PIN_HEAD[STATE].replace('docs-scope@', 'pinned@')),
                                      f'line 16 of {STATE} {swap}'),
            'a tag beside the sha': (state(PIN_HEAD[STATE].replace(f'docs-scope@{NEW}', f'docs-scope@{NEW} # ci/v49')),
                                     f'line 16 of {STATE} {swap}'),
            'a uses outside an entry': (
                both(STATE, '"workflows": [', '"uses": "' + FORK + '/fork-ci/x@{sha}",\n  "workflows": ['),
                f'{STATE} changes uses, not the uses of an entry'),
            'the config without the pin file': (
                bump(without(PIN_BASE, PINFILE), without(PIN_HEAD, PINFILE)),
                f'{STATE} moves a sha but {PINFILE} does not change'),
            'the config alone': (bump({STATE: PIN_BASE[STATE], INDEX: PIN_BASE[INDEX]},
                                      {STATE: PIN_HEAD[STATE], INDEX: PIN_BASE[INDEX]}),
                                 f'{STATE} moves a sha but {PINFILE} does not change'),
            'an escaped slash': (state(PIN_HEAD[STATE].replace(f'{FORK}/fork-ci/actions', f'{FORK}\\/fork-ci/actions')),
                                 f'line 16 of {STATE} {swap}'),
            'a key written twice': (both(STATE, '"workflows": [', '"actions": [],\n  "workflows": ['),
                                    f'{STATE} is not one JSON object with each key once'),
        }
        for name, ((changes, sides), why) in cases.items():
            with self.subTest(name):
                j = rj.judge(PIN_ONLY, changes, CONFIG_PATH, sides)
                if why is None:
                    self.assertEqual((j.lenses, j.pin_only), (('code',), ''), j.text())
                else:
                    self.assertEqual(j.lenses, rj.judge(CONFIGS['basic'], changes, CONFIG_PATH).lenses, j.text())
                    self.assertIn(why, j.pin_only)

    def test_anything_but_a_pin_swap_is_judged_by_path(self):   # each row checked to fail for its own reason
        def bare(sha):   # every pin moved to `sha`, the checkout ref written with no quotes
            return edited(BUMP, f"'{sha}'", sha, pin_tree(sha, 'ci/v49', BLOB_NEW))

        uses = f'{FORK}/fork-ci/actions/docs-scope@{NEW}'
        pin = f'{FORK}/fork-ci/actions/docs-scope@{{sha}} # {{tag}}'
        third = 'on: push\njobs:\n  a:\n    uses: third/party/.github/workflows/w.yml@{} # {}\n'
        base3 = {**PIN_BASE, '.github/workflows/x.yml': third.format(OLD, 'ci/v3')}
        scalar = ('on: push\njobs:\n  a:\n    runs-on: ubuntu-latest\n    steps:\n      - uses: actions/checkout@v4\n'
                  '        with:\n          repository: other/thing\n          sparse-checkout: |\n'
                  f'            repository: {FORK}\n' "          ref: '{}' # {}\n")
        DIGITS = '1234567890' * 4   # YAML reads it bare as an integer; the runner then formats a number
        not_a_key = 'is a uses: line that is no job\'s or step\'s uses key'
        unread = 'holds YAML the gate does not read'
        cases = {
            'one more changed line': (bump(new=edited(CI, 'echo done', 'echo gone')),
                                      'line 10 of .github/workflows/ci.yml is no fork CI pin swap'),
            'another owner/repo in uses': (bump(new=edited(CI, uses, uses.replace(FORK, 'other/fork-ci'))),
                                           'line 9 of .github/workflows/ci.yml is no fork CI pin swap'),
            'another action path in uses': (bump(new=edited(CI, uses, uses.replace('docs-scope', 'pinned'))),
                                            'line 9 of .github/workflows/ci.yml is no fork CI pin swap'),
            'a ref that is no 40-hex sha': (bump(new=edited(CI, uses, uses.replace(NEW, 'main'))),
                                            'line 9 of .github/workflows/ci.yml is no fork CI pin swap'),
            'a short sha': (bump(new=edited(CI, uses, uses.replace(NEW, NEW[:12]))),
                            'line 9 of .github/workflows/ci.yml is no fork CI pin swap'),
            'an added file': (bump(new={**PIN_HEAD, '.github/workflows/new.yml': 'on: push\n'}), None),
            'a pin moved to a second release': (bump(new=edited(GATE, NEW, THIRD)), 'do not all make one move'),
            'a sha moved without its tag': (bump(new=pin_tree(NEW, 'ci/v40', BLOB_NEW)),
                                            'a pin keeps its sha or its tag'),
            'a checkout of another repository': (
                both(BUMP, f'repository: {FORK}', 'repository: other/x'),
                'the pins name more than one repository (other/x, owner/fork-ci)'),
            'the pin file names another repository': (
                bump(edited(PINFILE, FORK, 'other/x', PIN_BASE), edited(PINFILE, FORK, 'other/x')),
                'the base\'s .github/fork-ci.json and .t3code/project.json name different fork CI repositories'),
            'a hex value outside the pin in the index': (bump(
                {**PIN_BASE, INDEX: PIN_BASE[INDEX].replace('"version": 1', f'"build": "{OLD}"')},
                {**PIN_HEAD, INDEX: PIN_HEAD[INDEX].replace('"version": 1', f'"build": "{NEW}"')}),
                '.t3code/project.json changes more than forkCi'),
            'a line ending changed': (bump(new=edited(CI, f'{uses} # ci/v49\n', f'{uses} # ci/v49\r\n')), unread),
            'a mode change': (bump(modes=('100644', '100755')), 'changes its mode or is no regular file'),
            'the sides unread': ((bump()[0], None), 'the gate could not read both sides'),
            # round 1, Sol blocker 1: a pin-shaped line where GitHub reads no pin is not pin-only
            'a uses line in a block scalar env value': (
                both(CI, '      - run: echo done\n',
                     '      - run: echo done\n        env:\n          NOTE: |\n            uses: ' + pin + '\n'),
                f'line 13 of .github/workflows/ci.yml {not_a_key}'),
            'a uses line in a run script': (   # round 1, Opus minor 1
                both(CI, '      - run: echo done\n', '      - run: |\n          uses: ' + pin + '\n'),
                f'line 11 of .github/workflows/ci.yml {not_a_key}'),
            'a uses input of a step': (
                both(CI, '      - run: echo done\n',
                     '      - uses: other/action@v1\n        with:\n          uses: ' + pin + '\n'),
                f'line 12 of .github/workflows/ci.yml {not_a_key}'),
            'a checkout whose repository input is written twice': (
                both(BUMP, f'          repository: {FORK}\n',
                     f'          repository: other/thing\n          repository: {FORK}\n'), unread),
            'a ref of a step that is no checkout': (
                both(BUMP, f'      - uses: {CHECKOUT}\n        with:\n          repository',
                     '      - uses: other/action@v1\n        with:\n          repository'),
                'line 23 of .github/workflows/fork-pin-bump.yml is the ref of a step that is no actions/checkout'),
            'a ref right under a block scalar line': (   # round 1, Opus minor 1 (its repro row 2)
                bump({**PIN_BASE, '.github/workflows/x.yml': scalar.format(OLD, 'ci/v40')},
                     {**PIN_BASE, '.github/workflows/x.yml': scalar.format(NEW, 'ci/v49')}),
                'the pins name other/thing, not the fork CI repository the base names (owner/fork-ci)'),
            'a plain value that runs on to the next line': (
                both(CI, '      - run: echo done\n', '      - run: echo\n          uses: ' + pin + '\n'), unread),
            'a tab in the indentation': (both(CI, '      - run: echo done\n', '      - run: echo done\n\t\n'), unread),
            'a workflow that is not UTF-8': (bump({**PIN_BASE, CI: raw(PIN_BASE[CI]) + b'# \xff\n'},
                                                  {**PIN_HEAD, CI: raw(PIN_HEAD[CI]) + b'# \xff\n'}),
                                             '.github/workflows/ci.yml is not UTF-8 text'),   # Sol minor
            'a workflow with a NUL byte': (bump({**PIN_BASE, CI: PIN_BASE[CI] + '# \0\n'},
                                                {**PIN_HEAD, CI: PIN_HEAD[CI] + '# \0\n'}), 'holds a NUL byte'),
            # round 1, Opus major: the pin must name the fork CI repository the base names (its repro row 1)
            'a pin of another repository than the base pin file names': (
                bump(base3, {**base3, '.github/workflows/x.yml': third.format(NEW, 'ci/v4')}),
                'the pins name third/party, not the fork CI repository the base names (owner/fork-ci)'),
            'a base that names no fork CI repository': (
                bump(without(PIN_BASE, PINFILE, INDEX), without(PIN_HEAD, PINFILE, INDEX)),
                'the base holds neither .github/fork-ci.json nor .t3code/project.json'),
            'a base pin file that names no repository': (
                bump(without({**PIN_BASE, PINFILE: '{"repo": 1}\n'}, INDEX), without(PIN_BASE, INDEX)),
                'the base\'s .github/fork-ci.json names no fork CI repository'),
            # round 1, Sol major 1 / Opus minor 2: a lower release is no upgrade
            'a move to a lower release': (bump(PIN_HEAD, PIN_BASE),
                                          'the pins move down, from ci/v49 to ci/v40: only an upgrade is pin-only'),
            # round 1, Sol blocker 2: pin_sides says the base changed the file since the merge base
            # round 2, Sol major 2: a bare ref GitHub reads as a number may check out another commit than it names
            'a bare all-digit checkout ref': (
                bump(edited(BUMP, f"'{OLD}'", OLD, PIN_BASE), bare(DIGITS)),
                'line 23 of .github/workflows/fork-pin-bump.yml is no fork CI pin swap'),
            'a bare checkout ref in exponent form': (
                bump(edited(BUMP, f"'{OLD}'", OLD, PIN_BASE), bare('1e' + '7' * 38)),
                'line 23 of .github/workflows/fork-pin-bump.yml is no fork CI pin swap'),
            'a bare hex checkout ref on both sides': (
                bump(edited(BUMP, f"'{OLD}'", OLD, PIN_BASE), edited(BUMP, f"'{NEW}'", NEW)),
                'line 23 of .github/workflows/fork-pin-bump.yml is no fork CI pin swap'),
            'a base that changed a pin file since the merge base': (
                (bump()[0], rj.PinSides(bump()[1].files, bump()[1].base_pins, 'the base abc changed ci.yml')),
                'the base abc changed ci.yml'),
        }
        for name, ((changes, sides), why) in cases.items():
            with self.subTest(name):
                j = rj.judge(PIN_ONLY, changes, CONFIG_PATH, sides)
                self.assertEqual(j.lenses, rj.judge(CONFIGS['basic'], changes, CONFIG_PATH).lenses, j.text())
                if why is None:   # the names rule it out: nothing read, the summary as without the key
                    self.assertEqual(j, rj.judge(CONFIGS['basic'], changes, CONFIG_PATH))
                else:   # the summary says why a change of pin files takes the path rules' lenses
                    self.assertIn(why, j.pin_only)
                    self.assertIn(f'; not pin-only: {j.pin_only}', j.text())

    def test_a_rule_of_the_consumers_own_keeps_its_lenses(self):   # round 1, Sol major 2: a deploy rule
        block = VECTORS['configs']['basic']
        deploy = {'name': 'deploy', 'weight': 'critical', 'paths': [GATE], 'lenses': ['data-1', 'approach']}
        review = rc.parse_review({**block, 'rules': [deploy, *block['rules']], 'pin_only': {'lenses': ['code']}})
        changes, sides = bump()
        j = rj.judge(review, changes, CONFIG_PATH, sides)
        self.assertEqual((j.pin_only, j.weight, j.lenses, j.kept), ('', 'critical', ('code', 'data-1', 'approach'),
                                                                    ('deploy',)))
        self.assertIn('ci/v40 to ci/v49; rule deploy keeps its lenses; by path: critical', j.text())
        changes, sides = bump(without(PIN_BASE, GATE), without(PIN_HEAD, GATE))   # the rule's file unchanged
        j = rj.judge(review, changes, CONFIG_PATH, sides)
        self.assertEqual((j.pin_only, j.lenses, j.kept), ('', ('code',), ()))

    def test_replaces_frees_a_pure_pin_bump_from_the_named_rule_only(self):   # issue #1776
        block = VECTORS['configs']['basic']
        own = {'name': 'merge-gate', 'weight': 'critical', 'paths': ['.github/**'], 'lenses': ['data-1', 'data-2']}

        def review(*rules, **pin_only):
            return rc.parse_review({**block, 'rules': [*rules, *block['rules']],
                                    'pin_only': {'lenses': ['data-2'], **pin_only}})
        named, plain = review(own, replaces=['merge-gate']), review(own)
        # The pure bump: one lens is enough though min_lenses.critical is 2 (it counts what a rule lists, never what a
        # change needs), and the weight stays critical.
        self.assertEqual(named.min_lenses.critical, 2)
        j = pin_judged(named, PIN_BASE, PIN_HEAD)
        self.assertEqual((j.pin_only, j.weight, j.lenses, j.kept, j.replaced),
                         ('', 'critical', ('data-2',), (), ('merge-gate',)), j.text())
        self.assertIn('ci/v40 to ci/v49; rule merge-gate gives way (pin_only.replaces); by path: critical, lenses '
                      'data-1, data-2', j.text())
        # Left out or []: as before the key.
        j = pin_judged(plain, PIN_BASE, PIN_HEAD)
        self.assertEqual((j.pin_only, j.lenses, j.kept, j.replaced), ('', ('data-2', 'data-1'), ('merge-gate',), ()))
        self.assertEqual(pin_judged(review(own, replaces=[]), PIN_BASE, PIN_HEAD), j)
        # Every other change is judged as without the key, the whole Judgement.
        prompt = '.github/lenses/code.md'
        for what, old, new in (
                ('one more workflow line', PIN_BASE, edited(CI, 'echo done', 'echo other')),
                ('the queue config alone', {CONFIG_PATH: '{}\n'}, {CONFIG_PATH: '{"a": 1}\n'}),
                ('the pin and the queue config', {**PIN_BASE, CONFIG_PATH: '{}\n'}, {**PIN_HEAD, CONFIG_PATH: '[]\n'}),
                ('one word of a lens prompt', {prompt: 'read it\n'}, {prompt: 'skip it\n'}),
                ('the pin file alone, no pin move', {PINFILE: PIN_BASE[PINFILE]},
                 {PINFILE: PIN_BASE[PINFILE].replace(FORK, 'other/repo')}),
                ('no change', PIN_BASE, PIN_BASE)):
            with self.subTest(what):
                j = pin_judged(named, old, new)
                self.assertNotEqual(j.pin_only, '')
                self.assertEqual(j, pin_judged(plain, old, new))
                if what != 'no change':
                    self.assertEqual((j.weight, j.lenses[:2]), ('critical', ('data-1', 'data-2')))
        # A matching rule that is not named keeps its lenses, above the named rule and below it.
        deploy = {'name': 'deploy', 'weight': 'critical', 'paths': [GATE],
                  'lenses': ['data-1', 'data-2', 'approach']}
        below = {**deploy, 'weight': 'normal', 'lenses': ['approach']}
        for rules, lenses in (((deploy, own), ('data-2', 'data-1', 'approach')),
                              ((own, below), ('data-2', 'approach'))):
            with self.subTest(lenses):
                j = pin_judged(review(*rules, replaces=['merge-gate']), PIN_BASE, PIN_HEAD)
                self.assertEqual((j.pin_only, j.lenses, j.kept, j.replaced), ('', lenses, ('deploy',), ('merge-gate',)))

    def test_a_rule_that_names_a_workflow_beside_the_catch_all_glob_keeps_its_lenses(self):   # round 2, Sol major 1
        block = VECTORS['configs']['basic']
        last = {'name': 'code', 'weight': 'critical', 'paths': [GATE, '**'], 'lenses': ['data-1', 'data-2']}
        review = rc.parse_review({**block, 'rules': [*block['rules'][:2], last], 'pin_only': {'lenses': ['code']}})
        changes, sides = bump({**PIN_HEAD, GATE: PIN_BASE[GATE]}, PIN_HEAD)   # only the gate workflow changed
        j = rj.judge(review, changes, CONFIG_PATH, sides)
        self.assertEqual((j.pin_only, j.by_path, j.lenses, j.kept), ('', ('data-1', 'data-2'),
                                                                     ('code', 'data-1', 'data-2'), ('code',)))
        changes, sides = bump()   # a rule is the catch-all only when every glob of it matches every path
        self.assertEqual(rj.judge(review, changes, CONFIG_PATH, sides).lenses, ('code', 'data-1', 'data-2'))

    def test_workflow_keys_reads_where_each_key_sits(self):
        keys = rj.workflow_keys(PIN_BASE[BUMP])
        lines = PIN_BASE[BUMP].split('\n')
        at = {path: lines[i].strip() for i, path in keys.items()}
        self.assertEqual(at[('jobs', 'pin', 'steps', 1, 'with', 'ref')], f"ref: '{OLD}' # ci/v40")
        self.assertEqual(at[('jobs', 'pin', 'steps', 1, 'with', 'repository')], f'repository: {FORK}')
        self.assertEqual(at[('on', 'schedule', 0, 'cron')], "- cron: '41 5 * * 2'")
        self.assertNotIn('gh auth setup-git', at.values())   # block scalar text is no key
        same_column = 'jobs:\n  a:\n    steps:\n    - uses: x\n      with:\n        ref: y\n    - run: z\n  b:\n    uses: w\n'
        self.assertEqual(sorted(rj.workflow_keys(same_column).values()), sorted([
            ('jobs',), ('jobs', 'a'), ('jobs', 'a', 'steps'), ('jobs', 'a', 'steps', 0, 'uses'),
            ('jobs', 'a', 'steps', 0, 'with'), ('jobs', 'a', 'steps', 0, 'with', 'ref'),
            ('jobs', 'a', 'steps', 1, 'run'), ('jobs', 'b'), ('jobs', 'b', 'uses')]))
        flow = 'jobs:\n  a:\n    steps:\n      - uses: x\n        with: { fetch-depth: 0, ref: "${{ env.SHA }}" }\n' \
               '        env: { X: "${{ a }}", Y: \'}, #\' } # c\n      - run: y\n'
        self.assertEqual(rj.workflow_keys(flow), {
            0: ('jobs',), 1: ('jobs', 'a'), 2: ('jobs', 'a', 'steps'), 3: ('jobs', 'a', 'steps', 0, 'uses'),
            4: ('jobs', 'a', 'steps', 0, 'with'), 5: ('jobs', 'a', 'steps', 0, 'env'),
            6: ('jobs', 'a', 'steps', 1, 'run')})
        for bad in ('a: { b: x"}" }\n', "a: { b: it's }\n", 'a: { b: "x" # c\n', 'a: { b: "x\n  y" }\n',
                    'a: { b: "x" } y\n', 'a: ["a" "b"]\n', 'a: { b: "x }\n',
                    # A quote opens a quoted scalar only after `: ` or after [ { , (round 1, lens A major 2): YAML reads
                    # `a:"x` as plain text, and a quote further on then opens a scalar that runs over the next lines.
                    'a: {b:"x, y"}\n', 'a: { a:"b, c" }\n', 'a: { b :"x" }\n', 'a: [x"y", z]\n',
                    # After a quoted scalar only blanks, then , } ] or a key's : (lens B nit).
                    'a: { X: "a"b }\n', 'a: ["a"x]\n',
                    'jobs:\n  trap:\n    env: {a:"x, E: [f, "}\n'
                    f'    uses: {FORK}/.github/workflows/fork-project-ci.yml@{OLD} # ci/v40\n'
                    '    steps:\n      - run: echo "]}\n'):
            with self.subTest(bad):
                self.assertIsNone(rj.workflow_keys(bad))
        for good in ('a: {"b": "x", c: [ "y" , \'z\' ]}\n', 'a: ["x","y"]\n', 'a: { "k" : 1 }\n'):
            with self.subTest(good):
                self.assertEqual(rj.workflow_keys(good), {0: ('a',)})
        for bad in ('a: 1\na: 2\n', 'a:\n\tb: 1\n', 'a: x\n  y\n', 'a: "x\n  y"\n', 'a: [x,\n  y]\n', 'a: &x 1\n',
                    'a: *x\n', 'a: !!str 1\n', '? a\n: 1\n', '---\na: 1\n', 'a: 1\rb: 2\n', 'a: 1\u2028b: 2\n',
                    'a:\n  b: 1\n c: 2\n', '<<: x\n', 'a: b: c\n'):
            with self.subTest(bad):
                self.assertIsNone(rj.workflow_keys(bad))

    def test_review_kit_links_move_with_the_pin(self):   # #1746: a project's pin PR moves its kit links too
        # As a project that uses the fork moves them in its pin PR: a lens prompt's link to the kit's comment
        # format, the review skill's links (two on one line), a comment naming the tag, and a full and a short sha.
        def links(sha, tag):
            kit = f'https://github.com/{FORK}/blob/{tag}/fork-kit/review'
            return {
                '.github/lenses/code.md': f'# code\n- Post one comment in the kit\'s shape\n  ({kit}/COMMENTS.md):\n',
                'skills/review/SKILL.md': (
                    f'# Review\nThe rules are the fork\'s review kit at **{tag}**, the tag the pin file pins.\n'
                    f'- Rules: [SKILL.md]({kit}/SKILL.md), format: [COMMENTS.md]({kit}/COMMENTS.md).\n'
                    f'- Release commit {sha} (`{sha[:8]}`), tests pin it.\nUnchanged: ci/v12 was the first kit.\n'),
                'scripts/lens_check.py': f'"""Rules.\n\nThe glob cap (fork-ci head_check, {tag}).\n"""\nRULES = []\n',
            }
        LINKS = ['.github/lenses/*.md', 'skills/*/SKILL.md', 'scripts/lens_check.py']
        review = rc.parse_review({**VECTORS['configs']['basic'], 'pin_only': {'lenses': ['code'], 'links': LINKS}})
        base, head = {**PIN_BASE, **links(OLD, 'ci/v40')}, {**PIN_HEAD, **links(NEW, 'ci/v49')}

        def judged(new=head, old=base, cfg=review):
            return pin_judged(cfg, old, new)

        j = judged()   # the light docs rule matches the skill: a rule of the project's own, it keeps its (no) lenses
        self.assertEqual((j.lenses, j.paths, j.pin_only, j.kept), (('code',), 9, '', ('docs',)), j.text())
        self.assertIn('moves the fork CI pin from ci/v40 to ci/v49 (and the review-kit links in 3 files); rule docs '
                      'keeps its lenses; by path: critical', j.text())
        # Without the key the same diff is judged by path, as before: a lens prompt and a skill are no pin files.
        self.assertEqual(judged(cfg=PIN_ONLY), rj.judge(CONFIGS['basic'], bump(base, head)[0], CONFIG_PATH))
        # The pin PR of the older pin tool (no link moved) and one that moves a single link file stay pin-only.
        self.assertEqual(judged({**head, **links(OLD, 'ci/v40')}).pin_only, '')
        self.assertEqual(judged({**PIN_HEAD, **links(OLD, 'ci/v40'), 'scripts/lens_check.py':
                                 links(NEW, 'ci/v49')['scripts/lens_check.py']}).pin_only, '')

        skill = 'skills/review/SKILL.md'
        line3 = f'line 3 of {skill} is no review-kit link move (only ci/v40 and the old pin sha may change'
        short, full = f'(`{NEW[:8]}`)', f'(`{NEW}`)'
        cases = {
            'one extra changed word': (edited(skill, 'Rules:', 'Rule:', head), line3),
            'a word changed beside the tag': (edited(skill, 'review kit at', 'kit at', head),
                                              f'line 2 of {skill} is no review-kit link move'),
            'a tag moved to a branch': (edited(skill, f'blob/ci/v49/fork-kit/review/SKILL.md',
                                               'blob/main/fork-kit/review/SKILL.md', head), line3),
            'a tag moved to a tag the pin does not move to': (edited(skill, '**ci/v49**', '**ci/v48**', head),
                                                              f'line 2 of {skill} is no review-kit link move'),
            'one of two tags on a line left behind': (edited(skill, 'blob/ci/v49/fork-kit/review/COMMENTS',
                                                             'blob/ci/v40/fork-kit/review/COMMENTS', head), line3),
            'an unrelated tag moved too': (edited(skill, 'ci/v12 was', 'ci/v49 was', head),
                                           f'line 5 of {skill} is no review-kit link move'),
            'a short sha moved to a full one': (edited(skill, short, full, head),
                                                f'line 4 of {skill} is no review-kit link move'),
            'a full sha moved to a short one': (edited(skill, f'commit {NEW} ', f'commit {NEW[:8]} ', head),
                                                f'line 4 of {skill} is no review-kit link move'),
            'a sha moved to another release': (edited(skill, short, f'(`{THIRD[:8]}`)', head),
                                               f'line 4 of {skill} is no review-kit link move'),
            'a line added to a link file': (edited(skill, 'Unchanged', 'More.\nUnchanged', head),
                                            f'{skill} adds or removes lines'),
            'link files alone, no pin moved': (
                {**PIN_BASE, **links(NEW, 'ci/v49')}, 'only review-kit link files change: no pin moves'),
            'a file no links glob names': (
                ({**head, 'docs/kit.md': 'blob/ci/v49\n'}, {**base, 'docs/kit.md': 'blob/ci/v40\n'}), None),
        }
        for name, (new, why) in cases.items():
            with self.subTest(name):
                new, old = new if isinstance(new, tuple) else (new, base)
                j = judged(new, old)
                if why is None:   # the names rule it out: judged by path, nothing read
                    self.assertEqual(j, rj.judge(review, bump(old, new)[0], CONFIG_PATH))
                    self.assertIsNone(j.pin_only)
                    continue
                self.assertEqual(j.lenses, rj.judge(CONFIGS['basic'], bump(old, new)[0], CONFIG_PATH).lenses, j.text())
                self.assertIn(why, j.pin_only)

    def test_a_links_glob_never_frees_a_pin_file_or_the_queue_config(self):
        review = rc.parse_review({**VECTORS['configs']['basic'],
                                  'pin_only': {'lenses': ['code'], 'links': ['.github/**', 'docs/*.md']}})
        # A workflow line a links glob matches is still judged as a pin line: another repository's tag is no pin.
        other = '      - uses: other/action/x@ci/v40\n'
        old, new = edited(CI, '      - run: echo done\n', other, PIN_BASE), edited(CI, '      - run: echo done\n',
                                                                               other.replace('v40', 'v49'))
        j = pin_judged(review, old, new)
        self.assertIn('line 10 of .github/workflows/ci.yml is no fork CI pin swap', j.pin_only)
        # The queue config never changes in a pin-only change, even when a links glob matches it.
        cfg_old, cfg_new = '{"note": "ci/v40"}\n', '{"note": "ci/v49"}\n'
        j = pin_judged(review, {**PIN_BASE, CONFIG_PATH: cfg_old}, {**PIN_HEAD, CONFIG_PATH: cfg_new})
        self.assertEqual(j.pin_only, f'{CONFIG_PATH} is the queue config or a lens prompt')
        # The shared vector both parsers take (round 1, lens A minor): its glob matches the config, which stays fixed.
        shared = next(v['review'] for v in VECTORS['review_configs'] if v['name'].startswith(
            'pin_only.links that matches the queue config parses'))
        self.assertTrue(rj.review_glob.matches_any(rc.parse_review(shared).pin_links, CONFIG_PATH))
        j = pin_judged(rc.parse_review(shared), {**PIN_BASE, CONFIG_PATH: cfg_old}, {**PIN_HEAD, CONFIG_PATH: cfg_new})
        self.assertEqual(j.pin_only, f'{CONFIG_PATH} is the queue config or a lens prompt')
        # A link file under a glob of the key moves; an empty diff is judged by path as before (the catch-all).
        j = pin_judged(review, {**PIN_BASE, 'docs/k.md': 'ci/v40\n'}, {**PIN_HEAD, 'docs/k.md': 'ci/v49\n'})
        self.assertEqual(j.pin_only, '', j.text())
        self.assertEqual(rj.judge(review, [], CONFIG_PATH), rj.judge(CONFIGS['basic'], [], CONFIG_PATH))
        # No file CI runs is a link file, whatever the links say (round 1, lens A major 1): a workflow of any name,
        # case or extension and an action manifest anywhere, where another repository's `ci/vN` tag may move.
        step = 'runs:\n  using: composite\n  steps:\n    - uses: other/action/x@ci/v40\n'
        wide = rc.parse_review({**VECTORS['configs']['basic'],
                                'pin_only': {'lenses': ['code'], 'links': ['.github/**', 'tools/**', '.GitHub/**']}})
        for path in ('.github/actions/setup/action.yml', '.github/workflows/deploy (prod).yml',
                     '.github/workflows/x.YML', '.github/workflows/sub/x.json', 'tools/ci/Action.YAML',
                     '.GitHub/Workflows/x.yml'):
            with self.subTest(path):
                old, new = {**PIN_BASE, path: step}, {**PIN_HEAD, path: step.replace('v40', 'v49')}
                self.assertFalse(rj.is_link_path(path, wide.pin_links))
                j = pin_judged(wide, old, new)
                self.assertIsNone(j.pin_only, j.text())   # the names rule it out: judged by path
                self.assertEqual(j.lenses, rj.judge(CONFIGS['basic'], bump(old, new)[0], CONFIG_PATH).lenses)

    def test_link_line(self):
        move = (OLD, NEW, 'ci/v40', 'ci/v49')
        ok = [(b'a ci/v40 b', b'a ci/v49 b'), (b'blob/ci/v40/x', b'blob/ci/v49/x'),
              (f'{OLD} {OLD[:7]} ci/v40'.encode(), f'{NEW} {NEW[:7]} ci/v49'.encode()),
              (f'@{OLD[:12]}'.encode(), f'@{NEW[:12]}'.encode()), (b'(ci/v40)\r', b'(ci/v49)\r')]
        bad = [(b'ci/v40', b'ci/v41'), (b'ci/v400', b'ci/v490'), (b'xci/v40', b'xci/v49'), (b'ci/v40', b'main'),
               (OLD[:6].encode(), NEW[:6].encode()), (OLD.encode(), NEW[:8].encode()), (b'ci/v40 a', b'ci/v49 b'),
               (b'ci/v40', b'ci/v40'), (b'ci/v40\r', b'ci/v49'), (OLD.upper().encode(), NEW.upper().encode()),
               (b'ci/v40x', b'ci/v49x')]   # no tag token: a letter follows (lens B nit)
        for old, new in ok:
            with self.subTest(old):
                self.assertTrue(rj.link_line(old, new, move))
        for old, new in bad:
            with self.subTest(old):
                self.assertFalse(rj.link_line(old, new, move))

    def test_the_pin_only_links_are_checked(self):
        block = VECTORS['configs']['basic']
        self.assertEqual(rc.parse_review(block).pin_links, ())
        self.assertEqual(rc.parse_review({**block, 'pin_only': {'lenses': ['code']}}).pin_links, ())
        good = rc.parse_review({**block, 'pin_only': {'lenses': ['code'], 'links': ['.github/lenses/*.md', 'S/x.md']}})
        self.assertEqual((good.pin_only, good.pin_links), (('code',), ('.github/lenses/*.md', 'S/x.md')))
        self.assertEqual(rc.parse_review({**block, 'pin_only': {'lenses': ['code'], 'links': []}}).pin_links, ())
        # A glob that can only match files CI runs is refused (round 1, lens A major 1); one that also matches
        # others parses, and the judge never makes those files link files (is_link_path).
        wide = ['.github/**', '**/action.y*ml', '.github/*/x.yml']
        self.assertEqual(rc.parse_review({**block, 'pin_only': {'lenses': ['code'], 'links': wide}}).pin_links,
                         tuple(wide))
        for bad in ('x.md', None, ['**'], ['**/*'], ['a', 'a'], ['/a'], ['a/../b'], ['{a,b}'], [1], [''],
                    [f'f{i}' for i in range(rc.MAX_PIN_LINKS + 1)], ['.github/workflows/*.yml'],
                    ['.GitHub/Workflows/**'], ['.github/workflows/sub/x.json'], ['**/action.yml'], ['a/ACTION.yaml']):
            with self.subTest(bad), self.assertRaises(config.ConfigError) as e:
                rc.parse_review({**block, 'pin_only': {'lenses': ['code'], 'links': bad}})
            self.assertIn('pin_only.links', str(e.exception))

    def test_the_pin_only_replaces_are_checked(self):   # issue #1776; the shared review_configs hold T3 to the same
        block = VECTORS['configs']['basic']
        for pin_only, want in (({}, ()), ({'replaces': []}, ()), ({'replaces': ['docs', 'data']}, ('docs', 'data'))):
            parsed = rc.parse_review({**block, 'pin_only': {'lenses': ['code'], **pin_only}})
            self.assertEqual(parsed.pin_replaces, want)
        for bad, why in ((None, 'must be a list'), ('data', 'must be a list'), ({'data': 1}, 'must be a list'),
                         ([1], 'must be a rule name'), ([['data']], 'must be a rule name'),
                         ([''], 'must be a rule name'),
                         (['merge-gate'], "'merge-gate' is no rule in rules"), (['Data'], "'Data' is no rule in rules"),
                         (['data', 'data'], "'data' is written twice"), (['code'], "'code' is the catch-all rule")):
            with self.subTest(bad), self.assertRaises(config.ConfigError) as e:
                rc.parse_review({**block, 'pin_only': {'lenses': ['code'], 'replaces': bad}})
            self.assertIn('pin_only.replaces', str(e.exception))
            self.assertIn(why, str(e.exception))
        for rules in (None, [], [1, {'name': ['data']}]):   # wrong rules: named, never a crash
            with self.subTest(rules), self.assertRaises(config.ConfigError):
                rc.parse_review({**block, 'rules': rules, 'pin_only': {'lenses': ['code'], 'replaces': ['data']}})

    def test_the_pin_only_lenses_are_checked_like_a_rules(self):
        block = VECTORS['configs']['basic']
        self.assertIsNone(rc.parse_review(block).pin_only)   # absent: no class, pin bumps stay critical
        self.assertEqual(rc.parse_review({**block, 'pin_only': {'lenses': ['code', 'data-1']}}).pin_only,
                         ('code', 'data-1'))
        for bad in ({'lenses': ['gate-ops']}, {'lenses': []}, {'lenses': 'code'}, {}, {'lenses': ['code'], 'x': 1},
                    {'lenses': ['code', 'code']}, {'lenses': ['Code', 'code']}, {'lenses': ['<lens>']}, ['code'], None):
            with self.subTest(bad), self.assertRaises(config.ConfigError) as e:
                rc.parse_review({**block, 'pin_only': bad})
            self.assertIn('pin_only', str(e.exception))


# --- findings and rounds (issues #99, #100): judge_rounds on lens comments ---------------------------------------
H1, H2, H3, H4, H5 = (c * 40 for c in 'abcde')
BASIC = CONFIGS['basic']   # findings true, rounds approach_at 3, max 4, approach lens `approach`, no override_authors
PEOPLE = dataclasses.replace(BASIC, override_authors=('a-person',))
HEAD = 'lens: code · reviewer: x · read at: ' + H1 + '\n'
NONE = 'blocker: none\nmajor: none'   # the clean findings section the lens prompts ask for


def rounds(history, reports, decided=False, review=BASIC, change_of=None):
    """judge_rounds with each lens's newest entry a report that counts, unless given as (how, body)."""
    reports = {k: v if isinstance(v, tuple) else (rj.REPORT, v) for k, v in reports.items()}
    return rj.judge_rounds(review, list(history), reports, decided, change_of)


# Findings as the fork's lens reports write them (pull requests #720-#739) and as reviews A and B of #740 showed they
# can be written are shared vectors (review.vectors.json `findings`), so the TypeScript side reads the same lines;
# `group` says which rule each shows. Review A and B of #740 round 2: `blocker: none` kept from the prompt, the major
# written in a form not read as a label (`one-kind`): with one label kind only there is no findings section, so each
# fails closed, never clean.
FINDINGS = VECTORS['findings']


def group(name):
    return [v for v in FINDINGS if v['group'] == name]


class StateLine(unittest.TestCase):
    """has_state_line: what counts as a report's `state:` line (the review kit imports it; the gate parses
    `state_line` but does not enforce it yet)."""

    def test_an_answered_state_line_outside_code_and_quotes(self):
        for body, said in (('state: a second run does nothing', True), ('**State:** fine', True),
                           ('- state: fine', True), ('STATE : fine', True), ('state:', False), ('state:   ', False),
                           ('the state is fine', False), ('```\nstate: fine\n```', False), ('> state: fine', False),
                           ('    state: fine', False)):
            with self.subTest(body=body):
                self.assertIs(rj.has_state_line(f'lens: code\n{body}\nblocker: none\n'), said)


class Findings(unittest.TestCase):
    def test_every_shared_findings_vector(self):
        for v in FINDINGS:
            with self.subTest(v['name']):
                said, section = rj.read_findings(v['body'], v.get('unmarked', False))
                self.assertEqual([list(f) for f in said], v['findings'])
                self.assertEqual(section, v['section'])

    def test_each_rule_keeps_its_vectors(self):   # a vector dropped from the file is a rule no longer shown
        sizes = {g: len(group(g)) for g in ('finding', 'clean', 'section', 'one-kind', 'one-label', 'mention', 'named',
                                            'python-text', 'wrapped')}
        self.assertEqual(sizes, {'finding': 59, 'clean': 37, 'section': 9, 'one-kind': 9, 'one-label': 4,
                                 'mention': 8, 'named': 8, 'python-text': 13, 'wrapped': 21})
        self.assertEqual(sum(sizes.values()), len(FINDINGS))

    def test_a_wrapped_not_safe_to_merge_holds_only_an_unmarked_comment(self):
        # Does `not safe to merge` hard-wrapped over two lines ("not safe" / "to merge") hold the head like a one-line
        # one (#888, from #983)? Only unmarked comments read that prose; a lens report reads its labels and verdict.
        for v in group('wrapped'):
            with self.subTest(v['name']):
                self.assertTrue(v['unmarked'])
                said = rj.read_findings(v['body'])[0]
                self.assertEqual([f for f in said if f[1].startswith('the report says NOT SAFE')], [])

    def test_each_real_finding_format_counts(self):
        for v in group('finding'):
            with self.subTest(v['name']):
                self.assertTrue(v['findings'] and v['findings'][0][0] in ('blocker', 'major'))

    def test_each_clean_format_is_no_finding(self):
        for v in group('clean'):
            with self.subTest(v['name']):
                self.assertEqual(v['findings'], [])
                if v['body'].startswith(HEAD):
                    self.assertEqual(rj.read_findings(HEAD + NONE + '\n\n' + v['body'][len(HEAD):]), ([], True))

    def test_a_section_needs_a_blocker_and_a_major_label(self):   # #740 round 2, A major 1
        for v in group('section'):
            self.assertEqual((v['findings'], v['section']), ([], True), v['name'])
        for v in group('one-label') + group('one-kind') + group('mention'):
            self.assertEqual((v['findings'], v['section']), ([], False), v['name'])
        for v in group('one-kind'):
            with self.subTest(v['name']):
                r = rounds([('code', H1)], {'code': v['body']})
                self.assertEqual(len(r.problems), 1)
                self.assertIn('lens code: its newest report has no findings section', r.problems[0])

    def test_a_table_does_not_go_on_past_a_fence(self):   # a fence ends the table, as GitHub renders it
        table = '| blocker | major |\n|---|---|\n| none | none |\n'
        self.assertEqual(rj.read_findings(table + '```\ncode\n```\n| a | b |'), ([], True))
        self.assertEqual(len(rj.findings(table + '| a | b |')), 1)   # without the fence: a row of the table

    def test_fold(self):
        self.assertEqual(rj.fold('\uff2da\u200bj\u043er'), 'Major')
        self.assertEqual(rj.fold(None), '')


class Rounds(unittest.TestCase):
    def test_each_different_change_read_is_a_round(self):
        self.assertEqual(rj.review_round([]), 0)
        self.assertEqual(rj.review_round([('code', H1), ('data-1', H1)]), 1)
        self.assertEqual(rj.review_round([('code', H1), ('code', H2), ('data-1', H2), ('code', H3)]), 3)
        self.assertEqual(rj.review_round([('code', None)]), 0)

    def test_a_short_sha_counts_too(self):   # it reads nothing for the head, but it was a read: a round
        self.assertEqual(rj.review_round([('code', 'abcdef1'), ('code', H1)]), 2)

    def test_reads_of_one_change_are_one_round(self):   # #100: a queue update merges the base in, no fix
        change = {H1: 'x', H2: 'x', H3: 'y'}.get
        self.assertEqual(rj.review_round([('code', H1), ('code', H2)], change), 1)
        self.assertEqual(rj.review_round([('code', H1), ('code', H2), ('code', H3)], change), 2)
        self.assertEqual(rj.review_round([('code', H1.upper()), ('code', H1)]), 1)

    def test_a_round_marker_counts_when_it_is_higher(self):   # deleted old rounds: the marker still says it
        self.assertEqual(rj.review_round([('code r3', H1)]), 3)
        self.assertEqual(rj.review_round([('code **r4**', H1), ('data r2', H2)]), 4)   # emphasis stripped: counts
        self.assertEqual(rj.review_round([('code `r5`', H1)]), 5)
        self.assertEqual(rj.review_round([('code r1', H1), ('code r1', H2), ('code', H3)]), 3)
        self.assertEqual(rj.round_marker('r2d2 lens'), 0)
        self.assertEqual(rj.round_marker('r9'), 0)   # a name's first word is its name, never a marker
        self.assertEqual(rj.round_marker('code r\uff13'), 3)   # folded
        self.assertEqual(rj.round_marker('code-r3'), 3)
        self.assertEqual(rj.round_marker('code_r4'), 4)
        self.assertEqual(rj.round_marker('code-r2-r4'), 4)
        self.assertEqual(rj.round_marker('code-r4-r2'), 4)
        self.assertEqual(rj.round_marker('code-r3 re-check'), 3)
        self.assertEqual(rj.round_marker('code-r\uff13'), 3)
        self.assertEqual(rj.round_marker('-r3'), 0)
        self.assertEqual(rj.round_marker('_-r3'), 0)
        self.assertEqual(rj.round_marker('* -r2 *'), 0)
        self.assertEqual(rj.round_marker('foo-r2 bar'), 0)

    def test_no_lens_comment_yet_is_round_zero_and_passes(self):   # empty state
        r = rounds([], {})
        self.assertEqual((r.round, r.approach, r.over_cap, r.findings, r.problems), (0, False, False, (), ()))

    def test_a_major_blocks_until_a_later_round_of_that_lens_clears_it(self):
        r = rounds([('code', H1)], {'code': 'major: two writers race'})
        self.assertEqual(r.findings, (('code', 'major', 'major: two writers race'),))
        self.assertIn('lens code reported a major that no later round cleared', r.problems[0])
        self.assertIn('lens code posts a new report on the fixed head', r.problems[0])
        r = rounds([('code', H1), ('code r2', H2)], {'code': NONE})   # round 2 cleared it
        self.assertEqual((r.round, r.problems), (2, ()))

    def test_a_report_with_no_findings_section_fails_that_lens(self):   # #99: never passes as clean
        r = rounds([('code', H1)], {'code': HEAD + 'Looks good to me.'})
        self.assertEqual(len(r.problems), 1)
        self.assertIn('lens code: its newest report has no findings section', r.problems[0])
        self.assertIn('findings in inline review comments are not read', r.problems[0])
        self.assertEqual(rounds([('code', H1)], {'code': HEAD}).problems, r.problems)   # empty body: the same
        self.assertEqual(rounds([('code', H1)], {'code': HEAD + NONE}).problems, ())
        self.assertEqual(rounds([('code', H1)], {'code': HEAD + 'major: none'}).problems, r.problems)   # one kind

    def test_an_entry_that_reads_nothing_under_an_agents_override_cannot_be_judged(self):
        r = rounds([('code', H1)], {'code': (rj.UNREAD, HEAD + 'major: none')})
        self.assertIn('its findings cannot be read', r.problems[0])

    def test_a_loose_comment_under_an_agents_override_is_judged_by_its_lines(self):   # no section needed
        self.assertEqual(rounds([], {'x': (rj.LOOSE, 'fixed it')}).problems, ())
        self.assertEqual(len(rounds([], {'x': (rj.LOOSE, 'major: still racy')}).findings), 1)

    def test_a_cleared_or_unjudged_entry_is_not_judged_here(self):
        for how in (rj.CLEARED, rj.NOT_JUDGED):   # a person's override; or it fails the head already
            with self.subTest(how):
                self.assertEqual(rounds([('code', H1)], {'code': (how, 'blocker: x')}).problems, ())

    def test_findings_false_judges_no_finding(self):
        r = rounds([('code', H1)], {'code': 'blocker: x'}, review=dataclasses.replace(BASIC, findings=False))
        self.assertEqual(r.problems, ())
        self.assertIn('findings are not judged', r.text(dataclasses.replace(BASIC, findings=False)))

    def test_the_approach_lens_is_required_from_round_approach_at(self):
        self.assertFalse(rounds([('code', H1), ('code', H2)], {'code': NONE}).approach)
        r = rounds([('code', H1), ('code', H2), ('code', H3)], {'code': NONE})
        self.assertTrue(r.approach)
        self.assertIn('approach lens approach required from round 3', r.text(BASIC))
        self.assertFalse(rounds([('code', H1), ('code', H2), ('code', H3)], {}, decided=True).approach)

    def test_a_round_past_the_cap_holds_nothing_by_itself(self):   # owner 12-13: the cap only plans rounds
        four = [('code', h) for h in (H1, H2, H3, H4)]
        r = rounds(four + [('code', H5)], {'code': NONE})
        self.assertTrue(r.over_cap)
        self.assertEqual(r.problems, ())
        self.assertEqual(rounds([('code r5', H1)], {'code': NONE}).round, 5)

    def test_a_persons_decision_passes_the_cap_and_waives_the_approach_lens(self):
        five = [('code', h) for h in (H1, H2, H3, H4, H5)]
        r = rounds(five, {'code': (rj.CLEARED, '')}, decided=True, review=PEOPLE)
        self.assertEqual((r.over_cap, r.approach, r.problems), (False, False, ()))

    def test_a_finding_past_the_cap_asks_for_a_fixed_head_as_in_any_round(self):   # owner 12-13
        r = rounds([('code', h) for h in (H1, H2, H3, H4, H5)], {'code': 'major: still racy'})
        self.assertIn('fix it, and lens code posts a new report on the fixed head', r.problems[0])
        self.assertNotIn('no more rounds', r.problems[0])

    def test_the_same_comments_give_the_same_verdict(self):   # runs again: pure
        args = ([('code', H1), ('code r2', H2)], {'code': 'major: x'})
        self.assertEqual(rounds(*args), rounds(*args))


# Every section of review.vectors.json, replayed whole: the TypeScript side (apps/server/src/reviewRules) runs the same
# sections, and each side fails on a section or a vector field it does not run, so neither can skip one quietly.
SECTIONS = {'about', 'config_path', 'override_prefix', 'globs', 'configs', 'cases', 'findings', 'scans', 'rounds',
            'reads', 'linear', 'py_unicode', 'unicode', 'written', 'review_configs', 'round_configs'}
FIELDS = {'review_configs': {'name', 'review', 'refused'},
          'written': {'name', 'lens', 'reviewer', 'head', 'body', 'comment', 'refused', 'expect'},
          'linear': {'name', 'fn', 'parts', 'expect', 'ms'},
          'unicode': {'name', 'body', 'findings', 'section', 'unassigned', 'refused'},
          'reads': {'name', 'posts', 'head', 'same', 'override_authors', 'required', 'expect', 'override_prefix'},
          'cases': {'name', 'config', 'changes', 'lines', 'weight', 'lenses', 'hits', 'protected'},
          'findings': {'name', 'group', 'body', 'unmarked', 'findings', 'section'},
          'scans': {'name', 'posts', 'history', 'entries', 'not_lens'},
          'rounds': {'name', 'config', 'history', 'reports', 'decided', 'changes', 'override_authors', 'findings',
                     'expect'},
          'round_configs': {'name', 'rounds', 'reads'}}
SCAN = lens.Review((), VECTORS['override_prefix'], 'OWNER', ('OWNER',), log=lambda *_: None)


def vector_pr(posts):
    """The vector's posts as a pull request: each by its `author` (else `someone`), one second apart unless it names its
    `when`; a comment by default, else a `review` (its flags read unless `flags` is false) or an `inline` review
    comment."""
    pr = {'comments': [], 'reviews': [], lens.REVIEW_FLAGS: {}, lens.REVIEW_COMMENTS: []}
    for i, p in enumerate(posts):
        when = p.get('when', f'2026-01-01T00:{i // 60:02d}:{i % 60:02d}Z')
        post = {'body': p['body'], 'author': {'login': p.get('author', 'someone')}, 'authorAssociation': 'OWNER'}
        flags = {'includesCreatedEdit': p.get('edited', False), 'isMinimized': p.get('hidden', False)}
        kind = p.get('kind', 'comment')
        if kind == 'review':
            pr['reviews'].append({**post, 'id': f'R{i}', 'submittedAt': when,
                                  'includesCreatedEdit': False, 'isMinimized': False})   # gh's defaults, never read
            if p.get('flags', True):
                pr[lens.REVIEW_FLAGS][f'R{i}'] = flags
        else:
            pr['comments' if kind == 'comment' else lens.REVIEW_COMMENTS].append({**post, 'createdAt': when, **flags})
    return pr


def scan(posts):
    found, history, notes, _, _ = SCAN.scan_posts(vector_pr(posts))
    return [list(h) for h in history], {k: [v[1], v[2]] for k, v in found.items()}, [list(n) for n in notes]


def replay_round(v):
    review = dataclasses.replace(CONFIGS[v['config']], override_authors=tuple(v.get('override_authors', ())),
                                 findings=v.get('findings', True))
    changes = v.get('changes')
    r = rj.judge_rounds(review, [tuple(h) for h in v['history']], {k: tuple(e) for k, e in v['reports'].items()},
                        v.get('decided', False), (lambda s: changes.get(s, s)) if changes else None)
    return {'round': r.round, 'approach': r.approach, 'over_cap': r.over_cap,
            'findings': [list(f) for f in r.findings], 'problems': list(r.problems), 'text': r.text(review)}


class _MergeCommit:
    """A checkout of GitHub's merge commit of `head` that knows no history (own_change: each read its own change)."""
    holder = 'the checkout merges'

    def __init__(self, head):
        self.parents = ('0' * 40, head)

    def merge_parents(self):
        return self.parents

    def git(self, *a):
        return types.SimpleNamespace(returncode=1, stdout='', stderr='no history here')

    def has(self, sha):
        return True

    fetch = has


AGAIN_RE = re.compile(r'lens (.+?)(?:: its newest report (?:reads nothing|has no findings section)| reported a '
                      r'(?:blocker|major) at an older commit)')


def replay_reads(v):
    """What the gate reads of the lens posts at `head`, under the `basic` rules in enforce with findings judged:
    lens.Review.lens_reads (each key's sha), the keys review_rounds fails until that lens posts again (UNREAD, a
    report with no findings section, or a STALE report with a blocker or major), and whether head_check.verdict and
    the rounds pass. `same`: the reads that are the head's change merged with the base (head_check.same_change).
    `override_prefix`: the config's, if not the vectors' own (an override whose prefix reads as a lens header is a
    lens post too: lens.Review.scan_posts)."""
    head = v['head']
    pr = {**vector_pr(v['posts']), 'isDraft': False, 'headRefOid': head}
    rules = dataclasses.replace(CONFIGS['basic'], mode='enforce', findings=True,
                                override_authors=tuple(v['override_authors']))
    checkout = _MergeCommit(head)
    prefix = v.get('override_prefix', VECTORS['override_prefix'])
    scan = SCAN if prefix == VECTORS['override_prefix'] else lens.Review((), prefix, 'OWNER', ('OWNER',),
                                                                            log=lambda *_: None)
    same = lambda _checkout, h, read: (read == h or read in v['same'], 'the same change')   # noqa: E731
    with unittest.mock.patch.object(head_check, 'same_change', same):
        reads = {k: sha for k, (sha, _, _) in scan.lens_reads(pr).items()}
        rounds, why = head_check.review_rounds(rules, scan, pr, checkout, prefix)
        ok, _, _ = head_check.verdict(pr, scan, checkout, {lens.lens_key(n): n for n in v['required']})
    if rounds is None:
        raise AssertionError(why)
    again = sorted({m.group(1) for p in rounds.problems for m in [AGAIN_RE.match(p)] if m})
    return {'reads': reads, 'again': again, 'passes': ok and not rounds.problems}


class SharedVectors(unittest.TestCase):
    def test_this_side_runs_every_section_and_field(self):
        self.assertEqual(set(VECTORS), SECTIONS)
        for section, fields in FIELDS.items():
            names = [v['name'] for v in VECTORS[section]]
            self.assertEqual(len(names), len(set(names)), f'{section}: two vectors share a name')
            for v in VECTORS[section]:
                self.assertLessEqual(set(v), fields, f'{section}: {v["name"]}')

    def test_every_linear_vector_in_its_time(self):   # #740 round 2: 81-91 s for one 65,000-character line before
        for v in VECTORS['linear']:   # each its own bound: a slow but not hanging path would pass a test timeout
            with self.subTest(v['name']):
                body = ''.join(text * times for text, times in v['parts'])
                start = time.monotonic()
                if v['fn'] in ('read_findings', 'read_findings_unmarked'):
                    said, section = rj.read_findings(body, v['fn'] == 'read_findings_unmarked')
                    got = [[list(f) for f in said], section]
                elif v['fn'] == 'lens_key':
                    got = lens.lens_key(body)
                elif v['fn'] == 'names_a_lens':
                    got = lens.names_a_lens(body)
                else:
                    self.assertEqual(v['fn'], 'lens_problem')
                    got = SCAN.lens_problem({'body': body})
                self.assertLess(time.monotonic() - start, v['ms'] / 1000)
                self.assertEqual(got, v['expect'])

    def test_the_unicode_table_is_this_pythons(self):   # T3 refuses text whose code points its Unicode assigns otherwise
        """Is py_unicode the table of the Unicode the gate pins (lens.PY_UNICODE), as far as this Python can tell? On a
        Python of that Unicode, every code point; on a newer one, each code point the table lists is assigned here (a
        Unicode never unassigns one); on an older one, each code point assigned here is listed. So another Unicode
        checks one direction only: a newer Python cannot catch a table missing a code point, an older one cannot catch
        an extra one. Only a Python of the pinned Unicode (CI's) catches both. The vectors' expected reads use the table,
        never this Python's own Unicode, so they hold on any Python."""
        import unicodedata
        u = VECTORS['py_unicode']
        self.assertEqual(u['version'], lens.PY_UNICODE,
                         'the gate pins one Unicode: regenerate py_unicode and T3\'s pyUnicode.ts together')
        starts, ends = lens.py_assigned()

        def listed(cp):
            i = bisect.bisect_right(starts, cp) - 1
            return i >= 0 and cp <= ends[i]
        here = tuple(int(x) for x in unicodedata.unidata_version.split('.'))
        pinned = tuple(int(x) for x in lens.PY_UNICODE.split('.'))
        if here == pinned:
            ranges, start = [], None
            for cp in range(0x110000):
                assigned = unicodedata.category(chr(cp)) != 'Cn'
                if assigned and start is None:
                    start = cp
                if not assigned and start is not None:
                    ranges.append((start, cp - 1))
                    start = None
            if start is not None:
                ranges.append((start, 0x10ffff))
            self.assertEqual(u['assigned'], ' '.join(f'{a:x}' if a == b else f'{a:x}-{b:x}' for a, b in ranges))
        else:
            wrong = [f'U+{cp:04X}' for cp in range(0x110000)
                     if (here > pinned and listed(cp) and unicodedata.category(chr(cp)) == 'Cn')
                     or (here < pinned and not listed(cp) and unicodedata.category(chr(cp)) != 'Cn')]
            self.assertEqual(wrong[:20], [], f'py_unicode is no Unicode {lens.PY_UNICODE} table, as read on '
                                             f'Unicode {unicodedata.unidata_version}')
        for v in VECTORS['unicode']:
            with self.subTest(v['name']):
                # The findings as the pinned Unicode reads them; refused (UnicodeDrift, never another read) where this
                # Python assigns a code point the vector says a rule reads otherwise.
                drift = sorted(c for c in v['refused'] if unicodedata.category(chr(int(c[2:], 16))) != 'Cn')
                if drift:
                    with self.assertRaises(lens.UnicodeDrift) as e:
                        rj.read_findings(v['body'])
                    self.assertEqual(e.exception.code_points, drift)
                else:
                    said, section = rj.read_findings(v['body'])
                    self.assertEqual(([list(f) for f in said], section), (v['findings'], v['section']))
                # As written or as its HTML references write it (`&#x1C89;`): the rules read both. Unassigned in the
                # Unicode the gate pins, not in this Python's.
                self.assertEqual(v['unassigned'],
                                 sorted({f'U+{ord(c):04X}' for c in v['body'] + html.unescape(v['body'])
                                         if not listed(ord(c))}))
                # What T3 refuses on a runtime that assigns them (a letter, number, mark, format or space there): a
                # subset; the rest (a new symbol) reads alike here and there.
                self.assertLessEqual(set(v['refused']), set(v['unassigned']))

    def test_a_finding_is_shown_as_the_pinned_unicode_writes_it(self):
        """Does the gate's reason text stay the same on a Python whose Unicode assigns a symbol the pinned one does
        not? Python's own repr escapes by the runner's Unicode: on Unicode 16 it wrote U+1FAE9 as itself where the
        gate (Unicode 15.0) and T3 write `\\U0001fae9`. Here 😀 (Unicode 6.1) stands in, with the table told it
        is new, so the test asks the same on any Python."""
        v = next(x for x in VECTORS['rounds'] if x['name'].startswith('a finding line with a symbol new after'))
        v = json.loads(json.dumps(v).replace('\\ud83e\\udee9', '\\ud83d\\ude00')
                       .replace('\\\\U0001fae9', '\\\\U0001f600'))
        self.assertIn('\\U0001f600', v['expect']['text'])
        starts, ends = lens.py_assigned()
        cut = bisect.bisect_right(starts, 0x1F600) - 1
        table = (starts[:cut] + [starts[cut], 0x1F601] + starts[cut + 1:],
                 ends[:cut] + [0x1F5FF, ends[cut]] + ends[cut + 1:])
        self.assertEqual((starts[cut] < 0x1F600, ends[cut] > 0x1F600), (True, True))
        with unittest.mock.patch.multiple(lens, UNIDATA='99.0.0', _ASSIGNED=table):
            self.assertEqual(replay_round(v), v['expect'])

    def test_every_scan(self):   # same comment twice, edited, hidden, old forms, no comment at all
        self.assertGreaterEqual(len(VECTORS['scans']), 31)
        for v in VECTORS['scans']:
            with self.subTest(v['name']):
                self.assertEqual(scan(v['posts']), (v['history'], v['entries'], v.get('not_lens', [])))

    def test_every_review_configs_vector(self):   # T3's lens_arm refuses exactly the blocks this parser refuses
        self.assertGreaterEqual(len(VECTORS['review_configs']), 30)
        for v in VECTORS['review_configs']:
            with self.subTest(v['name']):
                try:
                    rc.parse_review(v['review'])
                    refused = False
                except rc.ConfigError:
                    refused = True
                self.assertEqual(refused, v['refused'])

    def test_every_reads_vector(self):   # lens_start's copy of lens_reads, review_rounds' UNREAD and verdict
        self.assertGreaterEqual(len(VECTORS['reads']), 10)
        for v in VECTORS['reads']:
            with self.subTest(v['name']):
                self.assertEqual(replay_reads(v), v['expect'])

    def test_every_written_vector(self):   # T3's lens_report writes the header: the gate reads what it posts
        self.assertGreaterEqual(len(VECTORS['written']), 10)
        for v in VECTORS['written']:
            with self.subTest(v['name']):
                got = replay_reads({'posts': [{'body': v['comment']}], 'head': v['head'], 'same': [],
                                    'override_authors': [], 'required': [v['lens']]})
                self.assertEqual(got, v['expect'])
                self.assertTrue(v['comment'].startswith(f"lens: {v['lens']} · reviewer: "), v['comment'])
                if v['refused'] is None:   # a report T3 posts is one valid read of its lens at the head
                    self.assertEqual((got['reads'], got['again']), ({v['lens']: v['head']}, []))

    def test_every_round_config(self):
        """Does the gate take exactly the `review.rounds` values T3's reader takes (lensStartRun.test.ts runs these)?"""
        self.assertGreaterEqual(len(VECTORS['round_configs']), 39)
        for v in VECTORS['round_configs']:
            with self.subTest(v['name']):
                block = {**VECTORS['configs']['basic'], 'rounds': v['rounds']}
                if v['reads']:
                    r = rc.parse_review(block).rounds
                    self.assertEqual(r, rc.Rounds(v['rounds']['approach_at'], v['rounds']['max'],
                                                  v['rounds'].get('approach_lens')))
                else:
                    with self.assertRaises(config.ConfigError) as e:
                        rc.parse_review(block)
                    self.assertIn('rounds', str(e.exception))

    def test_every_round(self):
        self.assertGreaterEqual(len(VECTORS['rounds']), 28)
        for v in VECTORS['rounds']:
            with self.subTest(v['name']):
                self.assertEqual(replay_round(v), v['expect'])


class UnreadLenses(unittest.TestCase):
    """The gate's lens count (head_check.verdict), shared with the gardener's review-tiers: each required lens needs a
    read of its own name. Two reads of one lens, by two reviewers or in two rounds, are one lens (#1253: two
    merge-path reads and no state read)."""
    def test_each_required_name_needs_its_own_read(self):
        self.assertEqual(rj.unread_lenses(('merge-path', 'state'), {'merge-path'}), ['state'])
        self.assertEqual(rj.unread_lenses(('merge-path', 'state'), {'merge-path', 'state', 'code'}), [])
        self.assertEqual(rj.unread_lenses(('code',), set()), ['code'])
        self.assertEqual(rj.unread_lenses((), {'code'}), [])

    def test_names_match_as_the_gate_reads_them_and_each_lens_counts_once(self):
        # the reads are lens keys (lens.Review.lens_reads, the gardener's cached facts); a required name is keyed too
        self.assertEqual(rj.unread_lenses(('Merge-Path', 'merge-path r2', 'State'), ['merge-path']), ['State'])
        self.assertEqual(rj.unread_lenses(('state', 'STATE'), []), ['state'])

    def test_a_second_reviewer_of_one_lens_is_not_a_second_lens(self):
        reads = [lens.lens_key(lens.lens_header(f'lens: merge-path · reviewer: {who}')[0]) for who in ('a', 'b')]
        self.assertEqual(rj.unread_lenses(('merge-path', 'state'), reads), ['state'])


class OverrideAuthors(unittest.TestCase):
    def test_left_out_or_empty_is_no_person(self):   # #78: agents still post as the owner's login
        self.assertEqual(BASIC.override_authors, ())
        block = VECTORS['configs']['basic']
        self.assertEqual(rc.parse_review({**block, 'override_authors': []}).override_authors, ())
        self.assertEqual(rc.parse_review({**block, 'override_authors': ['a-person', 'B2']}).override_authors,
                         ('a-person', 'B2'))

    def test_a_wrong_list_is_refused(self):
        block = VECTORS['configs']['basic']
        for bad in ('a-person', [''], ['-x'], ['a b'], ['x', 'X'], [1], ['x'] * 21, [f'p{i}' for i in range(21)], None):
            with self.subTest(bad), self.assertRaises(config.ConfigError) as e:
                rc.parse_review({**block, 'override_authors': bad})
            self.assertIn('override_authors', str(e.exception))
        self.assertEqual(len(rc.parse_review({**block, 'override_authors': [f'p{i}' for i in range(20)]})
                             .override_authors), 20)


# --- the fork's own config (issue #730): in enforce, workflow, queue, lens and other CI files critical (#82) ---------
ROOT = os.path.join(HERE, '..', '..', '..')
FORK_CONFIG = '.github/fork-pr-queue.json'
# The .github files that are not workflow files or gate settings (#82), each a list a CI check compares with the tree,
# reviewed by the code lens like any normal change:
#   - fork-ci-tests.txt, a per-pull-request bookkeeping list (fork-ci-tests.cjs: every test file is listed). Most fork
#     pull requests add a line to it; as a critical file alone it made the gate lenses (merge-path, state) the only
#     required ones on plain app changes, and no lens read the code (the dry run of the switch, issue #82).
#   - fork-seams.json, the upstream-seam guard's list (which fork lines upstream files may hold). #968 made it
#     critical; the review policy (a seam-list-only or list-only change takes one code lens) puts it back with the
#     code rule (#1287: the merge dry run held #1252, #1253, #1296 and #1304 for the gate lenses on seam lines). A
#     pull request is judged by main's list, so a list change never loosens its own seam check, and the merge-path
#     files keep both gate lenses whatever list comes with them (below).
#   - fork-test-names.json, the test-name check's roots and allow list (#1493): its check refuses any growth of the
#     list and any root left out, so a change can only tighten it; the cleanup pull requests each shrink it.
# Every other file under .github stays critical: a new one fails this test until it is sorted.
NOT_GATE = ('.github/fork-ci-tests.txt', '.github/fork-seams.json', '.github/fork-test-names.json')
# fork-kit folders that are gate settings (#82): review is the lens-format checker and the lens skill (what a lens
# report must say to count), gh-apps keeps the gate App's key and mints its tokens (the gate-trust design). The
# other kits run machines and agents (adopt: shows and plans a repository's GitHub setup from a template, read only;
# placement-facts: example scripts a machine runs for its facts; slot-filler: starts queued agent tasks into free
# slots; labels: makes the issue labels and sets them from links and claims, the conveyor's two by name only;
# claude-settings: merges one config's keys into each user's Claude Code settings.json; blindspot: checks the
# blind-spot explorer's findings and files them as labelled issues; turn-end-guard: a Stop hook that keeps an
# orchestrator from ending a turn with open work and nothing to wake it; unit-watch: tells a T3 thread of failed
# systemd units; checkout-cleanup: deletes agent checkouts that are over, once a day), and the merge gate reads none of
# them.
GATE_KITS = ('gh-apps', 'review')
OTHER_KITS = ('.gitignore', 'README.md', 'adopt', 'agent-guards', 'blind-review', 'blindspot', 'checkout-cleanup',
              'ci-lane', 'claude-login', 'claude-settings', 'cleaner', 'common', 'desk', 'direction-board', 'gardener',
              'golive', 'heartbeat', 'heavy', 'homelab', 'labels', 'matched-views', 'model-guard', 'pc-agents',
              'placement-facts', 'playtest-web', 'purpose-map', 'review-notes', 'schedule-kick', 'slot-filler',
              'source-trace', 'toolfit', 'turn-end-guard', 'unit-watch', 'update-policy')
# toolfit (#859): a report format, its checker and a skill for project tool fit; it neither decides what the gate checks
# nor holds its keys, so it stays normal with the code lens. matched-views (#2033): compares two folders of captured
# views by name for an agent that judges visual work; it neither decides what the gate checks nor holds its keys.
# blind-review (#2043): blind case packs, an answer form and scoring against a sealed key, likewise.
# purpose-map (#2034) is the same: a checker of a project adapter's output that writes a report, read by no part of the
# gate. direction-board (#2042): a board for choosing a visual direction, built on matched-views; the same holds.
# review-notes (#2040): keep and change notes on those views; it neither decides what the gate checks nor holds its keys.
# source-trace (#2041): maps built outputs to their sources for an agent; it neither decides what the gate checks nor
# holds its keys.


class ForkConfig(unittest.TestCase):
    def setUp(self):
        with open(os.path.join(ROOT, FORK_CONFIG), encoding='utf-8') as f:
            self.cfg = config.parse(f.read(), FORK_CONFIG)
        self.review = self.cfg.review
        self.critical = next(x for x in self.review.rules if x.weight == 'critical')

    def judge(self, path):
        return rj.judge(self.review, [('M', (path,))], FORK_CONFIG)

    def test_it_parses_in_enforce_with_the_owners_numbers_and_no_person_yet(self):
        r = self.review   # #82 #99 #100 decided 2026-11-14, cap of 2 rounds 2026-11-16; no override author while agents
        # post as the owner (#78): listed only once they post under their own App identity (#916), or an orchestrator's
        # vouch for a read would count as the owner's decision (#1287)
        self.assertEqual((r.mode, r.findings, r.rounds.approach_at, r.rounds.max, r.warnings, r.override_authors),
                         ('enforce', True, None, 2, (), ()))
        # no approach lens: a PR stuck after round 2 gets an audit outside the gate
        self.assertEqual(r.order, ())
        self.assertGreaterEqual(r.min_lenses.critical, r.min_lenses.normal + 1)   # #82: one extra review
        self.assertEqual(r.rounds.approach_lens, 'approach')   # the audit's lens; the gate never requires it
        for x in r.lenses:
            with self.subTest(x.name):
                self.assertTrue(os.path.isfile(os.path.join(ROOT, x.prompt)), x.prompt)

    def test_workflow_queue_gate_config_and_lens_files_are_critical(self):   # #82
        for path in ('.github/workflows/fork-head-gate.yml', 'fork-ci/actions/pr-queue/review_judge.py',
                     'fork-ci/actions/head-check/head_check.py', FORK_CONFIG, '.github/fork-lens-state.md',
                     '.github/actions/setup-ci-deps/action.yml', '.github/fork-ci-release-rulesets.json',
                     '.github/fork-actions-policies.json', '.github/scripts/fork-contracts.test.py',
                     '.github/workflows/new.yml', '.github/new-folder/x.json', '.github/new.md', 'fork-ci/new.txt',
                     'fork-kit/review/lib/review_kit.py', 'fork-kit/gh-apps/libexec/x', 'fork-kit/review/SKILL.md',
                     'docs/fork/gate-trust.md',
                     # the follow config names upstream for fork-follow and the seam count (#854); the old upstream
                     # file is gone, and re-added beside it every seam count is refused, so adding it back is gated too
                     '.github/fork-follow.json', '.github/fork-upstream.json'):
            with self.subTest(path):
                j = self.judge(path)
                self.assertEqual((j.weight, j.lenses), ('critical', self.critical.lenses))
                self.assertGreaterEqual(len(j.lenses), 2)
        j = self.judge('apps/server/src/x.ts')
        self.assertEqual((j.weight, j.lenses), ('normal', ('code',)))

    def test_every_github_file_is_critical_but_the_bookkeeping_list(self):   # a new one must be sorted
        top = sorted(os.listdir(os.path.join(ROOT, '.github')))
        self.assertTrue(set(NOT_GATE) <= {f'.github/{x}' for x in top}, 'a bookkeeping list moved: update NOT_GATE')
        for name in top:
            path = f'.github/{name}' + ('/x' if os.path.isdir(os.path.join(ROOT, '.github', name)) else '')
            with self.subTest(path):
                weight = self.judge(path).weight
                if path in NOT_GATE:
                    self.assertEqual(weight, 'normal', f'{path} is a bookkeeping list (NOT_GATE)')
                else:
                    self.assertEqual(weight, 'critical', f'{path} is not in the gate rule: add it to the gate rule of '
                                     f'{FORK_CONFIG} (a workflow file or a gate setting, #82), or to NOT_GATE with why')

    def test_only_the_gate_trust_page_of_docs_fork_is_critical(self):
        # docs/fork/gate-trust.md holds the owner's paste commands that set up the gate App's key and tokens (a gate
        # setting, like fork-kit/gh-apps); the other docs/fork pages are runbooks people paste from, and seam and CI
        # test entries the checks read, so they stay normal, with the code lens, never a no-lens rule (a changed owner
        # command would merge unread), though other docs are light (rule agent-instructions, #1878).
        self.assertEqual(self.judge('docs/fork/gate-trust.md').hits[0].rule, self.critical.name)
        for name in sorted(os.listdir(os.path.join(ROOT, 'docs', 'fork'))):
            if name == 'gate-trust.md':
                continue
            with self.subTest(name):
                j = self.judge(f'docs/fork/{name}' + ('/x' if os.path.isdir(os.path.join(ROOT, 'docs', 'fork', name))
                                                      else ''))
                self.assertEqual((j.weight, j.lenses), ('normal', ('code',)))
        j = rj.judge(self.review, [('M', ('docs/fork/gate-trust.md',)), ('M', ('docs/fork/host-tools.md',))],
                     FORK_CONFIG)
        self.assertEqual((j.weight, j.lenses), ('critical', self.critical.lenses + ('code',)))

    # Owner decision 2026-12-12: a change of only test files or docs needs no lens (the rule `tests-and-docs`).
    def change(self, *changes):
        j = rj.judge(self.review, [(status, tuple(paths)) for status, *paths in changes], FORK_CONFIG)
        return j.weight, j.lenses

    def test_a_docs_only_change_needs_no_lens_and_the_summary_says_why(self):
        changes = [('M', ('README.md',)), ('A', ('docs/user/x.mdx',)), ('D', ('fork-kit/heavy/README.md',))]
        j = rj.judge(self.review, changes, FORK_CONFIG)
        self.assertEqual((j.weight, j.lenses), ('light', ()))
        self.assertEqual(j.text(), 'light, lenses none (3 changed paths; tests-and-docs (light): README.md, '
                                   'docs/user/x.mdx, fork-kit/heavy/README.md)')

    def test_docs_is_only_pages_and_images(self):   # a script or data file under docs/ is not a doc
        for path in ('docs/x.ts', 'docs/user/x.json', 'fork-kit/heavy/lib/testing.py', 'fork-kit/golive/bin/test-run'):
            with self.subTest(path):
                self.assertEqual(self.change(('M', path)), ('normal', ('code',)))
        self.assertEqual(self.change(('M', 'docs/user/a.png'), ('A', 'docs/b.svg')), ('light', ()))

    def test_files_that_steer_agents_or_that_people_paste_from_keep_the_code_lens(self):   # #1878
        # They change what agents, review lenses and tools do as soon as they are on main, so they are never light.
        for path in ('AGENTS.md', 'CLAUDE.md', 'apps/mobile-nitro/AGENTS.md', '.agents/skills/x/SKILL.md',
                     'skills/t3-workflows/SKILL.md', 'fork-kit/toolfit/SKILL.md', '.macroscope/approvability.md',
                     'fork-kit/agent-guards/COMMANDS.md', 'docs/fork/host-tools.md',
                     'docs/fork/seams/apps/web/src/main.tsx.json', 'docs/fork/ci-tests/x.json'):
            with self.subTest(path):
                j = self.judge(path)
                self.assertEqual((j.weight, j.lenses, j.hits[0].rule), ('normal', ('code',), 'agent-instructions'))
        self.assertEqual(self.change(('M', 'fork-kit/agent-guards/README.md')), ('light', ()))

    def test_a_test_only_change_needs_no_lens(self):
        self.assertEqual(self.change(
            ('M', 'apps/server/src/x.test.ts'), ('D', 'apps/web/src/x.spec.tsx'), ('A', 'apps/web/test/render.tsx'),
            ('M', 'fork-kit/heavy/tests/fake_tools.py'), ('M', 'packages/a/src/__tests__/b.ts'),
            ('A', 'fork-kit/heavy/test_x.py'), ('R100', 'a/old.test.ts', 'a/new.test.ts')), ('light', ()))

    def test_a_test_with_one_source_file_needs_the_code_lens(self):
        test = ('M', 'apps/server/src/x.test.ts')
        for other in (('M', 'apps/server/src/x.ts'), ('D', 'apps/server/src/x.ts'), ('M', 'package.json'),
                      ('R100', 'apps/server/src/x.ts', 'apps/server/src/y.test.ts')):   # the old path counts too
            with self.subTest(other):
                self.assertEqual(self.change(test, other), ('normal', ('code',)))

    def test_a_workflow_or_gate_test_with_a_test_needs_the_gate_lenses(self):
        for path in ('.github/workflows/ci.yml', '.github/scripts/fork-contracts.test.py',
                     'fork-ci/actions/pr-queue/lens.test.py'):
            with self.subTest(path):
                self.assertEqual(self.change(('M', 'apps/server/src/x.test.ts'), ('M', path)),
                                 ('critical', self.critical.lenses))

    def test_the_answer_rules_file_keeps_the_code_lens_and_gets_the_gate_lenses(self):   # #808
        # childPromptAnswer.ts decides which provider prompts an orchestrator may answer for the owner: a change to it
        # needs the code lens it had and the gate lenses. A path takes the FIRST rule that matches it, so the file has
        # its own critical rule (after the gate rule, which stays the first critical rule protected paths take, and
        # before the catch-all code rule); in the gate rule it would lose the code lens.
        path = 'apps/server/src/fork/childPromptAnswer.ts'
        j = self.judge(path)
        self.assertEqual(j.weight, 'critical')
        self.assertEqual(set(j.lenses), {'code', *self.critical.lenses})
        self.assertIs(self.critical, self.review.rules[0])
        # Every other path judges as it did before the rule (the rules without it, as on main), alone and with a gate
        # file.
        before = dataclasses.replace(self.review, rules=tuple(r for r in self.review.rules if r.name != 'answer-rules'))
        self.assertEqual(len(before.rules), len(self.review.rules) - 1)
        out = subprocess.run(['git', '-C', ROOT, 'ls-files', '-z'], capture_output=True, check=True).stdout
        paths = [p for p in os.fsdecode(out).split('\0') if p and p != path]
        self.assertGreater(len(paths), 100)
        for changes in ([[('M', (p,))] for p in paths]
                        + [[('M', (p,)), ('M', ('fork-ci/x',))] for p in paths[::50]]):
            self.assertEqual(rj.judge(self.review, changes, FORK_CONFIG), rj.judge(before, changes, FORK_CONFIG),
                             changes)

    def test_guard_files_take_the_gate_rule_and_no_other_path_gets_more_lenses(self):
        # fork-schema-check.cjs passes an edit of its own files or of a .gitattributes, so the gate rule must judge them.
        # They get no rule of their own: protected paths (every workflow, the config, the lens prompts) take the FIRST
        # critical rule's lenses, so a stricter rule placed first adds a paid read to every workflow pull request.
        gate = ('merge-path', 'state')
        for path in ('.github/scripts/fork-schema-check.cjs', '.github/scripts/fork-schema-check.test.cjs',
                     '.github/scripts/fork-upstream-files-check.cjs', '.github/scripts/fork-upstream-files-check.test.cjs',
                     '.github/workflows/fork-checks.yml', '.gitattributes', '.github/.gitattributes',
                     'apps/mobile/x/.gitattributes'):
            with self.subTest(path):
                j = self.judge(path)
                self.assertEqual((j.weight, j.lenses, j.hits[0].rule), ('critical', gate, 'gate'))
        for path in ('.github/workflows/ci.yml', '.github/workflows/new.yml', FORK_CONFIG, '.github/fork-lens-code.md'):
            with self.subTest(path):
                j = self.judge(path)
                self.assertTrue(j.protected)
                self.assertEqual((j.weight, j.lenses), ('critical', gate))

    def test_every_fork_kit_folder_is_sorted(self):   # a new kit must be sorted too
        top = sorted(os.listdir(os.path.join(ROOT, 'fork-kit')))
        self.assertTrue(set(GATE_KITS) <= set(top), 'a gate kit moved: update GATE_KITS and the gate rule')
        for name in top:
            path = f'fork-kit/{name}' + ('/x' if os.path.isdir(os.path.join(ROOT, 'fork-kit', name)) else '')
            with self.subTest(path):
                weight = self.judge(path).weight
                if name in GATE_KITS:
                    self.assertEqual(weight, 'critical', f'{path} is a gate kit (GATE_KITS): add it to the gate rule')
                else:
                    self.assertIn(name, OTHER_KITS, f'{path} is new: add it to the gate rule of {FORK_CONFIG} and '
                                  'GATE_KITS (it decides what the gate checks or holds its keys, #82), or to '
                                  'OTHER_KITS with why')
                    self.assertEqual(weight, 'light' if name == 'README.md' else 'normal',
                                     f'{path} is in OTHER_KITS but judged {weight}')

    def test_an_app_change_that_lists_a_test_needs_the_code_lens(self):   # the dry run's refusals
        # Since #1390 most tests are listed by their own entry file under docs/fork/ci-tests/ (outside .github, so no
        # gate path), and the settings docs are one page per setting: an entry file or a page is the code lens's.
        for extra in (*NOT_GATE, 'docs/fork/ci-tests/fork-kit/heavy/tests/facts.test.py.txt',
                      'docs/fork/ci-tests/.github/scripts/fork-x.test.cjs.txt', 'docs/fork/ci-tests/README.md',
                      'docs/fork/settings/server.lanes.md'):
            with self.subTest(extra):
                j = rj.judge(self.review, [('M', ('apps/server/src/x.ts',)), ('M', (extra,))], FORK_CONFIG)
                self.assertEqual((j.weight, j.lenses), ('normal', ('code',)))

    def test_a_seam_list_change_needs_the_code_lens_and_with_a_gate_file_the_gate_lenses_too(self):   # #1287
        # The list and its entry files (docs/fork/seams/, one per upstream file, #1390) alike: the checks read them.
        for seams, alone in (('.github/fork-seams.json', ('normal', ('code',), 'code')),
                             ('docs/fork/seams/apps/web/src/main.tsx.json', ('normal', ('code',), 'agent-instructions'))):
            with self.subTest(seams):
                j = self.judge(seams)   # an announcement alone, a list-only pull request (#1253, #1304)
                self.assertEqual((j.weight, j.lenses, j.hits[0].rule), alone)
                j = rj.judge(self.review, [('M', ('apps/server/src/x.ts',)), ('M', (seams,))], FORK_CONFIG)
                self.assertEqual((j.weight, j.lenses), ('normal', ('code',)))   # #1252, #1296
                j = rj.judge(self.review, [('M', ('fork-ci/actions/x.py',)), ('M', (seams,))], FORK_CONFIG)
                self.assertEqual((j.weight, j.lenses), ('critical', ('merge-path', 'state') + alone[1]))   # not weaker

    def test_an_app_change_plus_a_gate_file_needs_the_code_lens_and_the_gate_lenses(self):   # #82: one EXTRA review
        for gate in ('.github/workflows/ci.yml', '.github/SECURITY.md', 'fork-ci/actions/x.py',
                     'fork-kit/review/lib/review_kit.py'):
            with self.subTest(gate):
                j = rj.judge(self.review, [('M', ('apps/server/src/x.ts',)), ('M', ('.github/fork-seams.json',)),
                                           ('M', (gate,))], FORK_CONFIG)
                self.assertEqual((j.weight, j.lenses), ('critical', ('merge-path', 'state', 'code')))
        self.assertEqual(self.judge('.github/workflows/ci.yml').lenses, ('merge-path', 'state'))   # a gate change alone


class DaytimePilot(unittest.TestCase):
    def test_only_small_regular_edits_allowed_by_the_base_can_take_the_pilot(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            page = root / 'docs/user/example.md'
            page.parent.mkdir(parents=True)
            page.write_text('old\n', encoding='utf-8')
            (root / '.github/workflows').mkdir(parents=True)
            config_path = '.github/fork-pr-queue.json'
            source = Path(HERE).parents[2] / config_path
            (root / config_path).write_bytes(source.read_bytes())
            policy = root / daytime.POLICY
            settings = json.loads((Path(HERE).parents[2] / daytime.POLICY).read_text(encoding='utf-8'))
            settings['paths'] = ['docs/user/example.md']
            browser = root / settings['shadow_path']
            browser.parent.mkdir(parents=True)
            browser.write_text('old assertion\n', encoding='utf-8')
            other = browser.with_name('other.browser.test.tsx')
            other.write_text('old assertion\n', encoding='utf-8')
            policy.write_text(json.dumps(settings), encoding='utf-8')
            workflow = root / '.github/workflows/test.yml'
            workflow.write_text('original\n', encoding='utf-8')

            def git(*args):
                return subprocess.run(['git', *args], cwd=root, capture_output=True, text=True,
                                      errors='surrogateescape')

            def run(*args):
                return daytime.read_git(git, *args).strip()

            def commit():
                run('add', '-A')
                run('-c', 'user.name=Test', '-c', 'user.email=test@example.invalid',
                    'commit', '-qm', 'candidate')
                return run('rev-parse', 'HEAD')

            run('init', '-q')
            base = commit()
            page.write_text('new\n' * 99, encoding='utf-8')
            head = commit()
            self.assertEqual(daytime.eligible(git, base, head, config_path)[0], ('docs/user/example.md',))
            self.assertFalse(daytime.eligible(git, head, base, config_path)[0])

            for case in ('101 lines', 'mixed workflow', 'rename', 'mode change', 'empty', 'binary', 'policy edit'):
                with self.subTest(case):
                    run('reset', '--hard', base)
                    page.write_text('new\n' * (100 if case == '101 lines' else 1), encoding='utf-8')
                    if case == 'mixed workflow':
                        workflow.write_text('changed\n', encoding='utf-8')
                    elif case == 'rename':
                        page.rename(page.with_name('renamed.md'))
                    elif case == 'mode change':
                        run('config', 'core.filemode', 'true')
                        page.chmod(0o755)
                    elif case == 'empty':
                        page.write_text('old\n', encoding='utf-8')
                        run('-c', 'user.name=Test', '-c', 'user.email=test@example.invalid',
                            'commit', '--allow-empty', '-qm', 'empty')
                        self.assertFalse(daytime.eligible(git, base, run('rev-parse', 'HEAD'), config_path)[0])
                        continue
                    elif case == 'binary':
                        page.write_bytes(b'new\0binary')
                    elif case == 'policy edit':
                        policy.write_text(json.dumps({'max_lines': 100, 'paths': ['.github/workflows/test.yml']}),
                                          encoding='utf-8')
                    self.assertFalse(daytime.eligible(git, base, commit(), config_path)[0])

            run('reset', '--hard', base)
            browser.write_text('corrected assertion\n', encoding='utf-8')
            head = commit()
            tree = run('rev-parse', 'HEAD^{tree}')
            candidate = run('-c', 'user.name=Test', '-c', 'user.email=test@example.invalid',
                            'commit-tree', tree, '-p', base, '-p', head, '-m', 'merge candidate')

            def classify_candidate(candidate):
                return subprocess.run([sys.executable, '-I', daytime.__file__, base, head, candidate, config_path],
                                      cwd=root, capture_output=True, text=True, check=True).stdout.splitlines()

            shadow = [line for line in classify_candidate(candidate) if line.startswith('Daytime CI shadow eligible:')]
            self.assertEqual(shadow, [f'Daytime CI shadow eligible: {settings["shadow_path"]} '
                                      '(Test Web execution unverified)'])
            self.assertEqual(classify_candidate(candidate)[-1], 'paths=')
            self.assertEqual(classify_candidate(head)[-1], 'paths=')
            self.assertFalse(any('shadow eligible' in line for line in classify_candidate(head)))
            self.assertEqual(daytime.eligible(git, base, head, config_path)[0], ())

            for mixed in (page, workflow, root / config_path, other, policy):
                with self.subTest(mixed=mixed.name):
                    run('reset', '--hard', base)
                    browser.write_text('corrected assertion\n', encoding='utf-8')
                    mixed.write_text('changed\n', encoding='utf-8')
                    result = daytime.classify(git, base, commit(), config_path)
                    self.assertEqual((result.paths, result.shadow_path), ((), ''))

            run('reset', '--hard', base)
            other.write_text('corrected assertion\n', encoding='utf-8')
            self.assertEqual(daytime.classify(git, base, commit(), config_path).shadow_path, '')

            for old_policy in (None, {k: v for k, v in settings.items() if k != 'shadow_path'},
                               {**settings, 'paths': [settings['shadow_path']]},
                               {**settings, 'shadow_path': 'apps/web/**/*.browser.test.tsx'}):
                with self.subTest(old_policy=old_policy):
                    run('reset', '--hard', base)
                    if old_policy is None:
                        policy.unlink()
                    else:
                        policy.write_text(json.dumps(old_policy), encoding='utf-8')
                    policy_base = commit()
                    browser.write_text('corrected assertion\n', encoding='utf-8')
                    result = daytime.classify(git, policy_base, commit(), config_path)
                    self.assertEqual((result.paths, result.shadow_path), ((), ''))

            run('reset', '--hard', base)
            config = json.loads((root / config_path).read_text(encoding='utf-8'))
            config['review']['rules'][0]['paths'].extend(['docs/user/example.md', settings['shadow_path']])
            (root / config_path).write_text(json.dumps(config), encoding='utf-8')
            base = commit()
            page.write_text('new\n', encoding='utf-8')
            self.assertFalse(daytime.eligible(git, base, commit(), config_path)[0])
            run('reset', '--hard', base)
            browser.write_text('corrected assertion\n', encoding='utf-8')
            self.assertEqual(daytime.classify(git, base, commit(), config_path).shadow_path, '')


class PublicText(unittest.TestCase):
    """The fork is public, and a project that uses it may be private: the gate's docs, release notes, vectors and
    tests cite only this repository's issues and pull requests (`#N`, or a link into this repository), never another
    repository's (`name#N`, `owner/name#N`, or a link into its issues or pull requests)."""

    FILES = ('fork-ci/RELEASE-NOTES.md', 'fork-ci/actions/pr-queue/README.md', 'fork-ci/actions/head-check/README.md',
             'fork-ci/actions/pr-queue/review.vectors.json', 'fork-ci/actions/pr-queue/review_judge.py',
             'fork-ci/actions/pr-queue/review_judge.test.py', 'fork-ci/actions/pr-queue/review_config.py',
             'fork-ci/actions/pr-queue/review_config.test.py', 'fork-ci/actions/head-check/head_check.py',
             'fork-ci/actions/head-check/head_check.test.py')
    OTHER = re.compile(r'github\.com/(?!scuttletoby/t3code/)[\w.-]+/[\w.-]+/(?:issues|pull)/\d|'
                       r'(?<![\w/.-])[A-Za-z][\w.-]*(?:/[\w.-]+)?#\d')

    def test_the_gate_files_cite_only_this_repository(self):
        root = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))
        for rel in self.FILES:
            with open(os.path.join(root, rel), encoding='utf-8') as f:
                for n, line in enumerate(f, 1):
                    with self.subTest(f'{rel}:{n}'):
                        self.assertIsNone(self.OTHER.search(line), line)

    def test_the_pattern(self):
        n = '#1'   # split, so that this file passes the test above
        for bad in (f'see proj{n}2', f'(a/b{n})', 'https://github.com/someone/proj/issues/' + '5',
                    'github.com/o/r/pull/' + '7'):
            self.assertIsNotNone(self.OTHER.search(bad), bad)
        for good in ('issue #1714', 'https://github.com/scuttletoby/t3code/issues/1714', '(#1746)', "f'{a}#{b}'",
                     'x = "#12"'):
            self.assertIsNone(self.OTHER.search(good), good)


if __name__ == '__main__':
    unittest.main()
