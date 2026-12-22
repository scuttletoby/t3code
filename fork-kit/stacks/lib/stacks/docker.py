"""stacks.docker: the only place that runs the docker CLI. Tests replace Docker with a fake."""
import contextlib, ctypes, json, os, re, subprocess

PROJECT_LABEL = 'com.docker.compose.project'


class StackError(Exception):
    """A refusal or failure with a message for the caller."""


class StackBusy(StackError):
    """Another command holds the stack."""


def _die_with_parent():
    """preexec_fn: the child (docker, compose) gets SIGKILL when this process dies, so a killed command leaves no
    docker call running beside the next command that takes the stack."""
    with contextlib.suppress(Exception):
        ctypes.CDLL(None, use_errno=True).prctl(1, 9)   # PR_SET_PDEATHSIG, SIGKILL


def run_child(argv, **kw):
    """subprocess.run that dies with this process (Linux; elsewhere a plain run)."""
    return subprocess.run(argv, preexec_fn=_die_with_parent, **kw)


class Docker:
    def __init__(self, env=None):
        self.env = dict(os.environ, **(env or {}))

    def run(self, args, check=True, timeout=None):
        p = run_child(['docker', *args], env=self.env, timeout=timeout, stdout=subprocess.PIPE,
                      stderr=subprocess.PIPE, text=True)
        if check and p.returncode != 0:
            raise StackError(f'docker {" ".join(args[:4])} ... failed ({p.returncode}): {(p.stderr or "").strip()[-600:]}')
        return p

    def compose(self, project, compose_file, args, check=True, timeout=None):
        base = ['compose', '-p', project] + (['-f', str(compose_file)] if compose_file else [])
        return self.run(base + list(args), check=check, timeout=timeout)

    def containers(self, project):
        """[{name, service, state, health}] of every container of the compose project, running or not."""
        p = self.run(['ps', '-a', '--filter', f'label={PROJECT_LABEL}={project}', '--format', '{{json .}}'])
        out = []
        for line in p.stdout.splitlines():
            if not line.strip():
                continue
            d = json.loads(line)
            labels = dict(kv.split('=', 1) for kv in (d.get('Labels') or '').split(',') if '=' in kv)
            status = d.get('Status') or ''
            health = 'healthy' if '(healthy)' in status else 'unhealthy' if '(unhealthy)' in status else \
                'starting' if '(health: starting)' in status else ''
            out.append({'name': d.get('Names'), 'service': labels.get('com.docker.compose.service', ''),
                        'state': d.get('State', ''), 'health': health})
        return out

    def volumes(self, project):
        p = self.run(['volume', 'ls', '-q', '--filter', f'label={PROJECT_LABEL}={project}'])
        return [v for v in p.stdout.split() if v]

    def networks(self, project):
        p = self.run(['network', 'ls', '-q', '--filter', f'label={PROJECT_LABEL}={project}'])
        return [n for n in p.stdout.split() if n]

    def mem_used_mb(self, names):
        """{container name: MB of memory it uses now} (docker stats); a container stats cannot read is left out."""
        if not names:
            return {}
        p = self.run(['stats', '--no-stream', '--format', '{{.Name}} {{.MemUsage}}', *names], check=False)
        units = {'b': 1 / 2**20, 'kib': 1 / 1024, 'kb': 1 / 1024, 'mib': 1, 'mb': 1, 'gib': 1024, 'gb': 1024}
        out = {}
        for line in p.stdout.splitlines():
            m = re.match(r'^(\S+)\s+([\d.]+)\s*([A-Za-z]+)\s*/', line)
            if m and m.group(3).lower() in units:
                out[m.group(1)] = int(float(m.group(2)) * units[m.group(3).lower()])
        return out

    def projects(self, prefix):
        """Compose projects whose name starts with prefix and that have a container, a volume or a network."""
        names = set()
        for kind in (['ps', '-a'], ['volume', 'ls'], ['network', 'ls']):
            p = self.run(kind + ['--filter', f'label={PROJECT_LABEL}', '--format', '{{.Label "%s"}}' % PROJECT_LABEL])
            names.update(n.strip() for n in p.stdout.splitlines() if n.strip().startswith(prefix))
        return names
