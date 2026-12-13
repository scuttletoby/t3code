"""purpose_map: the purpose and outcome map (#2034). Each guided moment of a project (a lesson step, a quest stage, a
tutorial screen, a pause) gets one short purpose entry: what the person should notice, feel or decide, the action meant
to follow, the help allowed, the visible consequence, the recovery, a later moment where they do it unaided, and the
time allowed. The entries live beside the project's own definitions; a project adapter prints them, with the real
moment IDs and the flow between them, as one JSON object (the format, version 1, is in README.md next to this file).
This command checks that object with a graph walk and writes one static report for T3's HTML preview.

  report INPUT [--format html|md] [--out FILE] [--strict]   the report (stdout, or FILE written whole or not at all)
  check  INPUT [--strict]                                    one line per finding; nothing when there are none

INPUT is a file or `-` for stdin (`adapter | purpose_map.py report - --out map.html`, with `set -o pipefail`).
Findings: drift (an entry whose moment is gone), later-check (points to a missing moment or one not after it), empty
(a required field left empty; `unknown` is an honest answer, not a finding), adapter (the adapter's own lists disagree)
and coverage (a moment with no entry yet). Exit 0, or 1 with --strict when a finding other than coverage is left.
Exit 2: the input cannot be read, is not JSON, or is not a version this checker reads; nothing is written then.
Same input, same bytes: a rerun rewrites nothing. Python standard library only, no network, no model.
"""
import argparse, hashlib, html, json, os, sys, tempfile

VERSION = 1
UNKNOWN, NONE = 'unknown', 'none'
KINDS = ('moment', 'pause')
TEXT_FIELDS = ('question', 'action', 'help', 'consequence', 'recovery')
FIELDS = TEXT_FIELDS + ('laterCheck', 'time')
# A pause needs only what the person should notice or feel and how long it lasts; the rest may be left out.
REQUIRED = {'moment': FIELDS, 'pause': ('question', 'time')}
ENTRY_KEYS = ('id', 'kind', 'note') + FIELDS
TOP_KEYS = ('version', 'ids', 'edges', 'entries')
STRICT = ('adapter', 'drift', 'later-check', 'empty')   # coverage stays advisory even with --strict
LABELS = {'question': 'Notice, feel or decide', 'action': 'Intended action', 'help': 'Allowed help',
          'consequence': 'Visible consequence', 'recovery': 'Recovery', 'laterCheck': 'Later check',
          'time': 'Time'}


class Refused(Exception):
    """The input is not something this checker can read; nothing is reported."""


def load(text):
    """The adapter's JSON object, its structure checked; Refused names what is wrong."""
    if not text.strip():
        raise Refused('the adapter printed nothing: run it again and check its own errors (an empty project prints '
                      '{"version": 1, "ids": [], "edges": [], "entries": []})')
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        raise Refused(f'the input is not JSON ({e.msg} at line {e.lineno}): did the adapter stop half-way?')
    if not isinstance(data, dict):
        raise Refused('the input must be one JSON object {"version", "ids", "edges", "entries"}')
    version = data.get('version')
    if not isinstance(version, int) or isinstance(version, bool):
        raise Refused(f'"version" must be a whole number; this checker reads version {VERSION}')
    if version > VERSION:
        raise Refused(f'version {version} is newer than this checker (it reads {VERSION}): update the fork checkout')
    if version < VERSION:
        raise Refused(f'version {version} is older than any version this checker reads ({VERSION} is the first): '
                      f'the adapter must print version {VERSION}')
    extra = sorted(k for k in data if k not in TOP_KEYS)
    if extra:
        raise Refused(f'{", ".join(extra)}: not a key of version {VERSION} ({", ".join(TOP_KEYS)})')
    for key in ('ids', 'edges', 'entries'):
        if not isinstance(data.get(key), list):
            raise Refused(f'"{key}" must be a list (an empty one when there is nothing)')
    if not all(isinstance(i, str) and i.strip() for i in data['ids']):
        raise Refused('every item of "ids" must be a moment ID, a non-empty string')
    if not all(isinstance(e, list) and len(e) == 2 and all(isinstance(x, str) for x in e) for e in data['edges']):
        raise Refused('every item of "edges" must be a pair of moment IDs ["from", "to"]')
    if not all(isinstance(e, dict) and isinstance(e.get('id'), str) and e['id'].strip() for e in data['entries']):
        raise Refused('every item of "entries" must be an object with an "id" string')
    return data


def _blank(value):
    return value is None or (isinstance(value, str) and not value.strip())


