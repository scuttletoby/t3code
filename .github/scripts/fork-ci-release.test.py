"""Tests .github/scripts/fork-ci-release.py (the fork-ci release) against throwaway local repositories
(file:// remotes, so the partial fetch the real run uses is exercised), the real tree, the real
config, the ruleset file and .github/workflows/fork-ci-release.yml.

    python3 .github/scripts/fork-ci-release.test.py

Needs git, node and PyYAML. Reaches no network and no GitHub. Each check prints ok/FAIL; any FAIL
exits 1. Each row of the failure table (first release, re-run, half states, main moving, a push
refused half-way) is one block below.
"""
import atexit
import contextlib
import fcntl
import importlib.util
import io
import json
import os
import pathlib
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from stat import S_ISDIR

import yaml

sys.dont_write_bytecode = True  # importing fork-ci-release.py must not leave __pycache__ in the tree
root = pathlib.Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("fork_ci_release", root / ".github/scripts/fork-ci-release.py")
rel = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rel)
failures = []
# The ok lines printed, for the end line: fork-ci-tests.cjs checks its count against them (#664).
oks = []


def check(name, ok, detail=""):
    if ok:
        oks.append(1)
    print(("ok   " if ok else "FAIL ") + name + ("" if ok or not detail else f"\n     | {detail}"))
    if not ok:
        failures.append(name)


RUN_PREFIX, LOCK, OLD_AFTER = "fork-ci-release-test-", ".lock", 24 * 3600


def sweep_old_runs(tmp):
    """Remove the folders of earlier runs that never cleaned up (killed hard, a power cut): only a real folder of
    this user, untouched for a day, whose lock no live run holds (folders from before the lock count as free)."""
    for name in os.listdir(tmp) if os.path.isdir(tmp) else []:
        path, lock = os.path.join(tmp, name), os.path.join(tmp, name, LOCK)
        try:
            st = os.lstat(path)
            newest = max(st.st_mtime, os.lstat(lock).st_mtime) if os.path.lexists(lock) else st.st_mtime
        except OSError:
            continue
        if (not name.startswith(RUN_PREFIX) or not S_ISDIR(st.st_mode) or st.st_uid != os.geteuid()
                or time.time() - newest < OLD_AFTER):
            continue
        fd = None
        try:
            if os.path.lexists(lock):
                fd = os.open(lock, os.O_RDONLY | os.O_NOFOLLOW)
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)   # raises while a live run holds it
            shutil.rmtree(path, ignore_errors=True)
        except OSError:
            pass
        finally:
            if fd is not None:
                os.close(fd)


sweep_old_runs(tempfile.gettempdir())
work = pathlib.Path(tempfile.mkdtemp(prefix=RUN_PREFIX))
atexit.register(shutil.rmtree, work, ignore_errors=True)   # its release copies are tens of MB per run
run_lock = os.open(work / LOCK, os.O_RDWR | os.O_CREAT, 0o600)   # held while this run lives: sweep_old_runs skips it
fcntl.flock(run_lock, fcntl.LOCK_EX)
# A stop by SIGTERM (a job timeout, a cancel, `timeout`) exits through atexit, so the folder goes too.
signal.signal(signal.SIGTERM, lambda *_: sys.exit(128 + signal.SIGTERM))
gitconfig = work / "gitconfig"
gitconfig.write_text("[user]\n\tname = Test\n\temail = test@example.invalid\n[init]\n\tdefaultBranch = main\n"
                     "[protocol \"file\"]\n\tallow = always\n")
for k in ("GH_TOKEN", "GITHUB_TOKEN", "GITHUB_OUTPUT", "GITHUB_STEP_SUMMARY", "GIT_DIR", "GIT_INDEX_FILE"):
    os.environ.pop(k, None)
os.environ.update(GIT_CONFIG_GLOBAL=str(gitconfig), GIT_CONFIG_NOSYSTEM="1", GH_CONFIG_DIR=str(work / "gh"))

CFG = {"sourceBranch": "main", "requiredCheck": "Secret scan",
       "requiredWorkflow": ".github/workflows/fork-secret-scan.yml", "requiredEvents": ["push"], "branch": "ci-release",
       "tagPrefix": "ci/v",
       "legacyTags": ["ci/v1"], "paths": ["LICENSE", "fork-ci", ".github/workflows/fork-pr-queue.yml"]}
CALL_ONLY = "on:\n  workflow_call:\n    inputs:\n      x:\n        type: string\njobs: {}\n"


def sh(cwd, *args, input=None, check_=True):
    r = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, input=input)
    if check_ and r.returncode:
        raise RuntimeError(f"git {args}: {r.stderr}")
    return r.stdout.strip()


class World:
    """A bare 'GitHub' remote and a clone that pushes main to it."""

    def __init__(self, name):
        self.dir = work / name
        self.remote = self.dir / "remote.git"
        self.src = self.dir / "src"
        self.url = f"file://{self.remote}"
        sh(work, "init", "-q", "--bare", str(self.remote))
        for k, v in (("uploadpack.allowFilter", "true"), ("uploadpack.allowAnySHA1InWant", "true")):
            sh(self.remote, "config", k, v)
        sh(work, "init", "-q", str(self.src))
        self.write({"LICENSE": "MIT\n", "README.md": "upstream\n",
                    "fork-ci/actions/a/action.yml": "name: a\nruns: {using: composite, steps: []}\n",
                    "fork-ci/actions/a/a.py": "print('a')\n",
                    ".github/workflows/fork-pr-queue.yml": CALL_ONLY,
                    ".github/workflows/fork-tests.yml": "on:\n  push:\njobs: {}\n"})
        os.chmod(self.src / "fork-ci/actions/a/a.py", 0o755)
        (self.src / ".repos/x/.vscode").mkdir(parents=True)
        os.symlink("does/not/exist", self.src / ".repos/x/.vscode/tsgo")  # upstream's dangling symlink
        self.first = self.commit("upstream + fork")
        sh(self.src, "tag", "-a", "ci/v1", "-m", "ci/v1", self.first)
        sh(self.src, "push", "-q", self.url, "main", "ci/v1")

    def write(self, files):
        for path, text in files.items():
            p = self.src / path
            if text is None:
                p.unlink()
                continue
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text)

    def commit(self, msg, push=False):
        sh(self.src, "add", "-A")
        sh(self.src, "commit", "-q", "--allow-empty", "-m", msg)
        sha = sh(self.src, "rev-parse", "HEAD")
        if push:
            sh(self.src, "push", "-q", "-f", self.url, "main")
        return sha

    def refs(self):
        out = sh(self.remote, "for-each-ref", "--format=%(refname) %(objectname)")
        return dict(line.split() for line in out.splitlines())

    def run(self, source=None, write=True, cfg=CFG, **kw):
        """('released'|'none'|'refused', result or message)."""
        try:
            return "ok", rel.release(self.url, source or sh(self.remote, "rev-parse", "main"), cfg, write,
                                     log=lambda *_: None, **kw)
        except rel.Skip as e:
            return "none", str(e)
        except rel.Refuse as e:
            return "refused", str(e)


def tree_of(w, commit):
    out = sh(w.remote, "ls-tree", "-r", "--full-tree", commit)
    return {line.split("\t")[1]: line.split()[0] for line in out.splitlines()}


