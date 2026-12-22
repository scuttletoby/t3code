"""The two texts issue-state reads and writes, as pure functions: what a pull request body says it does to issues, and
the state block at the top of an issue. The check and the merge job both use this module, so they cannot disagree.

A pull request body says, one issue per line (best under a heading `## Issues`, but a line anywhere counts). A line
counts only when it is one of these forms from its start to its end (a list mark, bold and a full stop are allowed, and
a comment after it: COMMENT); one that starts like a form and goes on differently is unclear, and nothing is done for
its issues:
  Fixes #12                         the whole issue is finished
  Part of #12: done S1, S3          these steps are finished
  new: one line                     directly below (or after a `;`): work this found, a new step of that issue
  Part of #12: nothing finished     it only helps
  Part of #12: what is done         for an issue without a state block
  No issue: why                     it touches none

An issue with more than one step has one block; a line in it is a step, the marker or anything else (left alone):
  <!-- issue-state -->
  **State**
  - [x] S1 What is done, in one line (#123)
  - [ ] S2 What is left, in one line
  <!-- applied: #123 -->            the pull requests already worked in here (written by the merge job)
  <!-- /issue-state -->
"""
import os, re, sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'root-cause'))
import root_cause as rc   # noqa: E402 - the one reader of issue links (code blocks, comments, other repositories)

MAX_TEXT = 300   # a new step or a comment's "what was done"

CODE = re.compile(r'(?<!`)(`+)(?!`)(?:(?!\n).)+?(?<!`)\1(?!`)')
NO_LINK = re.compile(r'[0-9]{10,}')   # longer than any issue number, and int() refuses a very long one
EDGE = re.compile(r'(?<![^\W_])_+|_+(?![^\W_])')   # _ as a bold or italic mark, not inside a name
# The forms, read in a line after mask(): bold is only `*` there, and code holds no letters.
LIST = r'(?:(?:[-*+]|[0-9]{1,3}[.)])\s+)?'
LEAD = re.compile(rf' {{0,3}}{LIST}\**')
STOP = r'[\s*]{0,9}\.?[\s*]{0,9}'
STEP_LIST = r'S[1-9][0-9]{0,3}(?:(?:\s*,\s*(?:and\s+)?|\s+and\s+|\s*&\s*)S[1-9][0-9]{0,3})*'
DONE = re.compile(rf'done:?[\s*]+(?P<steps>{STEP_LIST})', re.IGNORECASE)
STEP_ID = re.compile(r'\bS([1-9][0-9]{0,3})\b', re.IGNORECASE)
NOTHING = re.compile(r'nothing\s+(?:is\s+)?finished', re.IGNORECASE)
# Words after a form, a comment: in brackets, after a full stop or `;`, or after a dash between spaces.
COMMENT = re.compile(r'[\s*]*(?:[(\[–—]|[.;]\s|\s-\s)')
LIKE_STEPS = re.compile(r'[\s*:;,.–—-]*(?:done\b.*\bS[0-9]|nothing\s+(?:is\s+)?finished\b)', re.IGNORECASE)
NEW = r'new[\s*]*:[\s*]*'
NEW_INLINE = re.compile(rf';[\s*]*{NEW}', re.IGNORECASE)
NEW_LINE = re.compile(rf'\s*{LIST}\**{NEW}', re.IGNORECASE)
LIKE_NEW = re.compile(rf'[\s>]*{LIST}(?:\[.?\]\s*)?\**{NEW}', re.IGNORECASE)
NEW_INSIDE = re.compile(r'\bnew[\s*]*:', re.IGNORECASE)
NO_ISSUE = re.compile(rf'{LEAD.pattern}No issue[\s*]*:[\s*]*', re.IGNORECASE)

START, END = '<!-- issue-state -->', '<!-- /issue-state -->'
MARKER = re.compile(r'<!--\s*/?\s*issue-state\s*-->', re.IGNORECASE)
STEP = re.compile(r'(?P<head>\s{0,3}[-*+] \[)(?P<tick>[ xX])(?P<tail>\]\s+[*_`]{0,3}S(?P<n>[1-9][0-9]{0,3})\b(?P<text>.*))')
BOX = re.compile(r'\s*[-*+] \[[ xX]\]')
APPLIED = re.compile(r'\s*<!-- applied:(?P<prs>(?: #[0-9]+)+) -->\s*')
INDENTED = re.compile(r' {4}| {0,3}\t')


