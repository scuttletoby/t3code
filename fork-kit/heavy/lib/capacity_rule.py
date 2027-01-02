"""capacity_rule: the capacity rule of dynamic slots, the kit's evaluator (packages/shared/src/capacity/README.md).

The server's TypeScript evaluator (packages/shared/src/capacityRule.ts, capacityPressure.ts, capacityFormat.ts,
capacityVectors.ts) and this one read the same capacity-rule.json and must give the same answer to every case of
capacity-vectors.json and capacity-format.json (tests/capacity_rule.test.py runs them). Each function here mirrors
the TypeScript function of the same name; change both together. Pure: no I/O but load(), no clock. Agreement rules
(capacity-format.json): a bool is never a number; NaN, Infinity and 1e400 are refused; JSON numbers are doubles.
Plain Python 3 standard library.
"""
import json, math, os

KIT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
MAX_SAFE = 2 ** 53 - 1


def folder():
    """The capacity files: <kit>/capacity once installed (heavy-install copies them), else the repository's."""
    for d in (os.path.join(KIT, 'capacity'),
              os.path.join(os.path.dirname(os.path.dirname(KIT)), 'packages', 'shared', 'src', 'capacity')):
        if os.path.isfile(os.path.join(d, 'capacity-rule.json')):
            return d
    raise FileNotFoundError('capacity-rule.json is neither in the kit nor in packages/shared/src/capacity')


def _no_constant(name):
    raise ValueError(f'{name} is not JSON')


def loads(text):
    return json.loads(text, parse_constant=_no_constant)


def load(name, where=None):
    with open(os.path.join(where or folder(), name), encoding='utf-8') as f:
        return loads(f.read())


def is_num(v):
    """A finite JSON number (a double): never a bool; an int too large for a double is infinity, as in JavaScript."""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return False
    try:
        return math.isfinite(float(v))
    except OverflowError:
        return False


def _dumps(v):
    return json.dumps(v, separators=(',', ':'))


# ---------- capacityFormat.ts ----------

def _alternative(value, alt, types, path, errors):
    if alt.startswith('='):
        return isinstance(value, str) and value == alt[1:]
    if alt.startswith('@'):
        if alt[1:] not in types:
            errors.append(f'{path}: the format names an unknown type {alt}')
            return False
        before = len(errors)
        _check(value, types[alt[1:]], types, path, errors)
        return len(errors) == before
    if alt == 'any':
        return True
    if alt == 'null':
        return value is None
    if alt == 'bool':
        return isinstance(value, bool)
    if alt == 'string':
        return isinstance(value, str)
    if alt == 'number':
        return is_num(value)
    if alt == 'number>=0':
        return is_num(value) and value >= 0
    if alt == 'uint':
        return is_num(value) and float(value).is_integer() and 0 <= value <= MAX_SAFE
    errors.append(f'{path}: the format has an unknown type "{alt}"')
    return False


def _check(value, spec, types, path, errors):
    if isinstance(spec, str):
        tries = []
        for alt in spec.split('|'):
            own = []
            if _alternative(value, alt, types, path, own) and not own:
                return
            tries.append(own)
        detail = next((own for own in tries if own), None)
        errors.extend(detail or [f'{path}: expected {spec}, got {_dumps(value)}'])
        return
    if 'array' in spec:
        if not isinstance(value, list):
            errors.append(f'{path}: expected a list')
            return
        if 'minItems' in spec and len(value) < spec['minItems']:
            errors.append(f'{path}: needs at least {spec["minItems"]} entries, has {len(value)}')
        for i, item in enumerate(value):
            _check(item, spec['array'], types, f'{path}[{i}]', errors)
        return
    if not isinstance(value, dict):
        errors.append(f'{path}: expected an object')
        return
    if 'map' in spec:
        for key, item in value.items():
            if not key.startswith('//'):
                _check(item, spec['map'], types, f'{path}.{key}', errors)
        return
    known = set()
    for raw, field in spec['object'].items():
        key = raw[:-1] if raw.endswith('?') else raw
        known.add(key)
        if key not in value:
            if not raw.endswith('?'):
                errors.append(f'{path}.{key}: missing')
            continue
        _check(value[key], field, types, f'{path}.{key}', errors)
    errors.extend(f'{path}.{key}: unknown key' for key in value if key not in known and not key.startswith('//'))


def spec_errors(value, spec, path='value', fmt=None):
    fmt = load('capacity-format.json') if fmt is None else fmt
    if not isinstance(fmt, dict) or fmt.get('format') != 'capacity-format/1' or not isinstance(fmt.get('types'), dict):
        return ['format file: not capacity-format/1']
    errors = []
    _check(value, spec, fmt['types'], path, errors)
    return errors


