#!/usr/bin/python3 -I
"""runner-pool dockergate: the only way a pool job reaches its slot's Docker (design C4/C5). An allow-list proxy over
the Docker Engine API: it runs as the slot's -d uid (the one that owns dockerd), gets its listening socket from
systemd (runner-pool-dockergate@<slot>.socket: /run/runner-pool/<slot>/docker.sock, 0660, the job's group), and
forwards a request to dockerd's own socket only when every part of it is known and allowed. Anything else, a request
it cannot parse, a JSON key it does not know or a value it does not allow, gets 403 and never reaches dockerd.

  dockergate.py --upstream /run/runner-pool/<slot>-d/docker.sock --job-dir /var/lib/runner-pool/job/<slot>

How a request is judged:
- HTTP/1.1 only, one request per connection (the answer closes it). Its head must parse strictly: CRLF lines, no
  folded or repeated framing header, Content-Length or chunked (never both), no other transfer coding.
- Path: an optional /vX.Y prefix, then one route of ROUTES (method and pattern); no %, no dot segment, no //.
  Query: each name in the route's list, once (`t` of a build may repeat), no `;`. dockerd always gets API version
  API, whatever the client asked: the fields judged here are that version's. /_ping answers with API so a client
  negotiates down to it.
- A JSON body is parsed whole (at most MAX_JSON bytes, UTF-8, no NaN), every key must be ASCII and known (compared
  without case, as Go's decoder matches them; two keys that differ only in case are refused), and every value that
  could weaken a wall is checked (CONTAINER, HOST_CONFIG, ...). What dockerd gets is the parsed JSON written again,
  never the client's bytes, so both sides read the same thing.
- A build or an image load body is a tar stream: passed on as it came (de-chunked and chunked again), unparsed.
- attach, exec start, and BuildKit's /session and /grpc switch to a raw stream only once dockerd has switched (101,
  or a raw-stream 200); any other answer goes back with Connection: close and nothing after the request reaches
  dockerd (switch_or_close). Both ways are then piped as they are. /grpc carries BuildKit's own API (HTTP/2), which this gate cannot read: dockerd's own
  builder settings (daemon.json builder.entitlements, set by runner-pool) refuse network.host and security.insecure.
Only the headers in FORWARD_HEADERS go on. Standard library only."""
import json, os, re, socket, sys, threading

API = '1.47'
MAX_HEAD = 65536
MAX_JSON = 4 << 20
MAX_CONNECTIONS = 64
FORWARD_HEADERS = ('content-type', 'user-agent', 'x-registry-auth', 'x-registry-config', 'accept')
# BuildKit's session (POST /session) names itself and the gRPC methods it serves in these (one header a method).
SESSION_HEADERS = ('x-docker-expose-session-uuid', 'x-docker-expose-session-name', 'x-docker-expose-session-sharedkey',
                   'x-docker-expose-session-grpc-method')
SINGLE_HEADERS = ('content-length', 'transfer-encoding', 'host', 'upgrade', 'connection', 'content-type',
                  'x-registry-auth', 'x-registry-config', 'expect', 'x-docker-expose-session-uuid',
                  'x-docker-expose-session-name', 'x-docker-expose-session-sharedkey')
TOKEN = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+")
HEADER_VALUE = re.compile(r'[\t\x20-\x7e]*')
PATH = re.compile(r'(?:/v(\d{1,3})\.(\d{1,3}))?(/[A-Za-z0-9._:@/+-]*)')
ID = r'[A-Za-z0-9][A-Za-z0-9_.-]{0,127}'
IMAGE = r'[A-Za-z0-9][A-Za-z0-9_.:/@+-]{0,511}'
VOLUME_NAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,127}')


class Refused(Exception):
    """A request this gate does not forward; the message says why (it reaches the client)."""


# ---- values ------------------------------------------------------------------------------------------------------

def empty(v):
    return v is None or v is False or v == 0 and not isinstance(v, bool) or v in ('', [], {})


def must_be_empty(path, v):
    if not empty(v):
        raise Refused(f'{path} is not allowed')


def must_be_false(path, v):
    if v not in (None, False):
        raise Refused(f'{path} must be false')


def absent(why):
    """A field that must not be there at all: dockerd reads even an empty list as "none of the defaults"."""
    def check(path, v):
        if v is not None:
            raise Refused(f'{path} is not allowed: {why}')
    return check


def string(path, v):
    if v is not None and not isinstance(v, str):
        raise Refused(f'{path} must be a string')


def boolean(path, v):
    if v is not None and not isinstance(v, bool):
        raise Refused(f'{path} must be true or false')


def number(path, v):
    if v is not None and (isinstance(v, bool) or not isinstance(v, int)):
        raise Refused(f'{path} must be a whole number')


def strings(path, v):
    """A list of strings (or one string: Go's StrSlice takes both)."""
    if v is None or isinstance(v, str):
        return
    if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
        raise Refused(f'{path} must be a list of strings')


