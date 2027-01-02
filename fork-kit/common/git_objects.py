"""The commits and tags available locally, shared by checkout-cleanup and fork-cleaner."""
import os, re, sys

OID = re.compile(r'[0-9a-f]{40}(?:[0-9a-f]{24})?')
OBJECT = re.compile(r'(commit|tag|blob|tree) ([0-9a-f]{40}(?:[0-9a-f]{24})?)\n')


class Local:
    """One inventory per common git directory per run. Even a refused lazy fetch can cost a partial clone a
    walk of its history, so never give git the remote's object names to look up. Each kit supplies its own
    offline git runner (`bare`: the folder is the git directory itself) and the exception its callers treat as a refusal."""

    def __init__(self, git, unreadable):
        self.git, self.unreadable = git, unreadable
        self.lists = {}

    def _store(self, cwd, **options):
        directory = self.git(cwd, 'rev-parse', '--git-common-dir', **options)
        if directory.count('\n') != 1 or not directory.endswith('\n') or directory == '\n':
            raise self.unreadable('git rev-parse: cannot tell the common git directory')
        return os.path.realpath(os.path.join(cwd, directory[:-1]))

    def objects(self, cwd, **options):
        return self._list(self._store(cwd, **options))

    def _list(self, store):
        common = store.lower() if sys.platform == 'darwin' else os.path.normcase(store)
        if common not in self.lists:
            # Read the store itself. The folder can go or point at another repository at any moment, and its
            # siblings share this answer.
            try:
                self.lists[common] = self._read(store)
            except self.unreadable as ex:
                self.lists[common] = str(ex)
                raise
        answer = self.lists[common]
        if isinstance(answer, str):
            raise self.unreadable(answer)
        return answer

    def with_tips(self, cwd, tips, **options):
        """objects(), after a look at each of these local tips it misses: other work may have committed since the list
        was read. A tip that is really there joins the list; one that is not stays missing. The list and the look ask
        the same store, found once: `cwd` may point at another repository a moment later."""
        store = self._store(cwd, **options)
        found = self._list(store)
        missing = sorted(set(tips) - found)
        if missing:
            found |= self._look_up(store, missing)
        return found

    def _look_up(self, store, oids):
        """Which of these are commits or tags here. `rev-parse --disambiguate` only searches the local packs and loose
        objects, so a missing one costs no walk and no fetch; `cat-file` is then asked only about what is there."""
        if not all(OID.fullmatch(oid) for oid in oids):
            raise self.unreadable('git rev-parse: a local tip is no object id')
        listing = self.git(store, 'rev-parse', *(f'--disambiguate={oid}' for oid in oids), bare=True)
        here = sorted(set(oids).intersection(listing.splitlines()))
        if not here:
            return set()
        return self._commits(self.git(store, 'cat-file', '--batch-check=%(objecttype) %(objectname)',
                                      stdin=''.join(f'{oid}\n' for oid in here), bare=True)).intersection(here)

    def _read(self, store):
        # `bare` names the directory to git, which otherwise may refuse it (safe.bareRepository, safe.directory).
        listing = self.git(
            store, 'cat-file', '--batch-all-objects', '--unordered', '--batch-check=%(objecttype) %(objectname)', bare=True
        )
        found = self._commits(listing)
        if not found:
            raise self.unreadable('git cat-file: no commits or tags listed')
        return found

    def _commits(self, listing):
        found, end = set(), 0
        while end < len(listing):
            match = OBJECT.match(listing, end)
            if not match:
                raise self.unreadable('git cat-file: incomplete or invalid object list')
            if match[1] in ('commit', 'tag'):
                found.add(match[2])
            end = match.end()
        return found
