"""The project index, starter workflows, and fork-ci pin updates for fork-adopt."""
import argparse
from datetime import date, datetime, timezone
from http.client import HTTPSConnection, HTTPException
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import tempfile
from urllib.parse import quote

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from adopt import REPOSITORY, ReadError, TemplateError, _api, _keys, gh_run, unique_keys  # noqa: E402

INDEX = '.t3code/project.json'
STARTER = '.github/workflows/fork-project-ci.yml'
PIN_WORKFLOW = '.github/workflows/fork-pin-bump.yml'
PIN_FILE = '.github/fork-ci.json'
SECRET_SCAN = '.github/workflows/fork-secret-scan.yml'
SECRET_SCAN_ACTION = 'fork-ci/actions/secret-scan'
# What a workflow step runs gitleaks with: a `uses:` of a gitleaks action or image, or a gitleaks command (a subcommand
# follows it) in a `run:`. Only those values are read (executable_steps), comments dropped, so a mention, a step's
# name, a .gitleaks.toml path or a lint of it is no local scan.
GITLEAKS_USES = re.compile(r'''^["']?[^\s"'#]*gitleaks''', re.I)
GITLEAKS_COMMAND = re.compile(r'''(?:^|[\s;&|(`'"/=])gitleaks(?:\.exe)?["']?[ \t]+'''
                              r'''(?:git|detect|dir|directory|protect|stdin)\b''', re.I | re.M)
STEP_KEY = re.compile(r'^[ \t]*(?:-[ \t]+)?(run|uses)[ \t]*:(?:[ \t]+|$)(.*)$')
YAML_COMMENT = re.compile(r'(^|\s)#.*$', re.M)
SCAN_CHECK = 'Secret scan'
INDEX_KEYS = ('version', 'repository', 'commands', 'workflow', 'forkCi', 'policies', 'apps', 'toolFitReport',
              'requiredChecks', 'secretScan', 'pinFiles', 'pinRunsOn', 'pinConfigs', 'precheck')
PRECHECK = ('lint', 'test')   # fork-precheck's own commands (fork-kit/agent-guards kitcmds.project_precheck)
CHECKOUT = 'actions/checkout@d23441a48e516b6c34aea4fa41551a30e30af803'  # v6
SHA = re.compile(r'[0-9a-f]{40}')
TAG = re.compile(r'ci/v([1-9][0-9]*)')
WORKFLOW = re.compile(r'\.github/workflows/[A-Za-z0-9_.-]+\.ya?ml')
APP_SLUG = re.compile(r'[a-z0-9][a-z0-9-]*')
RUNNER_LABEL = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,99}')
# Each policy's default file and the starter written when the file is missing; the project edits it from there.
# Review: the review kit's defaults. Capacity: heavy's kinds file. Models: model-guard's policy, off until rows are added.
POLICY = {
    'review': ('.github/review-kit.json', {'version': 1}),
    'capacity': ('.t3code/capacity-kinds.json', {'version': 1, 'kinds': {
        'review': {'fallbackMb': 1024, 'agent': True, 'measured': False}, 'test-run': {'fallbackMb': 2048}}}),
    'models': ('.t3code/model-policy.json', {'version': 1, 'mode': 'off', 'allow': []}),
}
# A workflow line that holds the fork CI pin outside a `uses:` step (an env value such as `KIT_TREE: "<sha>:<path>"`):
# a full sha and a `# ci/vN` comment.
USES_LINE = re.compile(r'^[ \t]*(?:-[ \t]+)?uses[ \t]*:')
FULL_SHA = re.compile(r'(?<![0-9A-Za-z])[0-9a-f]{40}(?![0-9A-Za-z])')
PIN_COMMENT = re.compile(r'(?:^|[ \t])#[ \t]*(ci/v[1-9][0-9]*)(?![0-9A-Za-z])')


def repo_name(value):
    if not isinstance(value, str) or not REPOSITORY.fullmatch(value) or value.split('/')[1] in ('.', '..'):
        raise TemplateError(f'{value!r} is not a GitHub owner/name')
    return value


def relative_path(value):
    if not isinstance(value, str) or not value or '\\' in value or any(ord(char) < 32 for char in value):
        raise TemplateError(f'{value!r} is not a project-relative path')
    p = PurePosixPath(value)
    if p.is_absolute() or '..' in p.parts or '.git' in p.parts or str(p) != value or value == '.':
        raise TemplateError(f'{value!r} is not a project-relative path')
    return value


def load_json(path):
    try:
        return json.loads(Path(path).read_text(encoding='utf-8'), object_pairs_hook=unique_keys)
    except (OSError, ValueError) as error:
        raise TemplateError(f'cannot read {path}: {error}') from error


