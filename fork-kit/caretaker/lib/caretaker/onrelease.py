"""A published release runs a command on this machine (`onRelease`, opt-in per repository), such as golive's
`t3-golive follow --target`.

Every run reads the repository's newest published release with the ETag of the last answer (unchanged: a free 304)
and, in write mode, runs the command with the release tag as its last argument, again on every run, until it exits
0 for that tag. A newer tag replaces one that never got there, so a machine back after days asks only for the
newest. Exit 75 means "going, ask again" and is a quiet report line; any other failure is a report line with what
the command said."""
import subprocess

from . import rules
from .gh import GhError

LATER = 75


def check_config(name, o):
    cmd = o.get('command') if isinstance(o, dict) else None
    if not isinstance(cmd, list) or not cmd or not all(isinstance(x, str) and x for x in cmd):
        raise ValueError(f'{name}: onRelease.command must be a list of words (the tag is added last)')
    o.setdefault('timeoutSeconds', 300)
    if not isinstance(o['timeoutSeconds'], int) or o['timeoutSeconds'] < 1:
        raise ValueError(f'{name}: onRelease.timeoutSeconds must be whole seconds above 0')


def _said(p):
    lines = [x.strip() for x in ((p.stdout or '') + '\n' + (p.stderr or '')).splitlines() if x.strip()]
    return lines[-1][:300] if lines else f'exit {p.returncode}'


def check(gh, r, rs, write, errors, run=subprocess.run):
    """Findings for one repository's newest release; keeps its state in rs['onRelease']."""
    o, repo = r['onRelease'], r['repo']
    st = rs['onRelease'] if isinstance(rs.get('onRelease'), dict) else {}
    rs['onRelease'] = st
    try:
        data, st['etag'] = gh.get_if_changed(f'repos/{repo}/releases/latest', st.get('etag'))
    except GhError as e:
        if not e.missing:            # 404: no release published yet
            errors.append(f'newest release ({e})')
        return []
    if data is not None:
        tag = data.get('tag_name') if isinstance(data, dict) else None
        st['tag'] = tag if isinstance(tag, str) and tag else None
    tag = st.get('tag')
    if not tag or st.get('done') == tag:
        return []
    argv = [*o['command'], tag]
    if not write:
        return [rules.finding('release.new', tag, f'would run {" ".join(argv)}', 'write mode runs it')]
    try:
        p = run(argv, capture_output=True, text=True, timeout=o['timeoutSeconds'], stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as e:
        return [rules.finding('release.failed', tag, f'{argv[0]}: {type(e).__name__}: {str(e)[:200]}',
                              'asked again on the next run')]
    if p.returncode == 0:
        st['done'] = tag
        return []
    if p.returncode == LATER:
        return [rules.finding('release.going', tag, _said(p), 'asked again on the next run', handled=True)]
    return [rules.finding('release.failed', tag, _said(p), 'asked again on the next run; see what it says')]
