#!/usr/bin/env python3
"""Every pinned release download in the fork's workflows and fork-ci's actions (gitleaks, actionlint, shellcheck): one curl with the same
bounded retries on every error (GitHub's release downloads now and then answer 403, 429 or 5xx for a moment, which
curl's plain --retry does not retry for a 403), then the pinned SHA256 checked before anything is unpacked, so a
mismatch fails the step, and every gitleaks step has the same pin. End to end: each step's own run text, against a local HTTP server that answers with errors
first (a curl on PATH sends the step's own flags there instead of to github.com). Nothing reaches GitHub.
The secret-scan action's other steps too, each its own run text: the checkout's token taken out of the git config, the
earlier heads handed over in a file (each once, any length), none looked up for a pull request from another repository,
and the token given back for this repository's URL only.
Run: python3 <this>. Needs PyYAML."""
import concurrent.futures, fcntl, functools, gzip, hashlib, lzma, http.server, io, os, pathlib, re, shutil, subprocess, sys, tarfile, tempfile
import threading, unittest

import yaml

sys.dont_write_bytecode = True
ROOT = pathlib.Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github/workflows"
ACTIONS = ROOT / "fork-ci/actions"
# The one download line every such step uses, flags in this order.
CURL = ('curl -fsSL --retry 5 --retry-all-errors --retry-max-time 120 --connect-timeout 20 --max-time 120 \\\n'
        '-o "$RUNNER_TEMP/$archive" \\\n')
CHECK = 'echo "$SHA256  $RUNNER_TEMP/$archive" | sha256sum -c -\n'
REAL_CURL = shutil.which("curl")
FAKE_TOOL = b"#!/bin/sh\nexit 0\n"
VERSION = "9.9.9"


def download_steps():
    """(label, step) for every step of a fork workflow or a fork-ci composite action whose run downloads a GitHub
    release."""
    found = []
    for path in sorted(WORKFLOWS.glob("fork-*.y*ml")):
        wf = yaml.safe_load(path.read_text())
        for job_id, job in (wf.get("jobs") or {}).items():
            for step in job.get("steps") or []:
                if "releases/download/" in str(step.get("run", "")):
                    found.append((f"{path.name}/{job_id}/{step.get('name')}", step))
    for path in sorted(ACTIONS.glob("*/action.y*ml")):
        for step in (yaml.safe_load(path.read_text()).get("runs") or {}).get("steps") or []:
            if "releases/download/" in str(step.get("run", "")):
                found.append((f"{path.parent.name}/{step.get('name')}", step))
    return found


# The release under test, not a pinned tool: a new version each run, so its checksums come from GitHub's own digest of
# each asset (the plan job's outputs) and not from the file. UnderTest holds it to the same flags and to that check.
UNDER_TEST = "fork-windows-install.yml/install/Download the installers under test"


def pinned_steps():
    return [(label, step) for label, step in download_steps() if label != UNDER_TEST]


def dedent(run):
    return "\n".join(line.strip() if line.startswith(" ") else line for line in run.split("\n"))