def parse_rule(value, fmt=None):
    """(rule, []) or (None, the reasons it cannot be used): shape first, then cross-references."""
    errors = spec_errors(value, '@rule', 'rule', fmt)
    if errors:
        return None, errors
    rule = dict(value, kinds={k: v for k, v in value['kinds'].items() if not k.startswith('//')})

    def need(name, group, where):
        if rule['kinds'].get(name, {}).get('group') != group:
            errors.append(f'rule.{where}: "{name}" is not a {group} kind')
    need(rule['unknownKinds']['job'], 'job', 'unknownKinds.job')
    need(rule['unknownKinds']['other'], 'agent', 'unknownKinds.other')
    errors.extend(f'rule.kinds.{n}.startMb: must be at least 1' for n, s in rule['kinds'].items() if s['startMb'] < 1)
    if rule['learnedBounds']['minPercent'] > rule['learnedBounds']['maxPercent']:
        errors.append('rule.learnedBounds: minPercent is above maxPercent')
    if rule['readingBounds']['minTotalMb'] > rule['readingBounds']['maxTotalMb']:
        errors.append('rule.readingBounds: minTotalMb is above maxTotalMb')
    if 'elevatedConfirmSeconds' not in rule['pressure']:    # a format file older than this code checks none
        errors.append('rule.pressure.elevatedConfirmSeconds: missing (the capacity format file is older than the rule '
                      'needs)')
    if 'growthRoom' not in rule:    # a format file older than this code checks no growthRoom (#1816 item 4)
        errors.append('rule.growthRoom: missing (the capacity format file is older than the rule needs)')
    elif rule['growthRoom']['agentsPerKeptGrowth'] < 1:
        errors.append('rule.growthRoom.agentsPerKeptGrowth: must be at least 1')
    return (None, errors) if errors else (rule, [])


def shipped_rule(where=None):
    fmt = load('capacity-format.json', where)
    rule, errors = parse_rule(load('capacity-rule.json', where), fmt)
    if errors:
        raise ValueError('capacity-rule.json: ' + '; '.join(errors))
    return rule


# ---------- capacityPressure.ts ----------

def read_psi(value):
    if value is None:
        return None
    if not isinstance(value, dict):
        return 'unreadable'
    some, full = value.get('someAvg10Pct'), value.get('fullAvg10Pct')
    ok = all(is_num(p) and 0 <= p <= 100 for p in (some, full))
    return {'someAvg10Pct': some, 'fullAvg10Pct': full} if ok else 'unreadable'


def _without_cap(psi, cap):
    """The machine's PSI less the stall of one cgroup at its own memory limit (#2188): that cgroup reclaims its own
    pages and holds the root's some/full up while the rest of the machine is calm. Machine severe always uses raw PSI."""
    if not (isinstance(psi, dict) and isinstance(cap, dict)):
        return psi
    return {k: max(0, psi[k] - cap[k]) for k in ('someAvg10Pct', 'fullAvg10Pct')}


def raw_level(prule, r, margin, previous_swap_free=None, now_ms=None):
    """(level, calm, trend known, unread, signal, stall only). Swap counts by its trend, not its level: nearly full and filling is
    elevated, filling is never calm; with no previous swap read the trend is unknown (see next_pressure). unread: the
    level is "elevated" because a part could not be read (it then goes up at once, see next_pressure). The machine's
    PSI counts without the stall of a cgroup at its own limit (capPsi) except for the severe line. The swap trend
    counts only where the machine has no PSI: where the kernel says how long tasks wait for memory, that decides, and
    free swap moves by tens of MB a second with nobody waiting (swap full of idle pages refills after a process
    exits; 12-22: 13 MB/s over 30 s, PSI some under 1 %). stall only: not calm because of PSI alone (under the severe
    line), all else would count as calm."""
    el, sev, calm = prule['elevated'], prule['severe'], prule['calm']
    avail100 = r['availableMb'] * 100
    # Only the same sample can vouch for a capped descendant and room in its parent slice.
    box = r['boxPsi']
    if (is_num(now_ms) and is_num(r.get('boxCapAtMs')) and r['boxCapAtMs'] == now_ms
            and isinstance(r['psi'], dict) and avail100 >= margin * el['availableBelowMarginPercent']):
        box = _without_cap(box, r.get('capPsi'))
    for name, psi in (('machine', r['psi']), ('box', box)):
        if isinstance(psi, dict) and psi['fullAvg10Pct'] >= sev['psiFullAvg10Pct']:
            return 'severe', False, True, False, f"{name} full {psi['fullAvg10Pct']:g}%", False
    if avail100 < margin * sev['availableBelowMarginPercent']:
        return 'severe', False, True, False, f"available {r['availableMb']} MB", False
    if r['osLevel'] == 'severe':
        return 'severe', False, True, False, 'os severe', False
    swap = r['swap'] if isinstance(r['swap'], dict) and r['psi'] is None else None
    trend_known = swap is None or is_num(previous_swap_free)
    filling = (swap is not None and is_num(previous_swap_free)
               and previous_swap_free - swap['freeMb'] > prule['swapFillingMb'])
    for key in ('psi', 'boxPsi', 'swap', 'osLevel'):
        if r[key] == 'unreadable':
            return 'elevated', False, True, True, f'{key} unreadable', False
    roomy = avail100 >= margin * calm['availableAtLeastMarginPercent'] and not filling and r['osLevel'] != 'elevated'
    if r['osLevel'] == 'elevated':
        return 'elevated', False, True, False, 'os elevated', False
    soft = [('machine', _without_cap(r['psi'], r.get('capPsi'))), ('box', box)]
    for name, psi in soft:
        if isinstance(psi, dict):
            for line, key in (('some', 'psiSomeAvg10Pct'), ('full', 'psiFullAvg10Pct')):
                pct = psi[line + 'Avg10Pct']
                if pct >= el[key]:
                    return 'elevated', False, True, False, f'{name} {line} {pct:g}%', roomy
    if avail100 < margin * el['availableBelowMarginPercent']:
        return 'elevated', False, True, False, f"available {r['availableMb']} MB", False
    if filling and swap['freeMb'] * 100 < swap['totalMb'] * el['swapFreeBelowPercent']:
        return 'elevated', False, True, False, f"swap filling, {swap['freeMb']} MB free", False
    no_stall = all(p['someAvg10Pct'] < calm['psiSomeAvg10Pct'] and p['fullAvg10Pct'] < calm['psiFullAvg10Pct']
                   for _, p in soft if isinstance(p, dict))
    return 'ok', no_stall and roomy, trend_known, False, None, not no_stall and roomy


