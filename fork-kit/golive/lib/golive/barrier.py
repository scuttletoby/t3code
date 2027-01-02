"""The live T3's update pause barrier (#886; apps/server/src/fork/updateBarrier.ts) around a stop by this kit.

While it is up T3 starts no new work and every run waits between two steps; a T3 started with it up holds what it
would continue until the lift. So a copy or switch raises it after its pre-copy, waits until every run is paused, stops
T3, and lifts it only once a T3 is verified again. A timeout lifts it and names the busy runs: nothing is cut off.
`by` names the run that raised it, so a guard lifts only its own run's barrier. One nobody lifts lifts itself (2 h).

Upstream and fork builds before #2505 have no barrier. Only a manual update skips their quiet wait by default.
"""
import base64, datetime, http.client, ipaddress, json, os, re, time

from golive import journal, live, osadapter
from golive.config import EXACT_VERSION

RELEASE = re.compile(r'[0-9]+\.[0-9]+\.[0-9]+(?:-nightly\.([0-9]{8})\.[0-9]+(?:\.fork\.[0-9]+)?)?')
FIRST_BARRIER = '0.1.18-nightly.20261219.6478.fork.13'  # first release with #2505
ROUTE = '/api/fork/update-barrier'
TOKEN = os.path.join('userdata', 'secrets', 'update-barrier-token.bin')
BY = 't3-golive'
TIMEOUT = 60     # one answer; a lift first starts what an update held
POLL = 1.0       # between two looks at the runs
LIFT_WAIT = 60   # a T3 that was just started may not answer yet
NAMED = 5        # busy runs named in one line


class Missing(Exception):
    """The live build has no update barrier."""


class Unanswered(Exception):
    """The live T3 did not answer about its barrier, or not in a way this kit knows."""


class TimedOut(str):
    """Why a barrier came down with runs still busy, with what ended() asks about: their threads, and until when."""
    threads, before = (), ''


class StillBusy(journal.Refused):
    """Refused because runs were still busy when the wait ran out; the barrier is down again and nothing was cut."""

    def __init__(self, why, timed_out):
        super().__init__(why)
        self.timed_out = timed_out


def _older_build(version):
    """Only recognize release versions. A missing route alone says nothing about barrier support."""
    match = RELEASE.fullmatch(version) if isinstance(version, str) else None
    if not match or not EXACT_VERSION.fullmatch(version):
        return False
    if date := match.group(1):
        try:
            datetime.date(int(date[:4]), int(date[4:6]), int(date[6:]))
        except ValueError:
            return False
    return not live.fork_build(version) or live.compare_versions(version, FIRST_BARRIER) < 0


def _call(home, server, method, path='', body=None):
    """(HTTP status, the JSON answer) of the live server's own barrier route, asked on loopback first (the route
    answers only local callers). The token goes to no process but the live server."""
    try:
        with open(os.path.join(home, TOKEN), 'rb') as f:
            token = base64.urlsafe_b64encode(f.read()).decode().rstrip('=')
    except FileNotFoundError:
        token = None
    except OSError as e:
        raise Unanswered(f'its token cannot be read: {e}') from None
    port, said = server['port'], []
    if type(port) is not int or not 0 < port < 65536:
        raise Unanswered(f'the server recorded no port to ask ({port})')
    for address in dict.fromkeys([live.LOOPBACK, *live._own_addresses(server['host'])]):
        conn = http.client.HTTPConnection(address, port, timeout=TIMEOUT)
        try:
            conn.connect()
            if not live._listens(server['pid'], address, port):
                said.append(f'{address}:{port} is not the live server')
                continue
            headers = {'content-type': 'application/json', **({'authorization': f'Bearer {token}'} if token else {})}
            conn.request(method, ROUTE + path, None if body is None else json.dumps(body), headers)
            answer = conn.getresponse()
            status, raw = answer.status, answer.read(1 << 24)
        except (OSError, http.client.HTTPException) as e:
            said.append(f'{address}:{port} does not answer: {e or type(e).__name__}')
            continue
        finally:
            conn.close()
        if status == 404 and path == '/ended':  # this question came after the barrier itself
            raise Missing
        if method == 'GET' and _older_build(server.get('version')):
            # An old server's catch-all GET serves the app page for an unknown route.
            if (status == 200 and answer.headers.get_content_type() == 'text/html'
                    and raw.startswith(b'<!doctype html>')):
                raise Missing
            if status == 404 and token is None and ipaddress.ip_address(address).is_loopback:
                raise Missing
        try:
            answer = json.loads(raw)
        except ValueError:
            answer = None
        if status not in (200, 409) or not isinstance(answer, dict):
            why = answer.get('error') if isinstance(answer, dict) else None
            raise Unanswered(f'HTTP {status}{f": {why}" if why else ""}')
        return answer
    raise Unanswered('; '.join(said))