def string_map(path, v):
    if v is None:
        return
    if not isinstance(v, dict) or not all(isinstance(x, str) for x in v.values()):
        raise Refused(f'{path} must map names to strings')


def empty_object_map(path, v):
    """ExposedPorts, Volumes: names to {}."""
    if v is None:
        return
    if not isinstance(v, dict) or any(x not in (None, {}) for x in v.values()):
        raise Refused(f'{path} must map names to {{}}')


def one_of(*allowed):
    def check(path, v):
        if v is not None and v not in allowed:
            raise Refused(f'{path} {v!r} is not allowed (only {", ".join(repr(a) for a in allowed)})')
    return check


def obj(schema):
    """An object whose every key is in schema (keys compared in lower case); each value checked by its entry."""
    def check(path, v):
        if v is None:
            return
        if not isinstance(v, dict):
            raise Refused(f'{path} must be an object')
        for key, value in v.items():
            rule = schema.get(key.lower())
            if rule is None:
                raise Refused(f'{path}.{key} is not a field this gate knows')
            rule(f'{path}.{key}', value)
    return check


def list_of(rule):
    def check(path, v):
        if v is None:
            return
        if not isinstance(v, list):
            raise Refused(f'{path} must be a list')
        for i, x in enumerate(v):
            rule(f'{path}[{i}]', x)
    return check


def map_of(rule, key=None):
    def check(path, v):
        if v is None:
            return
        if not isinstance(v, dict):
            raise Refused(f'{path} must be an object')
        for k, x in v.items():
            if key is not None:
                key(f'{path} key', k)
            rule(f'{path}[{k}]', x)
    return check


def schema(**fields):
    return {k.lower(): v for k, v in fields.items()}


# ---- paths a container may get from this host ----------------------------------------------------------------------

def inside_job(job_dir, src, path):
    """A bind source: an absolute, already-normal path inside the job folder. dockerd sees that folder through a
    nosymfollow mount (runner-pool lease), so a link in it leads nowhere; this check is the gate's own wall too."""
    if not isinstance(src, str) or not src.startswith('/'):
        raise Refused(f'{path}: a bind source must be an absolute path')
    parts = src.split('/')[1:]
    if src != '/' and (src.endswith('/') or any(p in ('', '.', '..') for p in parts)) or '\\' in src:
        raise Refused(f'{path}: {src!r} is not a plain path')
    if src != job_dir and not src.startswith(job_dir + '/'):
        raise Refused(f'{path}: {src!r} is outside the job folder ({job_dir})')


BIND_OPTIONS = {'ro', 'rw', 'nocopy', 'private', 'rprivate', 'slave', 'rslave'}
PROPAGATION = one_of('', 'private', 'rprivate', 'slave', 'rslave')
TMPFS_OPTION = re.compile(r'(?:size=\d+[kmgKMG%]?|mode=[0-7]{3,4}|uid=\d+|gid=\d+|nr_inodes=\d+[kmgKMG]?|'
                          r'noexec|exec|nosuid|suid|nodev|dev|ro|rw)')


def binds(job_dir):
    def check(path, v):
        strings(path, v)
        for i, b in enumerate(v or []):
            parts = b.split(':')
            if len(parts) not in (2, 3) or not parts[1].startswith('/'):
                raise Refused(f'{path}[{i}]: {b!r} is not SOURCE:TARGET[:OPTIONS]')
            if parts[0].startswith('/'):
                inside_job(job_dir, parts[0], f'{path}[{i}]')
            elif not VOLUME_NAME.fullmatch(parts[0]):
                raise Refused(f'{path}[{i}]: {parts[0]!r} is neither a path nor a volume name')
            if len(parts) == 3 and not set(parts[2].split(',')) <= BIND_OPTIONS:
                raise Refused(f'{path}[{i}]: options {parts[2]!r} are not allowed (only {sorted(BIND_OPTIONS)})')
    return check


def tmpfs_map(path, v):
    if v is None:
        return
    if not isinstance(v, dict):
        raise Refused(f'{path} must map container paths to options')
    for target, opts in v.items():
        if not isinstance(opts, str) or not target.startswith('/'):
            raise Refused(f'{path}[{target}] must be an absolute target with options')
        for o in filter(None, opts.split(',')):
            if not TMPFS_OPTION.fullmatch(o):
                raise Refused(f'{path}[{target}]: option {o!r} is not allowed')


