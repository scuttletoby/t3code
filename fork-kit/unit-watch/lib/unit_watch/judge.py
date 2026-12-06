"""unit_watch.judge: what one scan of failed units means, given the kept state. No I/O: the caller reads systemd and
the clock, and keeps the state (fork-kit/unit-watch/README.md, "The state question").

A unit's failure streak starts when a scan first finds it failed and ends at the first scan that finds it not
failed. One streak gives one alert, a reminder every `remindHours` while it lasts, and one "recovered" line."""
import shlex, time

STATE_VERSION = 1
OUTBOX_MAX = 50        # queued messages kept while T3 cannot take them; an older one goes to the journal only


def new_state():
    return {'version': STATE_VERSION, 'units': {}, 'outbox': [], 'seq': 0}


def key(scope, unit):
    return f'{scope}:{unit}'


def step(state, failed, judged_scopes, now, remind_seconds, allowed):
    """(state, events): `failed` is {key: facts} of the units failed now (allowlisted ones already left out, facts
    from systemctl: result, status, failedAt, plus journal lines); `judged_scopes` the scopes read in full this scan
    (a unit of another scope is never called recovered); `allowed(key)` whether a kept unit is now allowlisted.
    Events are (kind, key, facts, kept) with kind 'failed', 'reminder' or 'recovered'."""
    units, events = dict(state['units']), []
    for k, facts in sorted(failed.items()):
        kept = units.get(k)
        if kept is None:
            units[k] = {'since': now, 'failedAt': facts.get('failedAt') or '', 'alertedAt': now, 'alerts': 1}
            events.append(('failed', k, facts, units[k]))
            continue
        kept = dict(kept, failedAt=facts.get('failedAt') or kept.get('failedAt') or '')
        at = kept.get('alertedAt')
        # a clock set back (alertedAt in the future) counts as due: a reminder too many, never one lost
        if not (isinstance(at, (int, float)) and 0 <= now - at < remind_seconds):
            kept = dict(kept, alertedAt=now, alerts=int(kept.get('alerts') or 0) + 1)
            events.append(('reminder', k, facts, kept))
        units[k] = kept
    for k in sorted(set(units) - set(failed)):
        if k.split(':', 1)[0] not in judged_scopes:
            continue                      # that scope was not read (or is no longer watched): no verdict
        kept = units.pop(k)
        if not allowed(k):
            events.append(('recovered', k, {}, kept))
    return dict(state, units=units), events


def when(epoch):
    return time.strftime('%Y-%m-%d %H:%M %Z', time.localtime(epoch)) if isinstance(epoch, (int, float)) else '?'


def span(seconds):
    seconds = max(0, int(seconds))
    if seconds < 3600:
        return f'{seconds // 60} min'
    if seconds < 2 * 86400:
        return f'{seconds // 3600} h {seconds % 3600 // 60} min'
    return f'{seconds // 86400} days {seconds % 86400 // 3600} h'


def look(scope, unit):
    """The commands that show more, for that unit's scope."""
    u, user = shlex.quote(unit), ' --user' if scope == 'user' else ''
    return f'journalctl{user} -u {u} -n 50 --no-pager; systemctl{user} status {u}'


def block(kind, k, facts, kept, now, lines=True):
    scope, unit = k.split(':', 1)
    if kind == 'recovered':
        return (f'- {scope} unit {unit} recovered: no longer failed (failed from {when(kept.get("since"))}, '
                f'{span(now - kept.get("since", now))}).')
    what = f'{facts.get("result") or "failed"}, exit status {facts.get("status") or "?"}'
    head = (f'- {scope} unit {unit} FAILED ({what}) at {facts.get("failedAt") or "?"}.' if kind == 'failed' else
            f'- {scope} unit {unit} STILL FAILED ({what}), failing since {when(kept.get("since"))} '
            f'({span(now - kept.get("since", now))}); last failure {facts.get("failedAt") or "?"}.')
    tail = ''.join(f'\n  | {line}' for line in (facts.get('journal') or [])) if lines else ''
    if lines and facts.get('journalNote'):
        tail += f'\n  ({facts["journalNote"]})'
    return f'{head}{tail}\n  Look: {look(scope, unit)}'


def message(events, machine, now, remind_hours, limit):
    """One message for all of one scan's events, at most `limit` characters: journal lines are dropped from the
    later units first, then whole units (counted in a last line), never the header."""
    n_failed = sum(1 for e in events if e[0] != 'recovered')
    head = (f'[unit-watch] {machine}: ' + (f'{n_failed} systemd unit{"s" if n_failed != 1 else ""} failed. Find out '
            'why and fix it (or allowlist a unit that fails on purpose).' if n_failed else 'units recovered.'))
    foot = (f'\n(One alert per failure, a reminder every {remind_hours} h while it stays failed, a line when it '
            'recovers.)' if n_failed else '')
    full = [block(*e, now) for e in events]
    bare = [block(*e, now, lines=False) for e in events]
    for keep_lines in range(len(events), -1, -1):
        parts = full[:keep_lines] + bare[keep_lines:]
        text = '\n'.join([head] + parts) + foot
        if len(text) <= limit:
            return text
    parts = []
    for i, b in enumerate(bare):
        more = f'\n... and {len(bare) - i} more: unit-watch status'
        if len('\n'.join([head] + parts + [b])) + len(more) + len(foot) > limit:
            return ('\n'.join([head] + parts) + more + foot)[:limit]
        parts.append(b)
    return ('\n'.join([head] + parts) + foot)[:limit]