@functools.cache
def archive_bytes(xz):
    """The same bytes every call (the checksum the step checks is taken from them)."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for name in ("gitleaks", "actionlint", f"shellcheck-v{VERSION}/shellcheck"):
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(FAKE_TOOL), 0o755
            tar.addfile(info, io.BytesIO(FAKE_TOOL))
    return lzma.compress(buf.getvalue()) if xz else gzip.compress(buf.getvalue(), mtime=0)


class Server:
    """Answers the given status codes first, one per request, then the archive (by the path's extension)."""

    def __init__(self, errors):
        self.errors, self.requests = list(errors), 0
        server = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                server.requests += 1
                if server.errors:
                    code = server.errors.pop(0)
                    self.send_response(code)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                body = archive_bytes(self.path.endswith(".xz"))
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.port = self.httpd.server_address[1]

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


# Every fake curl a test writes (its path, before it is opened), and while WATCH holds a list, what the audit hook saw:
# ("write", path) for each opening of one to write, ("spawn", fds) for each process this one starts, fds being the
# writable descriptors it held to a fake curl then. A process forked while one is open for writing (by another thread)
# keeps that descriptor until it execs, and a fake curl run meanwhile fails: "bad interpreter: Text file busy".
STUBS, WATCH = set(), None


def audit(event, args):
    if WATCH is None:
        return
    if event == "open" and isinstance(args[0], str) and args[0] in STUBS and (args[1] or "r") != "r":
        WATCH.append(("write", args[0]))
    elif event == "subprocess.Popen":
        WATCH.append(("spawn", writable_stub_fds()))


def writable_stub_fds():
    stubs = set()
    for path in list(STUBS):
        try:
            st = os.stat(path)
            stubs.add((st.st_dev, st.st_ino))
        except FileNotFoundError:
            pass
    held = []
    for fd in range(3, 1024):
        try:
            st, flags = os.fstat(fd), fcntl.fcntl(fd, fcntl.F_GETFL)
        except OSError:
            continue
        if (st.st_dev, st.st_ino) in stubs and flags & os.O_ACCMODE != os.O_RDONLY:
            held.append(fd)
    return held


sys.addaudithook(audit)


def write_stub(path, text):
    """Writes an executable script and closes it before returning."""
    STUBS.add(str(path))
    with open(str(path), "w") as f:
        f.write(text)
    os.chmod(path, 0o755)


class Step:
    """A step's run text, ready to run as GitHub's default bash shell does: its server, its temp dir, and the fake curl
    on PATH (written and closed here, so steps made before any of them runs leave no fake curl open while one starts)."""

    def __init__(self, run, errors, sha=None):
        xz = ".tar.xz" in run
        self.run_text, self.server = run, Server(errors)
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="fork-release-downloads."))
        try:
            (self.tmp / "bin").mkdir()
            (self.tmp / "runner").mkdir()
            # Sends github.com's URLs to the local server, every flag as the step has it.
            write_stub(self.tmp / "bin/curl", '#!/bin/bash\nargs=()\nfor a in "$@"; do\n'
                       f'  args+=("${{a/#https:\\/\\/github.com\\//http://127.0.0.1:{self.server.port}/}}")\n'
                       f'done\nexec {REAL_CURL} "${{args[@]}}"\n')
        except BaseException:
            self.server.close()
            raise
        self.env = {"PATH": f"{self.tmp / 'bin'}:{os.environ['PATH']}", "RUNNER_TEMP": str(self.tmp / "runner"),
                    "VERSION": VERSION, "SHA256": sha or hashlib.sha256(archive_bytes(xz)).hexdigest(),
                    "HOME": str(self.tmp)}

    def __call__(self):
        """Returns (process, server requests, temp dir)."""
        try:
            p = subprocess.run(["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", self.run_text], cwd=self.tmp,
                               env=self.env, capture_output=True, text=True, timeout=180)
            return p, self.server.requests, self.tmp
        finally:
            self.server.close()


def run_step(run, errors, sha=None):
    return Step(run, errors, sha)()


def run_all(steps, errors):
    """Every step at once, one thread each: all of them made (each fake curl written and closed) before any starts."""
    made = []
    try:
        for _, step in steps:
            made.append(Step(step["run"], errors))
    except BaseException:
        for each in made:
            each.server.close()
        raise
    with concurrent.futures.ThreadPoolExecutor(len(made)) as pool:
        return list(pool.map(lambda step: step(), made))


def tools(tmp):
    return sorted(str(p.relative_to(tmp / "runner")) for p in (tmp / "runner").rglob("*")
                  if p.is_file() and not p.name.endswith((".gz", ".xz")))