def parse_index(raw):
    _keys('project', raw, INDEX_KEYS, ('version', 'repository', 'forkCi'))
    if type(raw['version']) is not int or raw['version'] != 1:
        raise TemplateError('project version must be 1')
    repo_name(raw['repository'])
    commands = raw.get('commands', {})
    _keys('commands', commands, ('build', 'test'))
    for key, command in commands.items():
        if (not isinstance(command, list) or not command or not all(isinstance(arg, str) and '\0' not in arg
                                                                    for arg in command) or not command[0]):
            raise TemplateError(f'commands.{key} must be a nonempty argument list')
    precheck = raw.get('precheck', {})
    _keys('precheck', precheck, PRECHECK)
    for key, cmds in precheck.items():
        if not isinstance(cmds, list) or not all(
                isinstance(c, list) and c and c[0] and all(isinstance(w, str) and '\0' not in w for w in c) for c in cmds):
            raise TemplateError(f'precheck.{key} must be a list of nonempty argument lists')
    workflow = raw.get('workflow', STARTER)
    if not isinstance(workflow, str) or not WORKFLOW.fullmatch(workflow) or workflow == PIN_WORKFLOW:
        raise TemplateError('workflow must name a CI workflow under .github/workflows')
    if workflow == STARTER and 'test' not in commands:
        raise TemplateError('the starter workflow needs commands.test')
    pin = raw['forkCi']
    _keys('forkCi', pin, ('repo', 'tag', 'sha', 'warnAfter', 'scheduled', 'hold', 'bumpLabels'), ('repo', 'tag', 'sha'))
    repo_name(pin['repo'])
    if not isinstance(pin['tag'], str) or not TAG.fullmatch(pin['tag']):
        raise TemplateError('forkCi.tag must be ci/vN')
    if not isinstance(pin['sha'], str) or not SHA.fullmatch(pin['sha']):
        raise TemplateError('forkCi.sha must be a full lowercase commit SHA')
    if type(pin.get('warnAfter', 3)) is not int or pin.get('warnAfter', 3) < 0:
        raise TemplateError('forkCi.warnAfter must be a nonnegative integer')
    if type(pin.get('scheduled', True)) is not bool:
        raise TemplateError('forkCi.scheduled must be a boolean')
    if 'hold' in pin:
        parse_hold(pin['hold'])
    labels = pin.get('bumpLabels', [])
    if (not isinstance(labels, list) or any(not isinstance(label, str) or not label.strip() or len(label) > 50
                                            or any(ord(char) < 32 for char in label) for label in labels)
            or len(set(labels)) != len(labels)):
        raise TemplateError('forkCi.bumpLabels must list distinct GitHub label names (1 to 50 characters)')
    if type(raw.get('secretScan', True)) is not bool:
        raise TemplateError('secretScan must be a boolean')
    if workflow == SECRET_SCAN:
        raise TemplateError(f'workflow must not be {SECRET_SCAN} (the generated secret scan)')
    policies = raw.get('policies', {})
    _keys('policies', policies, POLICY)
    written = {INDEX, STARTER, PIN_WORKFLOW, PIN_FILE, SECRET_SCAN, workflow}
    for key, path in policies.items():
        if relative_path(path) in written or list(policies.values()).count(path) > 1:
            raise TemplateError(f'policies.{key}: {path} is another policy\'s or a file fork-adopt writes')
    checks = raw.get('requiredChecks', ['CI'])
    if (not isinstance(checks, list) or not checks or any(not isinstance(check, str) or not check.strip()
                                                        for check in checks) or len(set(checks)) != len(checks)):
        raise TemplateError('requiredChecks must list distinct nonempty check names')
    if workflow == STARTER and checks != ['CI']:
        raise TemplateError('the starter workflow reports the CI check; use an existing workflow for other names')
    apps = raw.get('apps', [])
    if (not isinstance(apps, list) or any(not isinstance(slug, str) or not APP_SLUG.fullmatch(slug) for slug in apps)
            or len(set(apps)) != len(apps)):
        raise TemplateError('apps must list distinct GitHub App slugs')
    relative_path(raw.get('toolFitReport', '.t3code/tool-fit.json'))
    configs = raw.get('pinConfigs', [])
    if not isinstance(configs, list) or len(set(map(str, configs))) != len(configs):
        raise TemplateError('pinConfigs must list distinct project-relative paths')
    for name in configs:
        if own_rule(relative_path(name)):
            raise TemplateError(f'pinConfigs: {name} is moved by its own rule or is Git\'s; leave it out')
    patterns = raw.get('pinFiles', [])
    if not isinstance(patterns, list) or len(set(map(str, patterns))) != len(patterns):
        raise TemplateError('pinFiles must list distinct project-relative paths or globs')
    for pattern in patterns:
        if own_rule(relative_path(pattern), configs):
            raise TemplateError(f'pinFiles: {pattern} is moved by its own rule or is Git\'s; leave it out')
    runs_on(raw)
    return raw


def parse_hold(hold):
    """forkCi.hold: the project stays on its pin until `until` (a UTC date, inclusive), for the reason `why`. A hold
    without an end date is refused: it would be drift nobody looks at again."""
    if isinstance(hold, dict) and 'until' not in hold:
        raise TemplateError('forkCi.hold needs until (YYYY-MM-DD): a hold without an end date is not allowed')
    _keys('forkCi.hold', hold, ('until', 'why'), ('until', 'why'))
    until = hold['until']
    try:
        if not isinstance(until, str) or not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', until):
            raise ValueError(until)
        date.fromisoformat(until)
    except ValueError:
        raise TemplateError('forkCi.hold.until must be a date, YYYY-MM-DD') from None
    if not isinstance(hold['why'], str) or not hold['why'].strip():
        raise TemplateError('forkCi.hold.why must say why the project stays on its pin')
    return hold


def today():
    return datetime.now(timezone.utc).date()


def holding(pin):
    """True while forkCi.hold keeps the pin (today, UTC, is on or before its end date); each case says so."""
    hold = pin.get('hold')
    if hold is None:
        return False
    if today() <= date.fromisoformat(hold['until']):
        print(f'held until {hold["until"]}: {hold["why"]}')
        return True
    print(f'the hold until {hold["until"]} ran out ({hold["why"]}); updating as usual')
    return False


def runs_on(index):
    """The scheduled pin workflow's `runs-on` labels: one label, or a list a runner must carry all of."""
    value = index.get('pinRunsOn', 'ubuntu-latest')
    labels = value if isinstance(value, list) else [value]
    if (not labels or any(not isinstance(label, str) or not RUNNER_LABEL.fullmatch(label) for label in labels)
            or len(set(labels)) != len(labels)):
        raise TemplateError('pinRunsOn must be a runner label or a list of distinct runner labels '
                            '(letters, digits, "_", "." and "-")')
    return labels


def pin_index(raw):
    """The index as a pin update reads it: the keys this release knows are checked, any other top-level key is kept
    as it is. The scheduled update runs the pinned release's project.py, and an index may name a key from a newer
    release (secretScan was one: a release that refused it could never move its own pin past it)."""
    if not isinstance(raw, dict):
        return parse_index(raw)
    return {**raw, **parse_index({key: value for key, value in raw.items() if key in INDEX_KEYS})}


def location(root, name):
    candidate = root / relative_path(name)
    # Do not let a project redirect generated files, or a pin update, through symlinks.
    if candidate.resolve() != candidate:
        raise TemplateError(f'{name} goes through a symbolic link')
    return candidate


def file_text(value):
    return json.dumps(value, indent=2, ensure_ascii=False) + '\n'


def starter():
    return f'''# Generated by fork-adopt. Agent and CI policies live in the fork.
name: Project CI
on: [pull_request, push]
permissions:
  contents: read
jobs:
  ci:
    name: CI
    if: github.event_name == 'pull_request' || github.ref_name == github.event.repository.default_branch
    runs-on: ubuntu-latest
    steps:
      - uses: {CHECKOUT}
        with:
          persist-credentials: false
      - name: Run project tests
        run: |
          python3 - <<'PYTHON'
          import json
          import subprocess

          with open("{INDEX}", encoding="utf-8") as file:
              commands = json.load(file)["commands"]
          for step in ("build", "test"):
              if step in commands:
                  subprocess.run(commands[step], check=True)
          PYTHON
'''