# --- first release ever (no branch; only the legacy tag ci/v1) -----------------------------------
w = World("main")
before = w.refs()
kind, plan = w.run(write=False)
check("first release: plan says release ci/v2 and writes nothing",
      kind == "ok" and plan["action"] == "release" and plan["tag"] == "ci/v2" and w.refs() == before, str(plan))
kind, r = w.run()
refs = w.refs()
v2 = r["sha"] if kind == "ok" else ""
check("first release: released ci/v2", kind == "ok" and r["action"] == "released" and r["tag"] == "ci/v2", str(r))
check("first release: branch ci-release and tag ci/v2 name the same new commit",
      refs.get("refs/heads/ci-release") == v2 and sh(w.remote, "rev-parse", "ci/v2^{commit}") == v2)
check("first release: ci/v2 is an annotated tag",
      sh(w.remote, "cat-file", "-t", refs.get("refs/tags/ci/v2", "x"), check_=False) == "tag")
check("first release: ci/v1 (legacy) did not move", refs.get("refs/tags/ci/v1") == before["refs/tags/ci/v1"])
files = tree_of(w, v2)
check("first release: only the configured paths, at the same paths as on main",
      set(files) == {"LICENSE", "fork-ci/actions/a/action.yml", "fork-ci/actions/a/a.py",
                     ".github/workflows/fork-pr-queue.yml"}, str(sorted(files)))
check("first release: no symlink, only plain files", set(files.values()) <= {"100644", "100755"}, str(files))
check("first release: an executable keeps its mode", files.get("fork-ci/actions/a/a.py") == "100755")
check("first release: the release commit has no parent and names its source",
      sh(w.remote, "rev-list", "--parents", "-n1", v2) == v2 and
      f"Fork-CI-Source: {w.first}" in sh(w.remote, "log", "-1", "--format=%B", v2))
check("first release: the files are the source's files",
      all(sh(w.remote, "rev-parse", f"{v2}:{p}") == sh(w.remote, "rev-parse", f"{w.first}:{p}") for p in files))

# --- re-run: same main commit, or a main commit that does not change the release files -------------
kind, msg = w.run()
check("rerun: same main commit releases nothing and moves nothing", kind == "none" and w.refs() == refs, msg)
w.write({"README.md": "upstream moved on\n"})
w.commit("unrelated upstream change", push=True)
refs = w.refs()
kind, msg = w.run()
check("rerun: a main commit that leaves the release files alone releases nothing",
      kind == "none" and "already holds" in msg and w.refs() == refs, msg)

# --- a second release: parent is the previous release, ci/v2 never moves --------------------------
w.write({"fork-ci/actions/a/a.py": "print('a2')\n", "fork-ci/actions/b/action.yml": "name: b\n"})
w.commit("fork-ci change", push=True)
v2_tag = w.refs()["refs/tags/ci/v2"]
kind, r = w.run()
v3 = r["sha"] if kind == "ok" else ""
check("next release: ci/v3 whose parent is ci/v2's commit",
      kind == "ok" and r["tag"] == "ci/v3" and sh(w.remote, "rev-parse", f"{v3}^") == v2, str(r))
check("next release: ci/v2 still names the same tag object and commit",
      w.refs()["refs/tags/ci/v2"] == v2_tag and sh(w.remote, "rev-parse", "ci/v2^{commit}") == v2)

# --- what a release tree may hold --------------------------------------------------------------
def refused_tree(label, files, expect, mode=None, link=None):
    t = World(label)
    t.write(files)
    if link:
        os.symlink(link[1], t.src / link[0])
    sh(t.src, "add", "-A")
    if mode:  # after add -A, which would drop an index entry with nothing on disk
        sh(t.src, "update-index", "--add", "--cacheinfo", mode)
    sh(t.src, "commit", "-q", "-m", label)
    sh(t.src, "push", "-q", t.url, "main")
    refs = t.refs()
    kind, msg = t.run()
    check(f"tree: {label} is refused, nothing written",
          kind == "refused" and expect in msg and t.refs() == refs, f"{kind}: {msg}")


refused_tree("a symlink in fork-ci", {}, "symlink", link=("fork-ci/actions/a/link", "../../../README.md"))
refused_tree("a dangling symlink in fork-ci", {}, "symlink", link=("fork-ci/actions/a/tsgo", "nowhere"))
refused_tree("a submodule in fork-ci", {}, "commit", mode=f"160000,{'1' * 40},fork-ci/actions/sub")
refused_tree("a release workflow that starts on push",
             {".github/workflows/fork-pr-queue.yml": "on:\n  push:\n  workflow_call:\njobs: {}\n"}, "workflow_call only")
refused_tree("a release workflow whose triggers cannot be read",
             {".github/workflows/fork-pr-queue.yml": "on: &x\n  workflow_call:\njobs: {}\n"}, "cannot tell")
refused_tree("a configured path missing on main", {"LICENSE": None}, "LICENSE is not in")

# --- half states: tag pushed but branch push failed, and the other way round ---------------------
h = World("half")
h.run()
v2 = sh(h.remote, "rev-parse", "ci-release")
h.write({"fork-ci/actions/a/a.py": "print('half')\n"})
h.commit("change", push=True)
orphan = sh(h.remote, "commit-tree", f"{v2}^{{tree}}", "-p", v2, input="ci/v3 whose branch push failed\n")
sh(h.remote, "update-ref", "refs/tags/ci/v3", orphan)
refs = h.refs()
kind, msg = h.run()
check("half state: tag ci/v3 pushed, branch not: refused, nothing written, the message gives the repair",
      kind == "refused" and "ci/v3" in msg and f"git push <remote> {orphan}:refs/heads/ci-release" in msg
      and h.refs() == refs, msg)
sh(h.remote, "update-ref", "refs/heads/ci-release", orphan, v2)  # the repair the message gives
kind, r = h.run()
check("half state: after the repair the next release is ci/v4 on top of ci/v3",
      kind == "ok" and r["tag"] == "ci/v4" and sh(h.remote, "rev-parse", f"{r['sha']}^") == orphan, str(r))

b = World("branch-only")
b.run()
v2 = sh(b.remote, "rev-parse", "ci-release")
untagged = sh(b.remote, "commit-tree", f"{v2}^{{tree}}", "-p", v2, input="tag push failed\n")
sh(b.remote, "update-ref", "refs/heads/ci-release", untagged, v2)
b.write({"fork-ci/actions/a/a.py": "print('b')\n"})
b.commit("change", push=True)
refs = b.refs()
kind, msg = b.run()
check("half state: branch pushed, tag not: refused, nothing written, says to tag the head",
      kind == "refused" and untagged in msg and "git tag -a ci/v3" in msg and b.refs() == refs, msg)

n = World("no-branch")
n.run()
sh(n.remote, "update-ref", "-d", "refs/heads/ci-release")
n.write({"fork-ci/actions/a/a.py": "print('n')\n"})
n.commit("change", push=True)
refs = n.refs()
kind, msg = n.run()
check("half state: release tags but no branch: refused, nothing written",
      kind == "refused" and "branch ci-release does not" in msg and n.refs() == refs, msg)

