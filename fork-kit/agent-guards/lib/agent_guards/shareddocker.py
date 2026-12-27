"""agent_guards.shareddocker: a command that takes Docker away from every agent on the machine. For rule-guard's
sharedDocker (what it refuses, passes and does not cover is in its docstring). hit() says what a command takes,
others() whether another agent works; refusal() is both. It asks `ps` and `docker image inspect` (reads only) and only
for a command that would be refused, keeps nothing between calls, and is Python 3.9 (macOS's own).
"""
import collections, json, os, re, shutil, subprocess, sys

# one simple command: its program and arguments, the text it reads on stdin, whether xargs runs it, whether it runs on
# another machine
Call = collections.namedtuple('Call', 'name args stdin xargs remote')
SECONDS = 4             # for each ps or docker call
AGENTS = {'claude', 'codex', 'cursor-agent', 'opencode'}   # the programs agents run as
INTERPRETERS = {'node', 'bun', 'deno'}

# Docker Desktop's processes, by name and by path
DESKTOP_NAMES = ('Docker', 'Docker Desktop', 'com.docker.backend', 'com.docker.virtualization', 'com.docker.vmnetd')
DESKTOP_PATHS = DESKTOP_NAMES + tuple(f'/Applications/Docker.app/Contents/MacOS/{p}' for p in (
    'com.docker.backend', 'Docker Desktop.app/Contents/MacOS/Docker Desktop'))
APP = r'app(?:lication)?\s*(?:id\s*)?\(?\s*["\'](?:docker(?: desktop)?(?:\.app)?|com\.docker\.docker)["\']'
QUIT_APP = re.compile(rf'\bquit\s+(?:the\s+)?{APP}|\b{APP}[^"\']{{0,200}}\bquit\b', re.I)
SIGNAL = re.compile(r'-(?:[A-Z]{2,}\d*|\d+)')
GLOBAL_VALUES = {'-H', '--host', '-c', '--context', '--config', '-l', '--log-level', '--tlscacert', '--tlscert',
                 '--tlskey'}
IMAGE_ID = re.compile(r'(?:sha256:)?[0-9a-f]{3,64}')
DOCKER_PLACES = ('/usr/local/bin', '/opt/homebrew/bin', '~/.docker/bin',
                 '/Applications/Docker.app/Contents/Resources/bin')   # a hook's PATH may lack them


def names_desktop(name, args):
    """Whether the arguments of killall, pkill, pgrep or pidof match a process of Docker Desktop."""
    words = [a for a in args if not a.startswith('-')]
    flags = [a for a in args if a.startswith('-') and not SIGNAL.fullmatch(a)]
    short = ''.join(a[1:] for a in flags if not a.startswith('--'))
    case = re.I if 'i' in short or 'I' in short or '--ignore-case' in flags else 0
    exact = name in ('killall', 'pidof') and not set(short) & {'m', 'r'} and '--regexp' not in flags
    full = name in ('pkill', 'pgrep') and ('f' in short or '--full' in flags)
    for w in words:
        if 'docker' not in w.lower():   # `pkill -f .` is not about Docker; the fast path looks for the word too
            continue
        try:
            pattern = re.compile(re.escape(w) if exact else w, case)
        except re.error:
            pattern = re.compile(re.escape(w), case)
        match = pattern.fullmatch if exact or 'x' in short or '--exact' in flags else pattern.search
        if any(match(p) for p in (DESKTOP_PATHS if full else DESKTOP_NAMES)):
            return True
    return False


def docker_words(args):
    """The words after `docker` without its global flags."""
    i = 0
    while i < len(args) and args[i].startswith('-'):
        i += 2 if args[i] in GLOBAL_VALUES else 1
    return args[i:]


def stops_desktop(calls, hid):
    """(the command as text, whether another machine runs it) of the first call that stops Docker Desktop, or None."""
    looked_up = any(c.name in ('pgrep', 'pidof') and names_desktop(c.name, c.args) for c in calls)
    for c in calls:
        if c.name == 'docker':
            words = docker_words(c.args)
            if words[:1] == ['desktop'] and words[1:2] in (['stop'], ['restart']) and '--help' not in words:
                return f'`docker desktop {words[1]}`', c.remote
        elif c.name == 'osascript':
            if QUIT_APP.search('\n'.join([*c.args, c.stdin])):
                return 'this `osascript`', c.remote
        elif c.name == 'launchctl':
            if c.args[:1] and c.args[0] in ('bootout', 'kill', 'remove', 'stop', 'unload') and any(
                    'com.docker.' in a for a in c.args[1:]):
                return f'`launchctl {c.args[0]}` of Docker', c.remote
        elif c.name in ('killall', 'pkill'):
            if '-0' not in c.args and names_desktop(c.name, c.args):
                return f'this `{c.name}`', c.remote
        elif c.name == 'kill' and looked_up and '-0' not in c.args and (c.xargs or any(hid in a for a in c.args)):
            return 'this `kill` of Docker Desktop\'s process', c.remote
    return None