def pin_workflow(pin, labels=('ubuntu-latest',)):
    runner = ', '.join(f"'{label}'" for label in labels)
    return f'''# Generated by fork-adopt. This workflow only runs from the default branch.
name: Update fork CI pin
on:
  schedule:
    - cron: '41 5 * * 2'
  workflow_dispatch:
permissions:
  contents: read
concurrency:
  group: fork-ci-pin-bump
  cancel-in-progress: false
jobs:
  pin:
    if: github.ref_name == github.event.repository.default_branch
    runs-on: [{runner}]
    steps:
      - uses: {CHECKOUT}
        with:
          persist-credentials: false
      - uses: {CHECKOUT}
        with:
{pin_checkout(pin)}
          sparse-checkout: fork-kit/adopt
          persist-credentials: false
      - name: Plan upgrade and open a pull request if needed
        env:
          GH_TOKEN: ${{{{ secrets.FORK_ADOPT_TOKEN }}}}
          # Git asks gh for GH_TOKEN in this step only (the runner's own helpers are cleared first): nothing is
          # written to the runner's git config, so a self-hosted runner keeps no credentials after the job.
          GIT_CONFIG_COUNT: '2'
          GIT_CONFIG_KEY_0: credential.https://github.com.helper
          GIT_CONFIG_VALUE_0: ''
          GIT_CONFIG_KEY_1: credential.https://github.com.helper
          GIT_CONFIG_VALUE_1: '!gh auth git-credential'
        shell: bash
        run: |
          # gh reads an empty GH_TOKEN (a missing secret) as not set and would use the runner's own login.
          if [ -z "$GH_TOKEN" ]; then
            echo '::error::The fork CI pin update needs the FORK_ADOPT_TOKEN secret'
            exit 1
          fi
          # git before 2.31 ignores GIT_CONFIG_COUNT without a word and would use the runner's own login.
          if [ "$(git config --get credential.https://github.com.helper)" != "$GIT_CONFIG_VALUE_1" ]; then
            echo '::error::The fork CI pin update needs git 2.31 or newer on its runner'
            exit 1
          fi
          python3 -I .fork-adopt-runtime/fork-kit/adopt/project.py pin --open-pr
'''


def secret_scan_workflow(pin):
    return f'''# Generated by fork-adopt. The scan lives in the fork: {SECRET_SCAN_ACTION} (its README).
# Every push to any branch or tag, and every pull request: the commits they add (a branch is public from its first
# push, and a key force-pushed away within the week is still served by id). Weekly and by hand (run it once after
# adopting): every ref's whole history. Optional settings: .gitleaks.toml on the default branch.
name: Secret scan
on:
  pull_request:
  push:
  schedule:
    - cron: '17 4 * * 1'
  workflow_dispatch:
permissions:
  contents: read
jobs:
  scan:
    name: {SCAN_CHECK}
    if: ${{{{ !github.event.deleted }}}}
    runs-on: ubuntu-latest
    timeout-minutes: 30
    steps:
      - uses: {CHECKOUT}
        with:
          ref: ${{{{ github.event.pull_request.head.sha || github.sha }}}}
          fetch-depth: 0
          filter: blob:none
          persist-credentials: false
      - uses: {pin["repo"]}/{SECRET_SCAN_ACTION}@{pin["sha"]} # {pin["tag"]}
'''


def executable_steps(text):
    """The `uses:` values and the `run:` scripts of a workflow, comments dropped: what its steps execute. A `run:`
    value goes on over the lines indented deeper than its key (a block scalar, or a plain value over several lines)."""
    lines = YAML_COMMENT.sub(r'\1', text).splitlines()
    uses, runs = [], []
    i = 0
    while i < len(lines):
        match = STEP_KEY.match(lines[i])
        i += 1
        if not match:
            continue
        if match.group(1) == 'uses':
            uses.append(match.group(2).strip())
            continue
        script = [match.group(2)]
        while i < len(lines) and (not lines[i].strip() or
                                  len(lines[i]) - len(lines[i].lstrip()) > match.start(1)):
            script.append(lines[i])
            i += 1
        runs.append('\n'.join(script))
    return uses, runs


def local_secret_scans(root, index):
    """The project's other workflows that run gitleaks themselves: copies the generated scan replaces."""
    if not index.get('secretScan', True):
        return []
    folder = location(root, '.github/workflows')
    names = []
    for path in sorted(folder.glob('*.y*ml')) if folder.is_dir() else []:
        name = path.relative_to(root).as_posix()
        if name == SECRET_SCAN:
            continue
        uses, runs = executable_steps(location(root, name).read_text(encoding='utf-8'))
        if any(GITLEAKS_USES.search(value) for value in uses) or any(GITLEAKS_COMMAND.search(run) for run in runs):
            names.append(name)
    return names


def require_scan_action(gh, pin):
    """The pinned release has the secret-scan action, the release that first knows the secretScan key. On an older
    pin the only way on is a newer pin: such a release's project.py refuses the key, and the scheduled pin update runs
    it, so with the key in the index it could never move the pin again. A read that fails for any other reason than a
    404 (offline, gh not signed in) is said as such, never as an old pin."""
    endpoint = f'repos/{pin["repo"]}/contents/{SECRET_SCAN_ACTION}/action.yml?ref={pin["sha"]}'
    result = gh('api', endpoint)
    if result.returncode and 'HTTP 404' not in (result.stderr or ''):
        raise ReadError(f'cannot check the pin {pin["tag"]} for {SECRET_SCAN_ACTION} (read from GitHub whenever the '
                        f'index names secretScan): {(result.stderr or "").strip()[:300] or "no message"}. Check the '
                        'network and gh auth status, then run it again.')
    try:
        if result.returncode:
            raise ReadError((result.stderr or '').strip()[:300])
        if json.loads(result.stdout).get('type') != 'file':
            raise ReadError('the secret-scan action is not a regular file')
    except (ReadError, ValueError, AttributeError) as error:
        raise ReadError(f'{pin["tag"]} has no {SECRET_SCAN_ACTION}, and its project.py (the one the scheduled pin '
                        f'update runs) does not know the secretScan key. Update the pin first: project pin --write. '
                        f'{error}') from error


def pin_checkout(pin):
    return (f'          repository: {pin["repo"]}\n'
            f'          ref: \'{pin["sha"]}\' # {pin["tag"]}\n'
            '          path: .fork-adopt-runtime')