class Flags(unittest.TestCase):
    def test_found(self):
        names = [label for label, _ in download_steps()]
        self.assertEqual(names.count(UNDER_TEST), 1, names)
        names.remove(UNDER_TEST)
        self.assertEqual(len(names), 5, names)  # three gitleaks (scan, tests, the secret-scan action), actionlint, shellcheck

    def test_every_gitleaks_step_has_the_same_pin(self):
        # One version and checksum: the fork's scan and the secret-scan action other repositories use.
        pins = {(str(s["env"]["VERSION"]), s["env"]["SHA256"]) for label, s in pinned_steps() if "gitleaks" in s["run"]}
        self.assertEqual(len(pins), 1, pins)

    def test_each_step_retries_and_checks_before_unpacking(self):
        for label, step in pinned_steps():
            with self.subTest(label):
                run = dedent(step["run"])
                self.assertEqual(run.count("curl "), 1, run)
                self.assertIn(CURL, run)
                self.assertRegex(str(step["env"]["SHA256"]), r"^[0-9a-f]{64}$")
                self.assertTrue(step["env"]["VERSION"])
                # The checksum right after the download, before any tar (fail closed).
                after = run[run.index(CURL):]
                self.assertRegex(after, r'^[^\n]*\n[^\n]*\n"https://github\.com/[^"\s]+/releases/download/v\$\{VERSION\}/'
                                        r'\$\{archive\}"\n' + re.escape(CHECK) + r"tar ")
                self.assertNotIn("--retry-connrefused", run)
                self.assertNotIn("continue-on-error", step)


class UnderTest(unittest.TestCase):
    """The Windows installers of the release under test, downloaded by the step's own run text."""

    def setUp(self):
        self.step = dict(download_steps())[UNDER_TEST]

    def run_it(self, errors=(), **env):
        good = hashlib.sha256(archive_bytes(False)).hexdigest()
        step = Step(self.step["run"], list(errors))
        step.env.update({"GITHUB_REPOSITORY": "o/r", "NEW": "v3", "OLD": "v2", "STOCK": "v1", "NEW_SHA256": good,
                         "OLD_SHA256": good, "STOCK_SHA256": good, **env})
        p, requests, tmp = step()
        files = sorted(f.name for f in tmp.glob("*.exe"))
        shutil.rmtree(tmp)
        return p, requests, files

    def test_flags_and_checksums(self):
        run = dedent(self.step["run"])
        self.assertEqual(run.count("curl "), 1, run)
        # The pinned steps' flags; only --max-time is longer, for files of about 440 MB.
        flags = CURL.split(" \\\n")[0].replace("--max-time 120", "--max-time 600")
        self.assertIn(flags + ' \\\n-o "$1" \\\n"https://github.com/$2/releases/download/$3/T3-Code-${3#v}-x64.exe"\n'
                      'echo "$4  $1" | sha256sum -c -\n}', run)
        self.assertNotIn(".exe\n", run[run.index("}\ninstaller "):])  # downloads only: nothing here runs one
        self.assertNotIn("continue-on-error", self.step)
        for name, output in (("NEW", "tag"), ("OLD", "old"), ("STOCK", "stock")):
            self.assertEqual(self.step["env"][f"{name}_SHA256"], "${{ needs.plan.outputs.%s_sha256 }}" % output)

    def test_errors_retried_and_a_bad_or_missing_checksum_stops(self):
        p, requests, files = self.run_it([403])
        self.assertEqual((p.returncode, requests, files), (0, 4, ["new.exe", "old.exe", "stock.exe"]), p.stderr)
        p, requests, _ = self.run_it(NEW_SHA256="0" * 64)
        self.assertNotEqual(p.returncode, 0)
        self.assertEqual(requests, 1)
        for missing in ("", "null"):
            p, requests, files = self.run_it(OLD_SHA256=missing)
            self.assertNotEqual(p.returncode, 0)
            self.assertEqual((requests, files), (1, ["new.exe"]))