def mounts(job_dir):
    driver = obj(schema(Name=one_of('', 'local'), Options=must_be_empty))
    bind_options = obj(schema(Propagation=PROPAGATION, NonRecursive=boolean, CreateMountpoint=boolean,
                              ReadOnlyNonRecursive=boolean, ReadOnlyForceRecursive=boolean))
    volume_options = obj(schema(NoCopy=boolean, Labels=string_map, DriverConfig=driver, Subpath=must_be_empty))
    tmpfs_options = obj(schema(SizeBytes=number, Mode=number, Options=must_be_empty))
    shape = obj(schema(Type=one_of('bind', 'volume', 'tmpfs'), Source=string, Target=string, ReadOnly=boolean,
                       Consistency=string, BindOptions=bind_options, VolumeOptions=volume_options,
                       TmpfsOptions=tmpfs_options))

    def check(path, v):
        list_of(shape)(path, v)
        for i, m in enumerate(v or []):
            lower = {k.lower(): x for k, x in m.items()}
            p, kind, src = f'{path}[{i}]', lower.get('type'), lower.get('source')
            if kind == 'bind':
                inside_job(job_dir, src, p)
                must_be_empty(f'{p}.VolumeOptions', lower.get('volumeoptions'))
                must_be_empty(f'{p}.TmpfsOptions', lower.get('tmpfsoptions'))
            elif kind == 'volume':
                if src not in (None, '') and not VOLUME_NAME.fullmatch(src):
                    raise Refused(f'{p}: {src!r} is not a volume name')
                must_be_empty(f'{p}.BindOptions', lower.get('bindoptions'))
                must_be_empty(f'{p}.TmpfsOptions', lower.get('tmpfsoptions'))
            elif kind == 'tmpfs':
                must_be_empty(f'{p}.Source', src)
                must_be_empty(f'{p}.BindOptions', lower.get('bindoptions'))
                must_be_empty(f'{p}.VolumeOptions', lower.get('volumeoptions'))
            else:
                raise Refused(f'{p}: a mount needs Type bind, volume or tmpfs')
    return check


def not_host(*more):
    """A namespace mode: never host; only the listed values, or container:<id> where allowed."""
    allowed = set(more)

    def check(path, v):
        if v is None or v in allowed:
            return
        if 'container:' in allowed and isinstance(v, str) and re.fullmatch('container:' + ID, v):
            return
        raise Refused(f'{path} {v!r} is not allowed')
    return check


# A network a container may join, by name. dockerd finds a network by its full ID, then its name, then an ID prefix,
# so a hex value could name the host network by its ID: only names with a non-hex letter pass, never host.
NET = r'(?![0-9A-Fa-f]+(?![A-Za-z0-9_.-]))(?![Hh][Oo][Ss][Tt](?![A-Za-z0-9_.-]))' + ID


def network_name(path, v):
    if not (isinstance(v, str) and re.fullmatch(NET, v)):
        raise Refused(f'{path} {v!r} is not allowed (a network by name, never host or an ID)')


def network_mode(path, v):
    if v is None or v in ('', 'default', 'bridge', 'none'):
        return
    if isinstance(v, str) and re.fullmatch('container:' + ID, v):
        return
    network_name(path, v)


def security_opt(path, v):
    strings(path, v)
    for o in ([v] if isinstance(v, str) else v or []):
        if o not in ('no-new-privileges', 'no-new-privileges=true', 'no-new-privileges:true'):
            raise Refused(f'{path}: {o!r} is not allowed (seccomp, apparmor, label and systempaths stay default)')


def pids_limit(path, v):
    """0 is what the docker CLI sends when --pids-limit is not given (dockerd reads 0 as not set); a negative value
    asks for no limit at all. Either way the slice's TasksMax is the cap a container cannot leave."""
    number(path, v)
    if v is not None and v < 0:
        raise Refused(f'{path} {v} asks for no limit: refused')


PORT_BINDINGS = map_of(list_of(obj(schema(HostIp=string, HostPort=string))))
CONSOLE_SIZE = list_of(number)


def endpoint():
    # NetworkID picks the network ahead of the name it is listed under (moby's getNetworkID), so it could name the
    # host network by ID: it and the other fields dockerd fills in itself must be empty.
    return obj(schema(IPAMConfig=obj(schema(IPv4Address=string, IPv6Address=string, LinkLocalIPs=strings)),
                      Links=strings, Aliases=strings, MacAddress=string, DriverOpts=must_be_empty, GwPriority=number,
                      NetworkID=must_be_empty, EndpointID=must_be_empty, Gateway=must_be_empty,
                      IPAddress=must_be_empty, IPPrefixLen=must_be_empty, IPv6Gateway=must_be_empty,
                      GlobalIPv6Address=must_be_empty, GlobalIPv6PrefixLen=must_be_empty, DNSNames=strings))


