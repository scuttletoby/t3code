"""Checks the shape of .github/workflows/fork-release.yml that its guards rely on.

    python3 .github/scripts/fork-release-workflow.test.py [path/to/fork-release.yml]

Needs PyYAML. Each check prints ok/FAIL; any FAIL exits 1.
"""

import pathlib
import re
import sys

import yaml

from fork_workflow_expr import gh_eval

root = pathlib.Path(__file__).resolve().parents[2]
path = pathlib.Path(sys.argv[1]) if len(sys.argv) > 1 else root / ".github/workflows/fork-release.yml"
text = path.read_text()
wf = yaml.safe_load(text)
desktop = yaml.safe_load((root / ".github/workflows/release-desktop.yml").read_text())
jobs = wf["jobs"]
failures = []
# The ok lines printed, for the end line: fork-ci-tests.cjs checks its count against them (#664).
oks = []


def check(name, ok, detail=""):
    if ok:
        oks.append(1)
    print(("ok   " if ok else "FAIL ") + name + ("" if ok or not detail else f"\n     | {detail}"))
    if not ok:
        failures.append(name)


def steps(job):
    return job.get("steps", [])


def all_steps():
    for job_id, job in jobs.items():
        for step in steps(job):
            yield job_id, step


# Actions run by commit, so a moved tag cannot change what runs (the release action holds a write
# token). Local actions and workflows are part of this repository.
unpinned = []
for line in text.splitlines():
    m = re.match(r"\s*(?:-\s*)?uses:\s*(\S+)(.*)$", line)
    if not m or m.group(1).startswith("./"):
        continue
    if not re.fullmatch(r"[\w.-]+/[\w./-]+@[0-9a-f]{40}", m.group(1)) or not re.match(r"\s*#\s*v\d", m.group(2)):
        unpinned.append(m.group(1))
check("external actions are pinned by commit SHA with a version comment", not unpinned, ", ".join(unpinned))

# Runners are named by OS version: a moving label such as ubuntu-latest can swap the OS under a
# release, and a newer glibc on the build host breaks the Linux build's glibc ceiling
# (scripts/linux-glibc.ts). Upstream's release.yml pins its Linux runners to Ubuntu 24.04 too.
moving = []
for job_id, job in jobs.items():
    labels = [job.get("runs-on")] + [(job.get("with") or {}).get(k) for k in ("runner", "verify_runner")]
    moving += [f"{job_id}: {l}" for l in labels if isinstance(l, str) and re.search(r"-latest\b", l)]
check("no job runs on a moving -latest runner label", not moving, ", ".join(moving))
linux = [(job.get("with") or {}).get("runner") for job in jobs.values()
         if (job.get("with") or {}).get("platform") in ("linux", "win")]
check("Linux-built desktop jobs run on ubuntu-24.04", linux and all(r == "ubuntu-24.04" for r in linux),
      ", ".join(map(str, linux)))

# Named secrets only: the signing secrets release-desktop.yml declares, nothing inherited. The fork's
# macOS certificate goes to the macOS builds only.
declared = set(desktop[True]["workflow_call"]["secrets"])
mac_only = {"FORK_MAC_SIGNING_P12", "FORK_MAC_SIGNING_P12_PASSWORD"}
inherit = [j for j, job in jobs.items() if job.get("secrets") == "inherit"]
check("no job passes secrets: inherit", not inherit, ", ".join(inherit))
wrong = []
for job_id, job in jobs.items():
    if job.get("uses") == "./.github/workflows/release-desktop.yml":
        passed = job.get("secrets")
        expected = declared if (job.get("with") or {}).get("platform") == "mac" else declared - mac_only
        if not isinstance(passed, dict) or set(passed) != expected or any(
            v != "${{ secrets.%s }}" % k for k, v in passed.items()
        ):
            wrong.append(job_id)
check("release-desktop.yml gets exactly the secrets it declares", mac_only <= declared and not wrong, ", ".join(wrong))
check("FORK_PUSH_TOKEN appears nowhere", "FORK_PUSH_TOKEN" not in text)

# actions/checkout fails on upstream's gitlinks without .gitmodules once it cleans up credentials;
# every job checks out with the shared plain-git step instead (fork-contracts.test.py runs it).
bad = [j for j, s in all_steps() if str(s.get("uses", "")).startswith("actions/checkout@")]
check("no job uses actions/checkout", not bad, ", ".join(bad))
plain = {j for j, s in all_steps() if s.get("name") == "Checkout" and "git init" in str(s.get("run", ""))}
check("every job that checks out uses the plain-git step, with no token",
      plain == {"preflight", "build_bundle", "route", "release_watch", "assemble", "publish", "publish_macos"}
      and all("github.token" not in yaml.safe_dump(s) and "secrets." not in yaml.safe_dump(s)
              for _, s in all_steps() if s.get("name") == "Checkout"), ", ".join(sorted(plain)))

# The release pool (.github/fork-fleet.md, "The release pool"): route and its watch run the fleet
# script of this workflow's own commit, never of the commit being built; only the macOS jobs may go
# to the owner's Mac, and only for route's own attempt (a re-run of failed jobs is GitHub-hosted).
for job_id in ("route", "release_watch"):
    ck = next((s for j, s in all_steps() if j == job_id and s.get("name") == "Checkout"), {})
    check(f"{job_id}: checks out the fleet script at github.workflow_sha", (ck.get("env") or {}) == {
        "REF": "${{ github.workflow_sha }}", "HISTORY": "tip",
        "SPARSE": "/.github/fork-fleet.json /.github/scripts/"})
# actions: write starts the run whose title is the Mac's report as it is now (#2780); only that step gets the token.
check("route has no other permission, gives its token to its last step only, and never fails the release",
      jobs["route"].get("permissions") == {"actions": "write"}
      and [i for i, s in enumerate(jobs["route"]["steps"]) if "github.token" in str(s)] == [len(jobs["route"]["steps"]) - 1] and jobs["route"]["steps"][-1].get("continue-on-error") is True)
check("of this workflow's own jobs only these hold actions: write (tests calls fork-tests.yml)",
      jobs["release_watch"].get("permissions") == {"actions": "write"}
      and [j for j, job in jobs.items() if (job.get("permissions") or {}).get("actions") == "write"]
      == ["tests", "route", "release_watch", "follow_up_end"])