def setup_plan(root, index):
    existing_workflow = index.get('workflow', STARTER)
    files = {INDEX: file_text(index)}
    if existing_workflow == STARTER:
        files[STARTER] = starter()
    elif not location(root, existing_workflow).is_file():
        raise TemplateError(f'configured workflow {existing_workflow} does not exist')
    if index['forkCi'].get('scheduled', True):
        files[PIN_WORKFLOW] = pin_workflow(index['forkCi'], runs_on(index))
    if index.get('secretScan', True):
        files[SECRET_SCAN] = secret_scan_workflow(index['forkCi'])
    create, conflicts = {}, []
    for key, name in index.get('policies', {}).items():
        path = location(root, name)
        if not path.exists():
            create[name] = file_text(POLICY[key][1])
        elif not path.is_file():
            raise TemplateError(f'policies.{key}: {name} is not a file')
    for name, value in files.items():
        path = location(root, name)
        if not path.exists():
            create[name] = value
        elif path.read_text(encoding='utf-8') != value:
            if name != INDEX or load_json(path) != index:
                conflicts.append(name)
    return create, conflicts


def write_files(root, files, *, create=False):
    for name, value in files.items():
        path = location(root, name)
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', newline='', dir=path.parent,
                                         delete=False) as handle:
            temp = Path(handle.name)
            try:
                handle.write(value)
                handle.close()
                if path.exists():
                    temp.chmod(path.stat().st_mode & 0o777)
                else:
                    temp.chmod(0o644)
                if create:
                    path.hardlink_to(temp)
                else:
                    temp.replace(path)
            finally:
                temp.unlink(missing_ok=True)


def git(root, *args):
    result = subprocess.run(['git', *args], cwd=root, text=True, capture_output=True)
    if result.returncode:
        raise ReadError(f'git {args[0]} failed: {result.stderr.strip()[:300]}')
    return result


def verified_release(gh, repo, tag):
    obj = _api(gh, f'repos/{repo}/git/ref/tags/{quote(tag, safe="/")}')['object']
    # Annotated tags resolve to tag objects. Follow only the declared GitHub object type.
    for _ in range(8):
        if not isinstance(obj.get('sha'), str) or not SHA.fullmatch(obj['sha']):
            break
        if obj.get('type') == 'commit':
            sha = obj['sha']
            relation = _api(gh, f'repos/{repo}/compare/{sha}...ci-release?per_page=1')
            return sha if relation.get('status') in ('ahead', 'identical') else None
        if obj.get('type') != 'tag':
            break
        obj = _api(gh, f'repos/{repo}/git/tags/{obj["sha"]}')['object']
    raise ReadError(f'{repo} {tag} does not resolve to a commit')


def find_upgrade(gh, pin):
    repo = pin['repo']
    if verified_release(gh, repo, pin['tag']) != pin['sha']:
        raise ReadError('the configured fork-ci tag and SHA do not identify a commit on ci-release')
    current = int(TAG.fullmatch(pin['tag'])[1])
    release = latest_release(gh, repo, after=current)
    if release is None:
        return pin, 0
    tag, sha, number = release
    return {**pin, 'tag': tag, 'sha': sha}, number - current


def latest_release(gh, repo, *, after=0):
    versions = _api(gh, f'repos/{repo}/git/matching-refs/tags/ci/v?per_page=100', paginate=True,
                    jq='.[] | .ref | @json')
    numerals = sorted({int(m[1]) for ref in versions if isinstance(ref, str)
                       and (m := TAG.fullmatch(ref.removeprefix('refs/tags/')))}, reverse=True)
    for number in numerals:
        if number <= after:
            break
        tag = f'ci/v{number}'
        if sha := verified_release(gh, repo, tag):
            return tag, sha, number
    return None


def workflow_pins(root, repo):
    source = re.escape(repo)
    refs = re.compile(rf'(^[ \t]*(?:-\s+)?uses:\s*["\']?{source}/(?:fork-ci/|\.github/workflows/)'
                      r'[^@\s"\']+@)([0-9a-f]{40})(["\']?(?:[ \t]+#[ \t]*ci/v[1-9][0-9]*\b)?)', re.M)
    for path in sorted((root / '.github/workflows').glob('*.y*ml')):
        name = path.relative_to(root).as_posix()
        yield name, location(root, name).read_text(encoding='utf-8'), refs


def own_rule(name, configs=()):
    """True for a path the pin update moves by its own rule (the index, the pin file and the pinConfigs, a workflow)
    or never touches (.git). Case is ignored, as on a case-insensitive disk."""
    folded = name.casefold()
    return (folded in (INDEX.casefold(), PIN_FILE.casefold(), *(str(c).casefold() for c in configs))
            or folded.startswith('.github/workflows/') or '.git' in folded.split('/'))


def pin_files(root, index):
    """The files the index's pinFiles name (each a path or glob), as {name: text}, line ends as on disk. Files the pin
    update moves by its own rule are left out. A pattern that names no file is refused, so a moved or misspelt entry is
    never skipped."""
    files = {}
    for pattern in index.get('pinFiles', []):
        names = sorted(name for path in root.glob(pattern) if path.is_file()
                       and not own_rule(name := path.relative_to(root).as_posix(), index.get('pinConfigs', [])))
        if not names:
            raise TemplateError(f'pinFiles: {pattern} names no file. Fix or remove the entry.')
        for name in names:
            try:
                files[name] = location(root, name).read_bytes().decode('utf-8')
            except UnicodeDecodeError:
                raise TemplateError(f'pinFiles: {name} (from {pattern}) is not UTF-8 text') from None
    return files


# A reference to a repository at a version: `<owner>/<name>/<path>@<version>` (a checkout-state entry) or a link
# `<owner>/<name>/blob/<version>/...`. The version is a ci/vN tag, a full sha or a short one (7 or more hex digits, at
# least one a letter, so an issue number is no version).
REPO_REF = re.compile(r'(?<![A-Za-z0-9_.-])([A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9_.-]+)(?=[/@])[^\s"\'<>()\[\]@]*?[@/]'
                      r'(ci/v[1-9][0-9]{0,8}|[0-9a-f]{40}|(?=[0-9]*[a-f])[0-9a-f]{7,39})(?![0-9A-Za-z])')
# A tag or a sha (or a prefix of one) anywhere on a line: a whole token each, as the review gate's link_line reads them.
PIN_TOKEN = re.compile(r'(?<![A-Za-z0-9])(?:ci/v[1-9][0-9]{0,8}|[0-9a-f]{7,40})(?![0-9A-Za-z])')


def move_tag(text, old, new):
    """`text` with each whole ci/vN token equal to `old` moved to `new` (ci/v20 is never read as ci/v2, and a rerun
    never moves ci/v7 to ci/v744)."""
    return PIN_TOKEN.sub(lambda m: new if m[0] == old else m[0], text)


