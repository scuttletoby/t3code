"""gardener.brief: what a new session has to know now, on one page (README, Brief): what holds work, what happens next,
what is broken, and where the rest is. Made from the state folder only: no network, nothing written, safe to run
twice. It is private (it names local paths): T3's handoff `command` prints it, never an issue.

Never over MAX_BYTES: the first lines, what is uncertain, the rules and the details always fit; the other lists are
cut, saying how many are left out and what shows them. When something it needs is old, missing or unreadable, it says
so first and sends the reader to the full rules, instead of looking complete."""
import datetime, os, re

from gardener import repairs

MAX_BYTES = 15000
OLD_RUN_HOURS = 36
CELL = 300
ORDER = {'error': 0, 'warn': 1, 'info': 2}


def size(text):
    return len(text.encode('utf-8', 'replace'))


def line(text, limit=CELL):
    text = re.sub(r'\s+', ' ', text).strip()
    return text if size(text) <= limit else text.encode('utf-8', 'replace')[:limit - 3].decode('utf-8', 'ignore') + '...'


def tracked(r):
    return ', '.join(([f'owner {r["owner"]}'] if r.get('owner') else []) +
                     ([f'issue #{r["issue"]}'] if r.get('issue') else [])) or 'no owner, no issue'


def hours(then, now):
    return (now - then).total_seconds() / 3600


def cut(text, room, path, more=False):
    """Text in at most room bytes, whole lines (or whole characters of a single long line), naming where the rest is.
    more: the text is only the start of its file, so it is marked as cut even when it fits."""
    if size(text) <= room and not more:
        return text
    note = f'\n[cut here: read the rest in {path}]'
    part = text.encode('utf-8', 'replace')[:max(0, room - size(note))].decode('utf-8', 'ignore')
    return (part.rpartition('\n')[0] or part) + note


def read_file(f, now):
    """(one line about the file, its text or '', what is uncertain about it or '')."""
    path = os.path.expanduser(f['path'])
    try:
        if not os.path.isfile(path):
            raise FileNotFoundError(path)
        age = hours(datetime.datetime.fromtimestamp(os.stat(path).st_mtime, datetime.timezone.utc), now)
        with open(path, 'rb') as fh:
            raw = fh.read(f['include'] + 1) if f['include'] else b''
    except OSError as e:
        return f'{f["title"]}: {path} (missing)', '', f'{f["title"]} could not be read ({type(e).__name__}): {path}'
    text = cut(raw.decode('utf-8', 'ignore'), f['include'], path, len(raw) > f['include'] > 0)
    old = f'{f["title"]} is {age:.0f} h old (more than {f["maxAgeHours"]} h): {path}' if age > f['maxAgeHours'] else ''
    return f'{f["title"]}: {path} ({age:.0f} h old{", OLD" if old else ""})', text, old


def fit(title, items, room, more):
    """A section with as many of its lines as fit in room bytes; '' when there is nothing to say or no room."""
    if not items:
        return ''
    out, left = f'\n## {title}\n\n', room - size(f'\n## {title}\n\n') - size(more) - 40
    for i, item in enumerate(items):
        row = f'- {item}\n'
        if size(row) > left:
            return out + f'- {len(items) - i} more: {more}\n' if room > 200 else ''
        out, left = out + row, left - size(row)
    return out