# #2713: a follow-up's end starts no workflow_run (its run is made with fork-fleet.yml's token), so
# its last job dispatches fork-fleet.yml itself: no checkout, no code, only that dispatch.
end_job = jobs["follow_up_end"]
end_run = " ".join(str(s.get("run", "")) for s in end_job["steps"])
check("follow_up_end only dispatches fork-fleet.yml with this run's id, after every job a follow-up runs",
      end_job.get("permissions") == {"actions": "write"} and len(end_job["steps"]) == 1
      and "actions/workflows/fork-fleet.yml/dispatches" in end_run and "inputs[after_run]=$RUN_ID" in end_run
      and (end_job["steps"][0].get("env") or {}).get("RUN_ID") == "${{ github.run_id }}"
      and set(end_job["needs"]) == {"preflight", "route", "release_watch", "build_bundle", "desktop_mac_arm64",
                                    "verify_mac_signature", "publish_macos"},
      str(end_job.get("needs")))
attempt = "needs.route.outputs.attempt == github.run_attempt && "
check("release_watch runs in route's own attempt only (a re-run of failed jobs has no Mac job to wait for)",
      jobs["release_watch"].get("if")
      == "needs.route.outputs.watch == 'true' && needs.route.outputs.attempt == github.run_attempt")
mac_build = jobs["desktop_mac_arm64"]["with"]["runner"]
mac_verify = jobs["verify_mac_signature"]["runs-on"]
check("the macOS build goes to route's labels for route's own attempt only, else GitHub-hosted",
      mac_build == "${{ " + attempt + "needs.route.outputs.mac_build || vars.FORK_MACOS_RUNNER || 'macos-26' }}")
check("the macOS signature check goes to route's labels for route's own attempt only, else GitHub-hosted",
      mac_verify == "${{ " + attempt + "needs.route.outputs.mac_verify && fromJSON(needs.route.outputs.mac_verify)"
      " || vars.FORK_MACOS_RUNNER || 'macos-26' }}")
other = [j for j, job in jobs.items() if j not in ("desktop_mac_arm64", "verify_mac_signature")
         and "needs.route" in yaml.safe_dump({k: v for k, v in job.items() if k in ("runs-on", "with")})]
check("no other job's runner comes from route", not other, ", ".join(other))
check("release-desktop.yml takes a label or a JSON list of labels",
      desktop[True]["workflow_call"]["inputs"]["runner"]["type"] == "string"
      and desktop["jobs"]["build"]["runs-on"]
      == "${{ startsWith(inputs.runner, '[') && fromJSON(inputs.runner) || inputs.runner }}")
# On the release pool upstream's setup-ci-deps restores the hosted Vite+ entry, whose vp is missing there
# (#2663): its step runs on GitHub-hosted runners only, and the fork's copy (hosted-only Vite+ and saves)
# runs everywhere else, with the same install and no node_modules cache (signed output).
setups = {str(s.get("uses")): s for s in desktop["jobs"]["build"]["steps"]
          if str(s.get("uses", "")).endswith("setup-ci-deps")}
up, copy = setups.get("./.github/actions/setup-ci-deps"), setups.get("./.github/actions/fork-setup-ci-deps")
check("release-desktop.yml sets up with upstream's action on GitHub-hosted runners, the fork's copy elsewhere",
      len(setups) == 2 and up is not None and copy is not None
      and up.get("if") == "runner.environment == 'github-hosted'"
      and copy.get("if") == "runner.environment != 'github-hosted'"
      and copy["with"].get("install-args") == up["with"].get("install-args")
      and copy["with"].get("cache-node-modules") == "false", str(sorted(setups)))

# The release's files go up through fork-release.sh draft, which tries again (#3165): no action uploads them.
check("no release action uploads a file",
      not [s for _, s in all_steps() if "action-gh-release" in str(s.get("uses", ""))])

# The write token: only the publish job and the macOS follow-up's publish_macos have it, and only
# their release-writing steps use it.
write_jobs = [j for j, job in jobs.items() if (job.get("permissions") or {}).get("contents") == "write"]
check("only publish and publish_macos have contents: write", write_jobs == ["publish", "publish_macos"],
      ", ".join(write_jobs))
package_code = re.compile(r"(^|[\s;&|(])(vp|node|npm|npx|pnpm|bun)\s")
for job_id in write_jobs:
    job_steps = steps(jobs[job_id])
    runs_packages = [s.get("name") for s in job_steps
                     if str(s.get("uses", "")).startswith("./") or package_code.search(str(s.get("run", "")))]
    check(f"{job_id}: runs no package code", not runs_packages, ", ".join(map(str, runs_packages)))
    guard = [s for s in job_steps if "git init" in str(s.get("run", ""))]
    check(f"{job_id}: checks out only its guard scripts, at github.workflow_sha",
          len(guard) == 1 and guard[0].get("env") == {"REF": "${{ github.workflow_sha }}", "HISTORY": "tip",
                                                      "SPARSE": "/.github/scripts/"})
    conc = jobs[job_id].get("concurrency") or {}
    check(f"{job_id}: in the publish group, which never cancels",
          conc.get("group") == "fork-release-publish" and conc.get("cancel-in-progress") is False)

# The macOS follow-up's publish (#2699): the token reaches only the mac-sums and mac-add steps; it
# attests the new SHA256SUMS, compares the files with the verified hashes first, and adds last.
mac_steps = steps(jobs["publish_macos"])
mac_token = [s.get("name") for s in mac_steps if "github.token" in yaml.safe_dump(s) or "secrets." in yaml.safe_dump(s)]
mac_runs = [str(s.get("run", "")) for s in mac_steps]
mac_names = [s.get("name") for s in mac_steps]
check("publish_macos: the token reaches only its mac-sums and mac-add steps",
      mac_token == ["Write SHA256SUMS with this macOS", "Add macOS to the release"]
      and 'bash .github/scripts/fork-release.sh mac-sums "$TAG" release-assets' in mac_runs
      and any('bash .github/scripts/fork-release.sh mac-add "$TAG" "$VERSION" release-assets' in r for r in mac_runs),
      ", ".join(map(str, mac_token)))
mac_attest = [s for s in mac_steps if str(s.get("uses", "")).startswith("actions/attest-build-provenance@")]
mac_compare = [s for s in mac_steps if "needs.verify_mac_signature.outputs.sums" in str((s.get("env") or {}).get("VERIFIED"))]
check("publish_macos: compares with the verified hashes, writes and attests SHA256SUMS, then adds",
      len(mac_attest) == 1 and mac_attest[0]["with"]["subject-path"] == "release-assets/SHA256SUMS" and len(mac_compare) == 1
      and mac_names.index(mac_compare[0]["name"]) < mac_names.index("Write SHA256SUMS with this macOS")
      < mac_names.index(mac_attest[0]["name"]) < mac_names.index("Add macOS to the release") == len(mac_names) - 1
      and (jobs["publish_macos"].get("permissions") or {}) == {"contents": "write", "id-token": "write",
                                                                "attestations": "write"})
