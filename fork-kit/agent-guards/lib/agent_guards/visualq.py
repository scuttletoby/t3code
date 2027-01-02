"""agent_guards.visualq: a question about something a person has to look at comes with its pictures, in the issue and in
each reply that links it (#3435). For issues-named-guard.

An issue says it is one by its label LABEL, never by words in its text; it waits for the owner while it is open and also
has WAITING. What GitHub says of a linked issue is kept for KEEP seconds in ~/.cache/agent-guards/visual, one file per
repository, for this user only: a file holds numbers, times and yes or no. An answer that is not known is never kept,
and a file that is missing, broken or of another version is an empty one. One GitHub call at most per hook run.
"""
import hashlib, json, os, re, subprocess, time

from agent_guards import config

LABEL = 'question:visual'
WAITING = 'status:needs-owner-decision'
CACHE_DIR = '~/.cache/agent-guards/visual'
VERSION = 1
SECONDS, KEEP = 6, 180
TAIL_BYTES = 8 << 20   # the transcript's end read at Stop
FENCE = re.compile(r'^[ \t]*(```+|~~~+)[^\n]*\n.*?(?:^[ \t]*\1[`~]*[ \t]*$|\Z)', re.M | re.S)
HIDDEN = re.compile(r'<!--.*?(?:-->|\Z)|(?<!`)(`+)(?!`)[^\n]*?(?<!`)\1(?!`)', re.S)   # a comment, code in a line
IMAGE = r'!\[(?:[^\[\]]|\[[^\[\]]*\])*\]\(\s*<?'   # a Markdown image up to its target
LINK = re.compile(r'github\.com/([\w.-]+/[\w.-]+)/issues/(\d{1,9})(?!\d)', re.I)
SHOW_TOOL, SEND_TOOL = re.compile(r'^mcp__.+__html_render$'), re.compile(r'^mcp__.+__send_to_user$')
DARK = 'Dark pictures first (#3373).'
LACKING = (f'the label {LABEL} marks a question about how something looks, and %s has no picture. Put the pictures in '
           'the issue\'s body itself, uploaded, so GitHub shows them: `![what it shows](https://..)`. A line that says '
           f'the pictures are in a chat does not count. {DARK}')


def plain(text):
    """The text without what nobody sees as a picture or a link: code and HTML comments."""
    return HIDDEN.sub(' ', FENCE.sub('\n', text))


def picture_in_issue(body):
    """Whether GitHub shows a picture in this body: a file on someone's disk is none."""
    return re.search(IMAGE + r'https?://|<img\s[^>]*\bsrc\s*=\s*["\']?https?://', plain(body), re.I) is not None


def picture_in_reply(text):
    return re.search(IMAGE + r'[^\s<>)]', plain(text)) is not None


def labelled(names):
    return any(isinstance(n, str) and n.strip().lower() == LABEL for n in names)


def ask(issues, fields):
    """{(repo, number): GitHub's answer} of a set of issues, in one call; None for each that it did not give."""
    out, repos = dict.fromkeys(issues), {}
    for repo, number in sorted(issues):
        repos.setdefault(repo, []).append(number)
    parts = []
    for i, (repo, numbers) in enumerate(repos.items()):
        owner, name = repo.split('/')
        parts.append(f'r{i}:repository(owner:{json.dumps(owner)},name:{json.dumps(name)}){{' + ' '.join(
            f'i{n}:issueOrPullRequest(number:{n}){{__typename ...on Issue{{{fields}}}}}' for n in numbers) + '}')
    try:
        p = subprocess.run(['gh', 'api', 'graphql', '--hostname', 'github.com', '-f', f'query=query{{{" ".join(parts)}}}'],
                           stdin=subprocess.DEVNULL, capture_output=True, timeout=SECONDS,
                           env=dict(os.environ, GH_PROMPT_DISABLED='1', GH_NO_UPDATE_NOTIFIER='1'))
        data = json.loads(p.stdout)['data']   # gh fails when one of them is not there, and still gives the others
        for i, (repo, numbers) in enumerate(repos.items()):
            for n in numbers:
                found = (data.get(f'r{i}') or {}).get(f'i{n}')
                out[repo, n] = found if isinstance(found, dict) else None
    except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.SubprocessError):
        pass
    return out


def pictures(issues):
    """{(repo, number): whether its body has a picture, None: not known}."""
    return {key: picture_in_issue(got['body']) if got and isinstance(got.get('body'), str) else None
            for key, got in ask(issues, 'body').items()}


def _waits(got):
    """Whether an answer of ask() is an open visual question for the owner; None: not known."""
    if not got or got.get('__typename') not in ('Issue', 'PullRequest'):
        return None
    if got['__typename'] == 'PullRequest':
        return False
    try:
        names = {n['name'].lower() for n in got['labels']['nodes']}
        return got['state'] == 'OPEN' and {LABEL, WAITING} <= names
    except (KeyError, TypeError, AttributeError):
        return None


