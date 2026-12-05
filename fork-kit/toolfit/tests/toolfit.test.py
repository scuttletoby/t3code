"""toolfit.py: the tool-fit report format (#859). The example holds; each rule refuses the report that breaks it and
names the problem; render gives the owner's read in a fixed order; issues drafts only approved, unfiled proposals; the
command line's exit codes; and README.md and SKILL.md name exactly the format's keys and loops.

  python3 -I -B fork-kit/toolfit/tests/toolfit.test.py
"""
import copy, io, json, os, re, sys, tempfile, unittest
from contextlib import redirect_stderr, redirect_stdout

sys.dont_write_bytecode = True   # the CI runner has no -B; keep the kit folder free of __pycache__

KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, KIT)
import toolfit  # noqa: E402

with open(os.path.join(KIT, 'report.example.json'), encoding='utf-8') as f:
    EXAMPLE = json.load(f)


def report(change=None):
    r = copy.deepcopy(EXAMPLE)
    if change:
        change(r)
    return r


def loop(r, name):
    return next(e for e in r['loops'] if e['loop'] == name)


def proposal(r, pid):
    return next(p for p in r['proposals'] if p['id'] == pid)


class Holds(unittest.TestCase):
    def test_the_example_holds(self):
        self.assertEqual(toolfit.check(report()), [])

    def test_a_report_with_no_proposals_holds(self):
        self.assertEqual(toolfit.check(report(lambda r: r.update(proposals=[]))), [])

    def test_a_stuck_run_with_its_signal_holds(self):
        self.assertEqual(toolfit.check(report(lambda r: r.update(trigger='stuck', stuck='same red test 3 pushes'))), [])

    def test_a_loop_with_two_ways_in_counts_as_the_better_one(self):
        def two(r):
            r['loops'].append({'loop': 'measure', 'how': 'a CI benchmark', 'rating': 'good', 'evidence': 'run 12'})
            r['proposals'] = [p for p in r['proposals'] if 'measure' not in p['loops']]
        self.assertEqual(toolfit.check(report(two)), [])
        self.assertEqual(toolfit.best_ratings(report(two))['measure'], 'good')

    def test_a_later_run_keeps_decided_proposals_whose_loop_turned_good(self):
        def later(r):
            r.update(trigger='stuck', stuck='the same match bug came back twice')
            proposal(r, 'game-bridge').update(approved=True, issue=42)
            proposal(r, 'frame-probe').update(approved=False)
            for name in ('see', 'test', 'measure'):
                loop(r, name).update(how='the filed tool', rating='good', evidence='run 31')
        self.assertEqual(toolfit.check(report(later)), [])