mac_if = " ".join(str(jobs["publish_macos"].get("if") or "").split())
check("publish_macos runs for a follow-up only, after a verified build or to finish a stopped swap",
      "inputs.macos_for &&" in mac_if and "!cancelled()" in mac_if
      and "(needs.preflight.outputs.macos == 'finish' || (needs.preflight.outputs.macos == 'build' && "
          "needs.desktop_mac_arm64.result == 'success' && needs.verify_mac_signature.result == 'success'))" in mac_if,
      mac_if)

for job_id in ["publish"]:
    job_steps = steps(jobs[job_id])
    token_steps = [s for s in job_steps if "github.token" in yaml.safe_dump(s) or "secrets." in yaml.safe_dump(s)]
    allowed = [s for s in token_steps
               if re.fullmatch(r"bash \.github/scripts/fork-release\.sh (on-main|remove-drafts|draft|publish|tidy) .*", str(s.get("run", "")).strip())]
    check(f"{job_id}: the token reaches only the on-main, remove-drafts, draft, publish and tidy steps",
          len(token_steps) == len(allowed) == 5, ", ".join(str(s.get("name")) for s in token_steps))

    def index(pred):
        return next((i for i, s in enumerate(job_steps) if pred(s)), -1)

    remove = index(lambda s: "fork-release.sh remove-drafts" in str(s.get("run", "")))
    create = index(lambda s: str(s.get("run", "")).strip()
                   == 'bash .github/scripts/fork-release.sh draft "$TAG" "$REF" release-notes.md')
    publish = index(lambda s: "fork-release.sh publish" in str(s.get("run", "")))
    check(f"{job_id}: refuse/remove drafts, then create the draft, then publish it",
          -1 < remove < create < publish)
    tidy = job_steps[index(lambda s: str(s.get("run", "")).strip() == 'bash .github/scripts/fork-release.sh tidy "$TIDY"')]
    check(f"{job_id}: tidies the releases list last, only after a publish, never failing it, and removes nothing by default",
          tidy is job_steps[-1] and tidy.get("if") == "steps.publish.outputs.published == 'true'"
          and tidy.get("continue-on-error") is True and tidy.get("timeout-minutes", 99) <= 5
          and (tidy.get("env") or {}).get("TIDY") == "${{ vars.FORK_RELEASE_TIDY || 'list' }}", str(tidy))
    on_main = index(lambda s: str(s.get("run", "")).strip()
                    == 'bash .github/scripts/fork-release.sh on-main "$REF"')
    check(f"{job_id}: checks the commit is on main before anything is written",
          -1 < on_main < remove
          and (job_steps[on_main].get("env") or {}).get("WORKFLOW_REF") == "${{ github.workflow_ref }}"
          and (job_steps[on_main].get("env") or {}).get("REF") == "${{ needs.preflight.outputs.ref }}")
    attest = index(lambda s: str(s.get("uses", "")).startswith("actions/attest-build-provenance@"))
    subjects = str(((job_steps[attest].get("with") or {}) if attest >= 0 else {}).get("subject-path", "")).split()
    check(f"{job_id}: attests the server archives and SHA256SUMS before the draft is created",
          -1 < on_main < attest < create   # the certificate says refs/heads/main for any dispatched ref
          and subjects == ["release-assets/*.tar.gz", "release-assets/SHA256SUMS"])
    perms = jobs[job_id].get("permissions") or {}
    check(f"{job_id}: may sign (id-token) and store (attestations) the provenance",
          perms.get("id-token") == "write" and perms.get("attestations") == "write")
    if create >= 0 and publish >= 0:
        check(f"{job_id}: publishes the draft it created, by id",
              job_steps[create].get("id") == "draft"
              and "steps.draft.outputs.id" in yaml.safe_dump(job_steps[publish]))

# Shell steps fail on any error in a pipeline.
lax = []
for job_id, s in all_steps():
    run = s.get("run")
    if run is None:
        continue
    lines = [l for l in run.strip().splitlines() if l.strip() and not l.strip().startswith("#")]
    if s.get("shell") != "bash" or (len(lines) > 1 and lines[0].strip() != "set -euo pipefail"):
        lax.append(f"{job_id}/{s.get('name')}")
check("run steps use bash and multi-line ones start with set -euo pipefail", not lax, "; ".join(lax))

runs = "\n".join(str(s.get("run", "")) for _, s in all_steps())
check("preflight resolves the version through the guard script",
      "fork-release.sh resolve" in "\n".join(str(s.get("run", "")) for s in steps(jobs["preflight"])))
check("preflight runs the guard tests", "fork-release.test.sh" in runs)
check("the CLI archives are checked for the release repository", "fork-release.sh check-archives release-assets" in runs)
check("preflight runs this shape test", "fork-release-workflow.test.py" in
      "\n".join(str(s.get("run", "")) for s in steps(jobs["preflight"])))

# SHA256SUMS lists every file a person downloads, desktop apps included (#822), and is written in
# assemble, which runs after every desktop build.
sums = [s for s in steps(jobs["assemble"]) if "> SHA256SUMS" in str(s.get("run", ""))]
sums_run = str(sums[0].get("run", "")) if len(sums) == 1 else ""
check("assemble writes one SHA256SUMS over the server archives, the desktop files and the archive's own stamp",
      len(sums) == 1 and "sha256sum -- t3-*.tar.gz *.zip *.dmg *.exe *.AppImage runtime.sha256 > SHA256SUMS" in sums_run
      and '"t3-$VERSION-linux-x64/client/runtime.sha256" > runtime.sha256' in sums_run
      and {"desktop_linux_x64", "desktop_win_x64", "desktop_mac_arm64"}
      <= set(jobs["assemble"].get("needs", [])))

# The shipped macOS apps verify as a person unpacks them; assemble waits for it (#822).
verify_mac = jobs.get("verify_mac_signature", {})
verify_runs = "\n".join(str(s.get("run", "")) for s in steps(verify_mac))
check("verify_mac_signature unpacks each macOS zip and dmg and runs codesign --verify --deep --strict",
      "verify_mac_signature" in jobs["assemble"].get("needs", [])
      and {"desktop_mac_arm64"} <= set(verify_mac.get("needs", []))
      and "macos" in str(verify_mac.get("runs-on", ""))
      and "ditto -x -k" in verify_runs and "hdiutil attach" in verify_runs
      and "codesign --verify --deep --strict" in verify_runs)