def container_create(job_dir):
    host = schema(
        Binds=binds(job_dir), ContainerIDFile=string,
        LogConfig=obj(schema(Type=one_of('', 'json-file', 'local', 'none'), Config=string_map)),
        NetworkMode=network_mode, PortBindings=PORT_BINDINGS, RestartPolicy=obj(schema(Name=string,
                                                                                MaximumRetryCount=number)),
        AutoRemove=boolean, VolumeDriver=one_of('', 'local'), VolumesFrom=strings, ConsoleSize=CONSOLE_SIZE,
        Annotations=must_be_empty, CapAdd=must_be_empty, CapDrop=strings, CgroupnsMode=one_of('', 'private'),
        Dns=strings, DnsOptions=strings, DnsSearch=strings, ExtraHosts=strings, GroupAdd=strings,
        IpcMode=not_host('', 'none', 'private', 'shareable', 'container:'), Cgroup=must_be_empty, Links=strings,
        OomScoreAdj=number, PidMode=not_host('', 'container:'), Privileged=must_be_false, PublishAllPorts=boolean,
        ReadonlyRootfs=boolean, SecurityOpt=security_opt, StorageOpt=must_be_empty, Tmpfs=tmpfs_map,
        UTSMode=must_be_empty, UsernsMode=must_be_empty, ShmSize=number, Sysctls=must_be_empty,
        Runtime=must_be_empty, Isolation=one_of('', 'default'), Init=boolean,
        MaskedPaths=absent('the default masked paths stay'), ReadonlyPaths=absent('the default read-only paths stay'),
        Mounts=mounts(job_dir),
        # Resources: limits only (they can only tighten), never a device or another cgroup.
        CpuShares=number, Memory=number, NanoCpus=number, CgroupParent=must_be_empty, BlkioWeight=number,
        BlkioWeightDevice=must_be_empty, BlkioDeviceReadBps=must_be_empty, BlkioDeviceWriteBps=must_be_empty,
        BlkioDeviceReadIOps=must_be_empty, BlkioDeviceWriteIOps=must_be_empty, CpuPeriod=number, CpuQuota=number,
        CpuRealtimePeriod=must_be_empty, CpuRealtimeRuntime=must_be_empty, CpusetCpus=string, CpusetMems=string,
        Devices=must_be_empty, DeviceCgroupRules=must_be_empty, DeviceRequests=must_be_empty, KernelMemory=number,
        KernelMemoryTCP=number, MemoryReservation=number, MemorySwap=number, MemorySwappiness=number,
        OomKillDisable=must_be_false, PidsLimit=pids_limit,
        Ulimits=list_of(obj(schema(Name=string, Soft=number, Hard=number))), CpuCount=number, CpuPercent=number,
        IOMaximumIOps=number, IOMaximumBandwidth=number)
    health = obj(schema(Test=strings, Interval=number, Timeout=number, Retries=number, StartPeriod=number,
                        StartInterval=number))
    return obj(schema(
        Hostname=string, Domainname=string, User=string, AttachStdin=boolean, AttachStdout=boolean,
        AttachStderr=boolean, ExposedPorts=empty_object_map, Tty=boolean, OpenStdin=boolean, StdinOnce=boolean,
        Env=strings, Cmd=strings, Healthcheck=health, ArgsEscaped=boolean, Image=string, Volumes=empty_object_map,
        WorkingDir=string, Entrypoint=strings, NetworkDisabled=boolean, MacAddress=string, OnBuild=strings,
        Labels=string_map, StopSignal=string, StopTimeout=number, Shell=strings, HostConfig=obj(host),
        NetworkingConfig=obj(schema(EndpointsConfig=map_of(endpoint(), network_mode)))))


EXEC_CREATE = obj(schema(AttachStdin=boolean, AttachStdout=boolean, AttachStderr=boolean, ConsoleSize=CONSOLE_SIZE,
                         DetachKeys=string, Tty=boolean, Env=strings, Cmd=strings, Privileged=must_be_false,
                         User=string, WorkingDir=string))
EXEC_START = obj(schema(Detach=boolean, Tty=boolean, ConsoleSize=CONSOLE_SIZE))
NETWORK_CREATE = obj(schema(
    Name=string, CheckDuplicate=boolean, Driver=one_of('', 'bridge'), Scope=one_of('', 'local'), EnableIPv4=boolean,
    EnableIPv6=boolean, Internal=boolean, Attachable=boolean, Ingress=must_be_false, ConfigOnly=must_be_false,
    ConfigFrom=must_be_empty, Options=must_be_empty, Labels=string_map,
    IPAM=obj(schema(Driver=one_of('', 'default'), Options=must_be_empty,
                    Config=list_of(obj(schema(Subnet=string, IPRange=string, Gateway=string,
                                              AuxiliaryAddresses=must_be_empty)))))))
NETWORK_CONNECT = obj(schema(Container=string, EndpointConfig=endpoint()))
NETWORK_DISCONNECT = obj(schema(Container=string, Force=boolean))
VOLUME_CREATE = obj(schema(Name=string, Driver=one_of('', 'local'), DriverOpts=must_be_empty, Labels=string_map,
                           ClusterVolumeSpec=must_be_empty))


# ---- routes --------------------------------------------------------------------------------------------------------

class Route:
    """One allowed endpoint. body: None (none allowed), 'json' (checked by rule), 'stream' (tar, passed on).
    upgrade: the connection becomes a raw stream once dockerd answers."""

    def __init__(self, method, pattern, query=(), body=None, rule=None, upgrade=False, repeat=(), values=None):
        self.methods = (method,) if isinstance(method, str) else method
        self.pattern = re.compile(pattern)
        self.query, self.body, self.rule, self.upgrade = set(query), body, rule, upgrade
        self.repeat, self.values = set(repeat), values or {}