def render(project, state, store, now, folder, rules, files):
    """The brief (markdown). state: the project's cli.State."""
    unsure = []
    try:
        records = store.read()
        if store.note:
            unsure.append(store.note)
    except repairs.Refused as e:
        records = {}
        unsure.append(str(e))
    last = state.data.get('lastRun')
    try:
        last = datetime.datetime.fromisoformat(last)
        if hours(last, now) > OLD_RUN_HOURS:
            unsure.append(f'the last gardener run is {hours(last, now):.0f} h old: a finding may be fixed or new')
    except (TypeError, ValueError):
        last = None
        unsure.append(state.note or 'the gardener has not run here yet: nothing is known about findings')
    if state.data.get('reportPending') is True:
        unsure.append('the last report did not reach its issue yet')
    read = [read_file(f, now) for f in files]
    unsure += [u for _, _, u in read if u]
    for r in rules:
        if r.startswith(('/', '~/')) and not os.path.exists(os.path.expanduser(r)):
            unsure.append(f'a rules file is missing: {r}')

    # a test only one pull request saw fail is that pull request's own work, not something broken here
    opened = {k: r for k, r in records.items() if r['state'] == 'open' and r.get('severity', 'warn') != 'info'
              and (r.get('finding') or r.get('holds'))}
    holds, events = [], []
    for k, r in sorted(records.items()):
        for h in r.get('holds') or []:
            waiting = ', '.join(f'#{n}' for n in sorted(h['waiting'], key=int)) or 'none yet'
            if h['state'] == 'holding':
                holds.append(line(f'{r["title"]} ({r["where"]}): #{h["owner"]} fixes it, {tracked(r)}. Start no other '
                                  f'try on: {waiting}. Base {h["base"][:9]}, ends at the latest {h["until"]}'))
                events.append((h['until'], line(f'#{h["owner"]} merges the fix of {r["title"]} and wakes {waiting}; at '
                                                f'the latest {h["until"]} the hold ends')))
            for n, w in h['waiting'].items():
                if w.get('wake') == 'due':
                    events.append(('', line(f'#{n} still has to be told: '
                                            + repairs.WAKE[h['state']].format(name=r['title'], owner=h['owner'], pr=n))))
    late = []
    for r in opened.values():
        with_day = r.get('reported') or r['firstSeen']
        try:
            due = datetime.date.fromisoformat(with_day) + datetime.timedelta(days=project['repair']['overdueDays'])
            late.append((f'{due.isoformat()}T00:00:00Z', line(f'{r["title"]} is overdue on {due.isoformat()}')))
        except ValueError:
            pass
    events += sorted(late)[:1]
    if project['schedule']:
        events.append(('~', f'the gardener runs daily after {project["schedule"]}'))
    # the worst first, then the newest: what does not fit is the oldest of the least severe
    ranked = sorted(opened.values(), key=lambda r: (r['title'], r['where']))
    ranked.sort(key=lambda r: r.get('reopened') or r['firstSeen'], reverse=True)
    ranked.sort(key=lambda r: ORDER.get(r.get('severity') or 'warn', 1))
    listed = [line(f'{r.get("severity", "warn")}: {r["title"]}' + (f' at {r["where"]}' if r.get('where') else '')
                   + (f' ({r["count"]} findings)' if r.get('count', 1) > 1 else '')
                   + f': since {r.get("reopened") or r["firstSeen"]}, last {r["lastSeen"]}, {tracked(r)}. '
                   + (r.get('detail') or ''))
              for r in ranked]

    head = (f'# Brief: {project["name"]}, {repairs.stamp(now)}\n\nFrom the gardener\'s private record'
            + (f', last run {repairs.stamp(last)}' if last else '') + '. Check an item before you act on it. Private: '
            'never post this text.\n')
    if unsure:
        head += '\n## Not certain\n\n' + ''.join(f'- {line(u)}\n' for u in unsure[:10])
        head += f'- {len(unsure) - 10} more\n' if len(unsure) > 10 else ''
        head += '- So this brief may be incomplete. Read the full rules (below) before you act.\n' if rules else \
            '- So this brief may be incomplete: look at the live state before you act.\n'
    tail = '\n## Full rules and details\n\n' + ''.join(f'- Rules: {r}\n' for r in rules)
    tail += f'- Full report: {os.path.join(folder, "report.md")}\n- Record: {store.path} (`gardener repair list --project ' \
            f'{project["name"]}`)\n'
    if project['reportRepo'] and state.issue():
        tail += f'- Report issue: {project["reportRepo"]}#{state.issue()}\n'
    tail += ''.join(f'- {line(about)}\n' for about, _, _ in read)
    show = f'`gardener repair list --project {project["name"]}`'
    room = MAX_BYTES - size(head + tail)
    coming = fit('Next', [e for _, e in sorted(events)][:5] or ['nothing is scheduled'], room // 4, show)
    body = fit('Holds', holds or ['none'], room // 3, show) + coming
    texts = [(f, text.strip()) for f, (_, text, _) in zip(files, read) if text.strip()]
    asked = sum(size(t) + size(f['title']) + 10 for f, t in texts)
    room = MAX_BYTES - size(head + body + tail)
    body += fit(f'Open ({len(listed)})', listed or ['nothing is known to be broken'], room - min(asked, room // 2), show)
    for i, (f, text) in enumerate(texts):
        share = (MAX_BYTES - size(head + body + tail)) // (len(texts) - i) - size(f['title']) - 10
        if share > 400:
            body += f'\n## {f["title"]}\n\n{cut(text, share, os.path.expanduser(f["path"]))}\n'
        else:
            unsaid = f'\n## {f["title"]}\n\n- no room: read the file named below\n'
            body += unsaid if size(head + body + unsaid + tail) <= MAX_BYTES else ''
    return head + body + tail
