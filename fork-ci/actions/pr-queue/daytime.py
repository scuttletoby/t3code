"""Classify small changes for the daytime CI pilot using the base policy."""
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import NamedTuple

POLICY = '.github/fork-daytime-ci.json'
SHA = re.compile(r'[0-9a-f]{40}')
EXACT_PATH = re.compile(r'[a-zA-Z0-9._-]+(?:/[a-zA-Z0-9._-]+)+')
REGULAR_EDIT = re.compile(r':100644 100644 [0-9a-f]+ [0-9a-f]+ M')
DIFF = ('diff', '--no-ext-diff', '--no-textconv', '--ignore-submodules=none', '--no-renames', '-z')
RESULT = 'fork-scope-result'
NOTICE = 'daytime pilot base'


class Classification(NamedTuple):
    reason: str
    paths: tuple[str, ...] = ()
    shadow_path: str = ''


def exact_path(path):
    return (isinstance(path, str) and EXACT_PATH.fullmatch(path)
            and all(part not in ('.', '..') for part in path.split('/')))


def read_git(git, *args):
    result = git(*args)
    if result.returncode:
        raise ValueError(f'git {args[0]} failed')
    return result.stdout


def parents(git, commit):
    # cat-file also shows the real parents at a shallow checkout boundary.
    header = read_git(git, 'cat-file', 'commit', commit).split('\n\n', 1)[0]
    return [line[7:] for line in header.splitlines() if line.startswith('parent ')]


def classify(git, base, head, config_path):
    import config
    import review_judge

    try:
        if not SHA.fullmatch(base) or not SHA.fullmatch(head) or parents(git, head) != [base]:
            return Classification('the head must be a single commit directly on the tested base')
        policy = json.loads(read_git(git, 'show', f'{base}:{POLICY}'))
        if not isinstance(policy, dict) or set(policy) - {'shadow_path'} != {'max_lines', 'paths'}:
            return Classification('the base pilot policy is missing or invalid')
        limit, allow = policy['max_lines'], policy['paths']
        shadow_path = policy.get('shadow_path')
        if (type(limit) is not int or not 1 <= limit <= 100 or not isinstance(allow, list) or not allow
                or not all(exact_path(p) and p.startswith('docs/user/') and p.endswith('.md') for p in allow)
                or ('shadow_path' in policy and not (exact_path(shadow_path) and shadow_path.endswith('.browser.test.tsx')))):
            return Classification('the base pilot policy is missing or invalid')

        raw = read_git(git, *DIFF, '--raw', base, head, '--').split('\0')
        if len(raw) % 2 != 1 or raw[-1] != '':
            return Classification('could not read the complete diff')
        entries = list(zip(raw[0:-1:2], raw[1::2]))
        paths = tuple(path for _, path in entries)
        shadow = paths == (shadow_path,)
        if (not entries or not all(REGULAR_EDIT.fullmatch(status) for status, _ in entries)
                or (not shadow and not all(path in allow for path in paths))):
            return Classification('every changed file must be an allowlisted regular-file edit')
        changes = [('M', (path,)) for path in paths]

        review = config.parse(read_git(git, 'show', f'{base}:{config_path}')).review
        if review is None or review.mode != 'enforce':
            return Classification('the base must enforce review rules')
        verdict = review_judge.judge(review, changes, config_path)
        if verdict.weight != 'light' or verdict.lenses:
            return Classification('the base rules require normal or critical review')

        lines = review_judge.numstat_lines(read_git(git, *DIFF, '--numstat', base, head, '--'))
        if lines is None or not 1 <= lines <= limit:
            return Classification('the diff has unknown size or exceeds the pilot line limit')
    except (OSError, ValueError, config.ConfigError, review_judge.JudgeError):
        return Classification('could not read the base policy, review rules or diff')
    if shadow:
        return Classification(f'{lines} added and deleted lines in the shadow file', shadow_path=paths[0])
    return Classification(f'{lines} added and deleted lines in allowlisted files', paths=paths)


def eligible(git, base, head, config_path):
    """Guide paths eligible for the merge handoff."""
    result = classify(git, base, head, config_path)
    return result.paths, result.reason


def main(base, head, candidate, config_path):
    def git(*args):
        return subprocess.run(['git', *args], capture_output=True, text=True, errors='surrogateescape')

    if all(SHA.fullmatch(sha) for sha in (base, head, candidate)):
        try:
            if (parents(git, candidate) == [base, head]
                    and read_git(git, 'rev-parse', f'{candidate}^{{tree}}')
                    == read_git(git, 'rev-parse', f'{head}^{{tree}}')):
                return classify(git, base, head, config_path)
        except (OSError, ValueError):
            pass
    return Classification('could not verify the exact pull request merge candidate')


if __name__ == '__main__':
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    result = main(*sys.argv[1:])
    print(f'Daytime CI: {result.reason}')
    if result.shadow_path:
        print(f'Daytime CI shadow eligible: {result.shadow_path} (Test Web execution unverified)')
    print(f'paths={json.dumps(result.paths, separators=(",", ":"))}' if result.paths else 'paths=')
