"""user_kit: what the installers of the per-user kits share (fork-kit/common/README.md, "Kits one user installs").

    with user_kit.Install(folder) as kit:
        check(kit.stage({'bin/tool': source, ...}))     # the new copy beside the old one; check may raise
        kit.switch()                                    # the whole folder, in one step
        kit.timer('tool.timer', {path: text, ...}, systemctl)

State: any error inside the block puts back every file, link and folder it changed and the error goes on. A stop
half-way (power, SIGKILL) leaves one whole copy, the old or the new one; what it left beside that copy goes at the
start of the next install. Run again: the same result, and a timer somebody turned off stays off.
"""
import ctypes, os, shutil, sys

FIRST = '.first-install'     # beside a timer unit whose first start is not done yet


def remove(path):
    if os.path.isdir(path) and not os.path.islink(path):
        shutil.rmtree(path)
    elif os.path.lexists(path):
        os.unlink(path)


def exchange(a, b):
    """Swaps two paths in one step (Linux renameat2). False, and nothing changed, where the system cannot."""
    if not sys.platform.startswith('linux'):
        return False
    try:
        renameat2 = ctypes.CDLL(None).renameat2
    except (OSError, AttributeError):
        return False
    at_cwd, swap = -100, 2
    return renameat2(at_cwd, os.fsencode(a), at_cwd, os.fsencode(b), swap) == 0


def write(path, data, mode=None):
    """Whole or not at all. data: text or bytes."""
    part = path + '.part'
    try:
        with open(part, 'wb') as f:
            f.write(data.encode() if isinstance(data, str) else data)
        if mode is not None:
            os.chmod(part, mode)
        os.replace(part, path)
    except BaseException:
        remove(part)
        raise


ALIGN_AGENT = ('Library', 'LaunchAgents', 'fork-kit.fork-align.plist')    # gardener-user-install: fork-align on a Mac


def follows(home, platform=sys.platform):
    """One line for the end of an install on a machine where nothing brings the kit to the next release; '' elsewhere."""
    if platform == 'win32':
        return ('This copy does not follow new releases: fork-align does not run on Windows yet. Run this installer '
                'again to update it.')
    if platform == 'darwin' and not os.path.lexists(os.path.join(home, *ALIGN_AGENT)):
        return ('This copy does not follow new releases: fork-align is not installed on this Mac '
                '(fork-kit/gardener/README.md, macOS). Until then run this installer again to update it.')
    return ''


class Install:
    def __init__(self, folder):
        self.folder, self.new, self.old = folder, folder + '.new', folder + '.old'
        self.before, self.made = {}, []
        self.placed, self.aside = False, None        # the new copy is in place; where the one before it waits
        self.systemctl = self.enabling = None

    def __enter__(self):
        """Tidies what a stopped install left: where a system cannot swap in one step, the only whole copy may be
        the one set aside."""
        if os.path.lexists(self.old) and not os.path.lexists(self.folder):
            os.rename(self.old, self.folder)
        remove(self.old)
        remove(self.new)
        return self

    def __exit__(self, kind, error, trace):
        if kind is None:
            for left in (self.old, self.new):
                shutil.rmtree(left, ignore_errors=True)      # one that stays goes at the next install
            return
        try:
            self._back()
        except OSError as left:
            raise OSError(f'{error}; what this install changed could not all be put back ({left})') from error

    def _folder_of(self, path):
        folder, made = os.path.dirname(path), []
        while not os.path.isdir(folder):
            made.append(folder)
            folder = os.path.dirname(folder)
        for name in reversed(made):
            os.mkdir(name)
            self.made.append(name)

    def stage(self, files):
        """{path in the kit: its source file, or its bytes} as a folder beside the installed one. Returns it."""
        for name, source in files.items():
            path = os.path.join(self.new, *name.split('/'))
            self._folder_of(path)
            if isinstance(source, bytes):
                write(path, source)
            else:
                shutil.copy2(source, path)
        return self.new

    def switch(self):
        """The staged folder becomes the installed one; the old one is kept until the block ends."""
        if os.path.lexists(self.folder):
            if exchange(self.new, self.folder):
                self.aside = self.new
                return
            os.rename(self.folder, self.old)
            self.aside = self.old
        os.rename(self.new, self.folder)
        self.placed = True

    def _remember(self, path):
        """What is at `path` now. One that cannot be read fails the install before it is changed."""
        if path in self.before:
            return
        if os.path.islink(path):
            self.before[path] = ('link', os.readlink(path), None)
        elif os.path.lexists(path):
            with open(path, 'rb') as f:
                self.before[path] = ('file', f.read(), os.stat(path).st_mode & 0o7777)
        else:
            self.before[path] = None

    def write(self, path, data, mode=None):
        self._remember(path)
        self._folder_of(path)
        write(path, data, mode)

    def put(self, path, data, mode=None):
        """write(), on disk before the next step: a power cut must not leave a job that names an empty file. A file
        that is right already is left alone."""
        if os.path.isfile(path) and not os.path.islink(path):
            with open(path, 'rb') as f:
                if f.read() == data and mode in (None, os.stat(path).st_mode & 0o7777):
                    return
        self.write(path, data, mode)
        for name in (path, os.path.dirname(path)):
            fd = os.open(name, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)

    def link(self, target, path):
        """In one step: a command that is a link is never missing while it is updated."""
        self._remember(path)
        self._folder_of(path)
        remove(path + '.part')
        os.symlink(target, path + '.part')
        os.replace(path + '.part', path)

    def unlink(self, path):
        self._remember(path)
        remove(path)

    def timer(self, name, units, systemctl):
        """Writes the systemd user units ({path: text}) and starts the timer `name` on its first install only: an
        update leaves it on or off, as it was. systemctl(*args, must=True) runs `systemctl --user` and raises on a
        failure unless must=False. Returns whether the timer is on."""
        unit = next(path for path in units if os.path.basename(path) == name)
        mark = unit + FIRST
        if not os.path.lexists(unit):
            self.write(mark, '')                 # an install stopped before the start is still the first one
        first = os.path.lexists(mark)
        self.systemctl = systemctl
        for path, text in units.items():
            self.write(path, text)
        systemctl('daemon-reload')
        if first:
            self.enabling = name
            systemctl('enable', '--now', name)
            self.unlink(mark)
            return True
        return systemctl('is-active', '--quiet', name, must=False).returncode == 0

    def _back(self):
        """Everything put back that can be; the first that cannot is raised after the rest."""
        failed = None
        if self.enabling:
            self.systemctl('disable', '--now', self.enabling, must=False)
        for path, was in self.before.items():
            try:
                if was is None:
                    remove(path)
                elif was[0] == 'link':
                    remove(path)
                    os.symlink(was[1], path)
                else:
                    write(path, was[1], was[2])
            except OSError as ex:
                failed = failed or ex
        try:
            if self.aside:
                if os.path.lexists(self.folder) and not exchange(self.aside, self.folder):
                    os.rename(self.folder, self.old if self.aside == self.new else self.new)
                if not os.path.lexists(self.folder):
                    os.rename(self.aside, self.folder)
            elif self.placed:
                remove(self.folder)
            remove(self.old)
            remove(self.new)
            for folder in reversed(self.made):
                if os.path.isdir(folder) and not os.listdir(folder):
                    os.rmdir(folder)
        except OSError as ex:
            failed = failed or ex
        if self.systemctl:
            self.systemctl('daemon-reload', must=False)
        if failed:
            raise failed