def next_pressure(prule, raw, previous, now_ms, idle=False):
    """capacityPressure.ts nextPressure: severe at once; from "ok" up to "elevated" only on the second elevated read
    in a row, at least elevatedConfirmSeconds after the first (elevatedSeenMs keeps when that was; reads closer to it,
    elevated or not, are the same sample), at once when a part
    could not be read, without a clock, or with a clock that went back; no previous state: the raw level. One stall
    sample does not restart a running wait from "elevated" to "ok" (raw's stall only, its time in elevatedSeenMs), as
    one does not end "ok"; a second in the same wait does."""
    level, calm, trend_known, unread = raw[:4]
    stall_only = raw[5]
    if level == 'severe':
        return {'level': 'severe', 'calmSinceMs': None}
    if previous is None:
        return {'level': level, 'calmSinceMs': None}
    if previous.get('level') == 'ok':
        seen = previous.get('elevatedSeenMs')
        same_sample = (is_num(seen) and is_num(now_ms)                 # closer than elevatedConfirmSeconds to the
                       and seen <= now_ms < seen + prule['elevatedConfirmSeconds'] * 1000)     # first: one sample
        pending = {'level': 'ok', 'calmSinceMs': None, **({'elevatedSeenMs': seen} if same_sample else {})}
        if level == 'ok':
            return pending
        if unread or not is_num(now_ms):
            return {'level': 'elevated', 'calmSinceMs': None}
        if not is_num(seen):                    # the first elevated read: one sample is no trend yet
            return {'level': 'ok', 'calmSinceMs': None, 'elevatedSeenMs': now_ms}
        if same_sample:
            return pending
        return {'level': 'elevated', 'calmSinceMs': None}       # a second sample, or a clock that went back

    def step_down(to, seconds):
        if not is_num(now_ms):
            return {'level': previous['level'], 'calmSinceMs': previous.get('calmSinceMs')}
        since = previous.get('calmSinceMs')
        since = since if is_num(since) and since <= now_ms else now_ms
        if now_ms - since >= seconds * 1000:
            return {'level': to, 'calmSinceMs': None}
        return {'level': previous['level'], 'calmSinceMs': since}
    if previous.get('level') == 'severe':
        normal = step_down('elevated', prule['severeClearSeconds'])
        # Non-severe time may include busy or elevated samples. Only consecutive empty, quiet
        # readings earn the shorter wait, and they release just the existing first-job floor.
        if normal['level'] == 'severe' and idle and calm and is_num(now_ms):
            since = previous.get('idleSinceMs')
            if not (is_num(since) and normal['calmSinceMs'] <= since <= now_ms):
                since = now_ms
            if now_ms - since >= prule['elevatedConfirmSeconds'] * 1000:
                return {'level': 'elevated', 'calmSinceMs': None}
            normal['idleSinceMs'] = since
        return normal
    confirm = prule['elevatedConfirmSeconds'] * 1000
    seen, read, since = (previous.get(k) for k in ('elevatedSeenMs', 'waitReadMs', 'calmSinceMs'))
    # Reads far apart cannot tell one stall from many: then none is forgiven.
    close = is_num(now_ms) and is_num(read) and 0 <= now_ms - read <= confirm / 2
    if level == 'elevated' or not calm:
        # PSI avg10 keeps one short stall above the calm lines for about 10 s: one sample of a running wait.
        if stall_only and close and is_num(since) and (not is_num(seen) or seen <= now_ms < seen + confirm):
            return {'level': 'elevated', 'calmSinceMs': since, 'waitReadMs': now_ms,
                    'elevatedSeenMs': seen if is_num(seen) else now_ms}
        return {'level': 'elevated', 'calmSinceMs': None}
    if not trend_known:       # an unknown swap trend starts or keeps the wait but never ends it
        if not (is_num(since) and (not is_num(now_ms) or since <= now_ms)):
            since = now_ms if is_num(now_ms) else None
        return {'level': previous['level'], 'calmSinceMs': since}
    after = step_down('ok', prule['elevatedClearSeconds'])
    if not is_num(now_ms):
        return after
    if not is_num(seen):
        return after if after['level'] == 'ok' else dict(after, waitReadMs=now_ms)
    if not close or seen > now_ms:
        return {'level': 'elevated', 'calmSinceMs': now_ms, 'waitReadMs': now_ms}
    # After a forgiven stall, calm must last elevatedConfirmSeconds too.
    over = previous.get('stallOverMs')
    over = over if is_num(over) else now_ms
    if after['level'] == 'ok' and now_ms - over >= confirm:
        return after
    return {'level': 'elevated', 'calmSinceMs': since, 'waitReadMs': now_ms, 'elevatedSeenMs': seen,
            'stallOverMs': over}