# --- main moved: before the run, during it, and a source older than the release -----------------
m = World("moved")
old = sh(m.remote, "rev-parse", "main")
m.write({"fork-ci/actions/a/a.py": "print('m')\n"})
newer = m.commit("newer", push=True)
kind, r = m.run(source=old)
check("main moved on after the source was tested: the tested commit (an ancestor of the tip) is released",
      kind == "ok" and r["source"] == old and sh(m.remote, "log", "-1", "--format=%B", "ci-release").endswith(
          f"Fork-CI-Source: {old}"), str(r))
kind, r = m.run()
check("then the newer tip is released on top of it", kind == "ok" and r["source"] == newer, str(r))
refs = m.refs()
kind, msg = m.run(source=old)
check("a source older than the current release's: releases nothing", kind == "none" and "newer than" in msg
      and m.refs() == refs, msg)


def rewrite_main():   # a rebase: main no longer holds the commits it had
    sh(m.src, "reset", "-q", "--hard", old)
    m.write({"fork-ci/actions/a/a.py": "print('rebased')\n"})
    m.commit("rebased", push=True)


m.write({"fork-ci/actions/a/a.py": "print('m3')\n"})
m.commit("third", push=True)
kind, msg = m.run(before_push=rewrite_main)
check("main rewritten during the run (the source is no longer on it): nothing pushed, exit 0 with the reason",
      kind == "none" and "no longer on it" in msg and m.refs()["refs/heads/ci-release"] == refs["refs/heads/ci-release"],
      msg)
kind, msg = m.run(source=newer)
check("a source that is not on main (rebased away): releases nothing", kind == "none" and "is not on main" in msg, msg)
kind, r = m.run()
check("after a rebase the new tip is released",
      kind == "ok" and r["source"] == sh(m.remote, "rev-parse", "main"), str(r))
m.write({"fork-ci/actions/a/a.py": "print('m4')\n"})
m.commit("fourth", push=True)
moved_on = m.run(source=sh(m.remote, "rev-parse", "main"), before_push=lambda: m.commit("main moves on", push=True))
check("main moved on during the run (the source still on it): released", moved_on[0] == "ok", str(moved_on))

# Scans finish out of order: C (newer, release files changed) and B (older, release files changed) both on main; the
# run for C's scan waited and was replaced by B's (one waiting run per group). B's run plans the tip, so C is released.
oo = World("out-of-order")
oo.write({"fork-ci/actions/a/a.py": "print('B')\n"})
b_sha = oo.commit("B", push=True)
oo.write({"fork-ci/actions/a/a.py": "print('C')\n"})
c_sha = oo.commit("C", push=True)
seen = []
kind, r = oo.run(source=rel.TIP, required=lambda sha: (seen.append(sha), ("success", "scan passed"))[1])
check("scans out of order: B's run plans the tip and releases C (checked C's scan, not B's)",
      kind == "ok" and r["action"] == "released" and r["source"] == c_sha and seen == [c_sha], f"{r} {seen}")
kind, msg = oo.run(source=b_sha)
check("scans out of order: B by its SHA after C is released plans none (older than the release)",
      kind == "none" and "newer than" in msg, msg)
kind, msg = oo.run(source=rel.TIP, required=lambda sha: ("pending", "scan running"))
check("the tip's scan not finished: none (its own scan's run plans it again)", kind == "none", msg)

c = World("race")
mine = sh(c.remote, "rev-parse", "main")
kind, msg = c.run(before_push=lambda: sh(c.remote, "update-ref", "refs/tags/ci/v2", mine))
check("a tag made by someone else during the run is never moved: refused, nothing pushed",
      kind == "refused" and sh(c.remote, "rev-parse", "ci/v2") == mine and "refs/heads/ci-release" not in c.refs(), msg)

# --- the push stops half-way: the remote refuses one of the two refs -------------------------------
p = World("atomic")
hook = p.remote / "hooks/update"
hook.write_text('#!/bin/sh\ncase "$1" in refs/tags/*) echo "no tags today" >&2; exit 1;; esac\nexit 0\n')
hook.chmod(0o755)
kind, msg = p.run()
check("push refused for the tag only: refused, and the branch was not written either (atomic)",
      kind == "refused" and "refs/heads/ci-release" not in p.refs() and "refs/tags/ci/v2" not in p.refs(), msg)
hook.unlink()
kind, r = p.run()
check("push refused: a re-run once the remote accepts releases ci/v2", kind == "ok" and r["tag"] == "ci/v2", str(r))

# --- the required check (Secret scan of the push to main: releases follow main on its light check) ---------------
q = World("checks")
for verdict, want in (("pending", "none"), ("failure", "refused"), ("missing", "refused"), ("success", "ok")):
    kind, msg = q.run(required=lambda sha, v=verdict: (v, f"secret scan {v}"))
    check(f"required check {verdict}: {want}", kind == want, str(msg))
SCAN, FULL = ".github/workflows/fork-secret-scan.yml", ".github/workflows/fork-tests-full.yml"
PUSH, DISPATCH, OTHER = 505, 506, 502  # check suite ids
wf_runs = [{"id": 5, "event": "push", "path": SCAN, "head_branch": "main", "status": "completed", "check_suite_id": PUSH},
           {"id": 6, "event": "workflow_dispatch", "path": SCAN, "head_branch": "main", "status": "completed", "check_suite_id": DISPATCH},
           {"id": 2, "event": "workflow_dispatch", "path": FULL, "head_branch": "main", "status": "completed", "check_suite_id": OTHER},
           {"id": 7, "event": "push", "path": SCAN, "head_branch": "feature", "status": "completed", "check_suite_id": 507},
           {"id": 3, "event": "pull_request", "path": SCAN, "head_branch": "main", "status": "completed", "check_suite_id": 503}]
EV = tuple(CFG["requiredEvents"])
check("trusted suites: only the scan workflow's push runs on main (the config's events)",
      rel.trusted_suites(wf_runs, SCAN, "main", EV) == {PUSH}, str(rel.trusted_suites(wf_runs, SCAN, "main", EV)))
bad_cfg = work / "bad-events.json"
for label, events in (("missing", None), ("empty", []), ("not a list", "push"), ("not an event name", ["push; rm"])):
    bad_cfg.write_text(json.dumps({k: v for k, v in dict(CFG, requiredEvents=events).items()
                                   if not (k == "requiredEvents" and v is None)}))
    try:
        rel.load_config(bad_cfg)
        refused = False
    except rel.Refuse:
        refused = True
    check(f"config: requiredEvents {label} refuses", refused)
NAME = CFG["requiredCheck"]
run = lambda i, status, conclusion, slug="github-actions", suite=PUSH: {  # noqa: E731
    "id": i, "name": NAME, "status": status, "conclusion": conclusion, "app": {"slug": slug}, "check_suite": {"id": suite}}