BUILD_QUERY = ('dockerfile', 't', 'extrahosts', 'q', 'nocache', 'cachefrom', 'pull', 'rm', 'forcerm', 'memory',
               'memswap', 'cpushares', 'cpusetcpus', 'cpuperiod', 'cpuquota', 'buildargs', 'shmsize', 'squash',
               'labels', 'networkmode', 'platform', 'target', 'outputs', 'version', 'session', 'buildid', 'ulimits')
LOGS = ('follow', 'stdout', 'stderr', 'since', 'until', 'timestamps', 'tail', 'details')


def routes(job_dir):
    c = '/containers/(' + ID + ')'
    return [
        Route(('GET', 'HEAD'), '/_ping'),
        Route('GET', '/version'),
        Route('GET', '/info'),
        Route('GET', '/events', ('since', 'until', 'filters')),
        Route('POST', '/images/create', ('fromImage', 'tag', 'platform')),
        Route('GET', '/images/json', ('all', 'filters', 'digests', 'shared-size', 'manifests')),
        Route('GET', '/images/(' + IMAGE + ')/json', ('manifests', 'platform')),
        Route('POST', '/images/(' + IMAGE + ')/tag', ('repo', 'tag')),
        Route('DELETE', '/images/(' + IMAGE + ')', ('force', 'noprune', 'platforms')),
        Route('POST', '/images/load', ('quiet', 'platform'), body='stream', repeat=('platform',)),
        Route('POST', '/build', BUILD_QUERY, body='stream', repeat=('t',),
              values={'networkmode': ('', 'default', 'bridge', 'none'), 'version': ('1', '2')}),
        Route('POST', '/session', upgrade=True),
        Route('POST', '/grpc', upgrade=True),
        Route('POST', '/containers/create', ('name', 'platform'), body='json', rule=container_create(job_dir)),
        Route('GET', '/containers/json', ('all', 'limit', 'size', 'filters')),
        Route('POST', c + '/start', ('detachKeys',)),
        Route('POST', c + '/wait', ('condition',)),
        Route('GET', c + '/logs', LOGS),
        Route('POST', c + '/attach', ('stream', 'stdin', 'stdout', 'stderr', 'logs', 'detachKeys'), upgrade=True),
        Route('GET', c + '/json', ('size',)),
        # ps_args go to the ps that dockerd runs (in the helper): a few plain forms only, no option that reads files.
        Route('GET', c + '/top', ('ps_args',), values={'ps_args': ('', '-ef', 'aux', '-o pid,comm')}),
        Route('POST', c + '/resize', ('h', 'w')),
        Route('POST', c + '/stop', ('t', 'signal')),
        Route('POST', c + '/kill', ('signal',)),
        Route('DELETE', c, ('v', 'force', 'link')),
        Route('POST', c + '/exec', body='json', rule=EXEC_CREATE),
        Route('POST', '/exec/(' + ID + ')/start', body='json', rule=EXEC_START, upgrade=True),
        Route('GET', '/exec/(' + ID + ')/json'),
        Route('POST', '/exec/(' + ID + ')/resize', ('h', 'w')),
        Route('POST', '/networks/create', body='json', rule=NETWORK_CREATE),
        Route('GET', '/networks', ('filters',)),
        Route('GET', '/networks/(' + ID + ')', ('verbose', 'scope')),
        Route('DELETE', '/networks/(' + ID + ')'),
        Route('POST', '/networks/(' + NET + ')/connect', body='json', rule=NETWORK_CONNECT),
        Route('POST', '/networks/(' + ID + ')/disconnect', body='json', rule=NETWORK_DISCONNECT),
        Route('POST', '/volumes/create', body='json', rule=VOLUME_CREATE),
        Route('GET', '/volumes', ('filters',)),
        Route('GET', '/volumes/(' + ID + ')'),
        Route('DELETE', '/volumes/(' + ID + ')', ('force',)),
    ]


# ---- parsing -------------------------------------------------------------------------------------------------------

class Request:
    def __init__(self, method, path, query, headers, body_kind):
        self.method, self.path, self.query, self.headers, self.body_kind = method, path, query, headers, body_kind


def parse_head(head):
    """The request line and headers of one request (bytes up to, not with, the blank line). Strict: see the top."""
    try:
        text = head.decode('ascii')
    except UnicodeDecodeError:
        raise Refused('the request head is not ASCII')
    lines = text.split('\r\n')
    if any('\n' in x or '\r' in x for x in lines):
        raise Refused('the request head has a bare CR or LF')
    parts = lines[0].split(' ')
    if len(parts) != 3 or parts[2] != 'HTTP/1.1' or not TOKEN.fullmatch(parts[0]):
        raise Refused('not an HTTP/1.1 request line')
    headers = {}
    for line in lines[1:]:
        if line[:1] in (' ', '\t'):
            raise Refused('a folded header line')
        name, sep, value = line.partition(':')
        if not sep or not TOKEN.fullmatch(name) or not HEADER_VALUE.fullmatch(value):
            raise Refused('a header that does not parse')
        name, value = name.lower(), value.strip(' \t')
        if name in headers and name in SINGLE_HEADERS:
            raise Refused(f'header {name} twice')
        headers.setdefault(name, []).append(value)
    return parts[0], parts[1], headers