def _after(edges, start):
    """Every moment reachable from start along one or more edges (a loop back to start counts)."""
    nxt = {}
    for a, b in edges:
        nxt.setdefault(a, []).append(b)
    seen, todo = set(), list(nxt.get(start, ()))
    while todo:
        node = todo.pop()
        if node not in seen:
            seen.add(node)
            todo.extend(nxt.get(node, ()))
    return seen


def analyse(data):
    """(rows, findings): one row per moment in the adapter's order, then drifted entries; findings sorted the same."""
    ids, edges = data['ids'], [tuple(e) for e in data['edges']]
    known = set(ids)
    order = {i: n for n, i in enumerate(dict.fromkeys(ids))}
    findings = []

    def find(kind, mid, text):
        findings.append({'kind': kind, 'id': mid, 'text': text})

    counts = {}
    for i in ids:
        counts[i] = counts.get(i, 0) + 1
    for i in sorted((i for i, n in counts.items() if n > 1), key=order.get):
        find('adapter', i, f'the moment ID is listed {counts[i]} times')
    for i in sorted({i for i in ids if i in (UNKNOWN, NONE)}, key=order.get):
        find('adapter', i, f'"{i}" is a word of the format, not a moment ID: rename the moment')
    for a, b in edges:
        for end in (a, b):
            if end not in known:
                find('adapter', end, f'the edge {a} -> {b} names a moment the adapter did not list')

    entries, rows = {}, []
    for e in data['entries']:
        if e['id'] in entries:
            find('adapter', e['id'], 'two entries have this ID: keep one')
        else:
            entries[e['id']] = e

    def check_entry(e):
        mid = e['id']
        bad = sorted(k for k in e if k not in ENTRY_KEYS and not k.startswith('x-'))
        if bad:
            find('adapter', mid, f'{", ".join(bad)}: not a key of an entry (project keys start with "x-")')
        kind = e.get('kind', 'moment')
        if kind not in KINDS:
            find('adapter', mid, f'kind must be one of {", ".join(KINDS)} (got {json.dumps(kind)})')
            kind = 'moment'
        for f in FIELDS:
            v = e.get(f)
            if _blank(v):
                if f in REQUIRED[kind]:
                    find('empty', mid, f'{LABELS[f]} is empty: write it, or "{UNKNOWN}" when it is not known yet')
                continue
            if f in TEXT_FIELDS and not isinstance(v, str):
                find('adapter', mid, f'{LABELS[f]} must be text')
            elif f == 'time' and v not in (UNKNOWN, NONE) and (
                    isinstance(v, bool) or not isinstance(v, (int, float)) or v <= 0):
                find('adapter', mid, f'Time must be seconds above 0, "{UNKNOWN}" or "{NONE}" (got {json.dumps(v)})')
            elif f == 'laterCheck':
                if not isinstance(v, str):
                    find('adapter', mid, 'Later check must be a moment ID, "unknown" or "none"')
                elif v not in (UNKNOWN, NONE):
                    if v not in known:
                        find('later-check', mid, f'the later check {v} is not a moment of the project (removed or '
                                                 'renamed?)')
                    elif v not in _after(edges, mid):
                        find('later-check', mid, f'the later check {v} does not come after this moment in the flow')
        return kind

    for mid in dict.fromkeys(ids):
        e = entries.get(mid)
        if e is None:
            find('coverage', mid, 'no purpose entry yet')
            rows.append({'id': mid, 'entry': None, 'kind': None})
        else:
            rows.append({'id': mid, 'entry': e, 'kind': check_entry(e)})
    for mid in sorted(i for i in entries if i not in known):
        find('drift', mid, 'this entry has no moment of that ID any more (removed or renamed?)')
        rows.append({'id': mid, 'entry': entries[mid], 'kind': check_entry(entries[mid]), 'drift': True})

    pos = {r['id']: n for n, r in enumerate(rows)}
    kinds = ('adapter', 'drift', 'later-check', 'empty', 'coverage')
    findings.sort(key=lambda f: (pos.get(f['id'], -1), kinds.index(f['kind']), f['text']))
    return rows, findings


def summary(data, rows, findings):
    entries = [r for r in rows if r['entry'] is not None]
    unknown = sum(1 for r in entries for f in FIELDS if r['entry'].get(f) == UNKNOWN)
    by = {k: sum(1 for f in findings if f['kind'] == k) for k in ('adapter', 'drift', 'later-check', 'empty',
                                                                   'coverage')}
    moments = len(dict.fromkeys(data['ids']))
    return {'moments': moments, 'covered': sum(1 for r in entries if not r.get('drift')), 'unknown': unknown, **by}


