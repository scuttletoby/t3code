"""toolfit: the project tool-fit report (#859). Agents are only as good as their feedback loops; this report lists every
way agents will see and measure their results, rates each with evidence, records which existing tools were checked,
and proposes custom tools with cost and benefit, so the owner decides only what needs a decision.

  check   REPORT   refuse a report that breaks the format (exit 1, one line per problem); nothing on stdout when it holds
  render  REPORT   the owner's short read, as Markdown (checks first; a refused report renders nothing)
  issues  REPORT   one JSON line {"id", "title", "body"} per approved proposal that has no issue yet, to file by hand

The format (version 1) is in README.md next to this file; SKILL.md is how an agent writes one. Python standard library
only, no network. Exit 2: the report cannot be read or is not JSON.
"""
import argparse, json, re, sys

VERSION = 1
LOOPS = ('build', 'test', 'run', 'see', 'measure', 'reach')
LOOP_WHAT = {'build': 'build it', 'test': 'run the tests', 'run': 'run the product', 'see': 'see what it shows',
             'measure': 'measure speed and quality', 'reach': 'reach real users or data'}
RATINGS = ('missing', 'manual', 'slow', 'good')
TRIGGERS = ('kickoff', 'stuck')
CHECKED_KINDS = ('mcp', 'cli', 'harness', 'upstream', 'other')
VERDICTS = ('fits', 'partly', 'no')
PROPOSAL_KINDS = ('bridge', 'bot', 'probe', 'visual-diff', 'replay', 'other')
SIZES = ('small', 'medium', 'big')
DECIDERS = ('owner', 'agent')

TOP_KEYS = ('version', 'project', 'date', 'trigger', 'stuck', 'loops', 'checked', 'proposals')
LOOP_KEYS = ('loop', 'how', 'rating', 'evidence')
CHECKED_KEYS = ('name', 'kind', 'where', 'loops', 'verdict', 'note')
PROPOSAL_KEYS = ('id', 'title', 'kind', 'loops', 'considered', 'cost', 'benefit', 'decision', 'approved', 'issue')
COST_KEYS = ('size', 'note')

DATE = re.compile(r'^\d{4}-\d{2}-\d{2}$')
PROJECT = re.compile(r'^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$')
ID = re.compile(r'^[a-z0-9][a-z0-9-]{0,39}$')
TEXT_MAX = 600


def _text(problems, where, value, required=True, limit=TEXT_MAX):
    if value is None and not required:
        return
    if not isinstance(value, str) or not value.strip():
        problems.append(f'{where} must be text that says something')
    elif len(value) > limit:
        problems.append(f'{where} is longer than {limit} characters: keep the report short, link the rest')


def _keys(problems, where, raw, allowed, required):
    if not isinstance(raw, dict):
        problems.append(f'{where} must be an object')
        return False
    problems += [f'{where}: {k} is not a key here ({", ".join(allowed)})' for k in raw if k not in allowed]
    problems += [f'{where}: {k} is missing' for k in required if k not in raw]
    return True


def _one_of(problems, where, value, allowed):
    if value not in allowed:
        problems.append(f'{where} must be one of {", ".join(allowed)} (got {json.dumps(value)})')


def _loop_list(problems, where, value):
    if not isinstance(value, list) or not value:
        problems.append(f'{where} must name at least one loop ({", ".join(LOOPS)})')
        return []
    bad = [v for v in value if v not in LOOPS]
    if bad:
        problems.append(f'{where}: {", ".join(map(json.dumps, bad))} is not a loop ({", ".join(LOOPS)})')
    if len(set(map(json.dumps, value))) != len(value):
        problems.append(f'{where} names a loop twice')
    return [v for v in value if v in LOOPS]