def line_pins(line, repo):
    """(refs, loose) spans on one line: the versions of `repo`'s references, and the loose tag and sha tokens that
    belong to them (each belongs to the nearest reference before it, else the one after it). Another repository's
    references, and the loose tokens that belong to them, are left out. A line without a `repo` reference has neither.
    Repository names are compared without case, as GitHub does."""
    matches = [(m, m[1].casefold() == repo.casefold()) for m in REPO_REF.finditer(line)]
    ours = [m.span(2) for m, mine in matches if mine]
    if not ours:
        return [], []
    refs = [(m.start(), m.end(), mine) for m, mine in matches]
    loose = []
    for token in PIN_TOKEN.finditer(line):
        if any(start <= token.start() < end for start, end, _ in refs):
            continue
        before = [ref for ref in refs if ref[1] <= token.start()]
        owner = before[-1] if before else next(ref for ref in refs if ref[0] >= token.end())
        if owner[2]:
            loose.append(token.span())
    return ours, loose


def move_pin_file(name, text, old, new):
    """A pinFiles file with the pin moved on each line that holds a fork reference: the old tag becomes the new one and
    the old sha, or a prefix of it, the new sha cut to the same length (the review gate's link_line). Other text,
    another repository's references and the line ends stay. A file without a fork reference, or with one at another
    tag or sha, is refused."""
    found, lines = False, []
    for line in text.splitlines(keepends=True):
        ours, loose = line_pins(line, old['repo'])
        for start, end in ours:
            version = line[start:end]
            if version not in (old['tag'], new['tag']) and not any(p['sha'].startswith(version) for p in (old, new)):
                raise TemplateError(f'{name} has a different fork CI pin. Reconcile it before updating the index.')
            found = True
        for start, end in sorted(ours + loose, reverse=True):
            token = line[start:end]
            if token == old['tag']:
                line = line[:start] + new['tag'] + line[end:]
            elif not token.startswith('ci/v') and old['sha'].startswith(token):
                line = line[:start] + new['sha'][:len(token)] + line[end:]
        lines.append(line)
    if not found:
        raise TemplateError(f'{name} (pinFiles) holds no {old["repo"]} pin. Fix or remove the entry.')
    return ''.join(lines)


def pin_configs(root, index):
    """The JSON pin files ({name: path}): .github/fork-ci.json when it exists, and each pinConfigs entry, which must."""
    found = {PIN_FILE: location(root, PIN_FILE)} if location(root, PIN_FILE).exists() else {}
    for name in index.get('pinConfigs', []):
        if not (path := location(root, name)).is_file():
            raise TemplateError(f'pinConfigs: {name} does not exist. Fix or remove the entry.')
        found[name] = path
    return found


def config_disagreements(name, cfg, pin):
    if not isinstance(cfg, dict):
        return [(name, 'no JSON object', 'a repo, tag and sha')]
    return [(name, cfg[key] if isinstance(cfg.get(key), str) else f'no {key}' if key not in cfg else
             f'{key} {json.dumps(cfg[key])}', pin[key]) for key in ('repo', 'tag', 'sha') if cfg.get(key) != pin[key]]


def move_pin_config(name, path, old, new, gh):
    """A JSON pin file (`repo`, `sha`, `tag`, `files`: {path under fork-ci/actions: blob id}) moved to `new`, each blob
    id read again at the new sha; None when it is there already. It must be at the old or the new pin."""
    cfg = load_json(path)
    if not isinstance(cfg, dict) or not any(not config_disagreements(name, cfg, pin) for pin in (old, new)):
        raise TemplateError(f'{name} disagrees with the project index')
    blobs = cfg.get('files', {})
    if not isinstance(blobs, dict):
        raise TemplateError(f'{name}: files must be a map')
    for blob in blobs:
        relative_path(blob)
    updated = {}
    for blob in blobs:
        remote = _api(gh, f'repos/{new["repo"]}/contents/fork-ci/actions/{quote(blob)}?ref={new["sha"]}')
        oid = remote.get('sha', '')
        if remote.get('type') != 'file' or not SHA.fullmatch(oid):
            raise ReadError(f'{blob} did not resolve to a regular Git blob at {new["tag"]}')
        updated[blob] = oid
    contents = file_text({**cfg, 'sha': new['sha'], 'tag': new['tag'], 'files': updated})
    return None if path.read_text(encoding='utf-8') == contents else contents


def sha_lines(name, text):
    """(line, shas, comment tag match) for each workflow line that holds a fork CI pin outside a `uses:` step: a full
    sha and a `# ci/vN` comment. The scheduled workflow's runtime checkout has its own rule."""
    if name == PIN_WORKFLOW:
        return
    for line in text.splitlines(keepends=True):
        if not USES_LINE.match(line) and (shas := FULL_SHA.findall(line)) and (tag := PIN_COMMENT.search(line)):
            yield line, shas, tag


def move_sha_lines(name, text, old, new):
    """`text` with each line that holds the old full sha and a `# <old tag>` comment moved to the new sha and tag. A
    line with the old sha beside another tag is left alone (check names it)."""
    moving = {line for line, shas, tag in sha_lines(name, text) if tag[1] == old['tag'] and old['sha'] in shas}
    lines = []
    for line in text.splitlines(keepends=True):
        if line in moving:
            tag = PIN_COMMENT.search(line)
            line = line[:tag.start(1)] + new['tag'] + line[tag.end(1):]
            line = FULL_SHA.sub(lambda m: new['sha'] if m[0] == old['sha'] else m[0], line)
        lines.append(line)
    return ''.join(lines)


