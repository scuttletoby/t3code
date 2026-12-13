"""gardener.failures: the tests a GitHub failure annotation names, and whether two failures are the same one."""
import re

# The fork test runner's failure annotation: "<file>[ --run <run>] failed (exit N)[: names]", or "... timed out
# after N s".
RUNNER_MESSAGE = re.compile(r'\S+(?: --run .*?)? (?:failed \(exit [^)]*\)|timed out after \d+ s)(?:: (?P<names>.+))?')
MORE_NAMES = re.compile(r' and \d+ more$')


def tests_of(annotation):
    """[(test file, test name or None)] one failure annotation names; [] for a job-level line (no file)."""
    if annotation.get('annotation_level') != 'failure':
        return []
    path = annotation.get('path') or ''
    if path in ('', '.github'):
        return []
    title = (annotation.get('title') or '').strip()
    if title:
        first, sep, rest = title.partition(' > ')     # "[project] src/x.test.ts > describe > test"
        return [(path, rest if sep and path.endswith(first.split(' ')[-1]) else title)]
    m = RUNNER_MESSAGE.fullmatch((annotation.get('message') or '').split('\n')[0].strip())
    if m and m.group('names'):
        names = [n.strip() for n in MORE_NAMES.sub('', m.group('names')).split(', ') if n.strip()]
        return [(path, n) for n in dict.fromkeys(names)]
    return [(path, None)]


def test_key(path, name):
    """The stable key of one test in the repair record (gardener.repairs), whoever saw it fail."""
    return f'test:{path}::{name or ""}'


def signature(annotation):
    """What the failure said, without what differs from run to run (numbers, commit ids): two failures of one test on
    one base are the same failure when this is equal. '' when the annotation does not say (the fork test runner's
    message names only the test): two changes can break one test in different ways, so that proves nothing."""
    line = (annotation.get('message') or '').split('\n')[0].strip()
    return '' if RUNNER_MESSAGE.fullmatch(line) else steady(line)


def steady(text):
    """Text with its numbers, commit ids and spacing evened out."""
    return re.sub(r'\s+', ' ', re.sub(r'\b(?=[0-9a-f]*[0-9])[0-9a-f]{7,64}\b|\d+', '#', text)).strip()[:300]