# ---------- capacityRule.ts ----------

def _ceil_div(n, d):
    return math.ceil(n / d)


def _reading(v, total_raw):
    """An impossible reading (negative, larger than the machine) is not trusted."""
    return math.floor(v) if is_num(v) and 0 <= v <= total_raw else 0


def _read_reservations(rule, reservations, total_raw):
    b = rule['readingBounds']
    reserved = unused = 0
    for res in reservations:
        rec = res if isinstance(res, dict) else {}
        mb = min(math.ceil(rec['mb']), b['maxTotalMb']) if is_num(rec.get('mb')) and rec['mb'] > 0 else 0
        left = max(0, mb - _reading(rec.get('useMb'), total_raw))
        unused += left
        reserved += max(0, left - _reading(rec.get('owedMb'), total_raw))
    return reserved, unused


def _read_facts(rule, facts):
    b = rule['readingBounds']
    total_raw, avail, cores = facts.get('totalMb'), facts.get('availableMb'), facts.get('cpuCores')
    if not (is_num(total_raw) and is_num(avail) and is_num(cores)):
        return None
    total = math.floor(total_raw)
    if total < b['minTotalMb'] or total > b['maxTotalMb'] or avail < 0 or avail > total_raw:
        return None
    if cores <= 0 or cores > b['maxCpuCores'] or not isinstance(facts.get('pieces'), list):
        return None

    pieces = []
    for piece in facts['pieces']:
        rec = piece if isinstance(piece, dict) else {}
        demand = rec.get('demandMb')
        owes = rec.get('owesMb')
        pieces.append({'kind': rec['kind'] if isinstance(rec.get('kind'), str) else '',
                       'demandMb': _reading(demand, total_raw),
                       'unread': not (is_num(demand) and 0 <= demand <= total_raw),
                       'starting': rec.get('starting') is True, 'declaredMb': rec.get('declaredMb'),
                       'unlearned': rec.get('unlearned') is True,
                       'owesMb': math.ceil(owes) if is_num(owes) and 0 <= owes <= total_raw else None})
    reservations = facts.get('reservations')
    reservations = [] if reservations is None else reservations
    if not isinstance(reservations, list):
        return None
    swap = facts.get('swap')
    if swap is not None:
        st, sf = (swap.get('totalMb'), swap.get('freeMb')) if isinstance(swap, dict) else (None, None)
        if not (is_num(st) and is_num(sf)) or st < 0 or sf < 0 or sf > st or st > b['maxTotalMb']:
            swap = 'unreadable'
        else:
            swap = None if st == 0 else {'totalMb': math.floor(st), 'freeMb': math.floor(sf)}
    os_level = facts.get('osLevel')
    if os_level is not None and not (isinstance(os_level, str) and os_level in ('ok', 'elevated', 'severe')):
        os_level = 'unreadable'
    return {'totalMb': total, 'availableMb': math.floor(avail), 'centiCores': math.floor(cores * 100),
            'pieces': pieces, 'reservations': reservations,
            'swap': swap, 'psi': read_psi(facts.get('psi')),
            'idleJobBox': facts.get('idleJobBox') is True,
            'boxCapAtMs': facts.get('boxCapAtMs'), 'boxPsi': read_psi(facts.get('boxPsi')),
            'capPsi': _cap_psi(facts.get('capPsi')), 'osLevel': os_level}


def _cap_psi(value):
    """The PSI of the cgroup that sits at its own memory limit (#2188), or None: anything but a good reading is no
    discount (never calmer than the machine's own PSI)."""
    p = read_psi(value)
    return p if isinstance(p, dict) else None


