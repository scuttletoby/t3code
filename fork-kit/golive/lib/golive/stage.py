"""`t3-golive stage`: download, verify and extract a release archive into `golive.stageDir`.

Used directly (`t3-golive stage <version>`) and by `t3-golive rollout` when T3's `updateCommand` asks for a newer
release than what is already staged. Reads `golive.releaseBaseUrl` (must be https://, same layout as GitHub
releases and T3's `cliReleaseAssetUrl`: `<base>/v<version>/SHA256SUMS` and
`<base>/v<version>/t3-<version>-<platform>.tar.gz`).

Safety invariants:
- Idempotent: if `live.staged_build(stage_dir, version)` already passes, no release files change.
- Only `https://` requests and `https://` redirects are allowed (never downgrades to http or file).
- Archive SHA256 is verified against the release's `SHA256SUMS` before a single file is extracted.
- Extraction strips the top-level directory (`--strip-components=1`) and refuses absolute paths, `..`, symlinks,
  hardlinks, FIFOs and device nodes. Extracted files are re-verified byte-for-byte (`live.runtime_matches`).
- Writes happen in a private `.staging-<version>-*` temp directory under `stageDir` and swap into place atomically;
  `SHA256SUMS` merges the archive entry without discarding entries for other staged releases (such as W2/W3 builds).
- A killed run leaves only its `.staging-*` temp directory (cleaned on the next locked run) and never corrupts
  `stageDir/SHA256SUMS` or any previously staged release.
"""
import contextlib, fcntl, hashlib, os, re, shutil, stat, sys, tarfile, tempfile, urllib.error, urllib.parse, \
    urllib.request

from golive import coldcopy, journal, live
from golive.config import EXACT_VERSION

MB = 1024 * 1024
DOWNLOAD_TIMEOUT = 120
MAX_SUMS_BYTES = 1 * MB
MAX_ARCHIVE_BYTES = 2048 * MB
STAGE_MIN_BYTES = 1024 * MB  # conservative room for archive + extracted runtime beyond freeFloorMb
SUM_LINE = re.compile(r'^([0-9a-fA-F]{64})\s+\*?(\S.*)$')
STAGING_PREFIX = '.staging-'
STAGE_LOCK = 'stage.lock'