for label, runs, want in (
        ("none at all refuses (a wrong name or commit, never a wait)", [], "missing"),
        ("a check named Tests / fork-ci-result (the daily's, before 12-19) is not found",
         [dict(run(1, "completed", "success"), name="Tests / fork-ci-result")], "missing"),
        ("a push scan that passed is green", [run(1, "completed", "success")], "success"),
        ("a green scan run by hand does not count", [run(1, "completed", "success", suite=DISPATCH)], "missing"),
        ("a green Fork tests full run does not count", [run(1, "completed", "success", suite=OTHER)], "missing"),
        ("a green re-run after a red run releases", [run(1, "completed", "failure"), run(2, "completed", "success")],
         "success"),
        ("an old pass, a new failure", [run(1, "completed", "success"), run(2, "completed", "failure")], "failure"),
        ("a newer run in progress is pending", [run(1, "completed", "success"), run(2, "in_progress", None)], "pending"),
        ("a cancelled run is not a pass", [run(1, "completed", "cancelled")], "failure"),
        ("a check of the same name from another app does not count", [run(1, "completed", "success", "evil")],
         "missing")):
    got, why = rel.check_verdict(runs, NAME, rel.trusted_suites(wf_runs, SCAN, "main", EV))
    check(f"check verdict: {label}", got == want, f"{got}: {why}")
# The tip a run planned may be newer than its scan: no check yet while its push scan has not started or finished.
for label, runs_, want in (("no push scan of it yet", [], True),
                           ("its push scan queued", [dict(wf_runs[0], status="queued")], True),
                           ("its push scan finished", [dict(wf_runs[0], status="completed")], False),
                           ("only a finished run by hand", [dict(wf_runs[1], status="completed")], True)):
    check(f"scan waiting: {label}: {want}", rel.scan_waiting(runs_, SCAN, "main", EV) is want)
check("check verdict: no check while its scan has not finished is pending, not missing",
      rel.check_verdict([], NAME, set(), waiting=True)[0] == "pending")
check("check verdict: waiting never hides a red check", rel.check_verdict(
    [run(1, "completed", "failure")], NAME, {PUSH}, waiting=True)[0] == "failure")

# The same through main(): the API answers come from the fake gh_get, so the wiring (the check's name in the URL, the
# scan workflow's runs on main, the config's events) is what decides.
g = World("gate")
gate_sha = sh(g.remote, "rev-parse", "main")
gate_cfg = g.dir / "release.json"  # the world's paths, not the real config's (it may list files the world lacks)
gate_cfg.write_text(json.dumps(CFG))
for label, checks_, want in (
        ("main(): a red push scan refuses", [run(1, "completed", "failure")], 1),
        ("main(): only a green scan run by hand refuses (not found)", [run(2, "completed", "success",
                                                                          suite=DISPATCH)], 1),
        ("main(): a green push scan plans the release", [run(1, "completed", "success")], 0)):
    asked = []

    def fake_gh_get(path, checks_=checks_):
        asked.append(path)
        if "/check-runs?" in path:
            return {"check_runs": checks_}
        if "/actions/workflows/fork-secret-scan.yml/runs?" in path:
            return {"workflow_runs": wf_runs}
        raise AssertionError(path)
    real, rel.gh_get = rel.gh_get, fake_gh_get
    out = io.StringIO()
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = rel.main(["plan", "--require-check", "--config", str(gate_cfg), "--remote", g.url, "--repo", "o/r",
                             "--source", gate_sha])
    finally:
        rel.gh_get = real
    check(label, code == want and any(f"head_sha={gate_sha}&branch=main" in x for x in asked)
          and any("check_name=Secret%20scan&" in x for x in asked)
          and ("release:" in out.getvalue()) == (label.endswith("plans the release")), f"{code} {out.getvalue()} {asked}")

# --- verify-download (the consumer smoke test's check) -------------------------------------------
v = World("verify")
v.run()
commit = sh(v.remote, "rev-parse", "ci-release")


def unpacked(name):
    d = work / "unpacked" / name
    d.mkdir(parents=True)
    archive = subprocess.run(["git", "-C", str(v.remote), "archive", commit], capture_output=True, check=True).stdout
    subprocess.run(["tar", "-x", "-C", str(d)], input=archive, check=True)
    return d


check("verify-download: an unpacked release commit passes", rel.verify_download(unpacked("good"), commit, v.remote) == [])
d = unpacked("extra")
(d / "fork-ci/extra.txt").write_text("x")
check("verify-download: an extra file fails", any("extra.txt" in p for p in rel.verify_download(d, commit, v.remote)))
d = unpacked("changed")
(d / "LICENSE").write_text("other\n")
check("verify-download: a changed file fails", any("LICENSE differs" in p for p in rel.verify_download(d, commit, v.remote)))
d = unpacked("missing")
(d / "LICENSE").unlink()
check("verify-download: a missing file fails", any("LICENSE is missing" in p for p in rel.verify_download(d, commit, v.remote)))
d = unpacked("link")
os.symlink("nowhere", d / "fork-ci/tsgo")
check("verify-download: a symlink fails", any("symlink" in p for p in rel.verify_download(d, commit, v.remote)))
check("verify-download: no folder fails", rel.verify_download(work / "none", commit, v.remote) != [])
with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
    code = rel.main(["verify-download", "--dir", str(work / "none"), "--commit", commit, "--git-dir", str(v.remote)])
check("verify-download: the command exits 1 on a problem", code == 1)

# --- the command line: exit codes and outputs ------------------------------------------------------
cl = World("cli")
cfg_file = cl.dir / "cfg.json"
cfg_file.write_text(json.dumps(CFG))
out = cl.dir / "out"
os.environ["GITHUB_OUTPUT"] = str(out)
src = sh(cl.remote, "rev-parse", "main")
with contextlib.redirect_stdout(io.StringIO()):
    c1 = rel.main(["release", "--remote", cl.url, "--source", src, "--config", str(cfg_file)])
    c2 = rel.main(["release", "--remote", cl.url, "--source", src, "--config", str(cfg_file)])
with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
    c3 = rel.main(["release", "--remote", cl.url, "--source", "main", "--config", str(cfg_file)])
lines = out.read_text().splitlines()
os.environ.pop("GITHUB_OUTPUT")
check("cli: release exits 0 and writes action=released, tag and sha",
      c1 == 0 and "action=released" in lines and "tag=ci/v2" in lines and f"sha={sh(cl.remote, 'rev-parse', 'ci/v2^{commit}')}" in lines)
check("cli: the re-run exits 0 with action=none", c2 == 0 and lines.count("action=none") == 1)
check("cli: a source that is not a full SHA is refused (exit 1)", c3 == 1 and "action=refused" in lines)

# --- the real config, the real tree, the ruleset file, the workflow ------------------------------
cfg = rel.load_config()
check("config: the real config reads", cfg["branch"] and cfg["tagPrefix"] and cfg["paths"])
head = sh(root, "rev-parse", "HEAD")
try:
    entries = rel.release_entries(root, head, cfg)
    rel.check_workflows(root, entries)
    real_ok, why = True, ""
except rel.Refuse as e:
    real_ok, why = False, str(e)
check("real tree: this commit's release would hold plain files only and workflow_call-only workflows",
      real_ok and entries, why)
check("real tree: fork-ci-release.yml itself is not released (it starts on workflow_dispatch)",
      real_ok and not any(p.endswith("fork-ci-release.yml") for _, _, p in entries))
