"""agent_guards.issuedup: is a new issue close to one the repository already has? For rule-guard's issueDuplicates
(#1769). Plain code, no model: the words of the two titles, the file names and the #N both name.

The numbers below were tuned on this fork's own list (the pull request of #1769 S3 has the count): a title's words are
weighed by how rare they are in the list, and an open issue matches from 0.45, a closed one only from 0.6 (a closed one
is worth showing for the same thing, not for a related one).

The list comes from one GraphQL call (SECONDS at most) and is kept for KEEP seconds in ~/.cache/agent-guards/issues,
one file per repository, for this user only. A file holds numbers, states, titles, file names and the #N named, never a
body. After rule-guard let a new issue through (made), no list read before SETTLE seconds later is used again, so the
next check sees that issue. Everything that goes wrong here gives None: the issue is not compared.
"""
import collections, datetime, hashlib, json, math, os, re, subprocess, time

from agent_guards import config

TOOL_MATCHER = r'^mcp__.+__create_issue$'   # T3's own tool (apps/server/src/mcp/toolkits/issues)
TOOL_KEYS = {'projectId', 'scope', 'title', 'body', 'labels', 'assignees'}   # its input; another server's has others
CACHE_DIR = '~/.cache/agent-guards/issues'
VERSION = 1
SECONDS, KEEP, SETTLE = 4, 180, 60
DAYS, WINDOWS = 30, 10
SHOWN = 5
OPEN, CLOSED = 0.45, 0.6       # the score from which an open and a closed issue match
PATH, REF, RARE = 0.15, 0.05, 5   # for each of two shared file names, for a shared #N; only those RARE issues name
FILLER = set('''a an and or of the to in on for with from by at is are be it its as not no but when while that this than
    then into after before during via per so if up out off over under only also still too can must should may will do
    does did has have had was were they them their there one two three every each all any some more most other own same
    new old how what why which where who non yet now again never always just without instead follow followup followups
    ups minor minors leftover leftovers lens lenses review reviews reviewed reviewing round rounds found owner question
    decision step flaky test tests fail fails failed failing fix add make use uses used item items need needs
    kit'''.split())
FILE = re.compile(r'(?<![\w.@+-])[\w@+-][\w.@+-]*\.(?:[cm]?[jt]sx?|py|sh|ps1|bat|md|txt|json|ya?ml|toml|ini|cfg|conf|lock|'
                  r'css|html|vue|svelte|sql|xml|plist|gradle|service|timer|c|h|cc|cpp|cs|go|java|kt|php|rb|rs|swift)'
                  r'(?![\w-])', re.I)
SAID = re.compile(r'not a duplicate of\b([^:\n]*):[ \t]*(?!<reason>)\S[^\n]*', re.I)   # also in printf's text: no ^


def words(title):
    """The words of a title that say what it is about, without their endings."""
    return {re.sub(r'(?<=\w{4})(?:ing|ers|es|ed|s)$', '', w) for w in re.findall(r'[^\W_]+', title.lower())
            if len(w) > 1 and w not in FILLER and not w.isdigit()}


def named(repo, text):
    """(file names, issue and pull request numbers of `repo`) the text names."""
    own = re.escape(repo)
    refs = re.findall(rf'(?:(?<![\w/&])|(?<![\w./-]){own})#(\d{{1,9}})\b|'
                      rf'github\.com/{own}/(?:issues|pull)/(\d{{1,9}})\b', text, re.I)
    return sorted({f.lower() for f in FILE.findall(text)}), sorted({int(a or b) for a, b in refs})


def matches(repo, title, body, issues):
    """The issues close to a new one, the closest first, at most SHOWN."""
    mine, (files, refs) = words(title), named(repo, f'{title}\n{body}')
    theirs = [words(i['title']) for i in issues]
    count = collections.Counter(w for ws in theirs for w in ws)
    often = collections.Counter(x for i in issues for x in i['files'] + i['refs'])
    out = []

    def weight(ws):   # a rare word says more; + 50: in a short list every word is rare
        return sum(math.log((len(issues) + 50) / (count[w] + 1)) for w in ws)
    for issue, ws in zip(issues, theirs):
        shared = [f for f in files if f in issue['files'] and often[f] <= RARE]
        both = issue['number'] in refs or any(r in issue['refs'] and often[r] <= RARE for r in refs)
        score = 0
        if len(mine & ws) >= (2 if shared or both else 3):
            score = 2 * weight(mine & ws) / (weight(mine) + weight(ws)) + PATH * min(len(shared), 2) + REF * both
        if title.split() and title.lower().split() == issue['title'].lower().split():
            score = 2
        if score >= (OPEN if issue['state'] == 'open' else CLOSED):
            out.append((-score, -issue['number'], issue))
    return [issue for _s, _n, issue in sorted(out, key=lambda m: m[:2])[:SHOWN]]


def refusal(repo, title, body, issues):
    """Why this new issue must not be made yet, or None."""
    told = {int(n) for line in SAID.findall(body) for n in re.findall(r'\d{1,9}', line)}
    close = matches(repo, title, SAID.sub('', body), issues)
    if all(i['number'] in told for i in close):
        return None
    return (f'{repo} already has {"an issue" if len(close) == 1 else "issues"} close to this one '
            '(ruleGuard.issueDuplicates):\n'
            + ''.join(f'  #{i["number"]} {i["state"]}: {i["title"]}\n' for i in close)
            + f'Read {"it" if len(close) == 1 else "them"} first (`gh issue view N -R {repo} --json '
              'title,body,comments`). When this belongs to one of them, make no new issue: add it there, as a comment or as a step in its '
              '`<!-- issue-state -->` block. A small leftover of a review is a step of the issue it came from. When it '
              'is a different thing, do the same again with this line in the body:\n'
              f'Not a duplicate of {", ".join("#%d" % i["number"] for i in close)}: <reason>')


