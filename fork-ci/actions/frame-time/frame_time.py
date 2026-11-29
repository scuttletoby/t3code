#!/usr/bin/env python3
"""Frame-time gate (fork-ci frame-time; file formats, config and usage: README.md next to this file): compares a
pull request's frame-time samples with a baseline measured on the same machine, scene by scene, and fails when a
scene's p99 frame time got slower than the config allows or is over its budget.

  python3 -I frame_time.py --config FILE --baseline FILE [--baseline FILE ...] --results FILE [--results FILE ...] \
      [--summary FILE] [--out FILE] [--github-output FILE]

Exit 0: every configured scene was judged and none is slower or over budget. Exit 1: a scene is slower, over its
budget or not measured (missing, or fewer samples than min_samples). Exit 2: nothing could be judged: a file is
missing, not in the format or given twice, the files were measured on different machines (or name none), a scene
has no usable baseline (missing, or fewer samples than min_samples) and is not budget_only, or the config or the
arguments are bad. A run that measured nothing never passes.
Several files on one side are runs of the same build: their samples are pooled per scene, each run's first
warmup_frames frames of a scene dropped first. p99 is the nearest-rank value (no interpolation).
"""
import argparse, hashlib, json, math, os, re, sys

FORMAT_VERSION = 1
PERCENTILE = 99
DEFAULTS = {'max_slower_pct': 3.0, 'min_slower_ms': 0.1, 'min_samples': 1000, 'warmup_frames': 0, 'budget_ms': None}
CONFIG_KEYS = {'version', 'scenes', *DEFAULTS}
SCENE_KEYS = {'budget_ms', 'budget_only'}
NAME_RE = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,63}')   # scene names and machine keys reach a Markdown table
MACHINE_VALUE_RE = re.compile(r'[^\x00-\x1f|`<>]{1,200}')


class Unjudged(Exception):
    """Inputs that cannot be judged at all (exit 2)."""


def number(v):
    if not isinstance(v, (int, float)) or isinstance(v, bool):
        return False
    try:
        return math.isfinite(v)
    except OverflowError:   # an int too big for a float
        return False


def no_constant(c):
    raise ValueError(f'{c} is not a number')


def load_json(path, what):
    try:
        with open(path, encoding='utf-8') as f:
            return json.load(f, parse_constant=no_constant)
    except FileNotFoundError:
        raise Unjudged(f'{what} `{path}` is missing') from None
    except (OSError, ValueError) as e:
        raise Unjudged(f'{what} `{path}` is unreadable ({e})') from None


def load_config(path):
    raw = load_json(path, 'config')
    if not isinstance(raw, dict):
        raise Unjudged(f'config `{path}` is not a JSON object')
    unknown = sorted(set(raw) - CONFIG_KEYS)
    if unknown:
        raise Unjudged(f'config `{path}` has keys this release does not know: {", ".join(unknown)}')
    if raw.get('version') != FORMAT_VERSION:
        raise Unjudged(f'config `{path}`: version must be {FORMAT_VERSION}')
    cfg = {**DEFAULTS, **{k: v for k, v in raw.items() if k in DEFAULTS}}
    if not number(cfg['max_slower_pct']) or not 0 <= cfg['max_slower_pct'] <= 100:
        raise Unjudged('config: max_slower_pct must be a number from 0 to 100')
    if not number(cfg['min_slower_ms']) or cfg['min_slower_ms'] < 0:
        raise Unjudged('config: min_slower_ms must be a number of at least 0')
    if not isinstance(cfg['min_samples'], int) or isinstance(cfg['min_samples'], bool) or cfg['min_samples'] < 100:
        raise Unjudged('config: min_samples must be a whole number of at least 100 (a p99 needs frames above it)')
    if not isinstance(cfg['warmup_frames'], int) or isinstance(cfg['warmup_frames'], bool) or cfg['warmup_frames'] < 0:
        raise Unjudged('config: warmup_frames must be a whole number of at least 0')
    if cfg['budget_ms'] is not None and (not number(cfg['budget_ms']) or cfg['budget_ms'] <= 0):
        raise Unjudged('config: budget_ms must be a number above 0')
    scenes = raw.get('scenes')
    if not isinstance(scenes, dict) or not scenes:
        raise Unjudged('config: scenes must name at least one scene')
    cfg['scenes'] = {}
    for name, s in scenes.items():
        if not NAME_RE.fullmatch(name):
            raise Unjudged(f'config: scene name {json.dumps(name)} is not letters, digits, ".", "_" or "-"')
        if not isinstance(s, dict) or set(s) - SCENE_KEYS:
            raise Unjudged(f'config: scene {name} must be an object with only {", ".join(sorted(SCENE_KEYS))}')
        budget = s.get('budget_ms', cfg['budget_ms'])
        if budget is not None and (not number(budget) or budget <= 0):
            raise Unjudged(f'config: scene {name}: budget_ms must be a number above 0')
        budget_only = s.get('budget_only', False)
        if not isinstance(budget_only, bool):
            raise Unjudged(f'config: scene {name}: budget_only must be true or false')
        if budget_only and budget is None:
            raise Unjudged(f'config: scene {name}: budget_only needs a budget_ms')
        cfg['scenes'][name] = {'budget_ms': budget, 'budget_only': budget_only}
    return cfg