def digest(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(',', ':')).encode()).hexdigest()[:12]


def _cell(entry, f):
    """(text, state) of one field: state is ok, unknown, none, empty or blank (not needed)."""
    if entry is None:
        return '', 'blank'
    v = entry.get(f)
    if _blank(v):
        return '', 'empty' if f in REQUIRED.get(entry.get('kind', 'moment'), FIELDS) else 'blank'
    if v == UNKNOWN:
        return UNKNOWN, 'unknown'
    if v == NONE:
        return NONE, 'none'
    if f == 'time' and isinstance(v, (int, float)) and not isinstance(v, bool):
        return f'{v:g} s', 'ok'
    return str(v), 'ok'


def _n(count, word):
    return f'{count} {word}' + ('' if count == 1 else 's')


def _counts_line(s):
    return (f"{_n(s['moments'], 'moment')}, {s['covered']} with a purpose entry, {_n(s['unknown'], 'field')} marked "
            f"unknown. Findings: {s['drift']} drift, {s['later-check']} later check, {s['empty']} empty, "
            f"{s['adapter']} adapter, {s['coverage']} without an entry (advisory).")


def render_md(data, rows, findings):
    s = summary(data, rows, findings)
    out = ['# Purpose map', '', f'Input {digest(data)}. {_counts_line(s)}', '']
    if not rows:
        out += ['The adapter listed no moments and no entries: there is nothing to map yet.', '']
        return '\n'.join(out)
    esc = lambda t: t.replace('\\', '\\\\').replace('|', '\\|').replace('\n', ' ')   # noqa: E731
    head = ['Moment', 'Kind'] + [LABELS[f] for f in FIELDS]
    out += ['| ' + ' | '.join(head) + ' |', '|' + '---|' * len(head)]
    for r in rows:
        mid = esc(r['id']) + (' (drift)' if r.get('drift') else '')
        cells = []
        for f in FIELDS:
            text, state = _cell(r['entry'], f)
            cells.append({'empty': '**empty**', 'unknown': '_unknown_'}.get(state, esc(text)))
        kind = r['kind'] or 'no entry'
        out.append('| ' + ' | '.join([mid, kind] + cells) + ' |')
    out += ['', '## Findings', '']
    out += [f"- {f['kind']}: `{esc(f['id'])}`: {esc(f['text'])}" for f in findings] or ['None.']
    return '\n'.join(out) + '\n'


CSS = """
:root{--bg:#fbfbfa;--fg:#1d1d1b;--muted:#6b6b66;--line:#e2e1dc;--head:#f1f0ec;--warn:#9a3412;--warn-bg:#fdeee6;
--unk:#5b4b8a;--unk-bg:#efecf8;--ok:#1f6f43;--drift-bg:#fff4d6;color-scheme:light dark}
@media (prefers-color-scheme:dark){:root:not([data-theme="light"]){--bg:#171716;--fg:#ecebe6;--muted:#a19f97;
--line:#34332f;--head:#22211f;--warn:#fdba8c;--warn-bg:#3a2218;--unk:#c9bdf3;--unk-bg:#2a2540;--ok:#8fd6ad;
--drift-bg:#3a3014}}
:root[data-theme="dark"]{--bg:#171716;--fg:#ecebe6;--muted:#a19f97;--line:#34332f;--head:#22211f;--warn:#fdba8c;
--warn-bg:#3a2218;--unk:#c9bdf3;--unk-bg:#2a2540;--ok:#8fd6ad;--drift-bg:#3a3014}
*{box-sizing:border-box}body{margin:0;padding:24px 16px;background:var(--bg);color:var(--fg);
font:14px/1.45 system-ui,-apple-system,"Segoe UI",sans-serif}main{max-width:1280px;margin:0 auto}
h1{font-size:20px;margin:0 0 4px}h2{font-size:16px;margin:28px 0 8px}p{margin:4px 0;color:var(--muted)}
.wrap{overflow-x:auto;border:1px solid var(--line);border-radius:8px;margin-top:16px}
table{border-collapse:collapse;width:100%;min-width:960px}th,td{text-align:left;vertical-align:top;padding:8px 10px;
border-bottom:1px solid var(--line)}th{background:var(--head);font-weight:600;font-size:12px;white-space:nowrap}
tr:last-child td{border-bottom:0}td.id{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:13px;
white-space:nowrap}tr.drift td{background:var(--drift-bg)}tr.none td.id~td{color:var(--muted)}
.chip{display:inline-block;padding:0 6px;border-radius:4px;font-size:12px;white-space:nowrap}
.empty{color:var(--warn);background:var(--warn-bg)}.unknown{color:var(--unk);background:var(--unk-bg)}
.kind{color:var(--muted);font-size:12px}ul{padding-left:20px;margin:4px 0}li{margin:3px 0}
li .k{font-weight:600}li.coverage{color:var(--muted)}code{font-family:ui-monospace,Menlo,monospace;font-size:13px}
"""