class Broken(Exception):
    """The issue has a state block that cannot be read: it is never written."""


class Claim:
    """What one pull request says about one issue."""

    def __init__(self, issue, fixes=False, unclear=''):
        self.issue, self.fixes, self.unclear = issue, fixes, unclear   # unclear: why, for a person to read
        self.done, self.new, self.nothing, self.text = [], [], False, ''
        self.more = False   # words after the form

    def add(self, other):
        """The same issue named again: everything said about it counts, so it must not contradict itself."""
        if not (self.unclear or other.unclear) and self.fixes != other.fixes:
            self.unclear = f'the body says both `Fixes #{self.issue}` and `Part of #{self.issue}`. Keep the right one'
        self.unclear = self.unclear or other.unclear
        self.fixes |= other.fixes
        self.nothing |= other.nothing
        self.done += [s for s in other.done if s not in self.done]
        self.new += [t for t in other.new if t not in self.new]
        self.text = self.text or other.text

    def settle(self):
        if not self.unclear and self.fixes and self.new:
            self.unclear = (f'`Fixes #{self.issue}` closes it, so `new:` would be lost. Write '
                            f'`Part of #{self.issue}: done S1, S3` and the `new:` line below it')
        elif not self.unclear and self.nothing and self.done:
            self.unclear = 'the body says both `done` and `nothing finished`. Keep the right one'


def one_line(text):
    """Text from a pull request, safe as part of one line of an issue: no comment marks, no line ends, not long."""
    text = ' '.join(re.sub(r'<!--|-->', ' ', text).split())
    return text if len(text) <= MAX_TEXT else text[:MAX_TEXT - 1].rstrip() + '…'


def mask(line):
    """The line at the same length for reading its form: code, where a link is only an example (GitHub does not follow
    it either), is blanked."""
    line = CODE.sub(lambda m: '\0' * len(m.group(0)), line)
    return EDGE.sub(lambda m: '*' * len(m.group(0)), NO_LINK.sub(lambda m: '\0' * len(m.group(0)), line))


def says(text):
    """It says something: `<reason>` is the template."""
    return re.search(r'\w', re.sub(r'<[^>]*>', '', text))


def quoted(line):
    return f'"{one_line(line)[:120]}"'


def claims(body, repo):
    """What a pull request body says: ({issue number: Claim}, the reason of a `No issue:` line or None, {issue number:
    line} of the `Fixes #N` inside other text: no claim, but GitHub itself may close the issue for it)."""
    raw = [line.rstrip() for line in rc.visible_lines(body)]
    lines = [mask(line) or '\0' for line in raw]   # no link runs over a blank line
    text, at, links = '\n'.join(lines), 0, {}
    for m, numbers in rc.links(text, repo):
        links.setdefault(text.count('\n', 0, m.start()), []).append((m, numbers))
    found, why, closing, code = [], None, {}, False
    above, last, early = None, None, None   # the claims of the line above, of this section, and a `new:` before them
    for i, line in enumerate(lines):
        here, below, above = links.get(i, []), above, None
        code = bool(INDENTED.match(raw[i])) and (code or i == 0 or not raw[i - 1])   # else it goes on with the text above
        if rc.HEADING.match(line):
            last = early = None
        elif LIKE_NEW.match(mask(raw[i].replace('`', ''))):   # in backticks too: unclear, as NEW_LINE does not match
            new = NEW_LINE.match(line)
            item = one_line(raw[i][new.end():].strip(' ;*')) if new else ''
            if below and says(item):
                below[0].new.append(item)   # an unclear line may have more than one claim; nothing is done for those
                above = below
            elif below or last:
                for c in below or last:
                    c.unclear = c.unclear or _misplaced(raw[i])
            else:
                early = early or raw[i]
        if here and here[0][0].start() - at == LEAD.match(line).end():
            (m, numbers), *here = here
            claim = _claim(raw[i], line, m, m.end() - at, numbers)
            if claim.more and here:   # another issue in its words: which of them is meant is the question
                claim = Claim(claim.issue, unclear=_unreadable(raw[i], claim.fixes, claim.issue))
            above = [claim]
            if claim.unclear:   # every issue of the line: which of them is meant is the question
                above = [Claim(n, unclear=claim.unclear) for n in dict.fromkeys(numbers + [n for _, ns in here for n in ns])]
                here = []
            elif early:
                claim.unclear = _misplaced(early)
            last, early = above, None
            found += above
        for m, numbers in here:
            if not m.group(0).lower().startswith('part'):
                closing.setdefault(numbers[0], raw[i])
            elif not code and LIKE_STEPS.match(line[m.end() - at:]):
                found += [Claim(n, unclear=_unreadable(raw[i], False, n)) for n in numbers]
        no = NO_ISSUE.match(line)
        if no and not why and says(raw[i][no.end():]):
            why = one_line(raw[i][no.end():].strip(' *'))
        at += len(line) + 1
    out = {}
    for c in found:
        if out.setdefault(c.issue, c) is not c:
            out[c.issue].add(c)
    for c in out.values():
        c.settle()
    return out, why, closing