def image_parts(ref):
    """(repository, tag or None, digest or None) of an image name; Docker Hub's own prefixes dropped, `latest` when it
    names neither a tag nor a digest."""
    name, _, digest = ref.partition('@')
    head, slash, last = name.rpartition('/')
    last, _, tag = last.partition(':')
    repo = re.sub(r'^(?:(?:index\.|registry-1\.)?docker\.io/)?(?:library/)?', '', (head + slash + last).lower())
    return repo, tag or (None if digest else 'latest'), digest or None


def same_image(ref, pin):
    (repo, tag, digest), (want, pin_tag, pin_digest) = image_parts(ref), image_parts(pin)
    return repo == want and bool((tag and tag == pin_tag) or (digest and digest == pin_digest))


def image_ids(pin):
    """The ids and digests this Docker knows the pinned image by; empty when it has no such image; None: not known."""
    docker = shutil.which('docker') or shutil.which('docker', path=os.pathsep.join(map(os.path.expanduser,
                                                                                       DOCKER_PLACES)))
    if not docker:
        return None
    try:
        r = subprocess.run([docker, 'image', 'inspect', '--format', '{{.Id}} {{json .RepoDigests}}', pin],
                           stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=SECONDS)
        if r.returncode:
            return [] if 'no such image' in r.stderr.lower() else None
        own, _, digests = r.stdout.strip().partition(' ')
        return [own.replace('sha256:', '')] + [d.partition('@sha256:')[2] for d in json.loads(digests) or []]
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def removed_pin(images, pins, hid):
    """What `docker image rm IMAGES` does to a pinned image, as text for the reason, or None."""
    for ref in images:
        if hid in ref:
            return f'may delete {listed(pins)} (it names its images in a variable or by another command)'
        for pin in pins:
            if same_image(ref, pin):
                return f'deletes `{pin}`'
    for ref in images:
        if not (IMAGE_ID.fullmatch(ref) or '@sha256:' in ref):
            continue
        wanted = ref.rpartition('sha256:')[2]
        for pin in pins:
            ids = image_ids(pin)
            if ids is None:
                return f'may delete `{pin}` (Docker did not say which image `{ref}` is)'
            if any(i.startswith(wanted) for i in ids):
                return f'deletes `{pin}` (`{ref}` is that image)'
    return None


def pruned_pin(words, pins, hid):
    """What `docker image prune` or `docker system prune` (words: from `image|system` on) does to a pinned image."""
    if '--help' in words:
        return None
    filters = [words[i + 1] if w == '--filter' else w[len('--filter='):] for i, w in enumerate(words)
               if w.startswith('--filter=') or (w == '--filter' and i + 1 < len(words))]
    if any(f.startswith('label=') and hid not in f for f in filters):
        return None   # only images that carry the label
    every = ('--all' in words or 'dangling=false' in filters or any(hid in w for w in words)
             or any(re.fullmatch(r'-[a-z]*a[a-z]*', w) for w in words))
    # a plain prune takes images with no tag: one pulled by its digest has none in Docker's older image store
    taken = pins if every else [p for p in pins if '@' in p]
    return f'can delete {listed(taken)} (it takes every image no container uses at that moment)' if taken else None


def takes_image(calls, pins, hid):
    """(the command as text and what it does to a pinned image, whether another machine runs it) of the first call that
    deletes one, or None."""
    for c in calls:
        if c.name not in ('docker', 'docker-compose'):
            continue
        words = docker_words(c.args) if c.name == 'docker' else ['compose', *c.args]
        what, does = f'`docker {" ".join(words[:2])}`', None
        if words[:1] == ['rmi'] or words[:2] in (['image', 'rm'], ['image', 'remove']):
            rest = words[1 if words[0] == 'rmi' else 2:]
            images = [w for i, w in enumerate(rest) if not w.startswith('-') and rest[i - 1:i] != ['--platform']]
            what = '`docker rmi`' if words[0] == 'rmi' else what
            does = None if '--help' in rest else removed_pin(images + [hid] * c.xargs, pins, hid)
        elif words[:2] in (['image', 'prune'], ['system', 'prune']):
            does = pruned_pin(words + [hid] * c.xargs, pins, hid)
        elif words[:1] == ['compose'] and 'down' in words and '--help' not in words and (
                '--rmi=all' in words or ['--rmi', 'all'] in [words[i:i + 2] for i in range(len(words))]):
            what = '`docker compose down --rmi all`'
            does = f'deletes every image its file names, {listed(pins)} if it is one'
        if does:
            return f'{what} {does}', c.remote
    return None