# Once the variable is set, a build that fell back to ad hoc ("# designated => cdhash ...") fails:
# only the signed form's line is compared, and every app is compared.
verify_env = [s.get("env", {}) for s in steps(verify_mac) if s.get("id") == "verify"]
check("verify_mac_signature requires FORK_MAC_DESIGNATED_REQUIREMENT of each app once it is set",
      verify_env == [{"DESIGNATED_REQUIREMENT": "${{ vars.FORK_MAC_DESIGNATED_REQUIREMENT }}"}]
      and 'requirements="$(codesign -d -r- "${apps[0]}" 2>&1)"' in verify_runs
      and "got=\"$(sed -n 's/^designated => //p' <<< \"$requirements\")\"" in verify_runs
      and 'if [[ "$got" != "$want" ]]; then' in verify_runs
      and 'if [[ -n "$want" ]]; then' in verify_runs)
check("verify_mac_signature holds no token and detaches each dmg on any exit",
      verify_mac.get("permissions") == {}
      and "trap 'hdiutil detach \"$mount\" -force" in verify_runs)

# The macOS files that ship are the ones verified: assemble compares SHA256SUMS with the hashes
# verify_mac_signature printed (#822).
compare = [s for s in steps(jobs["assemble"])
           if "needs.verify_mac_signature.outputs.sums" in str(s.get("env", {}).get("VERIFIED", ""))]
assemble_names = [s.get("name") for s in steps(jobs["assemble"])]
check("assemble compares the macOS lines of SHA256SUMS with the verified hashes",
      "shasum -a 256 --" in verify_runs and "steps.verify.outputs.sums" in str(verify_mac.get("outputs", {}).get("sums"))
      and len(compare) == 1 and "SHA256SUMS" in str(compare[0].get("run", ""))
      and sums and assemble_names.index(compare[0].get("name")) > assemble_names.index(sums[0].get("name")))

# Every file the publish job uploads for people has a SHA256SUMS line: the check's patterns are the
# publish list less the files the apps read (*.blockmap, *.yml) and SHA256SUMS itself.
published = {line.strip().removeprefix("release-assets/")
             for line in str((jobs["publish"].get("env") or {}).get("RELEASE_FILES", "")).splitlines() if line.strip()}
shipped = published - {"*.blockmap", "*.yml", "SHA256SUMS"}
covers = [s for s in steps(jobs["assemble"]) if "sha256sum --check" in str(s.get("run", ""))]
covers_run = str(covers[0].get("run", "")) if len(covers) == 1 else ""
loop = re.search(r"for file in ([^;]+); do", covers_run)
check("assemble checks SHA256SUMS has a line for every file the publish job uploads",
      bool(shipped) and loop is not None and set(loop.group(1).split()) == shipped
      and assemble_names.index(covers[0].get("name")) < assemble_names.index("Upload release files"),
      f"publish uploads {sorted(shipped)}, the check reads {loop.group(1) if loop else None}")

# The server bundle check skips dist/client, which names this repository on every Actions build.
bundle_steps = [s for s in steps(jobs["build_bundle"]) if "check-bundle" in str(s.get("run", ""))]
check("the server bundle is checked through check-bundle (without dist/client)",
      [str(s.get("run", "")).strip() for s in bundle_steps]
      == ["bash .github/scripts/fork-release.sh check-bundle apps/server/dist"])

# What upstream's release.yml does to the bundle between building and uploading it, the fork does
# too: release-desktop.yml (shared) expects it, as with the staged web asset manifest (#42806).
def between(names, first, last):
    return names[names.index(first) + 1 : names.index(last)] if first in names and last in names else None


upstream_bundle = (yaml.safe_load((root / ".github/workflows/release.yml").read_text())["jobs"]
                   .get("build_bundle", {}))
up_names = [s.get("name") for s in steps(upstream_bundle)]
fork_names = [s.get("name") for s in steps(jobs["build_bundle"])]
up_between = between(up_names, "Build JS bundle", "Upload JS bundle")
fork_between = between(fork_names, "Build JS bundle", "Upload JS bundle") or []
missing = [n for n in (up_between or []) if n not in fork_between]
check("build_bundle runs every step upstream's release.yml runs between building and uploading the bundle",
      up_between is not None and not missing, f"missing: {missing}" if up_between is not None
      else "release.yml's build_bundle has no 'Build JS bundle' then 'Upload JS bundle'")

# The build names this fork through the setting scripts/lib/release-repository.ts reads.
build = next((s for s in steps(jobs["build_bundle"]) if s.get("name") == "Build JS bundle"), {})
check("the build sets T3CODE_DESKTOP_UPDATE_REPOSITORY to this repository",
      (build.get("env") or {}).get("T3CODE_DESKTOP_UPDATE_REPOSITORY") == "${{ github.repository }}")
check("the former name T3CODE_RELEASE_REPOSITORY appears nowhere", "T3CODE_RELEASE_REPOSITORY" not in text)

# The write job's guard script comes from the workflow's own commit, not the commit being built.
guard = [s for s in steps(jobs["publish"]) if "git init" in str(s.get("run", ""))]
check("publish checks out only its guard scripts, at github.workflow_sha",
      len(guard) == 1 and guard[0].get("env") == {"REF": "${{ github.workflow_sha }}", "HISTORY": "tip",
                                                  "SPARSE": "/.github/scripts/"})

# The release checks the whole fork for schema and migration changes (pull requests check their own changes):
# preflight, which every build and the publish job need, runs it over every commit since the upstream release it
# is built on, with nothing that could let it pass silently (no if:, no continue-on-error, no narrower range).
pre = steps(jobs["preflight"])
schema = [i for i, s in enumerate(pre) if "fork-schema-check.cjs" in str(s.get("run", ""))]
step = pre[schema[0]] if len(schema) == 1 else {}
meta = next((i for i, s in enumerate(pre) if s.get("id") == "meta"), None)
# fork-release.sh resolve fetches the upstream tags (refs/upstream-tags/*) the step's range starts at
resolve = next((i for i, s in enumerate(pre) if "fork-release.sh resolve" in str(s.get("run", ""))), None)
check("preflight's schema step: the whole fork since its upstream release, no if: or continue-on-error on the step, "
      "none on the job but the repository guard, after the resolve step that fetches the upstream tags, full history, and the build and publish "
      "jobs need preflight",
      len(schema) == 1 and meta is not None and meta < schema[0] and resolve is not None and resolve < schema[0]
      # A macOS follow-up adds to a release whose own run checked this; nothing else may skip it.
      and step.get("if") == "${{ !inputs.macos_for }}"
      and "continue-on-error" not in step and "continue-on-error" not in jobs["preflight"]
      and jobs["preflight"].get("if") in (None, "github.repository_id == '1455037189'")
      and {"build_bundle", "publish"} <= set(jobs)
      and step.get("run") == 'node .github/scripts/fork-schema-check.cjs --config-ref HEAD "refs/upstream-tags/$BASE_TAG^{commit}" HEAD'
      and step.get("env") == {"BASE_TAG": "${{ steps.meta.outputs.base_tag }}"}
      and pre[0].get("env", {}).get("HISTORY") == "full"
      and all("preflight" in ([j.get("needs")] if isinstance(j.get("needs"), str) else j.get("needs") or [])
              for name, j in jobs.items() if name in ("build_bundle", "publish")),
      f"schema steps {schema}, meta {meta}: {step}")

