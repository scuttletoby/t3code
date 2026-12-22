#!/usr/bin/env python3
"""Tests of fork-kit/agent-guards/bin/review-guard (the Claude Code PreToolUse hook that refuses a daytime review
start: daytime pull requests merge on green with no review, reviews run in the nightly audit; owner 12-19). One test
per behaviour: a daytime review is refused, a start of the nightly audit's open night passes, a start the owner asked
for in their own words passes. Its settings entry is tested in wiring.test.py.

  python3 -I -B fork-kit/agent-guards/tests/review-guard.test.py
"""
import datetime, json, os, shutil, sys, tempfile, unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import guards_fixture as fx  # noqa: E402

TODAY = datetime.datetime.now(datetime.timezone.utc).date()
NIGHT = TODAY.isoformat()


def agent(description, prompt, transcript=None):
    ev = {'hook_event_name': 'PreToolUse', 'tool_name': 'Agent', 'session_id': 's',
          'tool_input': {'description': description, 'prompt': prompt}}
    if transcript:
        ev['transcript_path'] = transcript
    return ev


class ReviewGuard(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='review-guard-')
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.state = os.path.join(self.tmp, 'nightly')
        self.machine = fx.own_machine(self.tmp, {'reviewGuard': {'nightlyStateDir': self.state}})

    def run_hook(self, event):
        r = fx.run_hook('review-guard', event, machine=self.machine)
        return r.returncode, r.stderr

    def night(self, state):
        os.makedirs(os.path.join(self.state, 'skyrpg'), exist_ok=True)
        with open(os.path.join(self.state, 'skyrpg', 'state.json'), 'w') as f:
            json.dump({'current': {'night': NIGHT, 'state': state}}, f)

    def transcript(self, *user_texts):
        path = os.path.join(self.tmp, 'session.jsonl')
        with open(path, 'w') as f:
            for t in user_texts:
                f.write(json.dumps({'type': 'user', 'message': {'role': 'user', 'content': t}}) + '\n')
        return path

    def test_a_daytime_review_start_is_refused_and_other_work_runs(self):
        for ev in (agent('Review PR #2766', 'Read-only review of skyrpg PR #2766. Post one comment.'),
                   agent('gate-correctness', 'Read the diff and post:\nlens: gate-correctness · reviewer: Opus'),
                   {'hook_event_name': 'PreToolUse', 'tool_name': 'mcp__t3-code__delegate_task',
                    'tool_input': {'task': 'Look at the change.', 'role': 'review', 'title': 'x'}},
                   {'hook_event_name': 'PreToolUse', 'tool_name': 'mcp__t3-code__lens_start', 'tool_input': {'pr': 7}},
                   {'hook_event_name': 'PreToolUse', 'tool_name': 'Skill', 'tool_input': {'skill': 'skyrpg-review'}}):
            code, err = self.run_hook(ev)
            self.assertEqual(code, 2, (ev, err))
            self.assertIn('Daytime PRs merge on green with no review; reviews run in the nightly audit', err)
        code, err = self.run_hook(agent('Fix the build', 'The build fails on main; fix it and open a PR.'))
        self.assertEqual((code, err), (0, ''))

    def test_a_start_of_the_open_nightly_audit_night_passes(self):
        ev = agent('Review PR #2766', f'item: na-skyrpg-{NIGHT.replace("-", "")}-g1-a\nRead-only review of PR #2766.')
        self.night('open')
        self.assertEqual(self.run_hook(ev)[0], 0)
        self.night('closed')   # the audit's state decides, not the clock: an ended night passes no new review
        self.assertEqual(self.run_hook(ev)[0], 2)

    def test_a_start_the_owner_asked_for_in_their_words_passes(self):
        words = 'please have #2766 reviewed by two lenses'
        line = f'[owner-asked-review] "{words}" (owner {NIGHT})'
        ev = agent('Review PR #2766', f'{line}\nRead-only review of PR #2766.')
        self.assertEqual(self.run_hook(dict(ev, transcript_path=self.transcript(f'Owner: {words}')))[0], 0)
        code, err = self.run_hook(dict(ev, transcript_path=self.transcript('merge it when green')))   # not said
        self.assertEqual(code, 2, err)
        self.assertIn('in no user message of this session', err)

    def test_the_open_pr_work_usage_guard_asks_for_is_no_review(self):
        """#2500: usage-guard's open-pr hint is the daytime rule's own wording, so a line written from it passes."""
        sys.path.insert(0, os.path.join(os.path.dirname(fx.KIT), 'common'))
        import usage_reserve
        about = usage_reserve.DEFAULT_KINDS['open-pr']['about']
        code, err = self.run_hook(agent('Finish PR #42', f'[important:open-pr] {about}\nGet PR #42 green.'))
        self.assertEqual((code, err), (0, ''))


if __name__ == '__main__':
    unittest.main()