class Refuses(unittest.TestCase):
    """Each case breaks one rule, and the check names it (a fragment of its line)."""

    CASES = {
        'not an object': (lambda r: r.clear() or r.update(x=1), 'x is not a key'),
        'an unknown top key': (lambda r: r.update(notes='x'), 'notes is not a key here'),
        'another version': (lambda r: r.update(version=2), 'version must be 1'),
        'version true': (lambda r: r.update(version=True), 'version must be 1'),
        'a project that is not owner/name': (lambda r: r.update(project='game'), 'project must be the repository'),
        'a date that is not a day': (lambda r: r.update(date='yesterday'), 'date must be'),
        'an unknown trigger': (lambda r: r.update(trigger='weekly'), 'trigger must be one of'),
        'a stuck run with no signal': (lambda r: r.update(trigger='stuck'), 'stuck (the signal'),
        'a stuck signal on a kickoff run': (lambda r: r.update(stuck='x'), 'stuck is only for'),
        'a loop left out': (lambda r: r.update(loops=[e for e in r['loops'] if e['loop'] != 'reach']),
                            'no entry for reach'),
        'an unknown loop': (lambda r: r['loops'].append({'loop': 'deploy', 'how': 'x', 'rating': 'good',
                                                         'evidence': 'x'}), 'loops[6].loop must be one of'),
        'a loop that is a list': (lambda r: loop(r, 'build').update(loop=['build']), 'no entry for build'),
        'an unknown rating': (lambda r: loop(r, 'build').update(rating='ok'), 'rating must be one of'),
        'a rating with no evidence': (lambda r: loop(r, 'build').update(evidence=' '), '(build).evidence must be'),
        'a rating with evidence left out': (lambda r: loop(r, 'build').pop('evidence'), 'evidence is missing'),
        'a rating other than missing with no how': (lambda r: loop(r, 'see').pop('how'), '(see).how (the way'),
        'evidence that is too long': (lambda r: loop(r, 'build').update(evidence='x' * 601), 'longer than 600'),
        'a checked tool named twice': (lambda r: r['checked'].append(copy.deepcopy(r['checked'][0])),
                                       'checked twice'),
        'a checked tool of an unknown kind': (lambda r: r['checked'][0].update(kind='app'), '.kind must be one of'),
        'a checked tool with no loops': (lambda r: r['checked'][0].update(loops=[]), 'must name at least one loop'),
        'a checked tool with a loop twice': (lambda r: r['checked'][0].update(loops=['see', 'see']),
                                             'names a loop twice'),
        'a checked tool with an unknown verdict': (lambda r: r['checked'][0].update(verdict='maybe'),
                                                   'verdict must be one of'),
        'a proposal for a loop rated good': (lambda r: proposal(r, 'frame-probe')['loops'].append('build'),
                                             'build is already rated good'),
        'a proposal not decided yet for a loop rated good, on a later run': (
            lambda r: (proposal(r, 'frame-probe').update(approved=None), loop(r, 'measure').update(
                how='a CI benchmark', rating='good', evidence='run 12')), 'measure is already rated good'),
        'a filed tool proposed again under a new id': (
            lambda r: (proposal(r, 'game-bridge').update(approved=True, issue=42), r['proposals'].append(
                dict(copy.deepcopy(proposal(r, 'game-bridge')), id='game-bridge-2', title=' game BRIDGE: read the '
                     "game's state and send input  from a test", approved=None, issue=None))),
            "the title is also game-bridge's"),
        'a proposal weighed against a tool for other loops': (
            lambda r: proposal(r, 'game-bridge').update(considered=['engine profiler']),
            'engine profiler serves none of its loops (see, test)'),
        'a proposal that checked nothing first': (lambda r: proposal(r, 'frame-probe').update(considered=[]),
                                                  'considered must name what was checked first'),
        'a proposal weighed against a tool not in checked': (
            lambda r: proposal(r, 'frame-probe').update(considered=['a profiler']), '"a profiler" is not in checked'),
        'a proposal for which an existing tool fits': (lambda r: r['checked'][1].update(verdict='fits'),
                                                       'engine profiler was checked and fits'),
        'a proposal id that is not a slug': (lambda r: proposal(r, 'frame-probe').update(id='Frame probe'),
                                             'id must be a short slug'),
        'a proposal id used twice': (lambda r: proposal(r, 'frame-probe').update(id='game-bridge'),
                                     'the id is used twice'),
        'a proposal of an unknown kind': (lambda r: proposal(r, 'frame-probe').update(kind='dashboard'),
                                          '.kind must be one of'),
        'a cost with no size': (lambda r: proposal(r, 'frame-probe')['cost'].pop('size'), 'size is missing'),
        'a cost of an unknown size': (lambda r: proposal(r, 'frame-probe')['cost'].update(size='tiny'),
                                      'cost.size must be one of'),
        'a medium tool the agent decides': (lambda r: proposal(r, 'game-bridge').update(decision='agent'),
                                            "a medium tool is the owner's decision"),
        'a big tool the agent decides': (lambda r: proposal(r, 'frame-probe')['cost'].update(size='big'),
                                         "a big tool is the owner's decision"),
        'an unknown decider': (lambda r: proposal(r, 'frame-probe').update(decision='lens'),
                               'decision must be one of'),
        'approved as text': (lambda r: proposal(r, 'frame-probe').update(approved='yes'),
                             'approved must be null'),
        'an issue on a proposal not approved': (lambda r: proposal(r, 'frame-probe').update(issue=12),
                                                'only an approved proposal is filed'),
        'an issue that is not a number': (lambda r: proposal(r, 'frame-probe').update(approved=True, issue='#12'),
                                          'issue must be null or an issue number'),
        'a proposal with a key left out': (lambda r: proposal(r, 'frame-probe').pop('benefit'),
                                           'benefit is missing'),
        'a proposal with an unknown key': (lambda r: proposal(r, 'frame-probe').update(owner='x'),
                                           'owner is not a key here'),
        'loops that are not a list': (lambda r: r.update(loops={}), 'loops must be a list'),
    }

    def test_each_rule(self):
        for name, (change, fragment) in self.CASES.items():
            with self.subTest(name):
                problems = toolfit.check(report(change))
                self.assertTrue(problems, 'the check let it through')
                self.assertTrue(any(fragment in p for p in problems), f'{fragment!r} not in {problems}')

    def test_a_report_that_is_not_an_object(self):
        self.assertEqual(toolfit.check([]), ['the report must be an object'])

    def test_every_problem_is_named_at_once(self):
        def three(r):
            r['date'] = 'x'
            loop(r, 'build')['evidence'] = ''
            proposal(r, 'frame-probe')['considered'] = []
        self.assertEqual(len(toolfit.check(report(three))), 3)