def capacity_kind(rule, kind):
    if kind in rule['kinds'] and not kind.startswith('//'):
        return kind
    u = rule['unknownKinds']
    return u['job'] if kind.startswith(u['jobPrefix']) else u['other']


def cost_of(rule, kind, learned, declared):
    spec = rule['kinds'][kind]
    sane = math.ceil(declared) if is_num(declared) and 0 < declared <= rule['readingBounds']['maxTotalMb'] else None
    if spec.get('plusDeclared') is True:
        mb = spec['startMb'] + (sane if sane is not None else spec.get('declaredFallbackMb', 0))
        return {'mb': mb, 'centiCores': spec['startCentiCores'], 'unlearnedMb': mb}
    lo, hi = rule['learnedBounds']['minPercent'], rule['learnedBounds']['maxPercent']

    def clamp(v, start):
        if not (is_num(v) and v > 0):
            return start
        return min(max(math.ceil(v), _ceil_div(start * lo, 100)), math.floor(start * hi / 100))
    own = learned.get(kind) if isinstance(learned, dict) else None
    own = own if isinstance(own, dict) else {}
    floor = sane or 0       # a declared size is a floor of any other kind's cost (#800)
    return {'mb': max(clamp(own.get('mb'), spec['startMb']), floor), 'centiCores': clamp(own.get('centiCores'),
            spec['startCentiCores']), 'unlearnedMb': max(spec['startMb'], floor)}


def _margin(rule, r, piece_caps):
    m = rule['margin']
    base100 = max(m['minMb'] * 100, r['totalMb'] * m['totalPercent'])
    wide = not piece_caps or r['swap'] is None or r['swap'] == 'unreadable'
    return _ceil_div(base100 * m['noSwapOrNoCapsPercent'], 10000) if wide else _ceil_div(base100, 100)


def _unreadable_level(previous):
    level = 'severe' if previous is not None and previous.get('level') == 'severe' else 'elevated'
    return level, {'level': level, 'calmSinceMs': None}


def _quiet_psi(rule, psi):
    calm = rule['pressure']['calm']
    return (isinstance(psi, dict) and psi['someAvg10Pct'] < calm['psiSomeAvg10Pct']
            and psi['fullAvg10Pct'] < calm['psiFullAvg10Pct'])


def _pressure_of(rule, r, margin, previous, now_ms):
    """capacityRule.ts pressureOf: the next pressure state, with this read's swap free for the next read's trend."""
    prev_swap = previous.get('swapFreeMb') if isinstance(previous, dict) else None
    raw = raw_level(rule['pressure'], r, margin, prev_swap, now_ms)
    idle = r['idleJobBox'] and r['boxPsi'] is None and _quiet_psi(rule, r['psi'])
    p = next_pressure(rule['pressure'], raw, previous, now_ms, idle)
    return dict(p, swapFreeMb=r['swap']['freeMb'] if isinstance(r['swap'], dict) else None), raw[4]


def level(rule, facts, previous=None, now_ms=None):
    return level_with_signal(rule, facts, previous, now_ms)[:3]


def level_with_signal(rule, facts, previous=None, now_ms=None):
    """capacityLevel: (level, pressure state to keep, margin or None, deciding input)."""
    r = _read_facts(rule, facts)
    if r is None:
        return (*_unreadable_level(previous), None, 'facts unreadable')
    margin = _margin(rule, r, facts.get('pieceCaps') is True)
    p, signal = _pressure_of(rule, r, margin, previous, now_ms)
    old = previous and previous.get('level')
    if (old, p['level']) in (('severe', 'elevated'), ('elevated', 'ok')):
        seconds = rule['pressure'][old + 'ClearSeconds']
        signal = f'{old} clear {seconds}s'
        since = previous.get('calmSinceMs')
        if old == 'severe' and is_num(since) and now_ms - since < seconds * 1000:
            signal = f"empty job slice calm {rule['pressure']['elevatedConfirmSeconds']}s"
    return p['level'], p, margin, signal


def usual_mb(rule, kind):
    """An agent kind's usual use: its measured usualMb, else the lowest cost it can learn."""
    spec = rule['kinds'][kind]
    if 'usualMb' in spec:
        return spec['usualMb']
    return _ceil_div(spec['startMb'] * rule['learnedBounds']['minPercent'], 100)


def agent_growth_mb(points, agents):
    """What `agents` agents grow together by the measured `points` ([{agents, mb}], both rising): the next measured
    count's amount; above the highest one its amount in proportion to the count. In proportion because that is the
    most it can be when each further agent grows like the ones measured (all at once); never less for more agents."""
    last = points[-1]
    if agents > last['agents']:
        return _ceil_div(last['mb'] * agents, last['agents'])
    return next(p['mb'] for p in points if p['agents'] >= agents)