# Releases follow main on push (event-driven, no schedule), queue push runs (never cancel a building one), serialize
# publishes across all triggers, run light checks on push (full tests stay on workflow_call and
# workflow_dispatch), and skip build/publish when preflight sees the commit is already released.
on_block = wf.get(True, wf.get("on")) or {}
check("triggers on push to main, with no schedule",
      on_block.get("push") == {"branches": ["main"]} and "schedule" not in on_block,
      f"on={on_block}")
wf_conc = wf.get("concurrency") or {}
pub_conc = jobs["publish"].get("concurrency") or {}
# #2438: a push never cancels a running release (it threw away its hosted jobs and starved releases in a burst of
# merges); GitHub keeps one pending run per group, the newest, which starts no job until the running one ends.
check("workflow concurrency queues push runs (never cancels one that builds); publish serializes in its own group",
      wf_conc.get("cancel-in-progress") is False
      and bool(wf_conc.get("group"))
      and pub_conc.get("group") == "fork-release-publish"
      and pub_conc.get("cancel-in-progress") is False
      and pub_conc.get("group") != wf_conc.get("group"),
      f"workflow={wf_conc}, publish={pub_conc}")
# #2520: no other setting may bring the cancel back. A job's own group that cancels in progress stops that job of
# the running release on the next push (the run then ends red with nothing published), and a `queue` key keeps more
# than the newest pending run, so a burst of merges would build every commit in turn instead of only the newest.
# A job's concurrency given as a plain string is a group only, which never cancels.
job_cancels = sorted(name for name, job in jobs.items() if isinstance(job.get("concurrency"), dict)
                     and job["concurrency"].get("cancel-in-progress", False) is not False)
queued = sorted(["workflow"] if "queue" in wf_conc else []) + sorted(
    name for name, job in jobs.items() if isinstance(job.get("concurrency"), dict) and "queue" in job["concurrency"])
check("no job has a concurrency group that cancels in progress, and no group keeps more than the newest pending run",
      not job_cancels and not queued,
      f"cancelling jobs {job_cancels}, queue keys {queued}, workflow={wf_conc}")
check("preflight checks out inputs.ref or github.sha on push",
      (pre[0].get("env") or {}).get("REF") == "${{ inputs.ref || github.sha }}",
      str((pre[0].get("env") or {}).get("REF")))
check("full tests job skips on push and in a macOS follow-up only (runs on workflow_call and workflow_dispatch)",
      jobs["tests"].get("if") == "github.event_name != 'push' && !inputs.macos_for",
      str(jobs["tests"].get("if")))
assemble_if = " ".join(str(jobs["assemble"].get("if") or "").split())
check("assemble requires preflight, Linux and Windows, and tests (except skipped on push); macOS is its carry step's",
      "github.repository_id == '1455037189'" in assemble_if
      and "!cancelled()" in assemble_if
      and "needs.preflight.result == 'success'" in assemble_if
      and "(needs.tests.result == 'success' || (github.event_name == 'push' && needs.tests.result == 'skipped'))" in assemble_if
      and "needs.desktop_linux_x64.result == 'success'" in assemble_if
      and "needs.desktop_win_x64.result == 'success'" in assemble_if
      and "!inputs.macos_for" in assemble_if
      and "desktop_mac_arm64" not in assemble_if and "verify_mac_signature" not in assemble_if,
      assemble_if)
# #2699: with no verified macOS, the release goes only when no macOS job ran our code (mac-lost), and then
# with the newest whole macOS part (mac-carry), before SHA256SUMS is written over it.
carry = next((s for s in steps(jobs["assemble"]) if s.get("id") == "macos"), {})
carry_run = str(carry.get("run", ""))
check("assemble carries macOS only when this run built none and none of its macOS jobs ran our code",
      (carry.get("env") or {}).get("BUILT")
      == "${{ needs.desktop_mac_arm64.result == 'success' && needs.verify_mac_signature.result == 'success' }}"
      and -1 < carry_run.find("fork-release.sh mac-lost") < carry_run.find("fork-release.sh mac-carry")
      and assemble_names.index(carry.get("name")) < assemble_names.index(sums[0].get("name"))
      and (compare[0].get("env") or {}).get("PART") == "${{ steps.macos.outputs.part }}", carry_run)
skip_if = ("(github.event_name != 'push' || needs.preflight.outputs.already_released != 'true') && "
           "(!inputs.macos_for || needs.preflight.outputs.macos == 'build')")
check("route and build_bundle skip on push when preflight reports already_released, and in a follow-up with no build",
      jobs["route"].get("if") == skip_if and jobs["build_bundle"].get("if") == skip_if,
      f"route={jobs['route'].get('if')}, build_bundle={jobs['build_bundle'].get('if')}")
publish_if = " ".join(str(jobs["publish"].get("if") or "").split())
check("publish checks repository_id, !cancelled(), preflight, assemble, and inputs.publish or push to main when not already_released",
      "github.repository_id == '1455037189'" in publish_if
      and "!cancelled()" in publish_if
      and "needs.preflight.result == 'success'" in publish_if
      and "needs.assemble.result == 'success'" in publish_if
      and "(inputs.publish || (github.event_name == 'push' && github.ref == 'refs/heads/main' && needs.preflight.outputs.already_released != 'true'))" in publish_if,
      publish_if)

# GitHub's implicit success() on a job with no status function is false whenever ANY transitive
# ancestor was skipped (e.g. `tests` skipped on push -> `assemble` -> `publish`). Simulate the
# full job graph under GitHub's rule so a skipped-ancestor publish cannot regress.
STATUS_FN = re.compile(r"\b(?:success|failure|cancelled|always)\(\s*\)")