def pin_disagreements(root, index):
    """Each (file, found, expected) whose fork CI sha or tag is not the index's: workflow `uses:` pins, workflow lines
    with a full sha and a `# ci/vN` comment, the scheduled workflow's runtime checkout (while the pin is scheduled), the
    pin file and the pinConfigs, and the pinFiles references. On a pinFiles
    line each reference must be at the index's pin, and its loose tags must include the index's tag (an older tag in
    the text is history) and its loose shas the index's sha or a prefix of it. Offline."""
    pin = index['forkCi']
    found = []

    def compare(name, sha, tag):
        if sha is not None and sha != pin['sha']:
            found.append((name, sha, pin['sha']))
        if tag is not None and tag != pin['tag']:
            found.append((name, tag, pin['tag']))

    tags = re.compile(r'ci/v[1-9][0-9]*')
    for name, text, refs in workflow_pins(root, pin['repo']):
        for match in refs.finditer(text):
            compare(name, match[2], (tags.search(match[3]) or [None])[0])
        if name == PIN_WORKFLOW and pin.get('scheduled', True):
            for match in re.finditer(r"^[ \t]*ref:[ \t]*'([0-9a-f]{40})'[ \t]*#[ \t]*(ci/v[1-9][0-9]*)", text, re.M):
                compare(name, match[1], match[2])
        for _, shas, tag in sha_lines(name, text):
            compare(name, None if pin['sha'] in shas else shas[0], tag[1])
    for name, path in pin_configs(root, index).items():
        found.extend(config_disagreements(name, load_json(path), pin))
    for name, text in pin_files(root, index).items():
        held = False
        for line in text.splitlines():
            ours, loose = line_pins(line, pin['repo'])
            held = held or bool(ours)
            for start, end in ours:
                version = line[start:end]
                if version.startswith('ci/v'):
                    compare(name, None, version)
                elif not pin['sha'].startswith(version):
                    found.append((name, version, pin['sha']))
            loose_tags = [line[s:e] for s, e in loose if line.startswith('ci/v', s)]
            if loose_tags and pin['tag'] not in loose_tags:
                found.append((name, loose_tags[0], pin['tag']))
            loose_shas = [line[s:e] for s, e in loose if not line.startswith('ci/v', s)
                          and re.search('[a-f]', line[s:e])]
            if loose_shas and not any(pin['sha'].startswith(sha) for sha in loose_shas):
                found.append((name, loose_shas[0], pin['sha']))
        if not held:
            found.append((name, f'no {pin["repo"]} pin', pin['sha']))
    return list(dict.fromkeys(found))


def upgrade_files(root, index, new, gh):
    old = index['forkCi']
    files = {}
    for name, original, refs in workflow_pins(root, old['repo']):
        if any(match[2] not in (old['sha'], new['sha']) for match in refs.finditer(original)):
            raise TemplateError(f'{name} has a different fork CI pin. Reconcile it before updating the index.')
        updated = original
        if name == PIN_WORKFLOW and old.get('scheduled', True):
            old_checkout, new_checkout = pin_checkout(old), pin_checkout(new)
            if original.count(old_checkout) + original.count(new_checkout) != 1:
                raise TemplateError(f'{name} has a different runtime checkout. Reconcile it before updating the pin.')
            updated = original.replace(old_checkout, new_checkout, 1)
        updated = refs.sub(lambda m: m[1] + new['sha'] + move_tag(m[3], old['tag'], new['tag']), updated)
        updated = move_sha_lines(name, updated, old, new)
        if original != updated:
            files[name] = updated
    for name, path in pin_configs(root, index).items():
        if (contents := move_pin_config(name, path, old, new, gh)) is not None:
            files[name] = contents
    for name, original in pin_files(root, index).items():
        if (updated := move_pin_file(name, original, old, new)) != original:
            files[name] = updated
    files[INDEX] = file_text({**index, 'forkCi': new})
    return files


def local_pin_update(root, gh):
    # Keep one verified target through partial writes, even if a newer release appears before a retry.
    state = Path(git(root, 'rev-parse', '--path-format=absolute', '--git-path', 'fork-adopt-pin.json')
                 .stdout.strip()).resolve()
    with state.with_suffix('.lock').open('a+b') as lock:
        try:
            if os.name == 'nt':
                import msvcrt
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            raise ReadError('another local fork pin update holds the checkout lock') from error
        index = pin_index(load_json(location(root, INDEX)))
        old = index['forkCi']
        if holding(old):
            return 0   # a pending update (below) stays for the run after the hold
        pending = load_json(state) if state.exists() else None
        if pending is None:
            new, gap = find_upgrade(gh, old)
            if not gap:
                print(f'Current: {old["tag"]}')
                return 0
        else:
            # The pin is its repo, tag and sha: a key edited meanwhile (a hold added or ended) is kept as it is now.
            source, target = pending['from'], pending['to']
            new = {**old, 'tag': target['tag'], 'sha': target['sha']}
            identity = ('repo', 'tag', 'sha')
            if (not any(all(old[key] == pin[key] for key in identity) for pin in (source, target))
                    or target['repo'] != old['repo'] or not TAG.fullmatch(new['tag'])
                    or verified_release(gh, new['repo'], new['tag']) != new['sha']):
                raise ReadError('pending fork pin update disagrees with the checkout or verified release')
            if old == new:
                state.unlink()
                print(f'Current: {old["tag"]}')
                return 0
            gap = int(TAG.fullmatch(new['tag'])[1]) - int(TAG.fullmatch(old['tag'])[1])
        files = show_pin_upgrade(root, index, new, gap, gh)
        if pending is None:
            write_files(state.parent, {state.name: file_text({'from': old, 'to': new})}, create=True)
        write_files(root, files)
        state.unlink()
        return 0


def show_pin_upgrade(root, index, latest, gap, gh):
    print(f'{index["forkCi"]["tag"]} -> {latest["tag"]} ({gap} versions behind)')
    if gap > latest.get('warnAfter', 3):
        print('::warning title=Fork CI pin is behind::Review the fork CI upgrade pull request.')
    files = upgrade_files(root, index, latest, gh)
    for name in files:
        print(f'update {name}')
    return files