class EndToEnd(unittest.TestCase):
    def test_passing_errors_retried(self):
        # 403 (what failed #1163's run), then 503: each step still installs its tool. All four at once (each waits
        # curl's backoff, about 3 s).
        steps = pinned_steps()
        results = run_all(steps, [403, 503])
        for (label, _), (p, requests, tmp) in zip(steps, results):
            with self.subTest(label):
                self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
                self.assertEqual(requests, 3)
                self.assertTrue(tools(tmp), "no tool unpacked")
            shutil.rmtree(tmp)

    def test_no_fake_curl_open_for_writing_once_a_process_starts(self):
        # The question: when the steps run at once, can a process start (fork) while a fake curl is still open for
        # writing, so that it holds the file open and that curl then fails as "Text file busy" (#1194, #1213)? Every
        # fake curl must be written before the first process starts, and none held writable at any start.
        global WATCH
        steps, WATCH = pinned_steps(), []
        try:
            results = run_all(steps, [])
        finally:
            seen, WATCH = WATCH, None
        for _, _, tmp in results:
            shutil.rmtree(tmp)
        writes = [i for i, (kind, _) in enumerate(seen) if kind == "write"]
        spawns = [i for i, (kind, _) in enumerate(seen) if kind == "spawn"]
        self.assertEqual((len(writes), len(spawns)), (len(steps), len(steps)), seen)
        self.assertLess(max(writes), min(spawns), f"a fake curl written after a process started: {seen}")
        self.assertEqual([fds for kind, fds in seen if kind == "spawn" and fds], [], "a fake curl open at a start")

    def test_a_download_that_keeps_failing_fails_the_step(self):
        # Never a pass without gitleaks: after the last retry the step fails, with nothing unpacked.
        label, step = next((label, s) for label, s in pinned_steps() if label.startswith("secret-scan/"))
        p, requests, tmp = run_step(step["run"], [503] * 10)
        self.assertNotEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(requests, 6)  # the first try and 5 retries
        self.assertEqual(tools(tmp), [])
        shutil.rmtree(tmp)

    def test_checksum_mismatch_fails_closed(self):
        for label, step in pinned_steps():
            with self.subTest(label):
                p, requests, tmp = run_step(step["run"], [], sha="0" * 64)
                self.assertNotEqual(p.returncode, 0, p.stdout + p.stderr)
                self.assertIn("FAILED", p.stdout + p.stderr)
                self.assertEqual(requests, 1)  # a wrong archive is not fetched again
                self.assertEqual(tools(tmp), [], "unpacked although its checksum did not match")
                shutil.rmtree(tmp)

    def test_without_retry_on_all_errors_a_403_fails(self):
        # The red: the old line (--retry 3 alone) and the new one without --retry-all-errors give up at the first 403.
        label, step = pinned_steps()[0]
        old = re.sub(r"curl -fsSL [^\n]*\\\n\s*-o", "curl -fsSL --retry 3 -o", step["run"])
        self.assertNotEqual(old, step["run"])
        for name, run in [("the old line", old), ("no --retry-all-errors", step["run"].replace(" --retry-all-errors", ""))]:
            with self.subTest(name):
                p, requests, tmp = run_step(run, [403])
                self.assertNotEqual(p.returncode, 0, p.stdout + p.stderr)
                self.assertEqual(requests, 1)
                self.assertEqual(tools(tmp), [])
                shutil.rmtree(tmp)


def action_step(name):
    steps = yaml.safe_load((ACTIONS / "secret-scan/action.yml").read_text())["runs"]["steps"]
    return next(s for s in steps if s.get("name") == name)


