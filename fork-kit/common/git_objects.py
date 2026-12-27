"""The commits and tags available locally, shared by checkout-cleanup and fork-cleaner."""
import os, re, sys

OBJECT = re.compile(r'(commit|tag|blob|tree) ([0-9a-f]{40}(?:[0-9a-f]{24})?)\n')


class Local:
    """One inventory per common git directory per run. Even a refused lazy fetch can cost a partial clone a
    walk of its history, so never give git the remote's object names to look up. Each kit supplies its own
    offline git runner and the exception its callers treat as a refusal."""

    def __init__(self, git, unreadable):
        self.git, self.unreadable = git, unreadable
        self.lists = {}

    def objects(self, cwd, **options):
        directory = self.git(cwd, 'rev-parse', '--git-common-dir', **options)
        if directory.count('\n') != 1 or not directory.endswith('\n') or directory == '\n':
            raise self.unreadable('git rev-parse: cannot tell the common git directory')
        path = os.path.realpath(os.path.join(cwd, directory[:-1]))
        common = path.lower() if sys.platform == 'darwin' else os.path.normcase(path)
        if common not in self.lists:
            try:
                self.lists[common] = self._read(cwd, **options)
            except self.unreadable as ex:
                self.lists[common] = str(ex)
        answer = self.lists[common]
        if isinstance(answer, str):
            raise self.unreadable(answer)
        return answer

    def _read(self, cwd, **options):
        listing = self.git(cwd, 'cat-file', '--batch-all-objects', '--unordered',
                           '--batch-check=%(objecttype) %(objectname)', **options)
        found, end = set(), 0
        while end < len(listing):
            match = OBJECT.match(listing, end)
            if not match:
                raise self.unreadable('git cat-file: incomplete or invalid object list')
            if match[1] in ('commit', 'tag'):
                found.add(match[2])
            end = match.end()
        if not found:
            raise self.unreadable('git cat-file: no commits or tags listed')
        return found
