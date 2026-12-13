"""purpose_map.py: the purpose and outcome map (#2034). A clean flow has no findings; a removed moment shows its entry as
drift; a later check to a missing or earlier moment is flagged; an empty required field is a finding and `unknown` is
not; a pause needs less; a moment with no entry stays advisory under --strict; the same input gives the same bytes and
leaves the written report alone; an empty project gives an honest empty report; input the checker cannot trust (empty,
cut off, another version) is refused and never replaces a report; project text cannot inject markup into the page.

  python3 -I -B fork-kit/purpose-map/tests/purpose-map.test.py
"""
import io, json, os, sys, tempfile, unittest
from contextlib import redirect_stderr, redirect_stdout

sys.dont_write_bytecode = True   # the CI runner has no -B; keep the kit folder free of __pycache__

KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, KIT)
import purpose_map  # noqa: E402

ENTRY = {'question': 'Notice the door', 'action': 'Open it', 'help': 'A glow', 'consequence': 'The door opens',
         'recovery': 'The glow returns', 'laterCheck': 'none', 'time': 20}


def flow(change=None):
    """A synthetic three-moment flow a -> b -> c, each with a full entry; a's later check is c."""
    d = {'version': 1, 'ids': ['a', 'b', 'c'], 'edges': [['a', 'b'], ['b', 'c']],
         'entries': [dict(ENTRY, id=i) for i in ('a', 'b', 'c')]}
    d['entries'][0]['laterCheck'] = 'c'
    if change:
        change(d)
    return d


def entry(d, mid):
    return next(e for e in d['entries'] if e['id'] == mid)


def findings(d):
    return [(f['kind'], f['id']) for f in purpose_map.analyse(purpose_map.load(json.dumps(d)))[1]]


def run(args, stdin=''):
    out, err = io.StringIO(), io.StringIO()
    old = sys.stdin
    sys.stdin = io.StringIO(stdin)
    try:
        with redirect_stdout(out), redirect_stderr(err):
            code = purpose_map.main(args)
    finally:
        sys.stdin = old
    return code, out.getvalue(), err.getvalue()


class Findings(unittest.TestCase):
    def test_a_complete_flow_has_no_findings(self):
        self.assertEqual(findings(flow()), [])

    def test_the_example_has_only_its_advisory_gap(self):
        with open(os.path.join(KIT, 'adapter.example.json'), encoding='utf-8') as f:
            d = json.load(f)
        self.assertEqual(findings(d), [('coverage', 'goodbye')])

    def test_an_entry_whose_moment_was_removed_is_drift(self):
        def drop_b(d):
            d['ids'].remove('b')
            d['edges'] = [['a', 'c']]
        self.assertEqual(findings(flow(drop_b)), [('drift', 'b')])

    def test_a_later_check_to_a_missing_moment_is_flagged(self):
        self.assertEqual(findings(flow(lambda d: entry(d, 'a').update(laterCheck='gone'))), [('later-check', 'a')])

    def test_a_later_check_to_an_earlier_moment_or_itself_is_flagged(self):
        self.assertEqual(findings(flow(lambda d: entry(d, 'c').update(laterCheck='a'))), [('later-check', 'c')])
        self.assertEqual(findings(flow(lambda d: entry(d, 'b').update(laterCheck='b'))), [('later-check', 'b')])

    def test_a_later_check_reached_through_a_loop_back_holds(self):
        def loop(d):
            d['edges'].append(['c', 'a'])
            entry(d, 'c')['laterCheck'] = 'b'
        self.assertEqual(findings(flow(loop)), [])

    def test_an_empty_field_is_a_finding_and_unknown_is_not(self):
        self.assertEqual(findings(flow(lambda d: entry(d, 'b').update(help='  '))), [('empty', 'b')])
        self.assertEqual(findings(flow(lambda d: entry(d, 'b').pop('recovery'))), [('empty', 'b')])
        d = flow(lambda d: entry(d, 'b').update(help='unknown', time='unknown', laterCheck='unknown'))
        self.assertEqual(findings(d), [])
        s = purpose_map.summary(d, *purpose_map.analyse(d))
        self.assertEqual(s['unknown'], 3)

    def test_a_pause_needs_only_its_question_and_time(self):
        d = flow(lambda d: d['entries'].__setitem__(1, {'id': 'b', 'kind': 'pause', 'question': 'Rest',
                                                        'time': 'none'}))
        self.assertEqual(findings(d), [])
        self.assertEqual(findings(flow(lambda d: d['entries'].__setitem__(
            1, {'id': 'b', 'kind': 'pause', 'time': 5}))), [('empty', 'b')])

    def test_a_typo_in_a_key_is_named_and_project_keys_pass(self):
        self.assertEqual(findings(flow(lambda d: entry(d, 'b').update({'consequense': 'x'}))), [('adapter', 'b')])
        self.assertEqual(findings(flow(lambda d: entry(d, 'b').update({'x-stage': 7}))), [])