# --- every kit installs from this commit's release ---------------------------------------------------
# A kit's bootstrap downloads a release commit, which holds only the config's paths, and runs the kit's installer
# on it; the kits' own tests run from a full checkout, so a file the installer reads from outside those paths
# passes them and fails every real install (heavy-install refused "capacity/capacity-rule.json is missing" on every
# release after the capacity rule moved to packages/shared/src/capacity). Here the release's files are written to a
# folder exactly as release_entries picks them, and each kit's installer, loaded from that folder, runs its own
# file check (missing_sources, or kit_install's) on the --source its bootstrap passes; heavy also copies itself and
# runs its self-test, and desk stages the release and runs its self-test (both under a throwaway PREFIX), so a
# copied script that loads a file the release lacks fails here too. Installable kits are discovered from
# fork-kit/common/bootstrap.sh (kit_install kits) plus CUSTOM_KITS (kits with their own bootstrap.sh); any
# fork-kit folder with sbin/ or bootstrap.sh that is not covered fails closed. Folders with neither need no row.
KIT_CHECK = r"""
import importlib.machinery, importlib.util, json, os, sys, tempfile
top, kit, how, installer, source = sys.argv[1:6]
src = os.path.join(top, 'fork-kit', kit)
source = top if source == 'top' else src
def load(rel, name):
    loader = importlib.machinery.SourceFileLoader(name, os.path.join(src, rel))
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, loader))
    loader.exec_module(mod)
    return mod
failed = []
if how == 'kit_install':        # agent-guards, ci-lane, cleaner, clock, gardener, golive, heartbeat, playtest-web, schedule-kick, turn-end-guard, unit-watch, update-policy: check_options' file part
    m = load(installer, 'kit_installer')
    inst, missing = m.INSTALLER, []
    for rel in inst.source_files():
        try:
            inst.read_source(os.path.realpath(source), rel)
        except m.kit_install.Refused as e:
            missing.append(f'{rel}: {e}')
    if not missing:
        inst.check_same_installer(os.path.realpath(source))
elif how == 'gh-apps':          # copy_tool's check
    sys.path.insert(0, os.path.join(src, 'lib'))
    from ghapps import install
    missing = install.missing_sources(source)
else:                           # heavy (check_options), model-guard (install), desk (install), pc-agents (setup)
    m = load(installer, 'kit_installer')
    missing = m.missing_sources(source)
if how in ('heavy', 'desk') and not missing:
    m.PREFIX, m.ROOT_UID = tempfile.mkdtemp(prefix=f'prefix-{kit}-', dir=os.getcwd()), os.geteuid()
    if how == 'heavy':          # install's copy and self-test steps
        os.makedirs(m.p(m.VERSIONS))
        failed = m.self_test(m.copy_tool(os.path.realpath(source), '0' * 40))
    else:                       # install's stage step (its self-test), for the release config's first pool
        # The staged scripts run with os.getppid() == 1, so fork-fleet.py's gate (which refuses here) never finds the
        # Runner.Worker of the CI job running this test, and never kills it. Should the gate find its parent some
        # other way, os.kill and os.killpg refuse every signal (logged, so the stage fails saying so, not exit 137);
        # each start is logged too, so a gate that no longer starts through the stand-in fails as well.
        shim, log = os.path.join(m.PREFIX, 'no-parent.py'), os.path.join(m.PREFIX, 'no-parent.log')
        with open(shim, 'w') as f:
            f.write("import os, runpy, sys\nos.getppid = lambda: 1\n"
                    f"def note(line):\n    with open({log!r}, 'a') as f:\n        f.write(line + '\\n')\n"
                    "def refuse(pid, sig):\n    if sig:\n        note(f'refused signal {int(sig)} to pid {pid}')\n"
                    "        raise PermissionError('the no-parent stand-in refused the signal')\n"
                    "os.kill = os.killpg = refuse\nargs = sys.argv[1:]\n"
                    "while args[0] in ('-I', '-B'):\n    args.pop(0)\nsys.argv = args\n"
                    "note('started ' + os.path.basename(args[0]))\n"
                    "runpy.run_path(args[0], run_name='__main__')\n")
        m.CMD['python3'] = [sys.executable, '-I', '-B', shim]
        os.makedirs(m.p(m.OPT))
        with open(os.path.join(source, '.github/fork-fleet.json')) as f:
            pool = ([x.get('name') for x in json.load(f).get('pools') or [] if isinstance(x, dict)] or [''])[0]
        try:
            m.stage(source, '0' * 40, None, pool)
        except m.Refused as e:
            failed = [str(e)]
        try:
            with open(log) as f:
                notes = f.read().splitlines()
        except OSError:
            notes = []
        failed += [f'a staged script tried to stop a process: the no-parent stand-in {n} (the gate finds its parent '
                   f'another way now: update the stand-in in KIT_CHECK)' for n in notes if n.startswith('refused ')]
        if 'started fork-fleet.py' not in notes:
            failed.append(f'the staged gate did not start through the no-parent stand-in (its log: {notes})')
print(json.dumps({'missing': missing, 'failed': failed}))
"""
# Kits with their own bootstrap.sh and custom check harness: kit -> (how, installer, --source).
# Shared kit_install kits are discovered from fork-kit/common/bootstrap.sh so adding a tool needs no edit here.
CUSTOM_KITS = {"heavy": ("heavy", "sbin/heavy-install", "kit"),
               "model-guard": ("own", "sbin/model-guard-install", "kit"),
               "gh-apps": ("gh-apps", "sbin/gh-apps-install", "kit"),
               "desk": ("desk", "sbin/desk-install", "top"),
               "pc-agents": ("own", "sbin/pc-agents", "top")}
# What each kind of failure asks for
CAUSES = {"path": "add the path(s) to .github/fork-ci-release.json paths",
          "self-test": "the installer's own self-test failed on the release: a file a copied script loads is not in "
                       "the release (add it to .github/fork-ci-release.json paths) or the kit is broken",
          "row": "add the kit to fork-kit/common/bootstrap.sh or CUSTOM_KITS of .github/scripts/fork-ci-release.test.py",
          "ran": "the check did not run: fix the installer, or the kit's row in CUSTOM_KITS"}


def discovered_kits(top):
    """({kit: (how, installer, source)}, {kit: [(cause, text)]}) from CUSTOM_KITS and fork-kit/common/bootstrap.sh."""
    kits = dict(CUSTOM_KITS)
    problems = {}
    shared = top / "fork-kit/common/bootstrap.sh"
    if shared.is_file():
        seen = set()
        for m in re.finditer(r"^\s*([a-z0-9-]+)\)\s+installer='([^']+)'", shared.read_text(), re.M):
            kit, installer = m.group(1), m.group(2)
            if kit in seen:
                problems.setdefault(kit, []).append(("row", "listed twice in fork-kit/common/bootstrap.sh"))
            elif kit in CUSTOM_KITS:
                problems.setdefault(kit, []).append(("row", "listed in both CUSTOM_KITS and fork-kit/common/bootstrap.sh"))
            else:
                kits[kit] = ("kit_install", installer, "kit")
            seen.add(kit)
    return kits, problems


def write_release(repo, entries, dest):
    """The files of a release tree, as a downloaded release commit holds them (plain files, their modes)."""
    batch = subprocess.run(["git", "-C", str(repo), "cat-file", "--batch"], capture_output=True, check=True,
                           input="".join(f"{oid}\n" for _, oid, _ in entries).encode()).stdout
    at = 0
    for mode, oid, path in entries:
        header_end = batch.index(b"\n", at)
        size = int(batch[at:header_end].split()[2])
        data = batch[header_end + 1:header_end + 1 + size]
        at = header_end + 2 + size
        p = dest / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        os.chmod(p, 0o755 if mode == "100755" else 0o644)