def status(home, server):
    """{'raised', 'barrier', 'paused', 'startingWork', 'notPaused'}, as the live server says it."""
    got = _call(home, server, 'GET')
    if not isinstance(got.get('raised'), bool) or not isinstance(got.get('paused'), bool):
        raise Unanswered('its status is not one this kit knows')
    return got


def there(cfg, server):
    """Whether the live build has a barrier. Refused when that cannot be told."""
    try:
        status(cfg.home, server)
    except Missing:
        return False
    except Unanswered as e:
        raise journal.Refused(f'the update barrier of the live T3 cannot be read: {e}; nothing was changed') from None
    return True


NO_QUIET = ('the live T3 has no update barrier (an older build) and the machine file has no golive.quietCommand: set '
            'one, or pass --owner-says-go')


def usable(cfg, server, owner_says_go, say):
    """there(), for a run about to stop T3: with the owner's go, one that cannot be read does not refuse."""
    try:
        return there(cfg, server)
    except journal.Refused as e:
        if not owner_says_go:
            raise
        say(f'{e}; going on without it, on the owner\'s go')
        return False


def needs_quiet(cfg, with_barrier, owner_says_go):
    """Only skip the legacy quiet wait on a manual request once this run has confirmed the route is absent."""
    if with_barrier or owner_says_go or cfg.manual_update:
        return False
    if cfg.quiet_command is None:
        raise journal.Refused(NO_QUIET)
    return True


def _by(run_id, command=''):
    return f'{BY} {run_id} {command}'.rstrip()


def _raised_by(got):
    by = (got.get('barrier') or {}).get('by') if got['raised'] else None
    return by if isinstance(by, str) else None


def busy(got):
    """The runs that are not paused, in words."""
    rows = got.get('notPaused') or []
    said = []
    for r in rows[:NAMED]:
        since = f', since {r["since"]}' if r.get('since') else ''
        said.append(f'"{r.get("title")}" ({r.get("why")}{since})')
    if len(rows) > NAMED:
        said.append(f'{len(rows) - NAMED} more')
    if got.get('startingWork'):
        said.append(f'{got["startingWork"]} piece(s) of work still starting')
    return '; '.join(said) or 'nothing it names'


def hold(run, cfg, server, owner_says_go, say, stopped=lambda: False):
    """Raise the barrier and wait until every run is paused, in one step. None, or why T3 must not be stopped (the
    caller lifts: let_go). With the owner's go the runs still busy are named, and it does not wait for them."""
    with run.step('barrier', by=_by(run.id, run.command), target=cfg.target_version, throwaway=True) as facts:
        why = _hold(run, cfg, server, owner_says_go, say, stopped, facts)
        if why is not None:
            facts['failed'] = why
    return why