def eval_release_dag(event_name, *, ref="refs/heads/main", inputs=None, preflight_outputs=None,
                     outcomes=None, cancelled=False, route_outputs=None):
    inputs = inputs or {}
    preflight_outputs = {"already_released": "false", **(preflight_outputs or {})}
    outcomes = outcomes or {}
    results, ancestors = {}, {}

    def direct_needs(job):
        raw = job.get("needs") or []
        return [raw] if isinstance(raw, str) else list(raw)

    while len(results) < len(jobs):
        ready = [j for j, job in jobs.items() if j not in results and all(n in results for n in direct_needs(job))]
        if not ready:
            raise ValueError("cycle in jobs.*.needs")
        for j in ready:
            dn = direct_needs(jobs[j])
            anc = set(dn)
            for n in dn:
                anc |= ancestors[n]
            ancestors[j] = anc
            all_anc_ok = all(results[a] == "success" for a in anc)
            status = ("cancelled" if cancelled else
                      "failure" if any(results[a] == "failure" for a in anc) else
                      "skipped" if not all_anc_ok else "success")
            raw_if = jobs[j].get("if")
            expr = re.sub(r"^\$\{\{\s*|\s*\}\}$", "", str(raw_if).strip()) if raw_if is not None else "success()"
            if not STATUS_FN.search(expr) and (cancelled or not all_anc_ok):
                results[j] = "skipped"
                continue
            ctx = {
                "status": status,
                "github": {"event_name": event_name, "ref": ref, "repository_id": "1455037189",
                           "workflow": wf["name"]},
                "inputs": inputs,
                "needs": {n: {"result": results[n], "outputs": preflight_outputs if n == "preflight"
                              else route_outputs or {} if n == "route" else {}} for n in dn},
            }
            results[j] = outcomes.get(j, "success") if gh_eval(expr, ctx) else "skipped"
    return results


push_run = eval_release_dag("push")
push_done = eval_release_dag("push", preflight_outputs={"already_released": "true"})
push_fail = eval_release_dag("push", outcomes={"desktop_linux_x64": "failure"})
push_cancel = eval_release_dag("push", cancelled=True)
disp_pub = eval_release_dag("workflow_dispatch", inputs={"publish": True})
disp_nopub = eval_release_dag("workflow_dispatch", inputs={"publish": False})
disp_test_fail = eval_release_dag("workflow_dispatch", inputs={"publish": True}, outcomes={"tests": "failure"})
call_pub = eval_release_dag("workflow_call", inputs={"publish": True})
call_nopub = eval_release_dag("workflow_call", inputs={"publish": False})
# #2699: macOS left to a follow-up (route's defer) or not built still publishes; a follow-up builds and adds
# macOS only, finishes a stopped swap without a build, and does nothing once preflight says done.
push_defer = eval_release_dag("push", route_outputs={"defer": "true"})
push_lost = eval_release_dag("push", outcomes={"desktop_mac_arm64": "cancelled"})
push_mac_red = eval_release_dag("push", outcomes={"desktop_mac_arm64": "failure"})
follow = {"macos_for": "v1", "publish": False}
f_build = eval_release_dag("workflow_dispatch", inputs=follow, preflight_outputs={"macos": "build"})
f_red = eval_release_dag("workflow_dispatch", inputs=follow, preflight_outputs={"macos": "build"},
                         outcomes={"verify_mac_signature": "failure"})
f_finish = eval_release_dag("workflow_dispatch", inputs=follow, preflight_outputs={"macos": "finish"})
f_done = eval_release_dag("workflow_dispatch", inputs=follow, preflight_outputs={"macos": "done"})
others = ("tests", "desktop_linux_x64", "desktop_win_x64", "assemble", "publish")
check("job graph: macOS deferred or lost still publishes (assemble's carry step decides); a follow-up adds macOS only",
      push_defer["desktop_mac_arm64"] == "skipped" and push_defer["verify_mac_signature"] == "skipped"
      and push_defer["publish"] == "success" and push_defer["publish_macos"] == "skipped"
      and push_lost["assemble"] == "success" and push_mac_red["assemble"] == "success"
      and push_run["publish_macos"] == "skipped" and disp_pub["publish_macos"] == "skipped"
      and f_build["desktop_mac_arm64"] == "success" and f_build["publish_macos"] == "success"
      and all(f_build[j] == "skipped" for j in others)
      and f_red["publish_macos"] == "skipped"
      and f_finish["build_bundle"] == "skipped" and f_finish["desktop_mac_arm64"] == "skipped"
      and f_finish["publish_macos"] == "success"
      and all(r == "skipped" for j, r in f_done.items() if j != "preflight"),
      f"defer={push_defer} build={f_build} finish={f_finish} done={f_done}")
f_cancel = eval_release_dag("workflow_dispatch", inputs=follow, preflight_outputs={"macos": "build"}, cancelled=True)
check("job graph: a follow-up hands every end but done to macos_follow (green, red, cancelled, finish); no other run does",
      all(r["follow_up_end"] == "success" for r in (f_build, f_red, f_cancel, f_finish))
      and f_done["follow_up_end"] == "skipped"
      and all(r["follow_up_end"] == "skipped" for r in (push_run, push_defer, disp_pub, call_pub)),
      f"cancel={f_cancel} done={f_done}")
check("job graph: push to main publishes despite skipped tests; already_released, failures, cancel, and dispatch/call publish rules hold",
      push_run["tests"] == "skipped" and push_run["assemble"] == "success" and push_run["publish"] == "success"
      and push_done["build_bundle"] == "skipped" and push_done["assemble"] == "skipped" and push_done["publish"] == "skipped"
      and push_fail["assemble"] == "skipped" and push_fail["publish"] == "skipped"
      and push_cancel["publish"] == "skipped"
      and disp_pub["tests"] == "success" and disp_pub["assemble"] == "success" and disp_pub["publish"] == "success"
      and disp_nopub["assemble"] == "success" and disp_nopub["publish"] == "skipped"
      and disp_test_fail["assemble"] == "skipped" and disp_test_fail["publish"] == "skipped"
      and call_pub["tests"] == "success" and call_pub["publish"] == "success"
      and call_nopub["assemble"] == "success" and call_nopub["publish"] == "skipped",
      f"push={push_run['publish']} done={push_done['publish']} fail={push_fail['publish']} "
      f"cancel={push_cancel['publish']} disp={disp_pub['publish']}/{disp_nopub['publish']}/{disp_test_fail['publish']} "
      f"call={call_pub['publish']}/{call_nopub['publish']}")
