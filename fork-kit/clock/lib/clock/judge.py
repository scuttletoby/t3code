"""What one check found, from its readings: no network, no clock, no files (fork-kit/clock/README.md)."""
import statistics

STATE_VERSION = 1
MIN_ANSWERS = 2


def new_state():
    return {'version': STATE_VERSION, 'unknowns': 0, 'alerted': None}


def reading(offsets, limit):
    """(verdict, offset, answered) from the servers' offsets (None: no answer). The offset is the median of the
    answers; fewer than MIN_ANSWERS is `unknown`, never a guess from one server."""
    got = [o for o in offsets if o is not None]
    if len(got) < MIN_ANSWERS:
        return 'unknown', None, len(got)
    mid = statistics.median(got)
    return ('drift' if abs(mid) > limit else 'ok'), mid, len(got)


def step(state, verdict, offset, limit, unknown_runs, role_problems):
    """(state, problems, informative): this check's problems as [(kind, text)] and whether it says anything about
    the offset. `unknown` counts checks in a row and is a problem only from the unknown_runs-th on: a short network
    outage says nothing, and neither alerts nor ends an alert."""
    state = dict(state)
    problems = []
    informative = True
    if verdict == 'unknown':
        state['unknowns'] += 1
        if state['unknowns'] >= unknown_runs:
            problems.append(('unknown', f'offset unknown: fewer than {MIN_ANSWERS} time servers answered '
                                        f'{state["unknowns"]} checks in a row'))
        else:
            informative = False
    else:
        state['unknowns'] = 0
        if verdict == 'drift':
            problems.append(('drift', drift_text(offset, limit)))
    problems += [(f'role:{reason}', text) for reason, text in role_problems]
    return state, problems, informative


def drift_text(offset, limit):
    """The offset is the servers' time minus ours: positive means this clock is behind."""
    return f'clock is {abs(offset):.2f} s {"behind" if offset > 0 else "ahead of"} real time (limit {limit:g} s)'


def episode(problems):
    """The key of an alert: the same problems keep one alert. Keys are fixed ids, never texts: a drift that changes
    size, or a role problem naming other addresses, is the same episode."""
    return '|'.join(kind for kind, _ in problems) or None


def decide(state, problems, informative):
    """('alert', key) | ('recovered', None) | (None, None): what to tell. An alert is sent once per key; a check that
    said nothing about the offset neither alerts on it nor ends it."""
    key = episode(problems)
    if not informative and state['alerted'] and key != state['alerted']:
        return None, None
    if key and key != state['alerted']:
        return 'alert', key
    if not key and state['alerted']:
        return 'recovered', None
    return None, None