def _hold(run, cfg, server, owner_says_go, say, stopped, facts):
    began = time.monotonic()
    try:
        left = _raised_by(status(cfg.home, server))
        if left is not None and not left.startswith(BY):
            return f'the update barrier is already up, raised by {left}'
        if left is not None:  # a killed run's (this run holds the kit's lock): a fresh one, with its full two hours
            _call(cfg.home, server, 'POST', '/lift')
        got = _call(cfg.home, server, 'POST', '/raise',
                    {'by': _by(run.id, run.command), 'targetVersion': cfg.target_version or server['version'],
                     **({'automatic': True} if cfg.automatic else {})})  # T3 refuses it after a person's "Not now"
    except (Missing, Unanswered) as e:
        got = {'state': 'refused', 'reason': str(e) or 'the live build has none'}
    if got.get('state') != 'raised':
        why = f'the update barrier could not be raised: {got.get("reason")}'
        if not owner_says_go:
            return why
        say(f'{why}; going on without it, on the owner\'s go')
        facts['without'] = why
        return None
    say('update barrier up: no new work starts, and every run stops between two steps')
    last = None
    while True:
        try:
            got = status(cfg.home, server)
            if _raised_by(got) != _by(run.id, run.command):
                return 'the update barrier was lifted by something else (a person may have pressed "Not now" in T3)'
            if got['paused']:
                facts['pausedAfterSeconds'] = round(time.monotonic() - began, 1)
                say(f'every run is paused after {facts["pausedAfterSeconds"]} s')
                return None
            now, answered, unknown = busy(got), True, got.get('cannotTell')
        except (Missing, Unanswered) as e:
            now, answered, unknown = f'the live T3 could not say: {e}', False, None
        if owner_says_go:
            facts['cut'] = now
            say(f'not waiting, on the owner\'s go, for: {now}')
            return None
        if stopped():
            return 'stopped while waiting for the runs to pause'
        if unknown:  # not a TimedOut: waiting cannot answer it, so no run raises the barrier again for it
            return f'{unknown} (`t3-golive {run.command} --owner-says-go`)'
        if time.monotonic() - began >= cfg.pause_wait_seconds:
            why = TimedOut(f'not every run paused within {cfg.pause_wait_seconds} s: {now}. Nothing was cut off and '
                           f'all work goes on; `t3-golive {run.command} --owner-says-go` stops them anyway')
            why.threads = [r['threadId'] for r in got.get('notPaused') or [] if isinstance(r.get('threadId'), str)]
            why.before = datetime.datetime.now(datetime.timezone.utc).isoformat()
            return why if answered else str(why)
        if now != last:
            say(f'waiting for: {now}')
            last = now
        time.sleep(POLL)


def still_paused(run, cfg, server):
    """The last look before the stop: None while this run's barrier is up and every run is paused. One more look when
    only terminals in use a moment ago are in the way: an idle shell that redraws (a resize) counts as use."""
    for again in (True, False):
        try:
            got = status(cfg.home, server)
        except (Missing, Unanswered) as e:
            return f'the update barrier cannot be read any more: {str(e) or "no such route"}'
        if _raised_by(got) != _by(run.id, run.command):
            return 'the update barrier is not up any more'
        if got['paused']:
            return None
        if not again or got.get('onlyInUse') is not True:
            return f'not paused any more: {busy(got)}'


def changed(run, cfg, server, with_barrier, quiet_now):
    """The last look at the work before the stop: None, or why T3 must not be stopped. quiet_now: an older T3's."""
    if with_barrier:
        return still_paused(run, cfg, server)
    if cfg.manual_update:  # no barrier on this build, as established under the run lock
        return None
    ok, detail = quiet_now()
    return None if ok else f'not quiet any more: {detail}'


def refusal(run, cfg, adapter, why, say, post_error=None):
    """The error that ends a run before the stop, its barrier lifted (one that stays up is not a clean refusal)."""
    held = None
    if 'barrier' in run.started:
        try:
            held = let_go(run, cfg, adapter, say)
        except Exception as e:
            held = f'update barrier cleanup failed: {type(e).__name__}: {e}'
            if 'barrier-lift' not in run.started:
                # The durable raise already authorizes undoing this run's pause. A broken journal must not
                # prevent that attempt, or cause a second one after a lost "done" record.
                try:
                    got = release(cfg, adapter, run.id, command=run.command)
                    if got['state'] == 'failed':
                        held += f'; {told(got)}'
                except Exception as lift:
                    held += f'; lift failed: {type(lift).__name__}: {lift}'
    if isinstance(why, BaseException) and not isinstance(why, journal.Refused):
        if post_error:
            why.add_note(f'then a post hook failed: {post_error}')
        if held:
            why.add_note(f'then {held}')
        return why
    said = f'{why}; T3 was not stopped'
    if post_error:
        said += f'; then a post hook failed: {post_error}'
    if held or post_error:
        return RuntimeError(f'{said}; then {held}' if held else said)
    return StillBusy(said, why) if isinstance(why, TimedOut) else journal.Refused(said)