class Render(unittest.TestCase):
    def test_the_owners_read(self):
        def decided(r):
            r['proposals'].append(dict(copy.deepcopy(proposal(r, 'game-bridge')), id='replay', title='Replay bot',
                                       approved=True, issue=None))
            r['proposals'].append(dict(copy.deepcopy(proposal(r, 'game-bridge')), id='filed', title='Filed tool',
                                       approved=True, issue=41))
            r['proposals'].append(dict(copy.deepcopy(proposal(r, 'game-bridge')), id='no', title='Not this',
                                       approved=False))
        text = toolfit.render(report(decided))
        self.assertTrue(text.startswith('# Tool fit: owner/game (2026-11-29)\n'))
        self.assertIn('2 of 6 loops are good; not yet: test, see, measure, reach.', text)
        rows = [line.split(' | ')[0] for line in text.splitlines() if line.startswith('| ') and '---' not in line]
        self.assertEqual(rows, ['| Loop', '| build', '| test', '| run', '| see', '| measure', '| reach'])
        self.assertIn('| measure | missing | - |', text)
        heads = [line for line in text.splitlines() if line.startswith('## ')]
        self.assertEqual(heads, ['## Waiting on the owner', '## Approved, not filed yet', '## Filed',
                                 '## The agent may build these (small)', '## Turned down'])
        self.assertIn('- **Filed tool** (#41): bridge for see, test; cost medium', text)
        self.assertIn('Checked first: browser MCP.', text)

    def test_a_stuck_run_says_its_signal_and_a_pipe_does_not_break_the_table(self):
        text = toolfit.render(report(lambda r: (r.update(trigger='stuck', stuck='same red test'),
                                                loop(r, 'build').update(evidence='a | b'))))
        self.assertIn('Run again because work got stuck: same red test', text)
        self.assertIn('a \\| b', text)

    def test_no_proposals(self):
        text = toolfit.render(report(lambda r: r.update(proposals=[])))
        self.assertIn('No new tools proposed.', text)
        self.assertNotIn('## ', text)