def charges_of(rule, live):
    """(charges by piece, debts): what live pieces are still likely to grow (README "The rule"). Each job owes
    its whole debt (cost less demand). Each agent owes its usual use (its kind's measured usualMb, else
    the lowest cost it can learn: learnedBounds.minPercent of its start cost) less its
    demand, never more than its debt; beside that only the largest
    rests (debt less usual) of max(keptGrowths, ceil(agents / agentsPerKeptGrowth)) agents are owed: agents hardly
    ever grow at once (the bounded overspend), and if more do, the pressure level brakes every start.
    With agentGrowth (#2850: agent_growth_mb) all agents that were read owe the one amount measured for as many agents
    as run, never more than their debts; one not read yet still owes its whole debt, so starts in a row never share
    one room. An agent marked `starting` (#2523: younger than the caller's settle window) owes its whole debt too,
    under both forms, unless startGrowth says what all agents were measured to grow together while at least that many
    started: then the starting ones that were read join the one amount, which is at least that much; more of them than
    were measured: in proportion, never above what those beyond owe whole. A job with owesMb (#2850: what its reader
    measured it can still grow at its age) owes at most that, never more than its debt."""
    debts = [max(0, p['cost']['mb'] - p['demandMb']) for p in live]
    debts = [debt if p['group'] != 'job' or p.get('owesMb') is None else min(debt, p['owesMb'])
             for p, debt in zip(live, debts)]
    if rule.get('agentGrowth'):
        amount = agent_growth_mb(rule['agentGrowth'], sum(p['group'] == 'agent' for p in live))
        settled = [i for i, p in enumerate(live) if p['group'] == 'agent' and not p['unread'] and not p['starting']]
        measured = rule.get('startGrowth')
        if measured:
            starting = sorted((i for i, p in enumerate(live)
                               if p['group'] == 'agent' and not p['unread'] and p['starting']), key=debts.__getitem__)
            if starting:
                seen = starting[:measured[-1]['agents']]
                # Above the last point its amount in proportion, but never more than the further ones owe whole (#3427),
                # nor than all of these owe beside the amount of the others.
                grown = min(agent_growth_mb(measured, len(starting)),
                            agent_growth_mb(measured, len(seen)) + sum(debts[i] for i in starting[len(seen):]))
                amount = max(amount, min(grown, amount + sum(debts[i] for i in starting)))
                settled = sorted(settled + starting)
        pooled = sum(debts[i] for i in settled)
        if pooled <= amount:
            return debts, debts
        # Attribute the one pool in proportion to its agents' debts. Round cumulative shares so no MB is lost
        # or credited twice. Jobs and the agents outside the pool keep their own charges.
        charges = debts.copy()
        through = paid = 0
        for i in settled:
            through += debts[i]
            share = through * amount // pooled
            charges[i], paid = share - paid, share
        return charges, debts
    room = rule['growthRoom']
    agents = sum(p['group'] == 'agent' for p in live)
    growths = max(room['keptGrowths'], _ceil_div(agents, room['agentsPerKeptGrowth']))

    def usual_of(p, debt):
        if p['group'] == 'job' or p['starting']:
            return debt
        return min(debt, max(0, usual_mb(rule, p['kind']) - p['demandMb']))
    usual = [usual_of(p, debt) for p, debt in zip(live, debts)]
    rests = [debt - u for debt, u in zip(debts, usual)]
    largest = sorted(range(len(rests)), key=rests.__getitem__, reverse=True)[:growths]
    remaining = room['trialCapMb'] if rule.get('growthBlocks') is True else sum(rests)
    for i in largest:
        growth = min(rests[i], remaining)
        usual[i] += growth
        remaining -= growth
    return usual, debts