def one(headers, name):
    """The one value of a header parse_head lets appear once (None when absent)."""
    return headers[name][0] if name in headers else None


def parse_query(raw, route):
    out = []
    if raw == '':
        return out
    if ';' in raw:
        raise Refused('a ; in the query')
    seen = set()
    for pair in raw.split('&'):
        name, sep, value = pair.partition('=')
        name, value = unquote(name), unquote(value)
        if name not in route.query:
            raise Refused(f'query parameter {name!r} is not allowed here')
        if name in seen and name not in route.repeat:
            raise Refused(f'query parameter {name!r} twice')
        seen.add(name)
        allowed = route.values.get(name)
        if allowed is not None and value not in allowed:
            raise Refused(f'{name}={value!r} is not allowed (only {", ".join(repr(a) for a in allowed)})')
        out.append((name, value))
    return out


def unquote(s):
    """Go's url.QueryUnescape: + is a space, %XX a byte; a bad escape is refused (Go drops the pair: never guess)."""
    out, i, b = bytearray(), 0, s.encode('latin-1', 'strict') if all(ord(ch) < 128 for ch in s) else None
    if b is None:
        raise Refused('a query that is not ASCII')
    while i < len(b):
        ch = b[i]
        if ch == 0x25:
            hexpart = b[i + 1:i + 3]
            if len(hexpart) != 2 or not all(x in b'0123456789abcdefABCDEF' for x in hexpart):
                raise Refused('a bad % escape in the query')
            out.append(int(hexpart, 16))
            i += 3
        else:
            out.append(0x20 if ch == 0x2b else ch)
            i += 1
    try:
        return out.decode('utf-8')
    except UnicodeDecodeError:
        raise Refused('a query value that is not UTF-8')


def quote(s):
    keep = b'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_.~'
    return ''.join(chr(c) if c in keep else '%%%02X' % c for c in s.encode('utf-8'))


def route_request(method, target, headers, table):
    path, sep, raw_query = target.partition('?')
    if '%' in path or '//' in path or '\\' in path:
        raise Refused('a path with %, // or \\')
    m = PATH.fullmatch(path)
    if not m:
        raise Refused('a path that does not parse')
    rest = m.group(3)
    if any(seg in ('.', '..') for seg in rest.split('/')):
        raise Refused('a path with a dot segment')
    for route in table:
        if method in route.methods and route.pattern.fullmatch(rest):
            break
    else:
        raise Refused(f'{method} {rest} is not an endpoint this gate allows')
    query = parse_query(raw_query, route)
    te = one(headers, 'transfer-encoding')
    cl = one(headers, 'content-length')
    if te is not None and cl is not None:
        raise Refused('both Content-Length and Transfer-Encoding')
    if te is not None and te.lower() != 'chunked':
        raise Refused('a transfer coding other than chunked')
    if cl is not None and not re.fullmatch(r'\d{1,15}', cl):
        raise Refused('a Content-Length that is not a number')
    if 'expect' in headers:
        raise Refused('Expect is not supported')
    has_body = te is not None or (cl is not None and int(cl) > 0)
    if has_body and route.body is None:
        raise Refused(f'{method} {rest} takes no body here')
    return route, rest, query, ('chunked' if te is not None else int(cl or 0))


def no_dupes(pairs):
    seen = {}
    for k, v in pairs:
        if not k.isascii():
            raise Refused(f'a JSON key that is not ASCII: {k!r}')
        low = k.lower()
        if low in seen:
            raise Refused(f'JSON key {k!r} twice (keys are compared without case)')
        seen[low] = True
    return dict(pairs)


def parse_json(data, rule, what):
    if len(data) == 0:
        return None
    try:
        text = data.decode('utf-8')
        value = json.loads(text, object_pairs_hook=no_dupes,
                           parse_constant=lambda c: (_ for _ in ()).throw(Refused(f'{c} in JSON')))
    except Refused:
        raise
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise Refused(f'{what}: the body is not JSON')
    if not isinstance(value, dict):
        raise Refused(f'{what}: the body must be a JSON object')
    rule(what, value)
    return value


# ---- I/O -----------------------------------------------------------------------------------------------------------