def _file(repo):
    return os.path.join(config.expand(CACHE_DIR), hashlib.sha256(repo.lower().encode()).hexdigest()[:32] + '.json')


def _kept(repo):
    """{number as text: [when, yes or no]} of the kept answers of `repo` that are still good."""
    try:
        with open(_file(repo), encoding='utf-8') as f:
            kept = json.load(f)
        if kept['version'] != VERSION or kept['repo'] != repo:
            return {}
        return {n: [at, yes] for n, (at, yes) in kept['issues'].items()
                if type(yes) is bool and 0 <= time.time() - at < KEEP}
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return {}


def _keep(repo, issues):
    """Write the answers whole (a temporary file, then a rename): of two agents at once the last one's stay."""
    path = _file(repo)
    tmp = f'{path}.{os.getpid()}'
    try:
        os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
        with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), 'w', encoding='utf-8') as f:
            json.dump({'version': VERSION, 'repo': repo, 'issues': {**_kept(repo), **issues}}, f)
        os.replace(tmp, path)
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass


def forget(repo):
    """Drop the kept answers of `repo` (None: of none): one of its issues is getting the label now."""
    try:
        if repo:
            os.unlink(_file(repo.lower()))
    except OSError:
        pass


def waiting(issues):
    """{(repo, number): whether it is an open visual question for the owner, None: not known}."""
    kept = {repo: _kept(repo) for repo in {r for r, _n in issues}}
    out = {(r, n): kept[r][str(n)][1] for r, n in issues if str(n) in kept[r]}
    at = time.time()
    new = {key: _waits(got) for key, got in ask(issues - set(out), 'state labels(first:100){nodes{name}}').items()} \
        if issues - set(out) else {}
    for repo in {r for r, _n in new}:
        known = {str(n): [at, yes] for (r, n), yes in new.items() if r == repo and yes is not None}
        if known:
            _keep(repo, known)
    return {**out, **new}


def shown(path):
    """Whether the turn the transcript ends with showed a picture through a tool: html_render that went through, or a
    picture in a message sent with send_to_user. Raises OSError."""
    with open(path, 'rb') as f:
        f.seek(0, os.SEEK_END)
        size = f.tell()
        f.seek(max(0, size - TAIL_BYTES))
        lines = f.read().split(b'\n')[1 if size > TAIL_BYTES else 0:]
    failed = set()
    for line in reversed(lines):
        try:
            entry = json.loads(line)
            content = entry['message']['content']
        except (ValueError, KeyError, TypeError, RecursionError):
            continue
        if entry.get('isSidechain'):
            continue
        blocks = [b for b in content if isinstance(b, dict)] if isinstance(content, list) else []
        if entry.get('type') == 'user':
            results = [b for b in blocks if b.get('type') == 'tool_result']
            failed |= {b.get('tool_use_id') for b in results if b.get('is_error') is True}
            if not results and not entry.get('isMeta') and not entry.get('isCompactSummary'):
                return False   # the message this turn answers
        for b in blocks if entry.get('type') == 'assistant' else []:
            if b.get('type') != 'tool_use' or b.get('id') in failed or not isinstance(b.get('name'), str):
                continue
            sent = b['input'].get('message') if isinstance(b.get('input'), dict) else None
            if SHOW_TOOL.match(b['name']) or (SEND_TOOL.match(b['name']) and isinstance(sent, str)
                                              and picture_in_reply(sent)):
                return True
    return False


def at_stop(event, repos):
    """(why this turn's reply goes back, or None; what could not be checked, or None). A reply is sent back once: the
    stop after that (stop_hook_active) is not looked at."""
    reply = event.get('last_assistant_message')
    if event.get('stop_hook_active') or not isinstance(reply, str) or picture_in_reply(reply):
        return None, None
    mine = {r.lower() for r in repos}
    linked = {(r.lower(), int(n)) for r, n in LINK.findall(plain(reply)) if r.lower() in mine}
    if not linked:
        return None, None
    found = waiting(linked)
    visual = sorted(key for key, yes in found.items() if yes)
    unknown = sorted(key for key, yes in found.items() if yes is None)
    note = f'GitHub gave no answer about {", ".join(f"{r}#{n}" for r, n in unknown)}' if unknown else None
    if not visual:
        return None, note
    try:
        if shown(event.get('transcript_path') or ''):
            return None, note
    except (OSError, TypeError) as e:
        return None, f'the transcript cannot be read ({type(e).__name__})'
    return (f'your reply links {", ".join(f"{r}#{n}" for r, n in visual)}, a question about how something looks that '
            f'waits for the owner ({LABEL}), and shows no picture. Write the whole reply again with the pictures in it: '
            '`![what it shows](/absolute/path.png)`, or show them with html_render first. The person must be able to '
            f'answer from this reply alone; a link to the pictures does not count. {DARK} The next reply goes through '
            'either way: when there is no picture to show, say so in it.'), None