def best_ratings(report):
    """loop -> its best rating over the report's entries (a loop with two ways in is as good as the better one)."""
    best = {}
    for entry in report.get('loops') or ():
        if isinstance(entry, dict) and entry.get('loop') in LOOPS and entry.get('rating') in RATINGS:
            now = best.get(entry['loop'])
            if now is None or RATINGS.index(entry['rating']) > RATINGS.index(now):
                best[entry['loop']] = entry['rating']
    return best


def check(report):
    """Every problem with a report, as lines; [] when it holds."""
    problems = []
    if not _keys(problems, 'the report', report, TOP_KEYS, ('version', 'project', 'date', 'trigger', 'loops',
                                                            'checked', 'proposals')):
        return problems
    if report.get('version') != VERSION or isinstance(report.get('version'), bool):
        problems.append(f'version must be {VERSION}')
    if not isinstance(report.get('project'), str) or not PROJECT.match(report['project']):
        problems.append('project must be the repository, owner/name')
    if not isinstance(report.get('date'), str) or not DATE.match(report['date']):
        problems.append('date must be the day the report was written, YYYY-MM-DD')
    _one_of(problems, 'trigger', report.get('trigger'), TRIGGERS)
    if report.get('trigger') == 'stuck':
        _text(problems, 'stuck (the signal that started this run)', report.get('stuck'))
    elif 'stuck' in report:
        problems.append('stuck is only for a report whose trigger is stuck')

    loops = report.get('loops')
    if not isinstance(loops, list):
        problems.append('loops must be a list')
        loops = []
    for i, entry in enumerate(loops):
        where = f'loops[{i}]'
        if not _keys(problems, where, entry, LOOP_KEYS, ('loop', 'rating', 'evidence')):
            continue
        _one_of(problems, f'{where}.loop', entry.get('loop'), LOOPS)
        where = f'loops[{i}] ({entry.get("loop")})'
        _one_of(problems, f'{where}.rating', entry.get('rating'), RATINGS)
        _text(problems, f'{where}.evidence', entry.get('evidence'))
        if entry.get('rating') == 'missing':
            _text(problems, f'{where}.how', entry.get('how'), required=False)
        else:
            _text(problems, f'{where}.how (the way agents do it today)', entry.get('how'))
    named = {e.get('loop') for e in loops if isinstance(e, dict) and isinstance(e.get('loop'), str)}
    problems += [f'loops has no entry for {loop} ({LOOP_WHAT[loop]}): rate every loop, missing included'
                 for loop in LOOPS if loop not in named]
    best = best_ratings(report)

    checked = report.get('checked')
    if not isinstance(checked, list):
        problems.append('checked must be a list')
        checked = []
    names = {}
    for i, entry in enumerate(checked):
        where = f'checked[{i}]'
        if not _keys(problems, where, entry, CHECKED_KEYS, ('name', 'kind', 'loops', 'verdict', 'note')):
            continue
        _text(problems, f'{where}.name', entry.get('name'), limit=80)
        name = entry.get('name')
        if isinstance(name, str):
            where = f'checked[{i}] ({name})'
            if name in names:
                problems.append(f'{where}: the name is checked twice')
            names[name] = entry
        _one_of(problems, f'{where}.kind', entry.get('kind'), CHECKED_KINDS)
        _text(problems, f'{where}.where', entry.get('where'), required=False)
        _loop_list(problems, f'{where}.loops', entry.get('loops'))
        _one_of(problems, f'{where}.verdict', entry.get('verdict'), VERDICTS)
        _text(problems, f'{where}.note', entry.get('note'))

    proposals = report.get('proposals')
    if not isinstance(proposals, list):
        problems.append('proposals must be a list')
        proposals = []
    ids, titles = set(), {}
    for i, p in enumerate(proposals):
        where = f'proposals[{i}]'
        if not _keys(problems, where, p, PROPOSAL_KEYS, ('id', 'title', 'kind', 'loops', 'considered', 'cost',
                                                         'benefit', 'decision', 'approved', 'issue')):
            continue
        pid = p.get('id')
        if not isinstance(pid, str) or not ID.match(pid):
            problems.append(f'{where}.id must be a short slug (a-z, 0-9, -)')
        else:
            where = f'proposals[{i}] ({pid})'
            if pid in ids:
                problems.append(f'{where}: the id is used twice')
            ids.add(pid)
        _text(problems, f'{where}.title', p.get('title'), limit=100)
        if isinstance(p.get('title'), str) and p['title'].strip():
            key = title_key(p['title'])
            if key in titles:
                problems.append(f'{where}: the title is also {titles[key]}\'s; a tool that comes back on a later run '
                                f'keeps its first proposal (and its approved and issue)')
            else:
                titles[key] = pid if isinstance(pid, str) else where
        _one_of(problems, f'{where}.kind', p.get('kind'), PROPOSAL_KINDS)
        loops_of = _loop_list(problems, f'{where}.loops', p.get('loops'))
        if p.get('approved') is None:   # a decided proposal is a record: its loop may have turned good since
            for loop in loops_of:
                if best.get(loop) == 'good':
                    problems.append(f'{where}: {loop} is already rated good; propose tools only for a loop that is '
                                    f'missing, manual or slow')
        considered = p.get('considered')
        if not isinstance(considered, list) or not considered:
            problems.append(f'{where}.considered must name what was checked first (names from checked)')
        else:
            for name in considered:
                entry = names.get(name) if isinstance(name, str) else None
                if entry is None:
                    problems.append(f'{where}.considered: {json.dumps(name)} is not in checked')
                elif entry.get('verdict') == 'fits':
                    problems.append(f'{where}: {name} was checked and fits; use it, or say in its note why not and '
                                    f'mark it partly')
                elif (loops_of and isinstance(entry.get('loops'), list)
                      and not set(loops_of) & {v for v in entry['loops'] if v in LOOPS}):
                    problems.append(f'{where}.considered: {name} serves none of its loops ({", ".join(loops_of)}); '
                                    f'name a tool checked for the same loop')
        cost = p.get('cost')
        if _keys(problems, f'{where}.cost', cost, COST_KEYS, COST_KEYS):
            _one_of(problems, f'{where}.cost.size', cost.get('size'), SIZES)
            _text(problems, f'{where}.cost.note', cost.get('note'))
        _text(problems, f'{where}.benefit', p.get('benefit'))
        _one_of(problems, f'{where}.decision', p.get('decision'), DECIDERS)
        if p.get('decision') == 'agent' and isinstance(cost, dict) and cost.get('size') in ('medium', 'big'):
            problems.append(f'{where}: a {cost["size"]} tool is the owner\'s decision')
        approved, issue = p.get('approved'), p.get('issue')
        if approved not in (None, True, False):
            problems.append(f'{where}.approved must be null (not decided yet), true or false')
        if issue is not None:
            if isinstance(issue, bool) or not isinstance(issue, int) or issue < 1:
                problems.append(f'{where}.issue must be null or an issue number')
            elif approved is not True:
                problems.append(f'{where}: only an approved proposal is filed as an issue')
    return problems