def bootstrap_runs(top, kit):
    """(the installer's path in the release, "kit" or "top" for its --source) as the kit's bootstrap runs it: its own
    bootstrap.sh, else its arm in the shared fork-kit/common/bootstrap.sh; None when no bootstrap names the kit."""
    own = top / "fork-kit" / kit / "bootstrap.sh"
    shared = top / "fork-kit/common/bootstrap.sh"
    if not own.is_file() and not shared.is_file():
        return None
    text = (own if own.is_file() else shared).read_text()
    names = {"top": ""}
    if not own.is_file():
        arm = re.search(rf"^\s*{re.escape(kit)}\) installer='([^']+)'", text, re.M)
        if not arm:
            return None
        names.update(kit=kit, installer=arm.group(1))

    def expand(s):
        return re.sub(r"\$\{?(\w+)\}?", lambda m: names.get(m.group(1), m.group(0)), s).strip("/")

    for name, value in re.findall(r'^(\w+)="(\$top[^"]*)"$', text, re.M):
        names[name] = "/" + expand(value)
    run, source = re.search(r'python3 -I -B "([^"]+)"', text), re.search(r'--source "([^"]+)"', text)
    if not run or not source:
        return None
    where = expand(source.group(1))
    return expand(run.group(1)), {"": "top", f"fork-kit/{kit}": "kit"}.get(where, where)


def kit_release_problems(top):
    """{kit: [(cause, text)]} for the release at TOP: what each kit's installer misses or fails on, and kit folders
    with an installer (sbin/ or bootstrap.sh) not covered by common/bootstrap.sh or CUSTOM_KITS."""
    kits, problems = discovered_kits(top)
    for kit_dir in sorted((top / "fork-kit").iterdir()) if (top / "fork-kit").is_dir() else []:
        if not kit_dir.is_dir():
            continue
        has_own_bootstrap = kit_dir.name != "common" and (kit_dir / "bootstrap.sh").is_file()
        has_installer = (kit_dir / "sbin").is_dir() or has_own_bootstrap
        if has_installer and kit_dir.name not in kits:
            problems.setdefault(kit_dir.name, []).append(
                ("row", "a fork-kit folder with an installer (sbin/ or bootstrap.sh) not in common/bootstrap.sh or CUSTOM_KITS"))
        elif kit_dir.name in kits and kit_dir.name not in CUSTOM_KITS and has_own_bootstrap:
            problems.setdefault(kit_dir.name, []).append(
                ("row", "has both its own bootstrap.sh and an arm in fork-kit/common/bootstrap.sh"))
    for kit, (how, installer, source) in kits.items():
        found = list(problems.get(kit, []))
        if not (top / "fork-kit" / kit / installer).is_file():
            found.append(("path", f"fork-kit/{kit}/{installer} is not in the release"))
            problems[kit] = found
            continue
        runs = bootstrap_runs(top, kit)
        if runs != (f"fork-kit/{kit}/{installer}", source):
            found.append(("row", f"its bootstrap runs {runs[0]} --source {runs[1] or 'top'}, the row says "
                                 f"fork-kit/{kit}/{installer} --source {source}" if runs else
                          "no bootstrap runs its installer with --source"))
        r = subprocess.run([sys.executable, "-I", "-B", "-c", KIT_CHECK, str(top), kit, how, installer, source],
                           capture_output=True, text=True, cwd=work)
        try:
            got = json.loads(r.stdout.strip().splitlines()[-1]) if r.returncode == 0 else None
        except (ValueError, IndexError):
            got = None
        if got is None:
            found.append(("ran", f"its file check failed to run: {(r.stderr or r.stdout).strip()[-400:]}"))
        else:
            found += [("path", m) for m in got["missing"]] + [("self-test", f) for f in got["failed"]]
        if found:
            problems[kit] = found
    return problems


def kit_failure_text(found):
    """One kit's problems, each kind of cause followed once by what it asks for."""
    causes = list(dict.fromkeys(c for c, _ in found))
    return " | ".join("; ".join(t for c, t in found if c == cause)[:1500] + f" ({CAUSES[cause]})" for cause in causes)


def mutated_release(name, change):
    """A copy of the release at rel_top, changed by CHANGE(folder)."""
    dest = work / name
    shutil.copytree(rel_top, dest, symlinks=True)
    change(dest)
    return dest


def edit(path, old, new):
    text = path.read_text()
    if old not in text:
        raise RuntimeError(f"{path}: {old!r} not found (the mutation needs updating)")
    path.write_text(text.replace(old, new, 1))


if real_ok:
    rel_top = work / "release-of-head"
    write_release(root, entries, rel_top)
    kits, _ = discovered_kits(rel_top)
    kit_problems = kit_release_problems(rel_top)
    check("release check: discovers every shared kit_install kit plus CUSTOM_KITS",
          len(kits) >= len(CUSTOM_KITS) + 12, str(sorted(kits)))
    for kit in sorted(set(kits) | set(kit_problems)):
        check(f"release holds what the {kit} kit's installer reads", kit not in kit_problems,
              kit_failure_text(kit_problems.get(kit, [])))
else:
    check("release holds what each kit's installer reads (the release tree above was refused)", False, why)