alert = jobs.get("release_alert", {})


def alert_result(run):
    if run.get("release_alert") != "success":
        return None
    ctx = {"needs": {j: {"result": run[j]} for j in alert["needs"]}}
    return gh_eval(steps(alert)[-1]["env"]["RESULT"].strip()[3:-2], ctx, raw=True)


check("job graph: main release failures including preflight alert, only publication clears them",
      all(alert_result(r) == "failure" for r in (
          eval_release_dag("push", outcomes={"preflight": "failure"}), push_fail, disp_test_fail, push_mac_red))
      and all(alert_result(r) == "success" for r in (push_run, disp_pub))
      and all(r.get("release_alert") == "skipped" for r in (
          push_done, push_cancel, disp_nopub, f_red, call_pub,
          eval_release_dag("workflow_dispatch", ref="refs/heads/topic", inputs={"publish": True})))
      and "fork-run-alert.sh" in steps(alert)[-1]["run"] and "--by-step" in steps(alert)[-1]["run"]
      and alert["permissions"].get("issues") == "write")
# The release pool's hand-off (#2696): the build job's keep step and the check's take step, run as written.
import os, subprocess, tempfile


# Run the allowlist against a synthetic checkout, including a value the build must never copy.
bundle = jobs["build_bundle"]
connect = next(step for step in steps(bundle) if step.get("id") == "connect")
keys = ("clerk_publishable_key", "clerk_jwt_template", "clerk_cli_oauth_client_id", "relay_url")
public = {"T3CODE_" + k.upper(): "value-" + k for k in keys}
with tempfile.TemporaryDirectory() as tmp:
    env_file, outputs = (pathlib.Path(tmp, name) for name in ("env", "outputs"))

    def read_connect(settings):
        pathlib.Path(tmp, ".env.example").write_text("".join(f"{k}={v}\n" for k, v in settings.items()))
        return subprocess.run(["bash", "-c", connect["run"]], cwd=tmp, capture_output=True,
                              env=dict(os.environ, GITHUB_ENV=str(env_file), GITHUB_OUTPUT=str(outputs)))

    platforms = [j["with"] for j in jobs.values() if j.get("uses") == "./.github/workflows/release-desktop.yml"]
    check("only the four public Connect values reach the JS bundle and all desktop and CLI builds",
          steps(bundle).index(connect) < steps(bundle).index(build)
          and read_connect(dict(public, PRIVATE_VALUE="excluded")).returncode == 0
          and set(env_file.read_text().splitlines()) == {f"{k}={v}" for k, v in public.items()}
          and set(outputs.read_text().splitlines()) == {f"{k}=value-{k}" for k in keys}
          and all(bundle["outputs"][k] == "${{ steps.connect.outputs.%s }}" % k for k in keys)
          and {job["platform"] for job in platforms} == {"linux", "win", "mac"}
          and all(job["relay_client_tracing"] is False
                  and all(job[k] == "${{ needs.build_bundle.outputs.%s }}" % k for k in keys)
                  for job in platforms))
    check("missing or blank Connect values fail the build",
          all(read_connect({k: v for k, v in public.items() if k != key}).returncode != 0
              and read_connect({**public, key: " "}).returncode != 0 for key in public))

# Run the real steps with a carried Mac version and a newer Windows build.
with tempfile.TemporaryDirectory() as tmp:
    assets = pathlib.Path(tmp, "release-assets")
    assets.mkdir()
    downloads = {"T3-Code-Windows.exe": "T3-Code-2-x64.exe", "T3-Code-Mac.dmg": "T3-Code-1-arm64.dmg",
                 "T3-Code-x86_64.AppImage": "T3-Code-x86_64.AppImage"}
    for name in downloads.values():
        (assets / name).write_text(name)
    direct = next(s for s in steps(jobs["publish"]) if s.get("name") == "Add direct downloads")
    notes = next(s for s in steps(jobs["assemble"]) if s.get("name") == "Write release notes")
    subprocess.run(["bash", "-c", direct["run"]], cwd=pathlib.Path(tmp, direct["working-directory"]), check=True)
    env = dict(os.environ, GITHUB_SERVER_URL="https://github.com", GITHUB_REPOSITORY="me/app",
               GITHUB_STEP_SUMMARY=os.devnull, REF="abc", UPSTREAM="up/app", BASE_TAG="v1")
    subprocess.run(["bash", "-c", notes["run"]], cwd=tmp, env=env, check=True)
    release = (assets / "release-notes.md").read_text()
    page = (root / "docs/fork/download.md").read_text()
    latest = "https://github.com/scuttletoby/t3code/releases/latest"
    # A cached page must work across versions. Only the single Latest publication changes.
    links = re.findall(r"\]\((https://[^)]+)\)", page)
    check("visitors get one fixed link per system and one link to the update files",
          sorted(links) == sorted([latest, *(f"{latest}/download/{name}" for name in downloads)])
          and "../docs/fork/download.md" in (root / ".github/README.md").read_text()
          and "https://github.com/me/app/blob/main/docs/fork/download.md" in release
          and "/download/" not in release)
    check("direct links use the verified installers and both aliases have checksums before attestation",
          all((assets / name).read_text() == (assets / source).read_text() == source
              for name, source in downloads.items())
          and {line.split()[1] for line in (assets / "SHA256SUMS").read_text().splitlines()} == set(downloads) - {"T3-Code-x86_64.AppImage"}
          and steps(jobs["publish"]).index(direct) < attest)

    # Resolve the publish job's actual globs, including a carried Mac manifest.
    feeds = {"latest.yml": downloads["T3-Code-Windows.exe"], "latest-mac.yml": "T3-Code-1-arm64.zip",
             "latest-linux.yml": "T3-Code-x86_64.AppImage"}
    for manifest, payload in feeds.items():
        (assets / manifest).write_text(f"path: {payload}")
        (assets / payload).touch()
    server = {"t3-2-linux-x64.tar.gz", "t3-2-win32-x64.zip", "runtime.sha256", "SHA256SUMS"}
    maps = {"T3-Code-2-x64.exe.blockmap", "T3-Code-1-arm64.zip.blockmap"}
    for name in server | maps:
        (assets / name).touch()
    shipped = {f.name for pattern in jobs["publish"]["env"]["RELEASE_FILES"].split()
               for f in pathlib.Path(tmp).glob(pattern)}
    check("older clients can still fetch every platform feed, payload, blockmap and server file by name",
          set(feeds) | set(feeds.values()) | server | maps | set(downloads) | set(downloads.values()) <= shipped)