def open_pin_pr(root, index, tag, files, gh):
    """Opens the pin PR, or finds the one a previous run opened: ('opened' or 'exists', its URL). The index's
    forkCi.bumpLabels go on it either way."""
    repo = index['repository']
    labels = index['forkCi'].get('bumpLabels', [])
    remote = git(root, 'remote', 'get-url', 'origin').stdout.strip()
    if remote not in (f'https://github.com/{repo}', f'https://github.com/{repo}.git'):
        raise ReadError('origin does not match the project index GitHub repository')
    branch = f'fork-ci/pin-{tag.removeprefix("ci/")}'
    base = _api(gh, f'repos/{repo}')['default_branch']
    prs = gh('pr', 'list', '--repo', repo, '--head', branch, '--base', base, '--json', 'url,isCrossRepository,labels')
    if prs.returncode:
        raise ReadError(prs.stderr.strip() or 'could not check for an existing pin pull request')
    if existing := next((row for row in json.loads(prs.stdout) if row.get('isCrossRepository') is False), None):
        has = {label.get('name') for label in existing.get('labels') or [] if isinstance(label, dict)}
        if missing := [label for label in labels if label not in has]:
            edit = gh('pr', 'edit', existing['url'], '--repo', repo, *(arg for label in missing
                                                                        for arg in ('--add-label', label)))
            if edit.returncode:
                raise ReadError(edit.stderr.strip() or 'could not label the pin pull request')
        print(existing['url'])
        return 'exists', existing['url']
    if git(root, 'status', '--porcelain', '--untracked-files=no').stdout:
        raise ReadError('pin pull requests require a clean checkout')
    git(root, 'ls-files', '--error-unmatch', '--', *files)
    git(root, 'fetch', '--no-tags', 'origin', f'refs/heads/{base}')
    if git(root, 'rev-parse', 'HEAD').stdout != git(root, 'rev-parse', 'FETCH_HEAD').stdout:
        raise ReadError('the checkout is no longer at the default branch tip')
    remote_branch = git(root, 'ls-remote', '--heads', 'origin', f'refs/heads/{branch}').stdout
    if remote_branch:
        # A previous run may have pushed and stopped before creating the PR. Only reuse the
        # exact intended changes on a parent still in the default branch history.
        if git(root, 'rev-parse', '--is-shallow-repository').stdout.strip() == 'true':
            git(root, 'fetch', '--unshallow', '--no-tags', 'origin', f'refs/heads/{base}', f'refs/heads/{branch}')
        git(root, 'fetch', '--no-tags', 'origin', f'refs/heads/{branch}')
        git(root, 'merge-base', '--is-ancestor', 'FETCH_HEAD^', 'HEAD')
        changed = git(root, 'diff', '--name-only', 'FETCH_HEAD^', 'FETCH_HEAD').stdout.splitlines()
        if set(changed) != set(files) or any(git(root, 'show', f'FETCH_HEAD:{name}').stdout != value
                                               for name, value in files.items()):
            raise ReadError(f'{branch} already contains different changes')
    else:
        git(root, 'switch', '-c', branch)
        write_files(root, files)
        git(root, 'add', '--', *files)
        git(root, '-c', 'user.name=github-actions[bot]', '-c',
            'user.email=41898282+github-actions[bot]@users.noreply.github.com',
            'commit', '-m', f'Update fork CI pin to {tag}')
        git(root, 'push', 'origin', f'HEAD:refs/heads/{branch}')
    result = gh('pr', 'create', '--repo', repo, '--head', branch, '--base', base,
                '--title', f'Update fork CI pin to {tag}',
                '--body', f'Pins the verified fork CI release {tag}. Review the release notes before merging.',
                *(arg for label in labels for arg in ('--label', label)))
    if result.returncode:
        raise ReadError(result.stderr.strip() or 'could not open the pin pull request')
    url = result.stdout.strip().splitlines()[-1] if result.stdout.strip() else None
    print(result.stdout.strip())
    return 'opened', url


def github_template(index):
    template = load_json(Path(__file__).with_name('github.example.json'))
    rule = next(rule for rule in template['rulesets'][0]['rules'] if rule['type'] == 'required_status_checks')
    checks = list(index.get('requiredChecks', ['CI']))
    if index.get('secretScan', True) and SCAN_CHECK not in checks:
        checks.append(SCAN_CHECK)   # a pull request with a finding must not merge
    rule['parameters']['required_status_checks'] = [{'context': check} for check in checks]
    if index['forkCi'].get('scheduled', True):
        template['secrets'].append({'name': 'FORK_ADOPT_TOKEN',
                                    'why': 'The scheduled fork CI pin workflow pushes a branch and opens a PR.'})
    return template


def app_api(endpoint):
    jwt = os.environ.get('GH_TOKEN')
    if not jwt or not re.fullmatch(r'[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+', jwt):
        raise ReadError('GH_TOKEN must contain the GitHub App JWT')
    connection = HTTPSConnection('api.github.com', timeout=20)
    try:
        connection.request('GET', '/' + endpoint, headers={
            'Accept': 'application/vnd.github+json',
            'Authorization': f'Bearer {jwt}',
            'User-Agent': 'fork-adopt',
        })
        response = connection.getresponse()
        if response.status == 404:
            return None
        if response.status != 200:
            raise ReadError(f'GitHub App verification returned HTTP {response.status}')
        result = json.load(response)
        if not isinstance(result, dict):
            raise ReadError('GitHub App verification returned an unexpected response')
        return result
    except (OSError, HTTPException, ValueError):
        raise ReadError('could not read GitHub App verification response') from None
    finally:
        connection.close()


def apps(index, verify):
    repo = index['repository']
    configured = index.get('apps', [])
    if verify:
        if verify not in configured:
            raise TemplateError(f'{verify!r} is not in the project index apps list')
        if (app_api('app') or {}).get('slug') != verify:
            raise ReadError('GH_TOKEN is not the JWT for the app being checked')
        result = app_api(f'repos/{repo}/installation')
        if result is None:
            print(f'{verify}: install or grant access to {repo} at https://github.com/apps/{verify}/installations/new')
            return 2
        if result.get('app_slug') != verify or not result.get('id'):
            raise ReadError('GitHub returned an unrelated installation')
        if result.get('suspended_at'):
            print(f'{verify}: the installation is suspended')
            return 2
        print(f'{verify}: installed on {repo} (installation {result["id"]})')
        return 0
    for number, slug in enumerate(configured, 1):
        print(f'{number}. Install {slug} on {repo}: https://github.com/apps/{slug}/installations/new')
        print(f"   Confirm access with `project.py apps --verify-app {slug}` using that app's JWT in GH_TOKEN.")
    if index['forkCi'].get('scheduled', True):
        print(f'{len(configured) + 1}. Add FORK_ADOPT_TOKEN: https://github.com/{repo}/settings/secrets/actions')
        print('   Verify its presence with `adopt.py github plan` using a template that lists that secret.')
    return 0


def audit(root, index):
    path = location(root, index.get('toolFitReport', '.t3code/tool-fit.json'))
    tool = Path(__file__).resolve().parents[1] / 'toolfit'
    if not path.is_file():
        print(f'Tool-fit kickoff remains. Follow {tool / "SKILL.md"} and save the findings to {path}.')
        return 2
    report = load_json(path)
    if not isinstance(report, dict) or report.get('project') != index['repository'] or report.get('trigger') != 'kickoff':
        raise TemplateError('the tool-fit report must describe this repository and have trigger kickoff')
    return subprocess.run([sys.executable, '-I', str(tool / 'toolfit.py'), 'render', str(path)]).returncode