def listed(pins):
    return ', '.join(f'`{p}`' for p in pins)


def processes():
    """{pid: (parent, program, whole command line)} of this machine, or None when ps does not list this process."""
    table = {}
    try:   # one -o each: macOS's ps takes all after the first `=` as that column's title
        for column in ('comm', 'args'):   # two calls: a program's path may hold spaces
            r = subprocess.run(['/bin/ps', '-axww', '-o', 'pid=', '-o', 'ppid=', '-o', f'{column}='],
                               stdin=subprocess.DEVNULL, capture_output=True, text=True, errors='replace', timeout=SECONDS)
            for line in r.stdout.splitlines():
                pid, parent, text = (line.split(None, 2) + ['', ''])[:3]
                old = table.get(int(pid))
                table[int(pid)] = (int(parent), old[1] if old else text, text)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return table if os.getpid() in table else None


def agent_name(program, line):
    """The agent a process is (`claude`, ..), or None."""
    name = program.rsplit('/', 1)[-1]
    if name in AGENTS:
        return name
    if '/claude/versions/' in program:
        return 'claude'
    if name in INTERPRETERS:
        return next((b for b in (w.rsplit('/', 1)[-1] for w in line.split()[1:3]) if b in AGENTS), None)
    return None


def chain(table, pid):
    """`pid` and its parents, nearest first."""
    out = []
    while pid in table and pid not in out:
        out.append(pid)
        pid = table[pid][0]
    return out


def t3_count():
    """(T3's own count of running agents, its server's pid), or None when it cannot be read (common/t3_slot_count.py)."""
    kit = os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__))))
    common = os.path.join(kit, 'common')
    sys.path.insert(0, common if os.path.isdir(common) else os.path.join(os.path.dirname(kit), 'common'))
    try:
        import t3_slot_count
        count = t3_slot_count.read_named('')
        if not isinstance(count, dict):
            return None
        with open(t3_slot_count.default_runtime(), encoding='utf-8') as f:
            return count['used'], json.load(f)['pid']
    except Exception:   # noqa: BLE001 - no count: the processes decide
        return None


def others():
    """Who else works on this machine, as text for the reason; None: nobody. T3's count says it for T3's own agents (an
    idle T3 thread keeps its process); every other agent program counts while it runs, and all of them do without that
    count. This agent's own process, its parents and what it started are not others. No process list: cannot tell."""
    table = processes()
    if table is None:
        return 'this guard cannot tell whether other agents work now (no process list), so it takes it that they do'
    mine = chain(table, os.getpid())
    me = next((p for p in mine if agent_name(*table[p][1:])), None)
    t3 = t3_count()
    if t3:
        more = t3[0] - (t3[1] in mine)
        if more > 0:
            return f'T3 counts {more} other running agent{"s" if more > 1 else ""} on this machine'
    for pid, (_, program, line) in sorted(table.items()):
        name = agent_name(program, line)
        if name and pid not in mine:
            above = chain(table, pid)
            if me not in above and not (t3 and t3[1] in above):
                return f'another agent runs on this machine (`{name}`, process {pid})'
    return None


def refusal(calls, pins, hid):
    """The text of the refusal of a command (its calls), without the guard's name, or None."""
    quits = stops_desktop(calls, hid)
    hit = quits or (takes_image(calls, pins, hid) if pins else None)
    if not hit:
        return None
    what, remote = hit
    who = ('it runs on another machine, where this guard cannot tell whether other agents work, so it takes it that '
           'they do') if remote else others()
    if not who:
        return None
    if quits:
        return (f'{what} stops Docker Desktop, and {who}. All agents of a machine share one Docker Desktop: stopping it '
                'ends the containers of all of them, and their test runs fail. Remove or restart only your own container '
                'instead (`docker rm -f NAME`, `docker restart NAME`). If Docker itself hangs, tell the owner, or try '
                'again when no other agent works.')
    return (f'{what}, and {who}. The machine file pins that image (ruleGuard.sharedImages): the other agents\' test '
            'runs start from it. Remove only your own images instead, each by its name (`docker image rm NAME:TAG`), or '
            'by a label you gave them (`docker image prune -a --filter label=KEY=VALUE`). `docker builder prune` frees '
            'the build cache and takes no image.')