def _unreadable(line, fixes, n):
    form = f'`Fixes #{n}`' if fixes else (f'`Part of #{n}: done S1, S3` (or `: nothing finished`, or `: what is done` for '
                                          'an issue without steps)')
    return (f'{quoted(line)} cannot be read. Write {form} on a line of its own, one issue per line; more words go '
            'after it in brackets or after a full stop')


def _misplaced(line):
    return f'{quoted(line)} cannot be read. Write `new: one line` directly below the line of its issue, or reword it'


def _claim(raw, line, m, end, numbers):
    """The Claim of a line that starts with the link `m`, which ends at `end`."""
    claim = Claim(numbers[0], not m.group(0).lower().startswith('part'))
    unclear = Claim(numbers[0], unclear=_unreadable(raw, claim.fixes, numbers[0]))
    if len(numbers) > 1 or end > len(line):   # GitHub closes only the first of `Fixes #1, #2`
        return unclear
    if claim.fixes:
        return _rest(claim, raw, line, end, len(line)) or unclear
    news = list(NEW_INLINE.finditer(line, end))
    for new, after in zip(news, [*(n.start() for n in news[1:]), len(line)]):
        claim.new.append(one_line(raw[new.end():after].strip(' ;*')))
    stop = news[0].start() if news else len(line)
    if not all(says(t) for t in claim.new):
        return unclear
    colon = re.compile(r'[\s*]*:[\s*]*').match(line, end, stop)
    if not colon:
        return _rest(claim, raw, line, end, stop) or unclear
    what, words = line[colon.end():stop], raw[colon.end():stop]
    done, nothing = DONE.match(what), NOTHING.match(what)
    if done and _rest(claim, raw, line, colon.end() + done.end(), stop):
        claim.done = list(dict.fromkeys(int(n) for n in STEP_ID.findall(done.group('steps'))))
    elif nothing and _rest(claim, raw, line, colon.end() + nothing.end(), stop):
        claim.nothing = True
    elif LIKE_STEPS.match(words) or NEW_INSIDE.search(what) or not says(words):
        return unclear
    else:
        claim.text = one_line(words.strip(' .;,*_'))
    return claim


def _rest(claim, raw, line, end, stop):
    """The claim when line[end:stop] is nothing or a comment (its text then), else None. A `new:` in a comment would be
    lost, so that is not one."""
    if re.fullmatch(STOP, line[end:stop]):
        return claim
    if not COMMENT.match(line, end, stop) or NEW_INSIDE.search(raw[end:stop]):
        return None
    claim.more, claim.text = True, one_line(raw[end:stop].strip(' .;*_–—-'))
    return claim


def step_text(m):
    return one_line(m.group('text').strip(' *_`'))


def whole_steps(lines):
    """{step number: its text with the indented lines below it}."""
    steps, n = {}, None
    for line in lines:
        m = STEP.fullmatch(line.rstrip())
        if m:
            n = int(m.group('n'))
            steps[n] = step_text(m)
        elif n and line[:1] in (' ', '\t') and line.strip() and not APPLIED.fullmatch(line):
            steps[n] += '\n' + line.strip()
        else:
            n = None
    return steps


