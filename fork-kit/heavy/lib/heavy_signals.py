"""heavy_signals: heavy's one wait for blocked signals (bin/heavy and lib/heavy_queue.py both use it).

CPython 3.12 signal.sigtimedwait returns a siginfo built from uninitialised memory when an EINTR ends the wait after
its deadline (the process stopped and continued: SIGSTOP/SIGCONT, a cgroup freeze and thaw; skyrpg #2647), and that
garbage can name any signal. So heavy calls libc sigtimedwait itself, with a zeroed siginfo that is read only when
the call returned a signal, and runs its own EINTR and deadline loop. A siginfo that does not name the signal the call
returned, or names none of the wanted ones, still counts as a timeout. The wait is Linux only (heavy needs systemd);
a C library without sigtimedwait (macOS) still loads this module, so commands that never wait (`heavy facts`,
t3-capacity) work there, and wait_signal fails with OSError ENOSYS. Plain Python 3 standard library.
"""
import collections, ctypes, errno, os, time

SigInfo = collections.namedtuple('SigInfo', 'si_signo si_errno si_code si_pid si_uid')


class _Timespec(ctypes.Structure):
    _fields_ = [('tv_sec', ctypes.c_long), ('tv_nsec', ctypes.c_long)]


class _SigInfoT(ctypes.Structure):
    # the kernel's siginfo_t is 128 bytes: signo, errno, code, then (aligned to a pointer) the union, whose kill
    # member starts with pid and uid
    _pad = [('_pad', ctypes.c_int)] if ctypes.sizeof(ctypes.c_void_p) == 8 else []
    _fields_ = ([('si_signo', ctypes.c_int), ('si_errno', ctypes.c_int), ('si_code', ctypes.c_int)] + _pad
                + [('si_pid', ctypes.c_int), ('si_uid', ctypes.c_uint)])
    _fields_.append(('_rest', ctypes.c_ubyte * (128 - 12 - 4 * len(_pad) - 8)))


_SigSetT = ctypes.c_ubyte * 128       # glibc's sigset_t (1024 bits); filled by sigemptyset/sigaddset

_libc = ctypes.CDLL(None, use_errno=True)
_sigtimedwait = getattr(_libc, 'sigtimedwait', None)
if _sigtimedwait is not None:
    _sigtimedwait.argtypes = [ctypes.c_void_p, ctypes.POINTER(_SigInfoT), ctypes.POINTER(_Timespec)]
    _sigtimedwait.restype = ctypes.c_int


def _sigset(wanted):
    s = _SigSetT()
    _libc.sigemptyset(ctypes.byref(s))
    for sig in wanted:
        if _libc.sigaddset(ctypes.byref(s), int(sig)) != 0:
            raise ValueError(f'signal number {int(sig)} out of range')
    return s


def wait_signal(wanted, timeout=None, monotonic=time.monotonic):
    """The SigInfo of one of the blocked signals `wanted` that came within `timeout` seconds (None: no limit), else
    None. An EINTR (a Python handler's signal, a stop and continue) waits again for the rest of the time; Python's
    handlers run first, as signal.sigtimedwait does."""
    if _sigtimedwait is None:
        raise OSError(errno.ENOSYS, 'this C library has no sigtimedwait: heavy waits for signals on Linux only')
    wanted = [int(s) for s in wanted]
    sigset = _sigset(wanted)
    deadline = None if timeout is None else monotonic() + max(0.0, timeout)
    while True:
        ts = None
        if deadline is not None:
            left = max(0.0, deadline - monotonic())
            ts = _Timespec(int(left), int((left - int(left)) * 1e9))
        info = _SigInfoT()
        got = _sigtimedwait(ctypes.byref(sigset), ctypes.byref(info), None if ts is None else ctypes.byref(ts))
        if got > 0:
            if got != info.si_signo or got not in wanted:
                return None
            return SigInfo(info.si_signo, info.si_errno, info.si_code, info.si_pid, info.si_uid)
        err = ctypes.get_errno()
        if err == errno.EAGAIN:
            return None
        if err != errno.EINTR:
            raise OSError(err, os.strerror(err))
        ctypes.pythonapi.PyErr_CheckSignals()      # a handler that raises (KeyboardInterrupt) raises here
        if deadline is not None and monotonic() >= deadline:
            return None