class Command(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)

    def path(self, name):
        return os.path.join(self.dir.name, name)

    def write(self, name, text):
        with open(self.path(name), 'w', encoding='utf-8') as f:
            f.write(text)
        return self.path(name)

    def test_strict_fails_on_drift_but_not_on_a_moment_without_an_entry(self):
        drift = json.dumps(flow(lambda d: d['ids'].append('d') or d['entries'].append(dict(ENTRY, id='old'))))
        self.assertEqual(run(['check', '-'], drift)[0], 0)
        code, out, _ = run(['check', '-', '--strict'], drift)
        self.assertEqual(code, 1)
        self.assertEqual(out.splitlines(), ['coverage: d: no purpose entry yet',
                                            'drift: old: this entry has no moment of that ID any more '
                                            '(removed or renamed?)'])
        no_entry = json.dumps(flow(lambda d: d['ids'].append('d')))
        self.assertEqual(run(['check', '-', '--strict'], no_entry)[0], 0)

    def test_a_rerun_with_the_same_input_gives_the_same_bytes_and_rewrites_nothing(self):
        src = self.write('in.json', json.dumps(flow(lambda d: entry(d, 'b').update(help='unknown'))))
        for fmt in ('html', 'md'):
            out = self.path(f'map.{fmt}')
            self.assertEqual(run(['report', src, '--format', fmt, '--out', out])[0], 0)
            with open(out, 'rb') as f:
                first = f.read()
            before = os.stat(out)
            self.assertEqual(run(['report', src, '--format', fmt, '--out', out])[0], 0)
            with open(out, 'rb') as f:
                self.assertEqual(f.read(), first)
            after = os.stat(out)
            self.assertEqual((after.st_ino, after.st_mtime_ns), (before.st_ino, before.st_mtime_ns))
        self.assertEqual(sorted(os.listdir(self.dir.name)), ['in.json', 'map.html', 'map.md'])   # no temp left

    def test_an_empty_project_gives_an_honest_empty_report(self):
        empty = json.dumps({'version': 1, 'ids': [], 'edges': [], 'entries': []})
        for fmt in ('html', 'md'):
            code, out, err = run(['report', '-', '--format', fmt, '--strict'], empty)
            self.assertEqual((code, err), (0, ''))
            self.assertIn('0 moments, 0 with a purpose entry', out)
            self.assertIn('The adapter listed no moments and no entries', out)

    def test_input_it_cannot_trust_is_refused_and_never_replaces_a_report(self):
        out = self.write('map.html', 'the last good report\n')
        whole = json.dumps(flow())
        cases = {'': 'the adapter printed nothing',
                 whole[:len(whole) // 2]: 'did the adapter stop half-way?',
                 json.dumps(flow(lambda d: d.update(version=0))): 'version 0 is older than any version',
                 json.dumps(flow(lambda d: d.update(version=2))): 'version 2 is newer than this checker',
                 json.dumps(flow(lambda d: d.pop('version'))): '"version" must be a whole number'}
        for text, why in cases.items():
            with self.subTest(why):
                code, stdout, err = run(['report', '-', '--out', out], text)
                self.assertEqual((code, stdout), (2, ''))
                self.assertIn(why, err)
                with open(out, encoding='utf-8') as f:
                    self.assertEqual(f.read(), 'the last good report\n')
        self.assertEqual(os.listdir(self.dir.name), ['map.html'])

    def test_project_text_cannot_add_markup_to_the_page(self):
        d = flow(lambda d: entry(d, 'b').update(question='<script>alert(1)</script>', id='b'))
        d['ids'][1] = 'b'
        code, out, _ = run(['report', '-'], json.dumps(d))
        self.assertEqual(code, 0)
        self.assertNotIn('<script>', out)
        self.assertIn('&lt;script&gt;alert(1)&lt;/script&gt;', out)


if __name__ == '__main__':
    unittest.main()