def render_html(data, rows, findings):
    e = html.escape
    s = summary(data, rows, findings)
    out = ['<!doctype html><html lang="en"><head><meta charset="utf-8">',
           '<meta name="viewport" content="width=device-width, initial-scale=1">',
           '<title>Purpose map</title><style>' + CSS.strip() + '</style></head><body><main>',
           '<h1>Purpose map</h1>', f'<p>Input <code>{digest(data)}</code>. {e(_counts_line(s))}</p>']
    if not rows:
        out.append('<p>The adapter listed no moments and no entries: there is nothing to map yet.</p>')
    else:
        out.append('<div class="wrap"><table><thead><tr><th>Moment</th><th>Kind</th>'
                   + ''.join(f'<th>{e(LABELS[f])}</th>' for f in FIELDS) + '</tr></thead><tbody>')
        for r in rows:
            cls = 'drift' if r.get('drift') else ('none' if r['entry'] is None else '')
            mid = e(r['id']) + (' <span class="chip empty">drift</span>' if r.get('drift') else '')
            cells = []
            for f in FIELDS:
                text, state = _cell(r['entry'], f)
                cells.append({'empty': '<span class="chip empty">empty</span>',
                              'unknown': '<span class="chip unknown">unknown</span>'}.get(state, e(text)))
            kind = e(r['kind']) if r['kind'] else 'no entry'
            out.append(f'<tr class="{cls}"><td class="id">{mid}</td><td class="kind">{kind}</td>'
                       + ''.join(f'<td>{c}</td>' for c in cells) + '</tr>')
        out.append('</tbody></table></div>')
        out.append('<h2>Findings</h2>')
        if findings:
            out.append('<ul>' + ''.join(
                f'<li class="{e(f["kind"])}"><span class="k">{e(f["kind"])}</span> <code>{e(f["id"])}</code>: '
                f'{e(f["text"])}</li>' for f in findings) + '</ul>')
        else:
            out.append('<p>None.</p>')
    out.append('</main></body></html>')
    return '\n'.join(out) + '\n'


def write_whole(path, text):
    """Write text to path whole or not at all; an unchanged file is left as it is (a rerun rewrites nothing)."""
    data = text.encode('utf-8')
    try:
        with open(path, 'rb') as f:
            if f.read() == data:
                return False
    except FileNotFoundError:
        pass
    d = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(prefix='.purpose-map-', dir=d)
    try:
        with os.fdopen(fd, 'wb') as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise
    return True


def main(argv=None):
    p = argparse.ArgumentParser(prog='purpose_map.py', description=__doc__.split('\n\n')[0])
    sub = p.add_subparsers(dest='cmd', required=True)
    r = sub.add_parser('report')
    r.add_argument('input')
    r.add_argument('--format', choices=('html', 'md'), default='html')
    r.add_argument('--out')
    r.add_argument('--strict', action='store_true')
    c = sub.add_parser('check')
    c.add_argument('input')
    c.add_argument('--strict', action='store_true')
    a = p.parse_args(argv)
    try:
        if a.input == '-':
            text = sys.stdin.read()
        else:
            with open(a.input, encoding='utf-8') as f:
                text = f.read()
        data = load(text)
    except (OSError, UnicodeDecodeError) as e:
        print(f'purpose_map: cannot read {a.input}: {e}', file=sys.stderr)
        return 2
    except Refused as e:
        print(f'purpose_map: refused: {e}', file=sys.stderr)
        return 2
    rows, findings = analyse(data)
    if a.cmd == 'check':
        for f in findings:
            print(f"{f['kind']}: {f['id']}: {f['text']}")
    else:
        text = (render_html if a.format == 'html' else render_md)(data, rows, findings)
        if a.out:
            write_whole(a.out, text)
        else:
            sys.stdout.write(text)
    return 1 if a.strict and any(f['kind'] in STRICT for f in findings) else 0


if __name__ == '__main__':
    sys.exit(main())