def title_key(title):
    """A title as compared for sameness: case and spacing do not make a new tool."""
    return ' '.join(title.split()).casefold()


def _cell(text):
    return ' '.join(str(text or '').split()).replace('|', '\\|')


def render(report):
    """The owner's read: each loop's rating, then the decisions waiting on the owner, then the rest."""
    best = best_ratings(report)
    out = [f'# Tool fit: {report["project"]} ({report["date"]})', '']
    if report['trigger'] == 'stuck':
        out += [f'Run again because work got stuck: {_cell(report["stuck"])}', '']
    weak = [loop for loop in LOOPS if best.get(loop) != 'good']
    out += [f'{len(LOOPS) - len(weak)} of {len(LOOPS)} loops are good' +
            (f'; not yet: {", ".join(weak)}.' if weak else '.'), '',
            '| Loop | Rating | How agents do it | Evidence |', '| --- | --- | --- | --- |']
    order = {loop: n for n, loop in enumerate(LOOPS)}
    for entry in sorted(report['loops'], key=lambda e: order[e['loop']]):
        out.append(f'| {entry["loop"]} | {entry["rating"]} | {_cell(entry.get("how")) or "-"} | '
                   f'{_cell(entry["evidence"])} |')
    groups = (('Waiting on the owner', lambda p: p['decision'] == 'owner' and p['approved'] is None),
              ('Approved, not filed yet', lambda p: p['approved'] is True and p['issue'] is None),
              ('Filed', lambda p: p['issue'] is not None),
              ('The agent may build these (small)', lambda p: p['decision'] == 'agent' and p['approved'] is None),
              ('Turned down', lambda p: p['approved'] is False))
    for title, pick in groups:
        rows = [p for p in report['proposals'] if pick(p)]
        if not rows:
            continue
        out += ['', f'## {title}', '']
        for p in rows:
            filed = f' (#{p["issue"]})' if p['issue'] is not None else ''
            out += [f'- **{_cell(p["title"])}**{filed}: {p["kind"]} for {", ".join(p["loops"])}; cost '
                    f'{p["cost"]["size"]} ({_cell(p["cost"]["note"])}); benefit: {_cell(p["benefit"])}. Checked '
                    f'first: {", ".join(p["considered"])}.']
    if not report['proposals']:
        out += ['', 'No new tools proposed.']
    return '\n'.join(out) + '\n'