def _file(repo, end):
    return os.path.join(config.expand(CACHE_DIR), hashlib.sha256(repo.lower().encode()).hexdigest()[:32] + end)


def made(repo):
    """Note that a new issue of `repo` is being made: a list read before it, or just after, misses it."""
    try:
        os.makedirs(config.expand(CACHE_DIR), mode=0o700, exist_ok=True)
        with open(_file(repo, '.made'), 'w'):
            pass
        os.utime(_file(repo, '.made'))
    except OSError:
        pass


def _checked(issues):
    """The issues of a cache file, only when each is as fetch() makes it."""
    if not isinstance(issues, list):
        raise ValueError('not a list')
    for i in issues:
        if not (type(i['number']) is int and i['state'] in ('open', 'closed') and isinstance(i['title'], str)
                and isinstance(i['files'], list) and isinstance(i['refs'], list)
                and all(isinstance(f, str) for f in i['files']) and all(type(r) is int for r in i['refs'])):
            raise ValueError('not an issue')
    return issues


def cached(repo):
    """The kept list of `repo`, or None: none, too old, of another version or repository, broken, or read before a
    new issue could be in it."""
    try:
        with open(_file(repo, '.json'), encoding='utf-8') as f:
            kept = json.load(f)
        if kept['version'] != VERSION or kept['repo'] != repo.lower() or not 0 <= time.time() - kept['at'] < KEEP:
            return None
        try:
            if kept['at'] < os.stat(_file(repo, '.made')).st_mtime + SETTLE:
                return None
        except FileNotFoundError:
            pass
        return _checked(kept['issues'])
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        return None


def keep(repo, at, issues):
    """Write the list whole (a temporary file, then a rename): two agents at once each leave a full one."""
    path = _file(repo, '.json')
    tmp = f'{path}.{os.getpid()}'
    try:
        os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
        with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), 'w', encoding='utf-8') as f:
            json.dump({'version': VERSION, 'repo': repo.lower(), 'at': at, 'issues': issues}, f)
        os.replace(tmp, path)
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass


def query(now):
    """One query: the 100 newest and the 100 oldest open issues, the 100 closed ones changed last, and 100 closed ones
    from the start of each of WINDOWS parts of the last DAYS days (a page holds 100, and the next page of a list would
    be another call)."""
    def part(name, states, field, direction, since=''):
        return (f'{name}:issues(first:100,states:{states},{since}orderBy:{{field:{field},direction:{direction}}})'
                '{nodes{...i}}')
    parts = [part('a', 'OPEN', 'CREATED_AT', 'DESC'), part('b', 'OPEN', 'CREATED_AT', 'ASC'),
             part('c', 'CLOSED', 'UPDATED_AT', 'DESC')]
    for k in range(WINDOWS):
        start = now - datetime.timedelta(days=DAYS * (WINDOWS - k) / WINDOWS)
        parts.append(part(f'w{k}', 'CLOSED', 'UPDATED_AT', 'ASC', f'filterBy:{{since:"{start:%Y-%m-%dT%H:%M:%SZ}"}},'))
    return ('query($owner:String!,$name:String!){repository(owner:$owner,name:$name){' + ' '.join(parts)
            + '}} fragment i on Issue{number title state closedAt body}')


def fetch(repo, seconds):
    """The open issues of `repo` and those closed in the last DAYS days, or None when gh cannot tell in time."""
    if seconds <= 0:
        return None
    now = datetime.datetime.now(datetime.timezone.utc)
    oldest = f'{now - datetime.timedelta(days=DAYS):%Y-%m-%dT%H:%M:%SZ}'
    owner, name = repo.split('/')
    try:
        p = subprocess.run(['gh', 'api', 'graphql', '--hostname', 'github.com', '-f', f'owner={owner}', '-f',
                            f'name={name}', '-f', f'query={query(now)}'], stdin=subprocess.DEVNULL, capture_output=True,
                           timeout=seconds, env=dict(os.environ, GH_PROMPT_DISABLED='1', GH_NO_UPDATE_NOTIFIER='1'))
        if p.returncode:
            return None
        out = {}
        for part in json.loads(p.stdout)['data']['repository'].values():
            for i in part['nodes']:
                if i is not None and (i['state'] == 'OPEN' or (i['closedAt'] or '') >= oldest):   # both may be null
                    files, refs = named(repo, f'{i["title"]}\n{i["body"]}')
                    title = ' '.join(''.join(c if c.isprintable() else ' ' for c in i['title']).split())
                    out[i['number']] = {'number': i['number'], 'state': i['state'].lower(), 'title': title,
                                        'files': files, 'refs': refs}
        return list(out.values())
    except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.SubprocessError):
        return None


def recent(repo, seconds):
    """The issues to compare a new one with, from the cache or from GitHub, or None."""
    issues = cached(repo)
    if issues is None:
        at = time.time()   # before the call: an issue made while it runs may be missing
        issues = fetch(repo, seconds)
        if issues is not None:
            keep(repo, at, issues)
    return issues