class _HttpsOnlyRedirect(urllib.request.HTTPRedirectHandler):
    """Allow only https:// redirects (e.g. github.com -> objects.githubusercontent.com); refuse any scheme change."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        resolved = urllib.parse.urljoin(req.full_url, newurl)
        parsed = urllib.parse.urlsplit(resolved)
        if parsed.scheme != 'https' or not parsed.hostname:
            raise urllib.error.URLError(f'refused redirect to non-https URL: {parsed.scheme or "unknown"}://')
        return super().redirect_request(req, fp, code, msg, headers, resolved)


def asset_url(base_url, version, filename):
    """`<base_url>/v<version>/<filename>`, preserving any query string (matching packages/shared/src/cliRelease.ts)."""
    parsed = urllib.parse.urlsplit(base_url)
    base_path = parsed.path.rstrip('/')
    extra = '/'.join(urllib.parse.quote(seg, safe='') for seg in (f'v{version}', filename))
    path = f'{base_path}/{extra}' if base_path else f'/{extra}'
    return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, path, parsed.query, ''))


def _download_bytes(url, max_bytes, timeout=DOWNLOAD_TIMEOUT):
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != 'https' or not parsed.hostname:
        raise journal.Refused(f'release URL must be https:// (got {parsed.scheme or "unknown"})')
    opener = urllib.request.build_opener(_HttpsOnlyRedirect())
    req = urllib.request.Request(url, headers={'User-Agent': 't3-golive/1'})
    try:
        with opener.open(req, timeout=timeout) as resp:
            final_scheme = urllib.parse.urlsplit(resp.geturl()).scheme
            if final_scheme != 'https':
                raise journal.Refused(f'refused non-https response URL ({final_scheme})')
            data = resp.read(max_bytes + 1)
    except (urllib.error.URLError, OSError, TimeoutError) as e:
        raise journal.Refused(f'download {url} failed: {e}') from None
    if len(data) > max_bytes:
        raise journal.Refused(f'{url} exceeds {max_bytes // MB} MB limit')
    return data


def _download_file(url, dest_path, max_bytes, timeout=DOWNLOAD_TIMEOUT):
    """Download `url` to `dest_path` while hashing SHA256; returns (bytes_written, sha256_hex)."""
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != 'https' or not parsed.hostname:
        raise journal.Refused(f'release URL must be https:// (got {parsed.scheme or "unknown"})')
    opener = urllib.request.build_opener(_HttpsOnlyRedirect())
    req = urllib.request.Request(url, headers={'User-Agent': 't3-golive/1'})
    h = hashlib.sha256()
    total = 0
    try:
        with opener.open(req, timeout=timeout) as resp:
            final_scheme = urllib.parse.urlsplit(resp.geturl()).scheme
            if final_scheme != 'https':
                raise journal.Refused(f'refused non-https response URL ({final_scheme})')
            with open(dest_path, 'wb') as out:
                while True:
                    chunk = resp.read(1 << 20)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > max_bytes:
                        raise journal.Refused(f'{url} exceeds {max_bytes // MB} MB limit')
                    h.update(chunk)
                    out.write(chunk)
                out.flush()
                os.fsync(out.fileno())
    except journal.Refused:
        raise
    except (urllib.error.URLError, OSError, TimeoutError) as e:
        raise journal.Refused(f'download {url} failed: {e}') from None
    return total, h.hexdigest()


def _parse_sums(text):
    listed = {}
    for line in text.splitlines():
        m = SUM_LINE.match(line.strip())
        if m:
            listed[m.group(2)] = m.group(1).lower()
    return listed


def _safe_extract(archive_path, dest_dir):
    """Extract a release `.tar.gz` into `dest_dir` stripping the single top-level directory (`--strip-components=1`).
    Refuses any absolute path, `..` traversal, symlink, hardlink or special file."""
    os.makedirs(dest_dir, mode=0o755, exist_ok=True)
    dest_real = os.path.realpath(dest_dir)
    count = 0
    try:
        with tarfile.open(archive_path, mode='r:gz') as tar:
            for member in tar:
                parts = member.name.split('/', 1)
                if len(parts) < 2 or not parts[1]:
                    if member.isdir():
                        continue
                    raise journal.Refused(f'unexpected top-level entry in archive: {member.name!r}')
                rel = parts[1].rstrip('/')
                if not rel:
                    continue
                if rel.startswith('/') or '..' in rel.split('/'):
                    raise journal.Refused(f'unsafe path in archive: {member.name!r}')
                if member.isdir():
                    target = os.path.join(dest_dir, rel)
                    os.makedirs(target, mode=0o755, exist_ok=True)
                    continue
                if not member.isfile():
                    raise journal.Refused(f'archive holds non-file entry {rel!r} (type {member.type!r})')
                target = os.path.join(dest_dir, rel)
                parent = os.path.dirname(target)
                os.makedirs(parent, mode=0o755, exist_ok=True)
                if os.path.commonpath([dest_real, os.path.realpath(parent)]) != dest_real:
                    raise journal.Refused(f'archive entry escapes target folder: {rel!r}')
                src = tar.extractfile(member)
                if src is None:
                    raise journal.Refused(f'cannot read archive entry {rel!r}')
                with src, open(target, 'wb') as out:
                    shutil.copyfileobj(src, out, length=1 << 20)
                mode = 0o755 if (member.mode & 0o111) else 0o644
                os.chmod(target, mode)
                count += 1
    except journal.Refused:
        raise
    except (tarfile.TarError, EOFError, OSError) as e:
        raise journal.Refused(f'cannot extract {archive_path}: {e}') from None
    if count == 0:
        raise journal.Refused(f'{archive_path} contained no files')


def _merge_sums(stage_dir, archive_name, expected_sha, tmp_dir):
    """Atomically update `<stage_dir>/SHA256SUMS`, keeping entries for all other archives intact."""
    sums_path = os.path.join(stage_dir, 'SHA256SUMS')
    kept = []
    try:
        with open(sums_path, encoding='utf-8') as f:
            for line in f:
                m = SUM_LINE.match(line.strip())
                if m and m.group(2) == archive_name:
                    continue
                if line.strip():
                    kept.append(line.rstrip('\n'))
    except FileNotFoundError:
        pass
    kept.append(f'{expected_sha}  {archive_name}')
    staged_sums = os.path.join(tmp_dir, 'SHA256SUMS')
    with open(staged_sums, 'w', encoding='utf-8') as f:
        f.write('\n'.join(kept) + '\n')
        f.flush()
        os.fsync(f.fileno())
    os.chmod(staged_sums, 0o644)
    os.replace(staged_sums, sums_path)
    _fsync_dir(stage_dir)


def _fsync_dir(path):
    try:
        fd = os.open(path, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError:
        pass


def _clean_stale_staging(stage_dir):
    """Remove leftover `.staging-*` directories from killed stage runs (called only under the stage lock)."""
    try:
        names = os.listdir(stage_dir)
    except OSError:
        return
    for name in names:
        if not name.startswith(STAGING_PREFIX):
            continue
        p = os.path.join(stage_dir, name)
        try:
            st = os.lstat(p)
            if stat.S_ISDIR(st.st_mode):
                shutil.rmtree(p, ignore_errors=True)
        except OSError:
            pass


@contextlib.contextmanager
def _stage_lock(state_dir, create=True):
    """Exclusive flock on `<stateDir>/stage.lock` so two stage runs never race on `stageDir` or `SHA256SUMS`."""
    if create:
        os.makedirs(state_dir, mode=0o700, exist_ok=True)
    path = os.path.join(state_dir, STAGE_LOCK)
    try:
        fd = os.open(path, (os.O_CREAT | os.O_RDWR if create else os.O_RDONLY) | os.O_NOFOLLOW, 0o600)
    except FileNotFoundError:
        if create:
            raise
        yield  # read-only preview on an old installation without a lock file
        return
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise journal.Busy(f'another golive stage run holds {path}') from None
        yield
    finally:
        os.close(fd)


def _archive_name(target):
    key = live.platform_key()
    if key is None or key.startswith('win32'):
        raise journal.Refused(f'no release archive for this machine ({sys.platform})')
    return f't3-{target}-{key}.tar.gz'


def _listed_sha(cfg, target, archive_name, get_bytes):
    """This archive's sha256 in the release's SHA256SUMS at golive.releaseBaseUrl, or Refused when it lists none."""
    sums_url = asset_url(cfg.release_base_url, target, 'SHA256SUMS')
    listed = _parse_sums(get_bytes(sums_url, MAX_SUMS_BYTES).decode('utf-8', errors='replace'))
    if archive_name not in listed:
        raise journal.Refused(f'{archive_name} is not listed in {sums_url}')
    return listed[archive_name]


def published(cfg, version, fetch_bytes=None):
    """None when golive.releaseBaseUrl publishes this machine's archive of `version` (its SHA256SUMS lists it), else
    why not. Reads only SHA256SUMS (at most MAX_SUMS_BYTES)."""
    try:
        _listed_sha(cfg, version, _archive_name(version), _download_bytes if fetch_bytes is None else fetch_bytes)
    except journal.Refused as e:
        return f'{e}: golive.releaseBaseUrl does not publish t3 {version} for this machine'
    return None


def ensure_staged(cfg, version=None, say=print, fetch_bytes=None, fetch_file=None):
    """Ensure `version` (default `cfg.target_version`) is staged in `cfg.stage_dir`, matching its SHA256SUMS line
    and extracted byte-for-byte. Returns `(binary_path, archive_sha256, downloaded_bool)`.
    Idempotent: if already staged and valid, does no network I/O and returns `(binary, sha, False)`.
    A disk error (a full disk, a folder it may not write) is Refused naming the path: staging changes nothing live."""
    try:
        return _ensure_staged(cfg, version, say, fetch_bytes, fetch_file)
    except OSError as e:
        raise journal.Refused(f'staging t3 {cfg.target_version if version is None else version} in {cfg.stage_dir} '
                              f'failed: {e}; nothing live was changed') from None


def _ensure_staged(cfg, version, say, fetch_bytes, fetch_file):
    target = cfg.target_version if version is None else version
    if not isinstance(target, str) or not EXACT_VERSION.match(target):
        raise journal.Refused(f'{target!r} is not an exact version')
    try:
        # A cache hit must not race a prune while checking the archive and extracted files.
        with _stage_lock(cfg.state_dir, create=cfg.keep_staged is not None):
            binary, sha = live.staged_build(cfg.stage_dir, target)
            return binary, sha, False
    except live.NotLive:
        pass
    if not cfg.release_base_url:
        raise journal.Refused(f't3 {target} is not staged in {cfg.stage_dir}, and golive.releaseBaseUrl is not set '
                              'in the machine file')
    archive_name = _archive_name(target)
    if os.path.islink(cfg.stage_dir):
        raise journal.Refused(f'{cfg.stage_dir} is a link: stageDir must be a real folder')
    os.makedirs(cfg.stage_dir, mode=0o700, exist_ok=True)
    floor, floor_why = coldcopy.floor_bytes(cfg, cfg.stage_dir)
    need = floor + STAGE_MIN_BYTES
    have = coldcopy._free_bytes(cfg.stage_dir)
    if have < need:
        raise journal.Refused(f'{cfg.stage_dir}: {have // MB} MB free, needs {need // MB} MB to stage t3 {target} '
                              f'(stage {STAGE_MIN_BYTES // MB} MB + {floor_why})')
    get_bytes = _download_bytes if fetch_bytes is None else fetch_bytes
    get_file = _download_file if fetch_file is None else fetch_file
    with _stage_lock(cfg.state_dir):
        # Re-check under the lock in case a concurrent stage just finished.
        try:
            binary, sha = live.staged_build(cfg.stage_dir, target)
            return binary, sha, False
        except live.NotLive:
            pass
        _clean_stale_staging(cfg.stage_dir)
        tmp = tempfile.mkdtemp(prefix=f'{STAGING_PREFIX}{target}-', dir=cfg.stage_dir)
        try:
            say(f'staging t3 {target}: downloading SHA256SUMS')
            expected_sha = _listed_sha(cfg, target, archive_name, get_bytes)
            archive_url = asset_url(cfg.release_base_url, target, archive_name)
            tmp_archive = os.path.join(tmp, archive_name)
            say(f'staging t3 {target}: downloading {archive_name}')
            _, actual_sha = get_file(archive_url, tmp_archive, MAX_ARCHIVE_BYTES)
            if actual_sha != expected_sha:
                raise journal.Refused(f'{archive_name} checksum mismatch: got {actual_sha}, expected {expected_sha}')
            os.chmod(tmp_archive, 0o644)
            tmp_extracted = os.path.join(tmp, 'extracted')
            say(f'staging t3 {target}: extracting and verifying {archive_name}')
            _safe_extract(tmp_archive, tmp_extracted)
            try:
                checked_sha = live.runtime_matches(tmp_archive, tmp_extracted)
            except live.NotLive as e:
                raise journal.Refused(f'extracted {archive_name} failed verification: {e}') from None
            if checked_sha != expected_sha:
                raise journal.Refused(f'{archive_name} changed during extraction ({checked_sha} != {expected_sha})')
            final_archive = os.path.join(cfg.stage_dir, archive_name)
            os.replace(tmp_archive, final_archive)
            final_dir = os.path.join(cfg.stage_dir, target)
            if os.path.lexists(final_dir):
                os.rename(final_dir, os.path.join(tmp, 'replaced-old'))
            os.rename(tmp_extracted, final_dir)
            _merge_sums(cfg.stage_dir, archive_name, expected_sha, tmp)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        try:
            binary, sha = live.staged_build(cfg.stage_dir, target)
        except live.NotLive as e:
            raise journal.Refused(f'staged t3 {target} failed final check: {e}') from None
        if sha != expected_sha:
            raise journal.Refused(f'staged t3 {target} hash changed ({sha} != {expected_sha})')
        say(f'staged t3 {target}: {binary} (sha256 {sha[:12]}...)')
        return binary, sha, True
