"""heartbeat.judge: every decision of the kit, with no clock, file or network (tests/judge.test.py).

The state is one small JSON object, kept by cli.py in the state file:

  bootId, suspended   the boot and its total suspended seconds at the last read (read_counts, clocks)
  seen                the supervisor heartbeat's writtenAt and the awake clock when it was first seen
  recent              the last counted reads, oldest first, True for a failed one (at most window(reads))
  good                good reads in a row
  episode             None, or the open episode: key, since, why, failed (of the last
                      `of` reads at its start), tries, sent

One episode is one stretch of trouble, from `reads` counted failed reads among the last window(reads) (2 x reads)
to `reads` good reads in a row. `reads` good reads in a row also forget the failures before them. So a restart
shorter than `reads` reads says nothing, but a server in a crash loop (down 2 minutes, up 1, again and again) starts
an episode even though no `reads` failures come in a row. It sends one alert, keyed by the episode, tried again at
most MAX_TRIES times when the alert channel fails. A good read in between does not end it, so a server that
restarts over and over is one episode, not an alert each time."""

STATE_VERSION = 2
MAX_TRIES = 3
SLEEP_SLACK = 5.0   # seconds of suspend between two reads that still count as awake (clock reads are not exact)


def new_state():
    return {'version': STATE_VERSION, 'bootId': None, 'suspended': None, 'seen': None, 'recent': [], 'good': 0,
            'episode': None}


def window(reads):
    return 2 * reads


def read_counts(state, boot_id, suspended):
    """A failed read counts only when the machine was awake since the last read: the same boot, and no more than
    SLEEP_SLACK seconds suspended in between. Right after a resume or a boot, T3 and its timers are still waking."""
    if state['bootId'] is None:
        return True
    if state['bootId'] != boot_id or state['suspended'] is None:
        return False
    return suspended - state['suspended'] <= SLEEP_SLACK


def clocks(state, boot_id, suspended):
    """The state with this read's boot and suspended total. A new boot forgets `seen`: its awake clock restarted."""
    seen = state['seen'] if state['bootId'] == boot_id else None
    return {**state, 'bootId': boot_id, 'suspended': suspended, 'seen': seen}


def heartbeat_verdict(heartbeat, seen, now_wall, now_mono):
    """(ok, why, seen) for the supervisor's heartbeat file.

    heartbeat: None when the file is absent (no supervisor yet: passes), {'bad': why} when it cannot be used, else
    {'writtenAt': epoch seconds, 'intervalSeconds': n}. now_mono is an awake clock (CLOCK_MONOTONIC, which stops
    while the machine sleeps). Stale needs both: older than its own interval by the wall clock, and the same write
    seen for longer than that interval of awake time, so a sleep never makes it stale."""
    if heartbeat is None:
        return True, 'supervisor heartbeat absent (no supervisor yet)', None
    if 'bad' in heartbeat:
        return False, f'supervisor heartbeat: {heartbeat["bad"]}', seen
    written, interval = heartbeat['writtenAt'], heartbeat['intervalSeconds']
    if seen is None or seen['writtenAt'] != written:
        seen = {'writtenAt': written, 'firstSeen': now_mono}
    wall_age, awake_unchanged = now_wall - written, now_mono - seen['firstSeen']
    if wall_age > interval and awake_unchanged > interval:
        return (False, f'supervisor heartbeat is {int(wall_age)} s old and unchanged for {int(awake_unchanged)} s '
                       f'awake; it says it beats every {interval} s', seen)
    return True, 'supervisor heartbeat fresh', seen


def _alert_text(episode, reads):
    return (f'T3 health check: {episode["why"]} ({episode["failed"]} of the last {episode["of"]} reads failed). '
            f'Nothing was restarted; this is the only alert until {reads} good reads in a row end it.')


def step(state, reading, reads):
    """One read. reading: {'counts': bool (read_counts), 'problems': [why, ...] (none: a good read), 'now': epoch
    seconds}. Returns (state, to_send, lines): to_send is [(episode key, text)] for the caller to send and report
    back with sent(); lines are for the journal."""
    state, lines = dict(state), []
    episode = state['episode']
    if not reading['problems']:
        state['good'] += 1
        state['recent'] = [] if state['good'] >= reads else (state['recent'] + [False])[-window(reads):]
        if episode is not None and state['good'] >= reads:
            lines.append(f'recovered: {state["good"]} good reads in a row end episode {episode["key"]}')
            state['episode'] = episode = None
    else:
        why = '; '.join(reading['problems'])
        state['good'] = 0
        if not reading['counts']:
            lines.append(f'not counted (the machine slept or started since the last read): {why}')
        else:
            recent = state['recent'] = (state['recent'] + [True])[-window(reads):]
            failed = sum(recent)
            if episode is None and failed >= reads:
                since = reading['now']
                episode = {'key': f'episode-{int(since)}', 'since': since, 'why': why, 'failed': failed,
                           'of': len(recent), 'tries': 0, 'sent': False}
                state['episode'] = episode
                lines.append(f'episode {episode["key"]} starts: {why}')
            else:
                lines.append(f'failed read ({failed} of the last {len(recent)}): {why}')
    to_send = []
    if episode is not None and not episode['sent'] and episode['tries'] < MAX_TRIES:
        to_send.append((episode['key'], _alert_text(episode, reads)))
    return state, to_send, lines


def owner_step(told, alerts):
    """(told, to_send) for the supervisor's owner events (read.owner_alerts): each key is sent once, tried at most
    MAX_TRIES times. `told` maps a key to {'tries', 'sent'}; a key the file no longer lists was handled and is
    forgotten (the supervisor never lists a handled key again)."""
    keys = {alert['key'] for alert in alerts}
    told = {key: entry for key, entry in told.items() if key in keys}
    to_send = [(alert['key'], alert['text']) for alert in alerts
               if not told.get(alert['key'], {}).get('sent') and told.get(alert['key'], {}).get('tries', 0) < MAX_TRIES]
    return told, to_send


def owner_sent(told, key, ok):
    """`told` after one try to send the owner event `key`."""
    tries = told.get(key, {}).get('tries', 0)
    return {**told, key: {'tries': tries + 1, 'sent': bool(ok)}}


def sent(state, key, ok):
    """The state after one try to send the alert of episode `key`; a key that is not the open episode's (a late
    result) changes nothing."""
    episode = state['episode']
    if episode is None or episode['key'] != key:
        return state
    return {**state, 'episode': {**episode, 'tries': episode['tries'] + 1, 'sent': bool(ok)}}
