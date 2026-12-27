"""Ignored paths recreated by tools in a checkout, shared by both cleanup commands."""
import fnmatch

GENERATED_HOOKS = ('.vite-hooks/_',)


def made_again(name, regenerable):
    """True for an ignored file or folder a build makes again: its last parts fit a pattern or, for a pattern of a tool's
    own folder (one with a `/`, such as `.vite-hooks/_`), a folder it is in does. Git lists such a folder's files one by
    one when the folder ignores them itself (its own `.gitignore` of `*`). A one-name pattern (`build`) still takes
    only what git lists as that name, never a file that is merely inside a folder of that name."""
    parts = [p for p in name.strip('/').split('/') if p]
    for pattern in regenerable:
        pat = [p for p in pattern.strip('/').split('/') if p]
        ends = range(len(pat), len(parts) + 1) if len(pat) > 1 else [len(parts)]
        if pat and any(all(fnmatch.fnmatchcase(part, p) for part, p in zip(parts[end - len(pat):end], pat))
                       for end in ends):
            return True
    return False