def load_run(path, what):
    """(machine dict, {scene: [frame ms]}) of one run file."""
    raw = load_json(path, what)
    if not isinstance(raw, dict) or raw.get('version') != FORMAT_VERSION:
        raise Unjudged(f'{what} `{path}`: not a frame-time file (version {FORMAT_VERSION})')
    machine = raw.get('machine')
    if not isinstance(machine, dict) or not isinstance(machine.get('id'), str):
        raise Unjudged(f'{what} `{path}`: names no machine (machine.id): a frame time means nothing without one')
    for k, v in machine.items():
        if not NAME_RE.fullmatch(k) or not isinstance(v, str) or not MACHINE_VALUE_RE.fullmatch(v):
            raise Unjudged(f'{what} `{path}`: machine.{k[:64]} must be a short line of text')
    scenes = raw.get('scenes')
    if not isinstance(scenes, dict):
        raise Unjudged(f'{what} `{path}`: has no scenes object')
    out = {}
    for name, s in scenes.items():
        if not NAME_RE.fullmatch(name):
            raise Unjudged(f'{what} `{path}`: scene name {json.dumps(name)[:80]} is not letters, digits, ".", "_" or "-"')
        frames = s.get('frame_ms') if isinstance(s, dict) else None
        if not isinstance(frames, list) or not all(number(x) and x > 0 for x in frames):
            raise Unjudged(f'{what} `{path}`: scene {name}: frame_ms must be a list of numbers above 0')
        out[name] = frames
    return machine, out


def distinct(sides):
    """Refuse a file given twice (the same path, or a link to it) or two files with the same content, on one side
    or across both: pooled twice it counts one run twice; on both sides it compares a build with itself."""
    seen = {}
    for what, paths in sides:
        for p in paths:
            try:
                real = os.path.realpath(p)
                with open(real, 'rb') as f:
                    digest = hashlib.sha256(f.read()).hexdigest()
            except OSError:
                continue   # load_json says what is wrong with it
            for key, why in ((real, 'given twice'), (digest, 'the same content')):
                if key in seen:
                    raise Unjudged(f'{what} `{p}` and {seen[key][0]} `{seen[key][1]}` are {why}: '
                                   'each file must be a separate run')
                seen[key] = (what, p)


def no_baseline(cfg, base):
    """'scene: why' for each scene with no usable baseline that may not be judged by its budget alone."""
    need = cfg['min_samples']
    return [f'{name}: {baseline_gap(base.get(name), need)}' for name, sc in cfg['scenes'].items()
            if len(base.get(name) or []) < need and not sc['budget_only']]


def baseline_gap(b, need):
    return f'the baseline has {len(b)} frames after warmup, needs {need}' if b else 'not in the baseline'


def pooled(paths, what, warmup):
    """(machine, {scene: [ms]}) of several runs of one build; every run must name the same machine."""
    machine, pool = None, {}
    for p in paths:
        m, scenes = load_run(p, what)
        if machine is None:
            machine = m
        elif m != machine:
            raise Unjudged(f'{what} `{p}` was measured on another machine than the first {what} file '
                           f'({machine_diff(machine, m)})')
        for name, frames in scenes.items():
            pool.setdefault(name, []).extend(frames[warmup:])
    return machine, pool


def machine_diff(a, b):
    keys = sorted(k for k in set(a) | set(b) if a.get(k) != b.get(k))
    return ', '.join(f'{k}: {a.get(k, "(none)")} vs {b.get(k, "(none)")}' for k in keys)


def p99(frames):
    s = sorted(frames)
    return s[max(0, math.ceil(PERCENTILE / 100 * len(s)) - 1)]


