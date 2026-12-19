"""One SNTP question to each time server (RFC 4330): the local clock's offset from it. Plain standard library."""
import socket, struct, threading, time

NTP_EPOCH = 2208988800      # seconds from 1900-01-01 (NTP) to 1970-01-01 (Unix)


def to_ntp(t):
    seconds = int(t)
    return struct.pack('!II', (seconds + NTP_EPOCH) & 0xffffffff, int((t - seconds) * 2 ** 32) & 0xffffffff)


def from_ntp(raw):
    seconds, fraction = struct.unpack('!II', raw)
    return seconds - NTP_EPOCH + fraction / 2 ** 32


def request(t1):
    """A client request (leap 0, version 4, mode 3) whose transmit time is t1: the server echoes it back."""
    return b'\x23' + bytes(39) + to_ntp(t1)


def offset(sent, reply, t1, t4):
    """Server time minus local time, in seconds, from a reply to `sent` (sent at local t1, received at t4).
    ValueError when the reply is not a usable answer to that request."""
    if len(reply) < 48:
        raise ValueError(f'short reply ({len(reply)} bytes)')
    leap, mode, stratum = reply[0] >> 6, reply[0] & 7, reply[1]
    if mode != 4:
        raise ValueError(f'not a server reply (mode {mode})')
    if leap == 3 or not 1 <= stratum <= 15:
        raise ValueError(f'server not synchronised (leap {leap}, stratum {stratum})')
    if reply[24:32] != sent[40:48]:
        raise ValueError('reply does not answer this request')
    if reply[40:48] == bytes(8):
        raise ValueError('reply has no transmit time')
    t2, t3 = from_ntp(reply[32:40]), from_ntp(reply[40:48])
    return ((t2 - t1) + (t3 - t4)) / 2


def query(server, timeout):
    """The offset from one server, or an exception. t4 is t1 plus the monotonic time the question took, so a clock
    step while it waits cannot change the answer."""
    family, kind, proto, _, addr = socket.getaddrinfo(server, 123, type=socket.SOCK_DGRAM)[0]
    with socket.socket(family, kind, proto) as s:
        start, t1 = time.monotonic(), time.time()
        sent = request(t1)
        s.sendto(sent, addr)
        while True:
            left = start + timeout - time.monotonic()
            if left <= 0:
                raise TimeoutError(f'no answer within {timeout:g} s')
            s.settimeout(left)
            data, source = s.recvfrom(512)
            if source[:2] == addr[:2]:
                return offset(sent, data, t1, t1 + (time.monotonic() - start))


def ask_all(servers, timeout=3.0):
    """[(server, offset or None, why)] for every server, asked at once; a server whose name does not resolve
    within the time left counts as no answer (its thread is left behind, as a daemon)."""
    results = {}

    def ask(name):
        try:
            results[name] = (query(name, timeout), '')
        except Exception as ex:     # noqa: BLE001 - one server's failure is that server's answer
            results[name] = (None, f'{type(ex).__name__}: {ex}')

    threads = [threading.Thread(target=ask, args=(name,), daemon=True) for name in servers]
    for t in threads:
        t.start()
    end = time.monotonic() + timeout + 5
    for t in threads:
        t.join(max(0.0, end - time.monotonic()))
    return [(name,) + results.get(name, (None, 'no answer (name lookup hung)')) for name in servers]
