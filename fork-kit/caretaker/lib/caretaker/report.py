"""One live report per repository: a comment the caretaker owns on that repository's report issue (the gardener's
report issue, or one made for it), found again by its marker and edited in place. Text a person wrote anywhere
else on the issue is never touched. Edited only when what it says changed, or once per heartbeat so its time shows
the caretaker is alive.

The repositories can be public: what is published goes through `public()` (no home paths, addresses or thread
ids), names only `#N` references, and names a local file by its base name only."""
import hashlib, re, time

from .gh import GhError

MARK = '<!-- caretaker-report:%s -->'
WORDS = {'board.status': 'board cards moved', 'issue.close': 'delivered issues closed',
         'branch.delete': 'merged branches deleted', 'queue.writer': 'stuck-PR writers queued',
         'queue.doc': 'doc tidy writers queued', 'queue.cancel': 'queued writers for finished PRs cancelled',
         'prune.branch': 'unused branches deleted', 'prune.tag': 'unused tags deleted'}
HIDE = [(re.compile(r'(?:/home|/Users|/root)/\S*'), '<path>'),
        (re.compile(r'\b\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?\b'), '<address>'),
        (re.compile(r'\b(?:thread:|mcp:launch:)\S+'), '<thread>'),
        (re.compile(r'\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b'), '<id>'),
        (re.compile(r'\b(?:gh[pousr]_|github_pat_)[A-Za-z0-9_]+'), '<token>')]
MAX_LINES = 60


def public(text):
    for rx, sub in HIDE:
        text = rx.sub(sub, text)
    return text


def render(name, mode, findings, done_24h, errors, now, every_min):
    """(markdown, digest of everything but the time)."""
    todo = [f for f in findings if not f['handled']]
    handled = [f for f in findings if f['handled'] and not f.get('parked')]
    parked = [f for f in findings if f.get('parked')]
    counts = {}
    for r in done_24h:
        counts[r['type']] = counts.get(r['type'], 0) + 1
    body = []
    top = [f for f in todo if f.get('top')]
    if top:
        # a red default branch holds every merge that trusts it: above everything else
        body.append(f'**Fix first ({len(top)})**')
        for f in sorted(top, key=lambda f: (f['kind'], f['ref'])):
            body.append(f'- {f["ref"]}: {f["text"]} → {f["next"]} `{f["kind"]}`')
        body.append('')
        todo = [f for f in todo if not f.get('top')]
    fixed = ', '.join(f'{n} {WORDS.get(t, t)}' for t, n in sorted(counts.items())) or 'nothing'
    body.append(f'Fixed by itself in the last 24 h: {fixed}.')
    if todo:
        body.append(f'\n**Needs a person ({len(todo)})**')
        for f in sorted(todo, key=lambda f: (f['kind'], f['ref']))[:MAX_LINES]:
            nxt = f' → {f["next"]}' if f['next'] else ''
            body.append(f'- {f["ref"]}: {f["text"]}{nxt} `{f["kind"]}`')
        if len(todo) > MAX_LINES:
            body.append(f'- and {len(todo) - MAX_LINES} more (local report)')
    else:
        body.append('\n**Needs a person: nothing.**')
    if handled:
        refs = sorted({f['ref'] for f in handled})
        body.append(f'\n**In hand ({len(handled)})**: ' + ', '.join(refs[:40])
                    + (' …' if len(refs) > 40 else '') + ' (an agent or a queued writer has each).')
    if parked:
        # parked on purpose (red or idle by design): no writer, and the reason in sight
        body.append(f'\n**Parked ({len(parked)})**: ' + '; '.join(f'{f["ref"]} ({f["text"]})'
                                                              for f in sorted(parked, key=lambda f: f['ref'])[:40]))
    if errors:
        body.append('\n**Not read this run** (nothing was changed from these): '
                    + '; '.join(sorted(set(errors)))[:800])
    text = public('\n'.join(body))
    digest = hashlib.sha256((mode + text).encode()).hexdigest()
    head = (MARK % name + f'\n### Caretaker: {name}\n'
            f'_{time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(now))}, every {every_min} min, mode {mode}. '
            'Edited in place; the daily gardener report above stays the safety net._\n\n')
    return head + text + '\n', digest


def publish(gh, repo, issue, name, text, comment_id):
    """Edit the caretaker's comment (found by id, else by its marker), or post it. Returns the comment id."""
    mark = MARK % name
    if comment_id:
        try:
            c = gh.rest('GET', f'repos/{repo}/issues/comments/{comment_id}')
            if isinstance(c, dict) and mark in (c.get('body') or ''):
                gh.rest('PATCH', f'repos/{repo}/issues/comments/{comment_id}', {'body': text})
                return comment_id
        except GhError as e:
            if not e.missing:
                raise
    found = None
    for page in range(1, 11):
        got = gh.rest('GET', f'repos/{repo}/issues/{issue}/comments?per_page=100&page={page}')
        if not isinstance(got, list):
            raise GhError('comments: not a list')
        for c in got:
            if mark in (c.get('body') or ''):
                found = c['id']
        if len(got) < 100:
            break
    if found:
        gh.rest('PATCH', f'repos/{repo}/issues/comments/{found}', {'body': text})
        return found
    c = gh.rest('POST', f'repos/{repo}/issues/{issue}/comments', {'body': text})
    return c.get('id') if isinstance(c, dict) else None