class Issues(unittest.TestCase):
    def test_only_approved_proposals_not_filed_yet(self):
        def mixed(r):
            proposal(r, 'game-bridge').update(approved=True)
            proposal(r, 'frame-probe').update(approved=True, issue=7)
        drafts = toolfit.issue_drafts(report(mixed))
        self.assertEqual([d['id'] for d in drafts], ['game-bridge'])
        body = drafts[0]['body']
        self.assertEqual(drafts[0]['title'], 'Game bridge: read the game\'s state and send input from a test')
        self.assertIn('**Loops it closes:** see (now manual), test (now slow).', body)
        self.assertIn('- browser MCP (partly): shows the menus', body)
        self.assertIn('**Cost:** medium:', body)

    def test_a_title_already_filed_is_not_drafted_again(self):
        # check refuses this report; issue_drafts still skips it when called on its own
        def again(r):
            proposal(r, 'game-bridge').update(approved=True, issue=42)
            r['proposals'] += [dict(copy.deepcopy(proposal(r, 'game-bridge')), id=f'game-bridge-{n}', issue=None)
                               for n in (2, 3)]
            r['proposals'].append(dict(copy.deepcopy(proposal(r, 'frame-probe')), approved=True, id='probe-2'))
            proposal(r, 'frame-probe').update(approved=True)
        self.assertEqual([d['id'] for d in toolfit.issue_drafts(report(again))], ['frame-probe'])

    def test_nothing_approved_drafts_nothing(self):
        self.assertEqual(toolfit.issue_drafts(report()), [])


class CommandLine(unittest.TestCase):
    def run_main(self, *args, content=None):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, 'report.json')
            if content is not None:
                with open(path, 'w', encoding='utf-8') as f:
                    f.write(content)
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                code = toolfit.main([*args, path])
            return code, out.getvalue(), err.getvalue().replace(tmp, 'TMP')

    def test_check_of_a_good_report_says_nothing(self):
        self.assertEqual(self.run_main('check', content=json.dumps(report())), (0, '', ''))

    def test_a_refused_report_exits_1_and_renders_nothing(self):
        bad = json.dumps(report(lambda r: r.update(date='x')))
        for command in ('check', 'render', 'issues'):
            with self.subTest(command):
                code, out, err = self.run_main(command, content=bad)
                self.assertEqual((code, out), (1, ''))
                self.assertIn('does not hold (1 problem):\n  - date must be', err)

    def test_render_and_issues_print(self):
        code, out, _ = self.run_main('render', content=json.dumps(report()))
        self.assertEqual((code, out), (0, toolfit.render(report())))
        approved = json.dumps(report(lambda r: proposal(r, 'frame-probe').update(approved=True)))
        code, out, _ = self.run_main('issues', content=approved)
        self.assertEqual(code, 0)
        self.assertEqual([json.loads(line)['id'] for line in out.splitlines()], ['frame-probe'])

    def test_a_missing_or_broken_file_exits_2(self):
        self.assertEqual(self.run_main('check')[0], 2)
        code, _, err = self.run_main('check', content='{')
        self.assertEqual(code, 2)
        self.assertIn('could not be read as JSON', err)


class Docs(unittest.TestCase):
    """README.md documents exactly the format's keys and values; SKILL.md's loop table is the format's loops."""

    @staticmethod
    def read(name):
        with open(os.path.join(KIT, name), encoding='utf-8') as f:
            return f.read()

    def test_the_readme_names_every_key_and_value(self):
        readme = self.read('README.md')
        names = set(re.findall(r'`([a-z-]+)`', readme))
        for group in (toolfit.TOP_KEYS, toolfit.LOOP_KEYS, toolfit.CHECKED_KEYS, toolfit.PROPOSAL_KEYS,
                      toolfit.LOOPS, toolfit.RATINGS, toolfit.TRIGGERS, toolfit.CHECKED_KINDS, toolfit.VERDICTS,
                      toolfit.PROPOSAL_KINDS, toolfit.DECIDERS):
            with self.subTest(group):
                self.assertEqual([k for k in group if k not in names], [])
        self.assertIn(f'(version {toolfit.VERSION})', readme)
        self.assertIn(f'under {toolfit.TEXT_MAX} characters', readme)

    def test_the_skill_lists_the_six_loops_and_its_name(self):
        skill = self.read('SKILL.md')
        self.assertTrue(skill.startswith('---\nname: toolfit\ndescription: '))
        rows = re.findall(r'^\| `([a-z]+)` +\|', skill, re.M)
        self.assertEqual(tuple(rows), toolfit.LOOPS)
        for word in toolfit.RATINGS + toolfit.PROPOSAL_KINDS + toolfit.VERDICTS:
            with self.subTest(word):
                self.assertIn(f'`{word}`', skill)


if __name__ == '__main__':
    unittest.main()