class Reader:
    def __init__(self, sock, data=b''):
        self.sock, self.buf = sock, bytearray(data)

    def fill(self):
        chunk = self.sock.recv(65536)
        if not chunk:
            raise Refused('the client closed the connection mid-request')
        self.buf += chunk

    def until(self, marker, limit):
        while True:
            i = self.buf.find(marker)
            if i >= 0:
                out = bytes(self.buf[:i])
                del self.buf[:i + len(marker)]
                return out
            if len(self.buf) > limit:
                raise Refused('a request head or chunk line too long')
            self.fill()

    def exactly(self, n):
        while len(self.buf) < n:
            self.fill()
        out = bytes(self.buf[:n])
        del self.buf[:n]
        return out

    def chunks(self):
        """Yields the de-chunked body's pieces (trailers refused)."""
        while True:
            line = self.until(b'\r\n', 4096).decode('ascii', 'replace')
            size_text = line.split(';', 1)[0].strip()
            if not re.fullmatch(r'[0-9A-Fa-f]{1,12}', size_text):
                raise Refused('a chunk size that does not parse')
            size = int(size_text, 16)
            if size == 0:
                if self.until(b'\r\n', 4096) != b'':
                    raise Refused('chunked trailers are not supported')
                return
            yield from self.sized(size)   # as it comes: a chunk's size never sets what is held in memory
            if self.exactly(2) != b'\r\n':
                raise Refused('a chunk without its CRLF')

    def sized(self, n):
        while n > 0:
            if not self.buf:
                self.fill()
            take = bytes(self.buf[:n])
            del self.buf[:len(take)]
            n -= len(take)
            yield take


def body_pieces(reader, framing):
    return reader.chunks() if framing == 'chunked' else reader.sized(framing)


def refuse(sock, why):
    body = json.dumps({'message': f'runner-pool dockergate: refused: {why}'}).encode()
    head = (f'HTTP/1.1 403 Forbidden\r\nContent-Type: application/json\r\nContent-Length: {len(body)}\r\n'
            f'Api-Version: {API}\r\nConnection: close\r\n\r\n').encode()
    try:
        sock.sendall(head + body)
    except OSError:
        pass


def upstream_head(method, rest, query, headers, framing, upgrade):
    target = f'/v{API}{rest}'
    if query:
        target += '?' + '&'.join(f'{quote(k)}={quote(v)}' for k, v in query)
    lines = [f'{method} {target} HTTP/1.1', 'Host: docker']
    for name in FORWARD_HEADERS + (SESSION_HEADERS if rest == '/session' else ()):
        for value in headers.get(name, ()):
            lines.append(f'{name}: {value}')
    proto = one(headers, 'upgrade')
    if upgrade and proto is not None:
        if not TOKEN.fullmatch(proto):
            raise Refused('an Upgrade header that does not parse')
        lines += ['Connection: Upgrade', f'Upgrade: {proto}']
    else:
        lines.append('Connection: close')
    if framing == 'chunked':
        lines.append('Transfer-Encoding: chunked')
    else:
        lines.append(f'Content-Length: {framing}')
    return ('\r\n'.join(lines) + '\r\n\r\n').encode('ascii')


def pipe(src, dst):
    try:
        while True:
            data = src.recv(65536)
            if not data:
                break
            dst.sendall(data)
    except OSError:
        pass
    finally:
        try:
            dst.shutdown(socket.SHUT_WR)
        except OSError:
            pass


def relay_ping(up, client):
    """Passes dockerd's /_ping answer on with Api-Version set to API, so a client negotiates down to it."""
    r = Reader(up)
    head = r.until(b'\r\n\r\n', MAX_HEAD).decode('latin-1').split('\r\n')
    out = [head[0]] + [h for h in head[1:] if not h.lower().startswith('api-version:')] + [f'Api-Version: {API}']
    client.sendall(('\r\n'.join(out) + '\r\n\r\n').encode('latin-1') + bytes(r.buf))
    pipe(up, client)


RAW_STREAMS = ('application/vnd.docker.raw-stream', 'application/vnd.docker.multiplexed-stream')


def switch_or_close(up, client, reader):
    """An upgrade route turns raw only once dockerd has switched: 101, or a 200 raw stream (attach and exec start
    without an Upgrade header). No client byte after the request reaches dockerd before that. On any other answer
    (an error, exec start with Detach) dockerd keeps the connection open, as the gate asked to upgrade, so such a
    byte would be a request the gate never read: the answer is passed on with Connection: close and both sides
    close."""
    r = Reader(up)
    head = r.until(b'\r\n\r\n', MAX_HEAD).decode('latin-1').split('\r\n')
    fields = {}
    for line in head[1:]:
        name, _, value = line.partition(':')
        fields.setdefault(name.strip().lower(), []).append(value.strip(' \t'))
    status = (head[0].split(' ') + ['', ''])[1]
    kind = (fields.get('content-type') or [''])[0].split(';')[0].strip().lower()
    if status == '101' or status == '200' and kind in RAW_STREAMS:
        client.sendall(('\r\n'.join(head) + '\r\n\r\n').encode('latin-1') + bytes(r.buf))
        # Whatever the client sent after the request is the raw stream's first bytes.
        if reader.buf:
            up.sendall(bytes(reader.buf))
        t = threading.Thread(target=pipe, args=(client, up), daemon=True)
        t.start()
        pipe(up, client)
        t.join()
        return
    kept = [h for h in head[1:] if h.split(':', 1)[0].strip().lower() not in ('connection', 'upgrade')]
    client.sendall(('\r\n'.join([head[0], *kept, 'Connection: close']) + '\r\n\r\n').encode('latin-1'))
    length = (fields.get('content-length') or [None])[0]
    if 'chunked' in ','.join(fields.get('transfer-encoding', [])).lower():
        for piece in r.chunks():
            client.sendall(b'%x\r\n' % len(piece) + piece + b'\r\n')
        client.sendall(b'0\r\n\r\n')
    elif length is not None and re.fullmatch(r'\d{1,15}', length):
        for piece in r.sized(int(length)):
            client.sendall(piece)


