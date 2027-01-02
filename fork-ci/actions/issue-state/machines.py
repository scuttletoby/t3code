"""The `## Machines` section of a pull request body, as pure functions: how the change behaves on each kind of machine the
project runs on. The kinds come from the project's config (`machines`, README.md next to this file).

  ## Machines
  - Linux: works: the new test passed in the Linux job
  - Mac: refuses: "This needs a newer macOS."

One line per kind, each with how it was proven or the sentence the person sees. A change a person cannot use (only
documentation, tests or CI) needs no section: that is read from the changed files, never from the body.
"""
import fnmatch, os, re, sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'root-cause'))
import root_cause as rc   # noqa: E402 - the one reader of a body's visible lines and of what a test file is

KEYS = {'kinds': None, 'from': 1, 'free': []}
FREE = ['*.md', '*.mdx', 'docs/*', '.github/*']   # in every project, besides test files; `*` crosses folders
ITEM = re.compile(r'^\s{0,3}(?:[-*+]|[0-9]{1,3}[.)])\s+')
SAYS = re.compile(r'(works|refuses)\b(.*)', re.IGNORECASE | re.DOTALL)
QUOTE = re.compile(r'["“”„«`]([^"“”„«»`]+)["“”»`]')
# Words that stand where the proof should, and say there is none. Only at the start: a real proof may name its limits.
EXCUSE = re.compile(r'(?:but\s+|and\s+|is\s+|was\s+|has\s+|still\s+|yet\s+)*(?:(?:not|never|nobody)\s+(?:yet\s+|been\s+|really\s+)*'
                    r'(?:tried|tested|proven|proved|checked|verified|run|known|done)|untested|untried|unproven|unknown|'
                    r'later|todo|tbd|n/?a|none|nothing|should|probably|presumably|assumed|deferred|follow[- ]?up)\b',
                    re.IGNORECASE)


def problem_of(section):
    """What is wrong with the config's `machines` section, or None."""
    if not isinstance(section, dict) or set(section) - set(KEYS):
        return f'machines must be an object with only the keys {", ".join(KEYS)}'
    for key, empty in (('kinds', False), ('free', True)):
        value = section.get(key, KEYS[key])
        if not isinstance(value, list) or not (value or empty) or not all(isinstance(x, str) and x.strip() for x in value):
            return f'machines.{key} must be a list of {"path patterns" if empty else "the kinds of machines, at least one"}'
    if any(':' in k for k in section['kinds']) or len({k.lower() for k in section['kinds']}) != len(section['kinds']):
        return 'machines.kinds must be different names without a colon'
    if type(section.get('from', 1)) is not int:
        return 'machines.from must be a pull request number'
    return None


def usable(files, config):
    """The changed files that are part of something a person can use: not documentation, a test or CI."""
    free = [*FREE, *config['free']]
    return [f for f in files if not rc.is_test_file(f) and not any(fnmatch.fnmatchcase(f, glob) for glob in free)]


def lines_of(body):
    """The list items and lines of the `## Machines` section, each with its wrapped lines, or None: no such section."""
    found, inside = None, False
    for line in rc.visible_lines(body):
        heading = rc.HEADING.match(line)
        if heading:
            inside = (heading.group('text') or '').strip(' #*_:').lower() == 'machines'
            found = (found or []) if inside else found
        elif inside and line.strip():
            item = ITEM.match(line)
            if item or not found or re.match(r'\S[^:]*:', line):
                found.append(line[item.end():] if item else line)
            else:
                found[-1] += ' ' + line.strip()
    return found


def lacking(body, config):
    """What the body's section lacks, one line each; empty: every kind has its line."""
    lines = lines_of(body)
    if lines is None:
        return ['the body has no `## Machines` section']
    said = {}
    for line in lines:
        name, colon, text = re.sub(r'\*\*|__', '', line).partition(':')
        if colon:
            said.setdefault(' '.join(name.split()).lower(), []).append(text.strip())
    out = []
    for kind in config['kinds']:
        texts = said.get(' '.join(kind.split()).lower(), [])
        why = 'has no line' if not texts else 'has more than one line' if len(texts) > 1 else _wrong(texts[0])
        if why:
            out.append(f'{kind}: {why}')
    return out


def _words(text):
    return re.findall(r'\w+', re.sub(r'<[^>]*>', '', text))   # `<how it was proven>` is the template


def _wrong(text):
    m = SAYS.match(text)
    if not m:
        return 'say `works:` and how that was proven, or `refuses:` and the sentence the person sees'
    rest = m.group(2).strip(' \t*:;,.()–—-')
    if m.group(1).lower() == 'works':
        if EXCUSE.match(rest) or len(_words(rest)) < 3:
            return '`works` needs how that was proven, in a few words (a test and where it ran, a check by hand)'
        return None
    quote = QUOTE.search(m.group(2))
    if not quote or EXCUSE.match(quote.group(1).strip()) or len(_words(quote.group(1))) < 2:
        return '`refuses` needs the sentence the person sees, in quotes'
    return None


def help_of(config):
    return ['## Machines', *(f'- {kind}: works: <how it was proven>' for kind in config['kinds']),
            'or, where the app says no:', f'- {config["kinds"][0]}: refuses: "<the sentence the person sees>"']