keep = next(st for st in desktop["jobs"]["build"]["steps"] if st.get("name") == "Keep the build for the Mac's own signature check")
take = next(st for st in steps(jobs["verify_mac_signature"]) if st.get("name") == "Take the Mac's own build")
download = next(st for st in steps(jobs["verify_mac_signature"]) if st.get("name") == "Download macOS builds")


def hand_off(tamper=None, attempt="1"):
    """Keeps a build in attempt 1, then takes it in `attempt`: (taken, the files the check sees)."""
    with tempfile.TemporaryDirectory() as tmp:
        build, check_dir, shared = (os.path.join(tmp, d) for d in ("build", "check", "shared"))
        for d in (check_dir, shared, os.path.join(build, "release-publish")):
            os.makedirs(d)
        os.makedirs(os.path.join(build, ".github"))
        os.symlink(root / ".github/scripts", os.path.join(build, ".github/scripts"))
        for name in ("T3-Code-1-arm64.zip", "T3-Code-1-arm64.dmg"):
            pathlib.Path(build, "release-publish", name).write_text(name)
        env = {**os.environ, "FORK_FLEET_SHARED": shared, "GITHUB_RUN_ID": "7", "GITHUB_RUN_ATTEMPT": "1"}
        subprocess.run(["bash", "-c", keep["run"]], cwd=build, check=True, capture_output=True,
                       env={**env, "PATH": os.environ["PATH"]})
        if tamper:
            pathlib.Path(shared, "builds", "7-1", tamper).write_text("changed")
        out = os.path.join(tmp, "out")
        subprocess.run(["bash", "-c", take["run"]], cwd=check_dir, check=True, capture_output=True,
                       env={**env, "GITHUB_RUN_ATTEMPT": attempt, "GITHUB_OUTPUT": out})
        taken = pathlib.Path(out).exists() and "taken=true" in pathlib.Path(out).read_text()
        seen = sorted(os.listdir(os.path.join(check_dir, "release-assets"))) if taken else []
        left = os.listdir(os.path.join(shared, "builds"))
        return taken, seen, left


whole, tampered, other = hand_off(), hand_off("T3-Code-1-arm64.dmg"), hand_off(attempt="2")
check("the Mac's own build reaches its check whole, else the check downloads it (#2696)",
      keep["run"] == "bash .github/scripts/fork-release-handoff.sh release-publish"
      and whole == (True, ["T3-Code-1-arm64.dmg", "T3-Code-1-arm64.zip"], [])
      and tampered == (False, [], []) and other == (False, [], ["7-1"])
      and download.get("if") == "steps.own.outputs.taken != 'true'",
      f"whole={whole} tampered={tampered} other attempt={other}")
follow = yaml.safe_load((root / ".github/workflows/fork-follow.yml").read_text())
check("fork-follow calls fork-release only on rebase (upstream catch-up, never same-base push race)",
      follow["jobs"]["release"].get("if") == "needs.plan.outputs.action == 'rebase'",
      str(follow["jobs"]["release"].get("if")))


# fork-follow's jobs after the release call. When a macOS job of the call gets no hosted Mac, GitHub gives
# the caller the result `abandoned` and no outputs, also when the release was published (#2699, run
# 51876286663). `released` is what fork-follow-landed.sh finds on GitHub (fork-follow.test.sh tests it).
def follow_run(result, released, status="success", action="rebase", plan="success", attempt="1", outputs=None):
    """{job: ran} for landed and advance."""
    needs = {"guard": {"result": "success", "outputs": {"attempt": "1"}},
             "plan": {"result": plan, "outputs": {"action": action}},
             "release": {"result": result, "outputs": outputs or {}}}
    ran = {}
    for job_id in ("landed", "advance"):
        job = follow["jobs"].get(job_id, {"if": "false", "needs": []})
        ctx = {"github": {"repository_id": "1455037189", "run_attempt": attempt}, "status": status,
               "needs": {n: needs[n] for n in job["needs"]}}
        ran[job_id] = bool(gh_eval(job["if"], ctx))
        needs[job_id] = {"result": "success" if ran[job_id] else "skipped",
                         "outputs": {"published": "true" if released else "false"} if ran[job_id] else {}}
    return ran


for result in ("abandoned", "failure", "cancelled", "success"):
    check(f"fork-follow: this run's published release moves main when the call's result is {result} and its outputs are empty",
          follow_run(result, True) == {"landed": True, "advance": True}, str(follow_run(result, True)))
    # An output of the call that says published is no proof either.
    said = follow_run(result, False, outputs={"published": "true"})
    check(f"fork-follow: no published release of this run, result {result} -> main stays", not said["advance"], str(said))
off = {"a cancelled run": dict(status="cancelled"), "a failed plan": dict(plan="failure"),
       "an earlier attempt's guard": dict(attempt="2"), "a staged candidate": dict(action="stage")}
for name, case in off.items():
    check(f"fork-follow: {name} never moves main", not any(follow_run("abandoned", True, **case).values()))
check("fork-follow: a plan that only advances needs no release of this run",
      follow_run("skipped", False, action="advance") == {"landed": False, "advance": True})
landed = follow["jobs"].get("landed", {})
check("fork-follow: the job that reads the release only reads, in no Environment and without the push token",
      landed.get("permissions") == {"actions": "read", "contents": "read"} and "environment" not in landed
      and "FORK_PUSH_TOKEN" not in str(landed), str(landed.get("permissions")))
report_env = follow["jobs"]["report"]["steps"][-1]["env"]
check("fork-follow: nothing decides on the release call's outputs; the report reads the same answer as the move",
      "needs.release.outputs" not in str(follow["jobs"])
      and report_env.get("RELEASE_PUBLISHED") == "${{ needs.landed.outputs.published }}"
      and report_env.get("LANDED_RESULT") == "${{ needs.landed.result }}"
      and set(follow["jobs"]["report"]["needs"]) == {"guard", "plan", "release", "landed", "advance"},
      str(report_env))
# fork-follow-landed.sh finds the publish job by its name.
check("fork-follow: the publish job has the name fork-follow-landed.sh looks for",
      jobs["publish"]["name"] == "Publish release"
      and '(.+ / )?Publish release$' in (root / ".github/scripts/fork-follow-landed.sh").read_text())

if failures:
    print(f"{len(failures)} failed")
    sys.exit(1)
print(f"all passed: {len(oks)} ok, 0 skipped")