def handle(client, upstream, table):
    up = None
    try:
        reader = Reader(client)
        try:
            method, target, headers = parse_head(reader.until(b'\r\n\r\n', MAX_HEAD))
            route, rest, query, framing = route_request(method, target, headers, table)
            body = b''
            if route.body == 'json':
                data = b''.join(take_limited(body_pieces(reader, framing), MAX_JSON))
                value = parse_json(data, route.rule or (lambda p, v: None), f'{method} {rest}')
                body = b'' if value is None else json.dumps(value, separators=(',', ':')).encode()
                framing = len(body)
            head = upstream_head(method, rest, query, headers, framing, route.upgrade)
        except Refused as e:
            refuse(client, str(e))
            return
        up = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            up.connect(upstream)
        except OSError as e:
            refuse(client, f'dockerd is not there ({e.strerror})')
            return
        up.sendall(head + body)
        if route.body == 'stream':
            for piece in body_pieces(reader, framing):
                if framing == 'chunked':
                    up.sendall(b'%x\r\n' % len(piece) + piece + b'\r\n')
                else:
                    up.sendall(piece)
            if framing == 'chunked':
                up.sendall(b'0\r\n\r\n')
        if rest == '/_ping':
            relay_ping(up, client)
        elif route.upgrade:
            switch_or_close(up, client, reader)
        else:
            pipe(up, client)
    except (OSError, Refused):
        pass
    finally:
        for s in (up, client):
            if s is not None:
                try:
                    s.close()
                except OSError:
                    pass


def take_limited(pieces, limit):
    total = 0
    for p in pieces:
        total += len(p)
        if total > limit:
            raise Refused(f'a JSON body over {limit} bytes')
        yield p


def check_upstream(upstream):
    """dockerd must serve API (between its MinAPIVersion and ApiVersion): else the gate does not start."""
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.connect(upstream)
    s.sendall(b'GET /version HTTP/1.1\r\nHost: docker\r\nConnection: close\r\n\r\n')
    data = b''
    while True:
        chunk = s.recv(65536)
        if not chunk:
            break
        data += chunk
    s.close()
    head, _, body = data.partition(b'\r\n\r\n')
    if b'transfer-encoding: chunked' in head.lower():
        out, rest = b'', body
        while True:
            size_line, _, rest = rest.partition(b'\r\n')
            size = int(size_line.split(b';')[0], 16)
            if size == 0:
                break
            out, rest = out + rest[:size], rest[size + 2:]
        body = out
    v = json.loads(body)

    def num(x):
        a, b = x.split('.')
        return int(a), int(b)
    if not num(v['MinAPIVersion']) <= num(API) <= num(v['ApiVersion']):
        raise SystemExit(f'dockergate: dockerd serves API {v["MinAPIVersion"]} to {v["ApiVersion"]}, not {API}')


def listener_from_systemd():
    if os.environ.get('LISTEN_PID') != str(os.getpid()) or os.environ.get('LISTEN_FDS') != '1':
        raise SystemExit('dockergate: no socket from systemd (LISTEN_FDS=1 for this process)')
    return socket.socket(fileno=3)


def serve(listener, upstream, job_dir):
    table = routes(job_dir)
    slots = threading.BoundedSemaphore(MAX_CONNECTIONS)
    while True:
        client, _ = listener.accept()
        slots.acquire()

        def run(c=client):
            try:
                handle(c, upstream, table)
            finally:
                slots.release()
        threading.Thread(target=run, daemon=True).start()


def main(argv):
    if len(argv) != 4 or argv[0] != '--upstream' or argv[2] != '--job-dir':
        raise SystemExit('usage: dockergate.py --upstream SOCKET --job-dir DIR')
    upstream, job_dir = argv[1], argv[3]
    if not re.fullmatch(r'(/[A-Za-z0-9._-]+)+', job_dir):
        raise SystemExit('dockergate: --job-dir must be a plain absolute path')
    check_upstream(upstream)
    serve(listener_from_systemd(), upstream, job_dir)


if __name__ == '__main__':
    main(sys.argv[1:])