def judge(cfg, base, res):
    """[(scene, verdict, base_p99 or None, pr_p99 or None, note)]. Verdicts: ok, faster, slower, over-budget,
    not-measured; only ok and faster pass. A scene without a usable baseline is budget_only (no_baseline refused the
    others first)."""
    rows, need = [], cfg['min_samples']
    for name, sc in cfg['scenes'].items():
        budget = sc['budget_ms']
        frames = res.get(name)
        if not frames or len(frames) < need:
            got = len(frames or [])
            rows.append((name, 'not-measured', None, None,
                         f'{got} frames after warmup, needs {need}' if got else 'not in the results'))
            continue
        pr = p99(frames)
        b = base.get(name)
        b99 = p99(b) if b and len(b) >= need else None
        if budget is not None and pr > budget:
            rows.append((name, 'over-budget', b99, pr, f'p99 {pr:.2f} ms is over the budget {budget:g} ms'))
        elif b99 is None:
            rows.append((name, 'ok', None, pr, f'{baseline_gap(b, need)}: budget-only in the config, '
                                               f'judged by its budget {budget:g} ms only'))
        else:
            delta, margin = pr - b99, b99 * cfg['max_slower_pct'] / 100
            if delta > margin and delta > cfg['min_slower_ms']:
                rows.append((name, 'slower', b99, pr, f'{delta:+.2f} ms, allowed {max(margin, cfg["min_slower_ms"]):.2f} ms'))
            elif -delta > margin and -delta > cfg['min_slower_ms']:
                rows.append((name, 'faster', b99, pr, f'{delta:+.2f} ms'))
            else:
                rows.append((name, 'ok', b99, pr, f'{delta:+.2f} ms'))
    return rows


def failed(rows):
    return [r for r in rows if r[1] not in ('ok', 'faster')]


def render(rows, machine, extra):
    lines = ['## Frame time (p99)', '', f'Machine: {", ".join(f"{k} `{v}`" for k, v in sorted(machine.items()))}', '',
             '| Scene | Baseline p99 | This p99 | Change | Verdict | Note |', '|---|---:|---:|---:|---|---|']
    for name, verdict, b, pr, note in rows:
        change = f'{(pr - b) / b * 100:+.1f}%' if b is not None and pr is not None else ''
        cell = f'**{verdict}**' if verdict not in ('ok', 'faster') else verdict
        lines.append(f'| {name} | {fmt(b)} | {fmt(pr)} | {change} | {cell} | {note} |')
    if extra:
        lines += ['', f'Measured but not in the config (not judged): {", ".join(sorted(extra))}']
    return '\n'.join(lines) + '\n'


def fmt(v):
    return '' if v is None else f'{v:.2f} ms'


def write_outputs(path, result, reason):
    if path:
        with open(path, 'a', encoding='utf-8') as f:
            f.write(f'result={result}\nreason={reason.replace(chr(10), " ")}\n')


def append(path, text):
    if path:
        with open(path, 'a', encoding='utf-8') as f:
            f.write(text)


class Parser(argparse.ArgumentParser):
    """An argument error is an error like any other: result=error in --github-output (if it can be found)."""
    github_output = None

    def error(self, message):
        write_outputs(self.github_output, 'error', f'bad arguments: {message}')
        super().error(message)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else list(argv)
    pre = argparse.ArgumentParser(add_help=False)
    pre.add_argument('--github-output')
    ap = Parser(description=__doc__.split('\n\n')[0])
    ap.github_output = pre.parse_known_args(argv)[0].github_output
    ap.add_argument('--config', required=True)
    ap.add_argument('--baseline', action='append', required=True, help='a baseline run file (repeatable)')
    ap.add_argument('--results', action='append', required=True, help='a run file of this change (repeatable)')
    ap.add_argument('--summary', help='append the report here (the job summary: $GITHUB_STEP_SUMMARY)')
    ap.add_argument('--out', help='also write the report here')
    ap.add_argument('--github-output', help='append result= and reason= here ($GITHUB_OUTPUT)')
    try:
        a = ap.parse_args(argv)
    except SystemExit as e:
        return e.code
    try:
        cfg = load_config(a.config)
        distinct([('baseline', a.baseline), ('results', a.results)])
        bm, base = pooled(a.baseline, 'baseline', cfg['warmup_frames'])
        rm, res = pooled(a.results, 'results', cfg['warmup_frames'])
        if bm != rm:
            raise Unjudged(f'the baseline and the results were measured on different machines ({machine_diff(bm, rm)}):'
                           ' measure both on the same one')
        missing = no_baseline(cfg, base)
        if missing:
            raise Unjudged(f'no usable baseline for {"; ".join(missing)} (mark a scene budget_only to judge it by'
                           ' its budget alone)')
    except Unjudged as e:
        print(f'::error::frame-time: {e}')
        write_outputs(a.github_output, 'error', str(e))
        return 2
    rows = judge(cfg, base, res)
    report = render(rows, rm, set(res) - set(cfg['scenes']))
    print(report, end='')
    append(a.summary, report)
    if a.out:
        with open(a.out, 'w', encoding='utf-8') as f:
            f.write(report)
    bad = failed(rows)
    if bad:
        reason = '; '.join(f'{n}: {v} ({note})' for n, v, _, _, note in bad)
        print(f'::error::frame-time: {reason}')
        write_outputs(a.github_output, 'fail', reason)
        return 1
    write_outputs(a.github_output, 'pass', f'{len(rows)} scenes judged, none slower or over budget')
    return 0


if __name__ == '__main__':
    sys.exit(main())