def decision(rule, facts, ask, learned=None, previous=None, now_ms=None, *, reservations_for=None):
    """capacityDecision: admit one piece of ask['kind'] or not, and why (the same keys as the TypeScript)."""
    kind = capacity_kind(rule, ask['kind'])
    spec = rule['kinds'][kind]
    cost = cost_of(rule, kind, learned, ask.get('declaredMb'))
    r = _read_facts(rule, facts)
    if r is None:
        lvl, pressure = _unreadable_level(previous)
        return {'admit': False, 'reason': 'unreadable', 'kind': kind, 'level': lvl, 'pressure': pressure,
                'freeMb': None, 'marginMb': None, 'owedMb': None, 'reservedMb': None, 'costMb': cost['mb']}
    margin = _margin(rule, r, facts.get('pieceCaps') is True)
    live = []
    for p in r['pieces']:
        pk = capacity_kind(rule, p['kind'])
        live.append({'kind': pk, 'group': rule['kinds'][pk]['group'],
                     'cost': cost_of(rule, pk, None if p['unlearned'] else learned, p['declaredMb']),
                     'starting': p['starting'], 'demandMb': p['demandMb'],
                     'unread': p['unread'], 'owesMb': p['owesMb']})
    charges, debts = charges_of(rule, live)
    owed = sum(charges)
    # The kit reader can supply caller-specific folders once each piece's actual charge is known.
    reservations = reservations_for(facts['pieces'], charges) if reservations_for else r['reservations']
    reserved, unused = _read_reservations(rule, reservations, facts['totalMb'])
    free = r['availableMb'] - margin - owed - reserved
    pressure, _ = _pressure_of(rule, r, margin, previous, now_ms)

    def result(admit, reason):
        return {'admit': admit, 'reason': reason, 'kind': kind, 'level': pressure['level'], 'pressure': pressure,
                'freeMb': free, 'marginMb': margin, 'owedMb': owed, 'reservedMb': reserved,
                'costMb': cost['mb']}
    group_live = sum(p['group'] == spec['group'] for p in live)
    if group_live >= rule['ceilings'][spec['group']]:       # a safety stop for a broken reading, not a limit
        return result(False, 'ceiling')
    if pressure['level'] == 'severe':
        return result(False, 'severe')
    core_limit = math.floor(r['centiCores'] * rule['jobCoresPercent'] / 100)

    def fail():
        if pressure['level'] != 'ok':
            # Small machine-wide stalls can keep elevated set for minutes on a quiet job slice.
            # Check raw PSI (full is a subset of some), then require normal CPU and budget room.
            calm, psi = rule['pressure']['calm'], r['psi']
            if not (spec['group'] == 'job' and group_live >= rule['floors']['job'] > 0
                    and r['osLevel'] in (None, 'ok') and r['swap'] != 'unreadable'
                    and r['availableMb'] * 100 >= margin * calm['availableAtLeastMarginPercent']
                    and isinstance(psi, dict) and psi['fullAvg10Pct'] <= psi['someAvg10Pct'] < calm['psiSomeAvg10Pct']
                    and _quiet_psi(rule, r['boxPsi'])):
                return 'elevated'
        if spec['group'] == 'job':
            job_cores = sum(p['cost']['centiCores'] for p in live if p['group'] == 'job')
            if job_cores + cost['centiCores'] > core_limit:
                return 'cores'
        return None if cost['mb'] <= free else 'budget'
    why = fail()
    if why is None:
        return result(True, 'fits')
    # The floor never takes the machine below the severe line (capacityRule.ts).
    after = r['availableMb'] - owed - min(cost['mb'], cost['unlearnedMb'])
    above_severe = after * 100 >= margin * rule['pressure']['severe']['availableBelowMarginPercent']
    if group_live < rule['floors'][spec['group']] and above_severe:
        return result(True, 'floor')
    # #1762: the first job while none runs leaves room for keptGrowths whole debts only (agents hardly ever all grow
    # at once, and builds are what writers wait for), beside the margin and all unused reservations: this job pays
    # no debt, so the debts of pieces working in a reservation free none of it.
    if why == 'budget' and spec['group'] == 'job' and group_live == 0 and rule['floors']['job'] > 0:
        kept = sum(sorted(debts, reverse=True)[:rule['growthRoom']['keptGrowths']])
        if cost['mb'] <= r['availableMb'] - margin - unused - kept:
            return result(True, 'floor')
    return result(False, why)


def fill(rule, facts, steps, learned=None, previous=None, now_ms=None, *, reservations_for=None):
    """capacityFill: per step, how many were admitted one by one and the first refusal's reason (None: all were)."""
    readable = isinstance(facts.get('pieces'), list)
    pieces = list(facts['pieces']) if readable else []
    admitted, stopped = [], []
    for step in steps:
        count, stop = 0, None
        while count < step['count']:            # as the TypeScript loop (index < count): 2.5 asks three times
            ask = {'kind': step['kind']}
            if 'declaredMb' in step:
                ask['declaredMb'] = step['declaredMb']
            current = dict(facts, pieces=pieces) if readable else facts
            d = decision(rule, current, ask, learned, previous, now_ms, reservations_for=reservations_for)
            if not d['admit']:
                stop = d['reason']
                break
            count += 1
            pieces.append(dict(ask, demandMb=None))
        admitted.append(count)
        stopped.append(stop)
    return {'admitted': admitted, 'stoppedBy': stopped}


# ---------- slotObserve.ts: learned agent costs (dynamic slots D5) ----------
# The server's numbers, kept here as the server keeps them in its code; agent-learning.json holds both to them.

AGENT_PEAK_RUNS = 200           # finished runs kept per kind, newest last (more than a busy day's)
AGENT_PEAK_WINDOW_MS = 24 * 60 * 60 * 1000      # a learned cost looks back on the runs of the last 24 hours only
AGENT_RUNS_TO_LOWER = 10        # runs in the window before a learned cost may go below the start cost
PEAK_OUTLIER_PERCENT = 5        # p95: the highest 5 % of the window's runs are left out, at least one
PEAK_HEADROOM_PERCENT = 115     # a learned cost is the highest peak left plus this much...
PEAK_ROUND_MB = 128             # ...rounded up to this many MB