def ended(cfg, server, timed_out):
    """Whether the work a barrier timed out on has ended. T3 answers when it ends, or "not yet" after some seconds:
    ask again. Missing: a live build older than this question."""
    got = _call(cfg.home, server, 'POST', '/ended', {'threadIds': timed_out.threads, 'before': timed_out.before})
    if not isinstance(got.get('ended'), bool):
        raise Unanswered(got.get('cannotTell') or 'its answer is not one this kit knows')
    return got['ended']


def needs_lift(run):
    """A journalled run began to raise the barrier and no lift by it was answered."""
    done = [s for s in run['steps'] if (s['step'], s['phase']) == ('barrier-lift', 'done')]
    return (any(s['step'] == 'barrier' for s in run['steps'])
            and not any('failed' not in (s['data'] or {}) for s in done))


def release(cfg, adapter, run_id=None, *, command=None):
    """Lift the barrier run `run_id` raised (None: any this kit raised) on the T3 that runs. {'state': 'lifted' (with
    'runs', 'heldRuns' and 'seconds' it was up), 'none', or 'failed' with 'why'}. Safe to run again."""
    end = time.monotonic() + LIFT_WAIT
    while True:
        try:
            svc = adapter.service()
            if not svc['active']:
                return {'state': 'failed', 'why': f'{osadapter.UNIT} does not run'}
            server = live.live_server(cfg.home, svc['mainPid'])
            got = status(cfg.home, server)
            by = _raised_by(got)
            if run_id is not None:
                if by != _by(run_id, command):
                    return {'state': 'none'}
            elif by is None or not by.startswith(BY):
                return {'state': 'none'}
            answer = _call(cfg.home, server, 'POST', '/lift')
            if answer.get('state') in ('lifted', 'none'):
                return {**answer, 'seconds': _since(got['barrier'].get('raisedAt'))}
            why = answer.get('reason')
        except Missing:
            return {'state': 'none'}
        except (Unanswered, live.NotLive, osadapter.AdapterError) as e:
            why = str(e)
        if time.monotonic() >= end:
            return {'state': 'failed', 'why': why}
        time.sleep(min(POLL, 1))


def _since(at):
    try:
        raised = datetime.datetime.fromisoformat(str(at).replace('Z', '+00:00'))
        return round((datetime.datetime.now(datetime.timezone.utc) - raised).total_seconds(), 1)
    except (ValueError, TypeError):
        return None


def told(got):
    """release()'s answer in words, or None when no barrier was up."""
    if got['state'] == 'none':
        return None
    if got['state'] == 'failed':
        return f'the update barrier could not be lifted: {got["why"]}; held work waits until it lifts itself (2 h)'
    runs = got.get('runs') or []
    lost = [f'{r.get("runId")}: {r.get("why")}' for r in runs if r.get('outcome') == 'not-continued']
    return (f'update barrier lifted after {got["seconds"]} s: {len(runs) - len(lost)} of {len(runs)} runs go on'
            + (f'; not continued: {"; ".join(lost)}' if lost else ''))


def let_go(run, cfg, adapter, say):
    """Lift this run's barrier, in a step. None when it is down, else why it is not."""
    with run.step('barrier-lift', throwaway=True) as facts:
        got = release(cfg, adapter, run.id, command=run.command)
        facts.update(got)
        if got['state'] == 'failed':
            facts['failed'] = got['why']
    line = told(got)
    if line:
        say(line)
    return line if got['state'] == 'failed' else None