# The check itself: a kit whose file is not in the release fails (heavy without its capacity files, as on ci/v21).
if real_ok:
    mutated = work / "release-without-capacity"
    write_release(root, [e for e in entries if not e[2].startswith("packages/shared/src/capacity/")], mutated)
    caught = kit_release_problems(mutated).get("heavy", [])
    check("release check: a release without packages/shared/src/capacity fails the heavy kit, asking for the path",
          ("path", "capacity/capacity-rule.json") in caught and CAUSES["path"] in kit_failure_text(caught), str(caught))

    # Each installer's own missing_sources is what runs (not a copy of it in this test).
    DRIFT = "\n\ndef missing_sources(source):\n    return ['drift-sentinel']\n"
    OWN = {"heavy": "sbin/heavy-install", "model-guard": "sbin/model-guard-install", "desk": "sbin/desk-install",
           "pc-agents": "sbin/pc-agents", "gh-apps": "lib/ghapps/install.py"}

    def drift(top):
        for kit, rel_path in OWN.items():
            with open(top / "fork-kit" / kit / rel_path, "a") as f:
                f.write(DRIFT)
        (top / "fork-kit/newkit").mkdir()
        (top / "fork-kit/newkit/bootstrap.sh").write_text("#!/bin/sh\n")
        (top / "fork-kit/checkout-tool").mkdir()
        (top / "fork-kit/checkout-tool/README.md").write_text("# checkout-tool\n")
        edit(top / "fork-kit/model-guard/bootstrap.sh", '--source "$kit"', '--source "$top"')

    caught = kit_release_problems(mutated_release("release-drift", drift))
    for kit in OWN:
        check(f"release check: the {kit} row runs the installer's own missing_sources",
              ("path", "drift-sentinel") in caught.get(kit, []), str(caught.get(kit)))
    check("release check: a kit folder with only a bootstrap.sh and no row fails, asking for a row (not a path)",
          [c for c, _ in caught.get("newkit", [])] == ["row"] and CAUSES["row"] in kit_failure_text(caught["newkit"])
          and CAUSES["path"] not in kit_failure_text(caught["newkit"]), str(caught.get("newkit")))
    check("release check: a checkout-only kit folder (no sbin/, no bootstrap.sh) needs no row",
          "checkout-tool" not in caught, str(caught.get("checkout-tool")))
    no_shared = kit_release_problems(mutated_release("release-no-shared-bootstrap",
                                                     lambda t: (t / "fork-kit/common/bootstrap.sh").unlink()))
    check("release check: without common/bootstrap.sh, every kit_install folder with sbin/ fails closed",
          all([c for c, _ in no_shared.get(k, [])] == ["row"] for k in ("agent-guards", "cleaner", "golive")),
          str({k: no_shared.get(k) for k in ("agent-guards", "cleaner", "golive")}))
    check("release check: a bootstrap that passes another --source than its row fails, asking for the row",
          any(c == "row" and "--source top" in t for c, t in caught.get("model-guard", [])),
          str(caught.get("model-guard")))

    # The installers' copy, staging and self-test run on the release, and a check that cannot run says so.
    def loads_more(top):
        extra = "import os\nopen(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'not-in-release.txt'))\n"
        edit(top / "fork-kit/heavy/bin/heavy", '"""heavy:', extra + '"""heavy:')
        agent = top / ".github/scripts/fork-fleet-desk-agent.py"
        agent.write_text(extra + agent.read_text())
        (top / "fork-kit/agent-guards/sbin/agent-guards-install").write_text("this is not python\n")
        # a gate that finds its parent without os.getppid (here: the process that staged it, not a CI job's worker)
        edit(top / ".github/scripts/fork-fleet.py", "    pid = os.getppid() if pid is None else pid\n",
             "    if pid is None:\n        return int(open('/proc/self/stat').read().rsplit(')', 1)[1].split()[1])\n")

    caught = kit_release_problems(mutated_release("release-loads-more", loads_more))
    for kit, says in (("heavy", "bin/heavy --help failed"), ("desk", "fork-fleet-desk-agent.py --help fails")):
        check(f"release check: a copied {kit} script that loads a file the release lacks fails the {kit} self-test",
              any(c == "self-test" and says in t for c, t in caught.get(kit, []))
              and CAUSES["self-test"] in kit_failure_text(caught[kit]), str(caught.get(kit))[:1500])
    check("release check: a staged gate that finds its parent another way fails desk's self-test with the "
          "stand-in's message (the stand-in refused the kill: no exit 137)",
          any(c == "self-test" and "no-parent stand-in refused signal 9" in t for c, t in caught.get("desk", [])),
          str(caught.get("desk"))[:1500])
    check("release check: an installer that cannot run fails as 'did not run', not as a missing path",
          [c for c, _ in caught.get("agent-guards", [])] == ["ran"]
          and CAUSES["path"] not in kit_failure_text(caught["agent-guards"]), str(caught.get("agent-guards")))

for bad in ("/abs", "a/../b", "dir/", ""):
    t = work / f"cfg-{abs(hash(bad))}.json"
    t.write_text(json.dumps({**CFG, "paths": [bad]}))
    try:
        rel.load_config(t)
        ok = False
    except rel.Refuse:
        ok = True
    check(f"config: path {bad!r} is refused", ok)

rulesets = json.loads((root / ".github/fork-ci-release-rulesets.json").read_text())
by_target = {r["target"]: r for r in rulesets}
tag_rs, branch_rs = by_target.get("tag", {}), by_target.get("branch", {})
tag_patterns = tag_rs.get("conditions", {}).get("ref_name", {}).get("include", [])
check("ruleset: tags matching the release tags (and ci/v1) cannot be deleted or updated; creating them is allowed",
      any(cfg["tagPrefix"].startswith(p[len("refs/tags/"):-1]) for p in tag_patterns if p.endswith("*"))
      and {r["type"] for r in tag_rs.get("rules", [])} == {"deletion", "update"}, json.dumps(tag_rs))
check("ruleset: the release branch cannot be deleted or force-pushed; fast-forward pushes are allowed",
      branch_rs.get("conditions", {}).get("ref_name", {}).get("include") == [f"refs/heads/{cfg['branch']}"]
      and {r["type"] for r in branch_rs.get("rules", [])} == {"deletion", "non_fast_forward"}, json.dumps(branch_rs))
check("ruleset: both active, nobody bypasses",
      all(r.get("enforcement") == "active" and r.get("bypass_actors") == [] for r in rulesets) and len(rulesets) == 2)

wf = yaml.safe_load((root / ".github/workflows/fork-ci-release.yml").read_text())
on = wf.get(True, wf.get("on"))
jobs = wf["jobs"]
check("workflow: starts on the push secret scan of main (workflow_run) and by hand, with a source input",
      set(on) == {"workflow_dispatch", "workflow_run"} and on["workflow_dispatch"]["inputs"]["source"]["default"] == ""
      and on["workflow_run"] == {"workflows": [yaml.safe_load((root / cfg["requiredWorkflow"]).read_text())["name"]],
                                 "types": ["completed"]}
      and "SOURCE" not in wf["env"], str(on))
plan_step = next(s for s in jobs["plan"]["steps"] if s.get("id") == "plan")
rel_step = next(s for s in jobs["release"]["steps"] if s.get("id") == "release")
check("workflow: the plan plans main's tip (or the input), the release releases exactly what the plan resolved",
      plan_step["env"]["SOURCE"] == "${{ inputs.source || 'tip' }}"
      and jobs["plan"]["outputs"]["source"] == "${{ steps.plan.outputs.source }}"
      and rel_step["env"]["SOURCE"] == "${{ needs.plan.outputs.source }}")
check("workflow: the plan says whether the alert issue is open (the same title the alert uses)",
      '--alert-title "$ALERT_TITLE"' in plan_step["run"] and "$ALERT_TITLE" in json.dumps(jobs["alert"])
      and jobs["plan"]["outputs"]["alert_open"] == "${{ steps.plan.outputs.alert_open }}"
      and jobs["plan"]["permissions"].get("issues") == "read")
check("config: releases follow main's push runs (owner 12-19), not the night's full suite",
      cfg["requiredEvents"] == ["push"] and "daily" not in cfg["requiredWorkflow"], str(cfg["requiredEvents"]))
# The plan job's if:, as GitHub would evaluate it, for workflow_run events (a dispatch: no workflow_run).
sys.path.insert(0, str(root / ".github/scripts"))
from fork_workflow_expr import gh_eval  # noqa: E402
plan_if = jobs["plan"]["if"].strip()
plan_if = plan_if[3:-2] if plan_if.startswith("${{") else plan_if


def plan_runs(event_name, **wr):
    base = {"event": "push", "conclusion": "success", "head_branch": "main", "path": cfg["requiredWorkflow"],
            "head_repository": {"full_name": "scuttletoby/t3code"}}
    ctx = {"github": {"repository_id": "1455037189", "event_name": event_name, "repository": "scuttletoby/t3code",
                      "event": {"workflow_run": dict(base, **wr)} if event_name == "workflow_run" else {}},
           "inputs": {}}
    return bool(gh_eval(plan_if, ctx))


