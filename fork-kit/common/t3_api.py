"""t3_api: the one client of T3's fork routes that host kits call (fork-kit/common/README.md, "T3's message route").

The slot filler starts tasks and sends its idle alarm through it, and unit-watch sends its failed-unit alerts
through notify(): one message into a T3 thread, queued after that thread's run, the same way for both.

  Client(url, token_file, timeout)   T3's loopback origin, the file holding a session token (mode 600), seconds
  Client._call(method, path, body)   (HTTP status, JSON answer); a refusal T3 explains (400, 404, 409 with
                                     state "refused") is an answer, anything else raises ApiError
  Client.notify(thread, request_id, text)
                                     one message into that thread: {'state': 'sent'} or {'state': 'refused',
                                     'code', 'message'}; the same request id is one message within T3's
                                     30-minute wake window
  ApiError                           no answer: T3 down, a 5xx, a bad or unreadable token file; `transient` is True
                                     when T3 was not reached or said 5xx (a later try can do it)

The token needs the scopes orchestration:read and orchestration:operate (`t3 auth session issue --scopes
orchestration:read,orchestration:operate --token-only`). Plain Python 3 standard library."""
import http.client, ipaddress, json, os, urllib.error, urllib.parse, urllib.request

DEFAULT_URL = 'http://127.0.0.1:3773'
NOTIFY_PATH = '/api/fork/delegate/notify'
NOTIFY_MAX = 1500   # the server's NOTIFY_TEXT_MAX (apps/server/src/fork/fillerDelegate.ts): a longer text is cut


class ApiError(Exception):
    """No answer from T3 (down, 5xx, unreadable): nothing is known. `code` is the refusal code when T3 answered one
    (`parent_missing`: that thread is gone or archived); `children` what T3 still lists under that gone thread (the
    slot filler's), or None. `transient`: T3 was not reached, its answer broke off, or it said 5xx; False for what a
    retry does not mend (a token T3 does not take, a token file or URL that cannot be used). `timeout`: T3 took the
    call but gave no answer within the client's timeout (it may still act on it)."""

    def __init__(self, message, code=None, children=None, transient=False, timeout=False):
        super().__init__(message)
        self.transient = transient
        self.timeout = timeout
        self.code = code
        self.children = children


class Client:
    def __init__(self, url=None, token_file=None, timeout=90):
        self.url = (url or DEFAULT_URL).rstrip('/')
        self.token_file = token_file
        self.timeout = float(timeout or 90)
        # T3 on this machine is never reached through a proxy (http_proxy in the user manager's environment would
        # get the bearer token): urllib's own opener honours it for 127.0.0.1 too
        self.open = (urllib.request.build_opener(urllib.request.ProxyHandler({})).open if _loopback(self.url)
                     else urllib.request.urlopen)

    def _token(self):
        try:
            with open(self.token_file) as f:
                mode = os.fstat(f.fileno()).st_mode & 0o777
                if mode & 0o077:
                    raise ApiError(f'token file {self.token_file} can be read by group or others (mode '
                                   f'{mode:o}); run chmod 600 on it')
                t = f.read().strip()
        except OSError as e:
            raise ApiError(f'token file {self.token_file} unreadable ({e.strerror})')
        if not t:
            raise ApiError(f'token file {self.token_file} is empty')
        return t

    def _call(self, method, path, body=None):
        req = urllib.request.Request(self.url + path, method=method,
                                     data=None if body is None else json.dumps(body).encode(),
                                     headers={'authorization': 'Bearer ' + self._token(),
                                              'content-type': 'application/json'})
        try:
            with self.open(req, timeout=self.timeout) as r:
                return r.status, json.loads(r.read() or b'{}')
        except urllib.error.HTTPError as e:
            try:
                data = json.loads(e.read() or b'{}')
            except (OSError, ValueError, http.client.HTTPException):
                data = {}
            if e.code in (400, 404, 409) and isinstance(data, dict) and data.get('state') == 'refused':
                return e.code, data
            raise ApiError(f'{method} {path}: HTTP {e.code}', transient=e.code >= 500)
        except (OSError, ValueError, http.client.HTTPException) as e:
            raise ApiError(f'{method} {path}: {e}', transient=_not_reached(e),
                           timeout=isinstance(getattr(e, 'reason', e), TimeoutError))

    def notify(self, thread, request_id, text):
        """One message into `thread` (queued after its run): {'state': 'sent'} or a refusal. T3 sends one message
        per request id within its 30-minute wake window: a retry inside it is the same message, a later one a new."""
        return self._call('POST', NOTIFY_PATH, {'parentThreadId': thread, 'requestId': request_id, 'text': text})[1]


def _not_reached(e):
    """True for a connection that failed, timed out or broke off; False for a URL that cannot be used (urllib gives
    its reason as text) or an answer that is not JSON."""
    if isinstance(e, urllib.error.URLError):
        e = e.reason
    return isinstance(e, (OSError, http.client.IncompleteRead, http.client.BadStatusLine))


def _loopback(url):
    host = urllib.parse.urlsplit(url).hostname or ''
    if host == 'localhost':
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


__all__ = ['DEFAULT_URL', 'NOTIFY_PATH', 'NOTIFY_MAX', 'ApiError', 'Client']