def record_agent_peak(runs, peak_mb, at_ms, peak_s=None):
    """recordAgentPeak for one kind: `runs` with one more finished run ({mb, atMs}) that ended at at_ms (epoch ms). A
    peak that is not a positive finite number (an agent always uses memory) or a run with no time (an old file's bare
    number) is no run, so it never counts toward AGENT_RUNS_TO_LOWER. The kit's own addition (#1816 item 6, not in the
    server's recordAgentPeak): peak_s, the whole seconds from the run's first reading to the reading that saw its
    peak, kept as `peakS` when it is a number of at least 0 (unknown: left out); learning never reads it."""
    if not (is_num(peak_mb) and peak_mb > 0 and is_num(at_ms)):
        return list(runs)
    run = {'mb': math.ceil(peak_mb), 'atMs': math.floor(at_ms)}
    if is_num(peak_s) and peak_s >= 0:
        run['peakS'] = math.floor(peak_s)
    return (list(runs) + [run])[-AGENT_PEAK_RUNS:]


def recent_peaks(runs, now_ms):
    """recentAgentPeaks: the peaks of the runs that ended less than AGENT_PEAK_WINDOW_MS from now_ms, either way (a
    clock that went back a little keeps the runs it now sees ahead; further is no run). No clock: none."""
    if not is_num(now_ms):
        return []
    return [r['mb'] for r in runs if abs(now_ms - r['atMs']) < AGENT_PEAK_WINDOW_MS]


def short_run_counts(rule, runs, kind, peak_mb, now_ms):
    """shortAgentRunCounts: a run too short to show what its kind needs (a failed start) counts only when it used more
    than the kind's cost, and never when counting it would lower that cost."""
    before = learned_agent_mb(rule, runs, kind, now_ms)
    return peak_mb > before and learned_agent_mb(rule, record_agent_peak(runs, peak_mb, now_ms), kind, now_ms) >= before


def learned_agent_mb(rule, runs, kind, now_ms):
    """learnedAgentMb: the p95 of the kind's runs of the last 24 hours (the highest 5 % left out, at least one: a
    single run never sets a cost) x 1.15, rounded up to 128 MB, at most maxPercent of the start cost. Below
    AGENT_RUNS_TO_LOWER runs in the window the start cost is the floor (few runs only raise it); from then on the rule's
    minPercent of it. No run in the window: the start cost, never an old highest."""
    start = rule['kinds'][kind]['startMb']
    peaks = recent_peaks(runs, now_ms)
    left_out = max(1, len(peaks) * PEAK_OUTLIER_PERCENT // 100)
    if len(peaks) <= left_out:
        return start
    peak = sorted(peaks, reverse=True)[left_out]
    learned = math.ceil((peak * PEAK_HEADROOM_PERCENT) / (100 * PEAK_ROUND_MB)) * PEAK_ROUND_MB
    lo, hi = rule['learnedBounds']['minPercent'], rule['learnedBounds']['maxPercent']
    floor = math.ceil((start * lo) / 100) if len(peaks) >= AGENT_RUNS_TO_LOWER else start
    return min(math.floor((start * hi) / 100), learned if learned > floor else floor)


# ---------- capacityVectors.ts ----------

def run_vector(rule, vectors, vector):
    facts = vector['facts']
    if isinstance(facts, str):
        if facts.startswith('//') or facts not in vectors['factSets']:
            raise ValueError(f'{vector["name"]}: unknown fact set {facts}')
        facts = vectors['factSets'][facts]
    if ('ask' in vector) == ('fill' in vector):
        raise ValueError(f'{vector["name"]}: needs exactly one of ask and fill')
    rule = dict(rule, growthBlocks=vector.get('growthBlocks') is True, agentGrowth=vector.get('agentGrowth'),
                startGrowth=vector.get('startGrowth'),
                floors=vector.get('floors', rule['floors']), ceilings=vector.get('ceilings', rule['ceilings']),
                growthRoom=rule['growthRoom'] if vector.get('shippedGrowthRoom') is True   # these hold the shipped one
                else {**rule['growthRoom'], **vectors.get('growthRoom', {})})
    facts = dict(facts, **vector.get('patch', {}))
    args = (vector.get('learned'), vector.get('previous'), vector.get('nowMs'))
    if 'fill' in vector:
        return fill(rule, facts, vector['fill'], *args)
    d = decision(rule, facts, vector['ask'], *args)
    return {'admit': d['admit'], 'reason': d['reason'], 'level': d['level'],
            'calmSinceMs': d['pressure']['calmSinceMs'], 'elevatedSeenMs': d['pressure'].get('elevatedSeenMs'),
            'stallOverMs': d['pressure'].get('stallOverMs'), 'waitReadMs': d['pressure'].get('waitReadMs'),
            'freeMb': d['freeMb'], 'marginMb': d['marginMb'],
            'owedMb': d['owedMb'], 'reservedMb': d['reservedMb'], 'costMb': d['costMb']}
