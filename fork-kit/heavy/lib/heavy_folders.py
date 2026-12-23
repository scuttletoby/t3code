"""heavy_folders: the one way the heavy kit makes its own state folders (#2189, #2639).

os.makedirs(path, mode=0o700) gives that mode only to the last folder: every folder above it that it makes gets the
umask's mode, so under umask 002 (the usual login umask with a private group) a fresh home's ~/.local and
~/.local/state came out 775, and heavy then refused that ~/.local as its second notes folder for docker-label
(bin/heavy own_folder: no one else may write it) on every run. private_folders makes each missing folder 0700 itself.
Folders that already exist keep their mode: heavy never changes a folder it did not make. Plain Python 3 standard
library.
"""
import os


def private_folders(path):
    """os.makedirs(path, mode=0o700, exist_ok=True), but every folder it makes, the ones above `path` too, is 0700
    whatever the umask. Raises like os.makedirs: FileExistsError when `path` is there but is not a folder, OSError
    when a folder cannot be made. Two callers at once are fine: a folder made by the other one in between counts."""
    path = os.path.abspath(path)
    missing = []
    at = path
    while not os.path.isdir(at):
        missing.append(at)
        up = os.path.dirname(at)
        if up == at:
            break
        at = up
    for folder in reversed(missing):
        try:
            os.mkdir(folder, 0o700)     # 0700 less the umask: a umask only takes bits away, never group or other ones
        except FileExistsError:
            if not os.path.isdir(folder):
                raise
