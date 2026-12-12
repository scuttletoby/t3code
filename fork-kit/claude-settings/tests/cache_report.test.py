"""cache-report (fork-kit/claude-settings/bin/cache-report) on stand-in transcripts in a temporary folder.

  python3 -I -B fork-kit/claude-settings/tests/cache_report.test.py

What would mislead a reader if it broke: a streamed call (several lines, one message id) counted once, with its
last usage; sidechain lines and synthetic messages left out; a call after a gap longer than the TTL that rereads
little counted as a rewrite; the replay keeping tools + system warm under messages-5m and not under all-5m, and
writing a cold tools + system prefix at the 1h rate under messages-5m; odd lines and regex misses not crashing.
"""
import io, json, os, shutil, sys, tempfile, unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader

KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOL = os.path.join(KIT, 'bin', 'cache-report')


def load_tool():
    loader = SourceFileLoader('cache_report', TOOL)
    module = module_from_spec(spec_from_loader('cache_report', loader))
    loader.exec_module(module)
    return module


cr = load_tool()
T0 = datetime(2026, 12, 1, tzinfo=timezone.utc)


def call(msg_id, minute, write, read, w5m=False, sidechain=False, model='claude-opus-5-5'):
    split = {'ephemeral_1h_input_tokens': 0 if w5m else write, 'ephemeral_5m_input_tokens': write if w5m else 0}
    return {
        'type': 'assistant', 'isSidechain': sidechain,
        'timestamp': (T0 + timedelta(minutes=minute)).isoformat().replace('+00:00', 'Z'),
        'message': {'id': msg_id, 'model': model, 'usage': {
            'input_tokens': 2, 'cache_creation_input_tokens': write, 'cache_read_input_tokens': read,
            'cache_creation': split}},
    }


def user(text):
    return {'type': 'user', 'message': {'role': 'user', 'content': text}}


class Case(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix='t3-cache-report-')
        self.addCleanup(shutil.rmtree, self.dir, True)

    def session(self, name, entries):
        with open(os.path.join(self.dir, name + '.jsonl'), 'w') as f:
            for e in entries:
                f.write(json.dumps(e) + '\n')
            f.write('not json\n')

    def run_json(self, *extra):
        out = io.StringIO()
        with redirect_stdout(out):
            code = cr.main(['--dir', self.dir, '--days', '100000', '--json', *extra])
        self.assertEqual(code, 0)
        return json.loads(out.getvalue())

    def test_streamed_call_counted_once_with_its_last_usage(self):
        self.session('a', [
            user('Act as the lens for #1'),
            call('m1', 0, 100, 0),            # first streamed line, usage not final yet
            call('m1', 0, 9000, 30000),       # same message id: this usage wins
            call('m2', 1, 500, 39000),
            call('s1', 1, 99999, 0, sidechain=True),
            call('x1', 2, 77777, 0, model='<synthetic>'),
        ])
        row = self.run_json('--kind-regex', r'Act as the ([\w-]+)')['lens']
        self.assertEqual(row['sessions'], 1)
        self.assertEqual(row['first_call_shared_prefix'], '1/1')
        self.assertEqual(row['first_call_write_median'], 9000)
        self.assertEqual(row['written_1h'], 9500)
        self.assertEqual(row['read'], 69000)
        self.assertEqual(row['calls_median'], 2)

    def test_kind_is_other_without_a_match_and_all_without_a_regex(self):
        self.session('a', [user('Act as the writer here'), call('m1', 0, 10, 20000)])
        self.session('b', [user('hello'), call('m2', 0, 10, 20000)])
        grouped = self.run_json('--kind-regex', r'Act as the ([\w-]+)')
        self.assertEqual(sorted(grouped), ['ALL', 'other', 'writer'])
        self.assertEqual(sorted(self.run_json()), ['all'])

    def test_a_call_after_a_long_gap_that_rereads_little_is_a_rewrite(self):
        self.session('a', [
            user('x'),
            call('m1', 0, 50000, 30000),
            call('m2', 20, 1000, 80000),      # 20 min later, read everything: no rewrite
            call('m3', 100, 80000, 30000),    # 80 min later, only the base read back: a rewrite
        ])
        row = self.run_json()['all']
        self.assertEqual(row['gap_5_60m'], {'gaps': 1, 'rewrites': 0, 'rewrite_tokens': 0})
        self.assertEqual(row['gap_ge_60m'], {'gaps': 1, 'rewrites': 1, 'rewrite_tokens': 80000})

    def test_replay_keeps_the_shared_prefix_warm_only_under_messages_5m(self):
        # One session, nothing else running: its first call finds no warm 5m prefix under all-5m.
        self.session('a', [user('x'), call('m1', 0, 10000, 30000), call('m2', 1, 1000, 40000)])
        row = self.run_json()['all']
        now = 2 * 10000 + 0.1 * 30000 + 2 + 2 * 1000 + 0.1 * 40000 + 2
        msgs5m = 1.25 * 10000 + 0.1 * 30000 + 2 + 1.25 * 1000 + 0.1 * 40000 + 2
        all5m = 1.25 * (10000 + 30000) + 2 + 1.25 * 1000 + 0.1 * 40000 + 2
        self.assertEqual(row['cost_units'], round(now))
        self.assertAlmostEqual(row['replay_messages_5m_saving'], round(1 - msgs5m / now, 3))
        self.assertAlmostEqual(row['replay_all_5m_saving'], round(1 - all5m / now, 3))
        self.assertGreater(row['replay_messages_5m_saving'], row['replay_all_5m_saving'])

    def test_a_cold_first_call_writes_the_base_at_1h_under_messages_5m(self):
        # Nothing warm: messages-5m still writes tools + system (the 30K base) at 1h; only the rest is 5m.
        self.session('a', [user('x'), call('m1', 0, 40000, 0), call('m2', 1, 1000, 40000)])
        row = self.run_json()['all']
        now = 2 * 40000 + 2 + 2 * 1000 + 0.1 * 40000 + 2
        msgs5m = 2 * 30000 + 1.25 * 10000 + 2 + 1.25 * 1000 + 0.1 * 40000 + 2
        all5m = 1.25 * 40000 + 2 + 1.25 * 1000 + 0.1 * 40000 + 2
        self.assertAlmostEqual(row['replay_messages_5m_saving'], round(1 - msgs5m / now, 3))
        self.assertAlmostEqual(row['replay_all_5m_saving'], round(1 - all5m / now, 3))
        self.assertAlmostEqual(row['replay_messages_5m_saving'], 0.096)
        self.assertAlmostEqual(row['replay_all_5m_saving'], 0.358)

    def test_lines_that_are_not_objects_or_have_no_message_are_skipped(self):
        self.session('a', [[1, 2], 'text', None, {'type': 'user', 'message': None},
                           user('Act as the writer here'), call('m1', 0, 10, 20000)])
        self.assertEqual(sorted(self.run_json('--kind-regex', r'Act as the ([\w-]+)')), ['writer'])

    def test_an_optional_group_that_does_not_match_is_other(self):
        self.session('a', [user('Act as somebody'), call('m1', 0, 10, 20000)])
        self.session('b', [user('Act as the lens'), call('m2', 0, 10, 20000)])
        grouped = self.run_json('--kind-regex', r'Act as (?:the ([\w-]+))?')
        self.assertEqual(sorted(grouped), ['ALL', 'lens', 'other'])

    def test_no_sessions_is_exit_1(self):
        self.assertEqual(cr.main(['--dir', self.dir]), 1)


if __name__ == '__main__':
    unittest.main(verbosity=1)