class SecretScanAction(unittest.TestCase):
    """The secret-scan action's own steps, run as GitHub runs them, the scan script a stub that records what it got."""

    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="secret-scan-action."))
        self.addCleanup(shutil.rmtree, self.tmp)
        (self.tmp / "runner").mkdir()
        (self.tmp / "bin").mkdir()
        self.repo = self.tmp / "repo"
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)

    def bash(self, run, env):
        env = {"PATH": f"{self.tmp / 'bin'}:{os.environ['PATH']}", "HOME": str(self.tmp),
               "RUNNER_TEMP": str(self.tmp / "runner"), "GIT_CONFIG_NOSYSTEM": "1", **env}
        return subprocess.run(["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", run], cwd=self.repo, env=env,
                              capture_output=True, text=True, timeout=60)

    def test_the_checkouts_token_is_taken_out_before_any_fetch(self):
        # As checkout v6 leaves it: an include of a file under RUNNER_TEMP holding the header; and an older header.
        creds = self.tmp / "runner/git-credentials-1.config"
        creds.write_text('[http "https://github.com/"]\n\textraheader = AUTHORIZATION: basic c2VjcmV0\n')
        git = ["git", "-C", str(self.repo), "config", "--local"]
        subprocess.run([*git, f"includeIf.gitdir:{self.repo}/.git.path", str(creds)], check=True)
        subprocess.run([*git, "http.https://github.com/.extraheader", "AUTHORIZATION: basic b2xk"], check=True)
        run = action_step("Drop the checkout's token from the git config")["run"]
        for attempt in ("first", "again"):   # a re-run with nothing to remove passes too
            with self.subTest(attempt):
                p = self.bash(run, {})
                self.assertEqual(p.returncode, 0, p.stderr)
                left = subprocess.run(["git", "-C", str(self.repo), "config", "--get-regexp", "extraheader"],
                                      capture_output=True, text=True, env={**os.environ, "GIT_CONFIG_NOSYSTEM": "1",
                                                                           "HOME": str(self.tmp)})
                self.assertEqual((left.returncode, left.stdout), (1, ""))
                self.assertFalse(creds.exists())

    def scan(self, *, head_repo, activity):
        """The Scan step on a pull request event; returns (process, what the script got, whether gh was asked)."""
        action = self.tmp / "release/fork-ci/actions/secret-scan"
        action.mkdir(parents=True)
        script = self.tmp / "release/.github/scripts/fork-secret-scan.sh"
        script.parent.mkdir(parents=True)
        got = self.tmp / "got"
        # The stub: its environment (no OLD_HEADS, no LOOKUP_TOKEN), the file it was handed, and how git sees the URLs.
        script.write_text(f'''set -eu
{{ echo "OLD_HEADS=${{OLD_HEADS-unset}}"
  echo "LOOKUP_TOKEN=${{LOOKUP_TOKEN-unset}}"
  echo "file=$(tr '\\n' ' ' < "$OLD_HEADS_FILE")"
  echo "origin=$(git config --get-urlmatch http.extraheader https://github.com/owner/repo || true)"
  echo "upstream=$(git config --get-urlmatch http.extraheader https://github.com/up/name.git || true)"
  echo "other=$(git config --get-urlmatch http.extraheader https://github.com/owner/repo-other || true)"
}} > {got}
''')
        asked = self.tmp / "asked"
        write_stub(self.tmp / "bin/gh", f"#!/bin/bash\ntouch {asked}\ncat {self.tmp / 'activity'}\n")
        (self.tmp / "activity").write_text(activity)
        env = {"GITLEAKS": "/nonexistent", "MODE": "event", "EVENT": "pull_request", "HEAD_SHA": "b" * 40,
               "HEAD_REF": "main", "HEAD_REPO": head_repo, "PR_BEFORE": "", "PUSH_BEFORE": "", "AFTER": "b" * 40,
               "PUSH_REF": "", "CONFIG_BRANCH": "main", "UPSTREAM_INPUT": "", "LOOKUP_TOKEN": "tok",
               "GITHUB_REPOSITORY": "owner/repo", "GITHUB_SERVER_URL": "https://github.com",
               "GITHUB_ACTION_PATH": str(action)}
        p = self.bash(action_step("Scan")["run"], env)
        return p, dict(line.split("=", 1) for line in got.read_text().splitlines()) if got.exists() else {}, asked.exists()

    def test_earlier_heads_go_in_a_file_each_once_whatever_their_length(self):
        # 6000 ids from 3000 pushes: about 240 KiB, far past what the environment of a program can hold (#637).
        heads = [f"{i:040x}" for i in range(3000)]
        activity = "".join(f"{a}\n{b}\n" for a, b in zip(heads, heads[1:] + heads[:1]))
        p, got, asked = self.scan(head_repo="owner/repo", activity=activity)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertTrue(asked)
        self.assertEqual(got["file"].split(), sorted(heads))
        self.assertEqual((got["OLD_HEADS"], got["LOOKUP_TOKEN"]), ("unset", "unset"))
        # The token again, for this repository's URL only: never to upstream, never to a repository named alike.
        self.assertEqual(got["origin"], "AUTHORIZATION: basic eC1hY2Nlc3MtdG9rZW46dG9r")   # x-access-token:tok
        self.assertEqual((got["upstream"], got["other"]), ("", ""))

    def test_a_pull_request_from_another_repository_looks_up_no_earlier_heads(self):
        # This repository's record under the other repository's branch name would be this repository's main.
        p, got, asked = self.scan(head_repo="someone/repo", activity=f"{'c' * 40}\n")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertFalse(asked)
        self.assertEqual(got["file"].strip(), "")
        self.assertIn("a pull request from someone/repo", p.stdout)


if __name__ == "__main__":
    unittest.main()