class Block:
    """An issue's state block. Only its own lines ever change; the rest of the body is kept byte for byte."""

    def __init__(self, lines, start, end):
        self.lines, self.end, self.whole = lines, end, whole_steps(lines[start + 1:end])   # whole: as it was read
        self.eol = '\r' if lines[start].endswith('\r') else ''
        self.steps, self.applied, self.marker, self.last = {}, [], None, start
        for i in range(start + 1, end):
            m, a = STEP.fullmatch(lines[i].rstrip()), APPLIED.fullmatch(lines[i])
            if m:
                n = int(m.group('n'))
                if n in self.steps:
                    raise Broken(f'step S{n} is there twice')
                self.steps[n], self.last = i, i
            elif BOX.match(lines[i]):
                raise Broken(f'the box "{one_line(lines[i])[:60]}" has no step number (S1, S2, ...)')
            elif a and self.marker is None:
                self.marker, self.applied = i, [int(p) for p in re.findall(r'[0-9]+', a.group('prs'))]
            elif re.match(r'\s*<!-- applied', lines[i]):
                raise Broken('its "applied" line is damaged or there twice')
            elif lines[i][:1] in (' ', '\t') and lines[i].strip() and self.last == i - 1:
                self.last = i   # the rest of a step's text
        if not self.steps:
            raise Broken('it has no step')

    def _match(self, n):
        return STEP.fullmatch(self.lines[self.steps[n]].rstrip())

    def ticked(self, n):
        return self._match(n).group('tick') != ' '

    def left(self):
        return [n for n in self.steps if not self.ticked(n)]

    def text(self, n):
        return step_text(self._match(n))

    def tick(self, n, pr):
        m = self._match(n)
        if m.group('tick') == ' ':
            ref = '' if f'(#{pr})' in m.group('tail') else f' (#{pr})'
            self.lines[self.steps[n]] = f'{m.group("head")}x{m.group("tail")}{ref}{self.eol}'

    def _insert(self, at, line):
        self.lines.insert(at, line + self.eol)
        self.steps = {n: i + (i >= at) for n, i in self.steps.items()}
        self.end += 1
        if self.marker is not None and self.marker >= at:
            self.marker += 1

    def has_from(self, pr):
        return any(f'(from #{pr})' in self.lines[i] for i in self.steps.values())

    def add(self, text, pr):
        n, self.last = max(self.steps) + 1, self.last + 1
        self._insert(self.last, f'- [ ] S{n} {text} (from #{pr})')
        self.steps[n] = self.last
        return n

    def mark(self, pr):
        self.applied.append(pr)
        if self.marker is None:
            self._insert(self.end, '')
            self.marker = self.end - 1
        self.lines[self.marker] = f'<!-- applied:{"".join(f" #{p}" for p in self.applied)} -->{self.eol}'

    def body(self):
        return '\n'.join(self.lines)


def _outside_code(lines):
    """(index, line) of the lines that are in no code block: a state block in one is an example."""
    fence = None
    for i, line in enumerate(lines):
        f = rc.FENCE.match(line)
        if fence:
            if f and f.group(1)[0] == fence[0] and len(f.group(1)) >= len(fence) and not line.strip()[len(f.group(1)):]:
                fence = None
        elif f:
            fence = f.group(1)
        elif not INDENTED.match(line):
            yield i, line


def read_block(body):
    """The issue's Block, None when it has none; Broken when it has one that cannot be read."""
    lines = (body or '').split('\n')
    marks = [(i, line.strip()) for i, line in _outside_code(lines) if MARKER.fullmatch(line.strip())]
    if not marks:
        return None
    if [m for _, m in marks] != [START, END]:
        raise Broken(f'it needs exactly one line `{START}` and after it one line `{END}`')
    return Block(lines, marks[0][0], marks[1][0])


def steps_of(body):
    """{step number: its whole text} of a body as it is or once was. Of a block that cannot be read, every line that is a step."""
    try:
        block = read_block(body)
        return block.whole if block else {}
    except Broken:
        return whole_steps(line for _, line in _outside_code(body.split('\n')))