for label, args, want in (("a green push scan of main", ("workflow_run",), True),
                          ("a dispatch", ("workflow_dispatch",), True),
                          ("a red scan (it may have replaced a waiting green run; the tip's check decides)",
                           ("workflow_run",), True),
                          ("a cancelled scan", ("workflow_run",), True),
                          ("another workflow that took the name", ("workflow_run",), False),
                          ("a pull request's run", ("workflow_run",), False),
                          ("another branch", ("workflow_run",), False),
                          ("a run from another repository", ("workflow_run",), False)):
    wr = {"a red scan (it may have replaced a waiting green run; the tip's check decides)": {"conclusion": "failure"},
          "a cancelled scan": {"conclusion": "cancelled"},
          "another workflow that took the name": {"path": ".github/workflows/fork-tests.yml"},
          "a pull request's run": {"event": "pull_request"},
          "another branch": {"head_branch": "feature"},
          "a run from another repository": {"head_repository": {"full_name": "someone/t3code"}}}.get(label, {})
    check(f"workflow: plan runs for {label}: {want}", plan_runs(*args, **wr) is want)


def job_if(job, event_name, results, plan_out=None):
    """The job's if:, as GitHub evaluates it, with the needs' results; status functions from those results."""
    expr = jobs[job]["if"].strip()
    expr = expr[3:-2] if expr.startswith("${{") else expr
    needs = {k: {"result": v, "outputs": dict(plan_out or {}) if k == "plan" else {}} for k, v in results.items()}
    ctx = {"github": {"repository_id": "1455037189", "event_name": event_name, "ref": "refs/heads/main",
                      "repository": "scuttletoby/t3code"}, "inputs": {}, "needs": needs}
    return bool(gh_eval(expr, ctx))


S, K, F, C = "success", "skipped", "failure", "cancelled"
for label, res, out, smoke_want, alert_want in (
        ("a pull request's scan (plan skipped)", (K, K, K), {}, False, False),
        ("a merge that released", (S, S, S), {"action": "release"}, True, None),
        ("a merge that planned none, no alert open", (S, K, K), {"action": "none", "alert_open": "false"}, False, False),
        ("a merge that planned none with the alert open", (S, K, K), {"action": "none", "alert_open": "true"}, True,
         None),
        ("a plan that failed (refused)", (F, K, K), {"action": "refused", "alert_open": "true"}, False, True),
        ("a plan that was cancelled", (C, K, K), {}, False, True),
        ("a release that failed", (S, S, F), {"action": "release"}, False, True)):
    r3 = dict(zip(("plan", "guard", "release"), res))
    check(f"workflow: smoke runs after {label}: {smoke_want}", job_if("smoke", "workflow_run", r3, out) is smoke_want)
    for sm in ((S, F) if smoke_want else (K,)):
        want = alert_want if alert_want is not None else True
        check(f"workflow: alert runs after {label}, smoke {sm}: {want}",
              job_if("alert", "workflow_run", dict(r3, smoke=sm), out) is want)
check("workflow: by hand, smoke and alert always run",
      job_if("smoke", "workflow_dispatch", {"plan": K, "guard": K, "release": K})
      and job_if("alert", "workflow_dispatch", {"plan": K, "guard": K, "release": K, "smoke": S}))
check("workflow: one release at a time, never cancelled half-way",
      wf.get("concurrency", {}).get("cancel-in-progress") is False)
check("workflow: no write permission but the alert's issues (the push uses FORK_PUSH_TOKEN)",
      wf.get("permissions") == {} and jobs["alert"]["permissions"] == {"contents": "read", "issues": "write"}
      and all("write" not in json.dumps(j.get("permissions", {})) for k, j in jobs.items() if k != "alert"))
check("workflow: a refused or failed run opens an issue (alert after every job, fork-run-alert.sh)",
      set(jobs["alert"]["needs"]) == set(jobs) - {"alert"} and "always()" in jobs["alert"]["if"]
      and "fork-run-alert.sh" in json.dumps(jobs["alert"]))
uses_token = [jid for jid, j in jobs.items() if "secrets.FORK_PUSH_TOKEN" in json.dumps(j)]
check("workflow: only guard (presence) and release (value) see FORK_PUSH_TOKEN",
      set(uses_token) == {"guard", "release"} and jobs["release"].get("environment") == "fork-push"
      and "secrets.FORK_PUSH_TOKEN != ''" in json.dumps(jobs["guard"]), str(uses_token))
check("workflow: release runs only after this attempt's guard passed",
      jobs["release"].get("if") == "needs.guard.outputs.attempt == github.run_attempt")
rel_run = next((s.get("run", "") for s in jobs["release"]["steps"] if s.get("id") == "release"), "")
check("workflow: release is the script's release with the required check, of the given source",
      "fork-ci-release.py release --require-check" in rel_run and '--source "$SOURCE"' in rel_run)
# The check the release needs is the one the scan workflow's push run makes: its one job's name besides `outside_pr`
# (the pull-request notice every fork workflow has), which runs on a push to main (its if:, as GitHub evaluates it).
scan_wf = yaml.safe_load((root / cfg["requiredWorkflow"]).read_text())
scan_jobs = [j for jid, j in scan_wf["jobs"].items() if jid != "outside_pr"]
derived = scan_jobs[0].get("name") if len(scan_jobs) == 1 else None
check("config: requiredCheck is the check the scan workflow's push run makes", cfg["requiredCheck"] == derived, str(derived))
scan_if = scan_jobs[0]["if"].strip()
scan_if = scan_if[3:-2] if scan_if.startswith("${{") else scan_if
check("config: the scan job runs on a push to main", bool(gh_eval(scan_if, {"github": {
    "repository_id": "1455037189", "event_name": "push", "ref": "refs/heads/main", "repository": "scuttletoby/t3code",
    "event": {"deleted": False, "repository": {"default_branch": "main"}}}})))
check("config: the scan workflow starts on a push to main",
      (scan_wf.get(True) or scan_wf.get("on"))["push"] == {"branches": [cfg["sourceBranch"]]})
full = yaml.safe_load((root / ".github/workflows/fork-tests-full.yml").read_text())
check("full: the night's full run starts no release (releases follow main by day; its reds become fix PRs)",
      "fork-ci-release" not in json.dumps(full["jobs"]), str(list(full["jobs"])))
check("workflow: the plan job writes nothing (plan, no token)",
      "fork-ci-release.py plan --require-check" in json.dumps(jobs["plan"]) and "FORK_PUSH" not in json.dumps(jobs["plan"]))
smoke_uses = [s.get("uses", "") for s in jobs["smoke"]["steps"] if s.get("uses")]
check("workflow: the smoke test runs a released action from a remote ref of the release branch (not ./)",
      smoke_uses == [f"scuttletoby/t3code/fork-ci/actions/job-changed@{cfg['branch']}"], str(smoke_uses))
check("workflow: the smoke test checks the unpacked files and the released SHA",
      "verify-download" in json.dumps(jobs["smoke"]) and "needs.release.outputs.sha" in json.dumps(jobs["smoke"])
      and f"_actions/scuttletoby/t3code/{cfg['branch']}" in json.dumps(jobs["smoke"]))

print(f"\n{len(failures)} failed" if failures else f"\nall passed: {len(oks)} ok, 0 skipped")
sys.exit(1 if failures else 0)