def issue_drafts(report):
    """{"id", "title", "body"} for each approved proposal not filed yet (nor filed under another id)."""
    by_name = {c['name']: c for c in report['checked']}
    best = best_ratings(report)
    filed = {title_key(p['title']) for p in report['proposals'] if p['issue'] is not None}
    drafts = []
    for p in report['proposals']:
        if p['approved'] is not True or p['issue'] is not None or title_key(p['title']) in filed:
            continue
        filed.add(title_key(p['title']))
        loops = ', '.join(f'{loop} (now {best.get(loop)})' for loop in p['loops'])
        checked = '\n'.join(f'- {name} ({by_name[name]["verdict"]}): {by_name[name]["note"]}' for name in p['considered'])
        body = (f'From the tool-fit report of {report["date"]} ({report["trigger"]}).\n\n'
                f'**What:** {p["title"]} ({p["kind"]}).\n\n**Loops it closes:** {loops}.\n\n'
                f'**Benefit:** {p["benefit"]}\n\n**Cost:** {p["cost"]["size"]}: {p["cost"]["note"]}\n\n'
                f'**Checked first:**\n{checked}\n')
        drafts.append({'id': p['id'], 'title': p['title'], 'body': body})
    return drafts


def load(path):
    try:
        with open(path, encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError) as e:
        raise SystemExit(f'toolfit: {path} could not be read as JSON: {e}') from None


def main(argv=None):
    parser = argparse.ArgumentParser(prog='toolfit', description='The project tool-fit report: check, render, issues.')
    parser.add_argument('command', choices=('check', 'render', 'issues'))
    parser.add_argument('report', help='the report file (JSON, format version 1)')
    args = parser.parse_args(argv)
    try:
        report = load(args.report)
    except SystemExit as e:
        print(e, file=sys.stderr)
        return 2
    problems = check(report)
    if problems:
        print(f'toolfit: {args.report} does not hold ({len(problems)} problem{"s" if len(problems) > 1 else ""}):',
              file=sys.stderr)
        for line in problems:
            print(f'  - {line}', file=sys.stderr)
        return 1
    if args.command == 'render':
        sys.stdout.write(render(report))
    elif args.command == 'issues':
        for draft in issue_drafts(report):
            print(json.dumps(draft, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    sys.exit(main())
