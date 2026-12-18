"""Classify the small, explicitly allowlisted changes that can run affected CI on submission."""
import json
import re
import subprocess
import sys
from pathlib import Path

POLICY = '.github/fork-daytime-ci.json'
SHA = re.compile(r'[0-9a-f]{40}')
EXACT_PATH = re.compile(r'[a-zA-Z0-9._-]+(?:/[a-zA-Z0-9._-]+)+')
REGULAR_EDIT = re.compile(r':100644 100644 [0-9a-f]+ [0-9a-f]+ M')
DIFF = ('diff', '--no-ext-diff', '--no-textconv', '--ignore-submodules=none', '--no-renames', '-z')
RESULT = 'fork-scope-result'
NOTICE = 'daytime pilot base'


def read_git(git, *args):
    result = git(*args)
    if result.returncode:
        raise ValueError(f'git {args[0]} failed')
    return result.stdout


def parents(git, commit):
    # cat-file also shows the real parents at a shallow checkout boundary.
    header = read_git(git, 'cat-file', 'commit', commit).split('\n\n', 1)[0]
    return [line[7:] for line in header.splitlines() if line.startswith('parent ')]


def eligible(git, base, head, config_path):
    """(paths, reason). Empty paths keep the normal path for uncertain or out-of-scope changes."""
    import config
    import review_judge

    try:
        if not SHA.fullmatch(base) or not SHA.fullmatch(head) or parents(git, head) != [base]:
            return (), 'the head must be a single commit directly on the tested base'
        policy = json.loads(read_git(git, 'show', f'{base}:{POLICY}'))
        if not isinstance(policy, dict) or set(policy) != {'max_lines', 'paths'}:
            return (), 'the base pilot policy is missing or invalid'
        limit, allow = policy['max_lines'], policy['paths']
        if (type(limit) is not int or not 1 <= limit <= 100 or not isinstance(allow, list) or not allow
                or not all(isinstance(p, str) and EXACT_PATH.fullmatch(p)
                           and all(part not in ('.', '..') for part in p.split('/')) for p in allow)):
            return (), 'the base pilot policy is missing or invalid'

        raw = read_git(git, *DIFF, '--raw', base, head, '--').split('\0')
        if len(raw) % 2 != 1 or raw[-1] != '':
            return (), 'could not read the complete diff'
        entries = list(zip(raw[0:-1:2], raw[1::2]))
        if not entries or not all(REGULAR_EDIT.fullmatch(status) and path in allow for status, path in entries):
            return (), 'every changed file must be an allowlisted regular-file edit'
        changes = [('M', (path,)) for _, path in entries]

        review = config.parse(read_git(git, 'show', f'{base}:{config_path}')).review
        if review is None or review.mode != 'enforce':
            return (), 'the base must enforce review rules'
        verdict = review_judge.judge(review, changes, config_path)
        if verdict.weight != 'light' or verdict.lenses:
            return (), 'the base rules require normal or critical review'

        lines = review_judge.numstat_lines(read_git(git, *DIFF, '--numstat', base, head, '--'))
        if lines is None or not 1 <= lines <= limit:
            return (), 'the diff has unknown size or exceeds the pilot line limit'
    except (OSError, ValueError, config.ConfigError, review_judge.JudgeError):
        return (), 'could not read the base policy, review rules or diff'
    return tuple(path for _, path in entries), f'{lines} added and deleted lines in allowlisted files'


def main(base, head, candidate, config_path):
    def git(*args):
        return subprocess.run(['git', *args], capture_output=True, text=True, errors='surrogateescape')

    if all(SHA.fullmatch(sha) for sha in (base, head, candidate)):
        try:
            if (parents(git, candidate) == [base, head]
                    and read_git(git, 'rev-parse', f'{candidate}^{{tree}}')
                    == read_git(git, 'rev-parse', f'{head}^{{tree}}')):
                return eligible(git, base, head, config_path)
        except (OSError, ValueError):
            pass
    return (), 'could not verify the exact pull request merge candidate'


if __name__ == '__main__':
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    paths, reason = main(*sys.argv[1:])
    print(f'Daytime CI: {reason}')
    print(f'paths={json.dumps(paths, separators=(",", ":"))}' if paths else 'paths=')