def main(argv=None, gh=gh_run):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('command', choices=('init', 'check', 'plan', 'apply', 'github-template', 'pin', 'apps', 'audit'))
    p.add_argument('--root', default='.', help='the project checkout')
    p.add_argument('--template', help='project index template (default: checkout index)')
    p.add_argument('--write', action='store_true', help='update the local pin instead of printing its plan')
    p.add_argument('--open-pr', action='store_true', help='open a pin PR from a clean default-branch checkout')
    p.add_argument('--service', action='store_true',
                   help='pin --open-pr run by the service that owns pin updates: also when forkCi.scheduled is false')
    p.add_argument('--json', action='store_true', help='pin, pin --open-pr: end with one JSON line of the result')
    p.add_argument('--verify-app', help='verify this app with its JWT in GH_TOKEN')
    p.add_argument('--repo', help='init: project repository, owner/name')
    p.add_argument('--fork', help='init: source fork repository, owner/name')
    p.add_argument('--workflow', help='init: keep an existing CI workflow')
    p.add_argument('--test-json', help='init: JSON argument list for the starter test command')
    p.add_argument('--pin-tag', help='init: import an existing ci/vN pin')
    p.add_argument('--required-check', action='append', help='init: required check from an existing workflow')
    a = p.parse_args(argv)
    try:
        if (a.write or a.open_pr) and (a.command != 'pin' or a.template or (a.write and a.open_pr)):
            raise TemplateError('--write and --open-pr are alternatives and apply only to pin on the checkout index')
        if a.verify_app and a.command != 'apps':
            raise TemplateError('--verify-app applies only to apps')
        if (a.json and (a.command != 'pin' or a.write)) or (a.service and not a.open_pr):
            raise TemplateError('--json applies only to pin and pin --open-pr, --service only to pin --open-pr')
        if a.command == 'init':
            repo, fork = repo_name(a.repo), repo_name(a.fork)
            if bool(a.workflow) == bool(a.test_json):
                raise TemplateError('init needs either --workflow or --test-json')
            root = Path(a.root).resolve(strict=True)
            path = location(root, PIN_FILE)
            existing = load_json(path) if path.is_file() else None
            if existing is not None and (not isinstance(existing, dict) or existing.get('repo') != fork):
                raise TemplateError(f'{PIN_FILE} names a different fork')
            tag = a.pin_tag or (existing.get('tag') if existing is not None else None)
            if tag is not None:
                if not isinstance(tag, str) or not TAG.fullmatch(tag):
                    raise TemplateError('the existing pin tag must be ci/vN')
                sha = verified_release(gh, fork, tag)
                if sha is None or (existing is not None and (existing.get('sha'), existing.get('tag')) != (sha, tag)):
                    raise ReadError('the existing pin does not match a verified ci-release tag')
            else:
                release = latest_release(gh, fork)
                if release is None:
                    raise ReadError(f'{fork} has no verified ci-release tag')
                tag, sha, _ = release
            for name, body, refs in workflow_pins(root, fork):
                if any(match[2] != sha for match in refs.finditer(body)):
                    raise TemplateError(f'{name} pins a different release. Import its tag with --pin-tag first.')
            index = {'version': 1, 'repository': repo, 'forkCi': {'repo': fork, 'tag': tag, 'sha': sha},
                     'policies': {key: name for key, (name, _) in POLICY.items()}}
            if a.workflow:
                index['workflow'] = a.workflow
                if a.required_check:
                    index['requiredChecks'] = a.required_check
            else:
                if a.required_check:
                    raise TemplateError('--required-check needs --workflow')
                index['commands'] = {'test': json.loads(a.test_json)}
            print(file_text(parse_index(index)), end='')
            return 0
        if any((a.repo, a.fork, a.workflow, a.test_json, a.pin_tag, a.required_check)):
            raise TemplateError('--repo, --fork, --workflow, --test-json, --pin-tag and --required-check apply only to init')
        root = Path(a.root).resolve(strict=True)
        if a.write:
            return local_pin_update(root, gh)
        raw = load_json(a.template or location(root, INDEX))
        index = pin_index(raw) if a.command == 'pin' else parse_index(raw)
        if a.command == 'check':
            if a.template:
                return 0
            disagree = pin_disagreements(root, index)
            for name, value, expected in disagree:
                print(f'adopt: {name} has {value}, the project index has {expected}', file=sys.stderr)
            return 1 if disagree else 0
        if a.command == 'apps':
            return apps(index, a.verify_app)
        if a.command == 'github-template':
            print(file_text(github_template(index)), end='')
            return 0
        if a.command == 'audit':
            return audit(root, index)
        if a.command == 'pin':
            pin = index['forkCi']

            def result(code, status, to=None, pr=None):
                if a.json:
                    print(json.dumps({'status': status, 'from': pin['tag'], 'to': to, 'pr': pr,
                                      'hold': pin.get('hold')}))
                return code
            if a.open_pr and not pin.get('scheduled', True) and not a.service:
                print('Scheduled fork CI updates are disabled in the project index.')
                return result(0, 'disabled')
            if holding(pin):
                return result(0, 'held')
            latest, gap = find_upgrade(gh, pin)
            if not gap:
                print(f'Current: {latest["tag"]}')
                return result(0, 'current', latest['tag'])
            files = show_pin_upgrade(root, index, latest, gap, gh)
            if a.open_pr:
                status, url = open_pin_pr(root, index, latest['tag'], files, gh)
                return result(0, status, latest['tag'], url)
            return result(2, 'planned', latest['tag'])
        if 'secretScan' in index:
            require_scan_action(gh, index['forkCi'])
        files, conflicts = setup_plan(root, index)
        local_scans = local_secret_scans(root, index)
        for name in files:
            print(f'create {name}')
        for name in conflicts:
            print(f'needs reconciliation: {name}')
        for name in local_scans:
            print(f'replace local copy: {name} runs gitleaks itself; {SECRET_SCAN} is the fork\'s scan. Remove the'
                  f' local secret-scan job once its {SCAN_CHECK} check is green')
        if a.command == 'apply' and not conflicts:
            pin = index['forkCi']
            if files and verified_release(gh, pin['repo'], pin['tag']) != pin['sha']:
                raise ReadError('the configured fork-ci tag and SHA do not identify a commit on ci-release')
            if SECRET_SCAN in files and 'secretScan' not in index:
                require_scan_action(gh, pin)
            if PIN_WORKFLOW in files:
                try:
                    endpoint = f'repos/{pin["repo"]}/contents/fork-kit/adopt/project.py?ref={pin["sha"]}'
                    if _api(gh, endpoint).get('type') != 'file':
                        raise ReadError('the pin updater is not a regular file')
                except ReadError as error:
                    raise ReadError(f'{pin["tag"]} could not supply the scheduled pin updater. Use a newer release '
                                    f'or set forkCi.scheduled to false and update manually. {error}') from error
            write_files(root, files, create=True)
            apps(index, None)
            return audit(root, index)
        return 2 if conflicts or files or local_scans else 0
    except (ReadError, TemplateError, OSError, ValueError, KeyError, RuntimeError) as error:
        print(f'adopt: {error}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
