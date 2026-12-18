"""Which head a pull request's review vouched for: the lens-comment rules of the merge queue (pr_queue.py).

A lens is one review angle, posted as one PR comment whose FIRST line is its header (a PR review and an inline review
comment, on a line of the diff, are comments too: REVIEW_COMMENTS):

    lens: <name> · reviewer: <who> · read at: <sha>

also `Lens:`, `**Lens:**`, `## lens:`, `- lens:`. This grammar is fixed (README.md, "Lens comments"): it is the one
format the queue reads, and a project that writes its lens reports differently must change its reports, not this
file. What differs per project comes from the config (config.py): whose comments count at all (author associations;
which logins are bots), and the override comment (`<prefix> <40-hex sha>: ...`, posted by an account with one author
association and never edited) that vouches for a head when the lenses read older commits.

Only what GitHub records decides who wrote a comment: one by an account without a configured lens association (anyone
can comment on a public repository) or by a bot is ignored entirely, neither a read nor a lens that read nothing (the
run log names each such lens-looking comment). Among the rest, fail closed throughout: a comment that LOOKS like a lens
report but is not exactly one valid read, or a lens comment edited after posting or hidden (minimized), counts as a
lens that read nothing, so the queue never takes a reviewed PR for an unreviewed one. A hidden override counts nothing. A read is a full 40-hex sha: a shorter one could be matched by a commit pushed later.
"""
import bisect
import json
import os
import re
import unicodedata

# One normaliser (norm_line) reads every line alike, plain or in a fence, a quote or an indented block: NFKC first (the
# full-width colon `：` reads as `:`, as the findings rules fold it; issue #989), then quote, list and heading markers,
# emphasis, backticks, pipes, links and HTML tags go, so no Markdown shape hides a header or a `read at`. A header line
# (header_line) is a normalised line starting `lens:` with a hex `read at` in it. A first line that is indented 4+
# spaces, quoted or a fence is never the header (lens_header), but its header line still counts as one (lens_problem:
# fail closed).
LENS_RE = re.compile(r'lens\s*:\s*(.*)', re.I)
# A line that starts with a lens field in a form loose_header reads (`lens:`, `lens —`, `lens –`, and `lens=` with no
# blank before the `=`): below the first line, one with a sha is a second lens's header (lens_problem; issue #303).
# `LENS = '...'` is no field here: a report's test code assigns sample headers that way.
FIELD_START_RE = re.compile(r'lens(?:\s*[:—–]|=)\s*(.*)', re.I)
# The name ends at the first field: ` · reviewer:` or ` · read at:` (also `read at <hex>`; the separator may also be
# `,` `—` or none). A bare `reviewer` or `read at` stays in the name (`data-integrity reviewer 1` and `... 2` are two
# lenses).
# Every pattern here runs in time linear in the line, also for a trusted author's 64 KB comment: a blank run is tried
# once, from its start ((?<!\s)), and `\s*(?::\s*)?` never splits one blank run between two `\s*`.
FIELD_RE = re.compile(r'(?<!\s)\s*(?:[·,—]\s*)?\b(?:reviewer\s*:|read[\s-]*at\b\s*(?::|[0-9a-f]{7}))', re.I)
READ_AT_RE = re.compile(r'\bread[\s-]*at\b\s*(?::\s*)?([0-9a-f]{7,40})\b', re.I)
FULL_SHA = re.compile(r'[0-9a-f]{40}')
NO_HEADER = 'comment without a first-line lens header'
# The ways out of a NO_HEADER entry (lens_entries), for the queue's advice. A correct re-post adds a new entry and
# leaves the old one; hiding the old one is not enough either.
# The queue posts this text, so it never holds the lens marker with its colon (no_lens_text).
NO_HEADER_WAY_OUT = ('delete that comment (hiding it is not enough), or edit it to start with `not a lens` and a colon '
                     'and hold no lens header line and no sha on a line with a lens field, with any line that names '
                     'the sha a lens read quoted with `>`, or')
EDITED = 'edited after posting: post a new comment instead'
# A review's edit and hidden flags, by review node id, as the caller read them with a query of its own (pr_queue
# review_flags). gh pr view never fetches them for reviews but prints `includesCreatedEdit: false` anyway, so a review
# takes its flags from here only; one this does not hold reads nothing (FLAGS_UNREAD).
REVIEW_FLAGS = 'reviewFlags'
# The PR's inline review comments (on a line of the diff), which gh pr view does not list at all: the caller reads
# them with the same query and puts them here, each as a post like a PR comment (pr_queue inline_post), with its own
# edit and hidden flags and GitHub's author type. They are comments like any other (lens_posts).
REVIEW_COMMENTS = 'reviewComments'
FLAGS_UNREAD = 'a review whose edit and hidden flags were not read from GitHub: re-run, or post a new comment'
UNREAD = '_flagsUnread'   # the mark review_post puts on such a review
HIDDEN = 'hidden: post a new comment instead'
SHORT = 'not a full 40-hex sha'
EMBEDDED = 'holds a lens header line'   # lens_problem: `not a lens:` cannot clear it
# lens_problem: below a `not a lens:` first line, a hex `read at` outside a `>` quote (issue #77)
OPT_OUT_READ = 'says on its first line that it is no lens report, but holds a hex read-at sha outside a `>` quote'
# What a lens report looks like (ONE rule on normalised lines): on a plain line (outside code blocks and quotes) a
# `lens:`, a `read at:` or `read at <hex>`, `safe to merge` (also over the lines of one paragraph:
# review_judge.reads_safe_to_merge), or in its first TOP_LINES plain lines a Markdown heading
# naming a lens (looks_heading: the heading marks as GitHub reads them, on the raw line, then the lens word in NFKC;
# normalising drops `#`; a full-width `＃` is no heading, issue #1005), or two `covered:`/`checks:` field lines;
# on ANY line, fenced, indented or quoted too, a `read at` with a hex sha, a header line or a `lens:` field with any hex
# sha (loose_header). Such a comment without a valid first-line header is a lens that read nothing when it carries the
# lens marker (has_marker) or, without it, holds an open finding (Review.report_problem); else it is no lens report at
# all (issue #865). So is a comment with two or more header lines (one comment per lens). A round, fix or note comment says so on its first line, `not a lens: ...`; that clears
# it only when none of its lines is a header line or a lens field with a sha, and no line outside a `>` quote (a fence
# or an indented block is no quote) holds a hex `read at` (unquoted_lines, issue #77).
LOOKS_RE = re.compile(r'\blens\s*:|\bread[\s-]*at\b\s*(?::|[0-9a-f]{7})|\bsafe\s+to\s+merge\b', re.I)
NOT_A_LENS_RE = re.compile(r'not\s+a\s+lens\s*:', re.I)
FIELD_LINE_RE = re.compile(r'(?:covered|checks)\s*:', re.I)
HEADING_START_RE = re.compile(r' {0,3}#{1,6}[ \t]')
LENS_WORD_RE = re.compile(r'\blens\b', re.I)
TOP_LINES = 5
# Any hex sha with a digit (7-40 hex, not part of a longer word): `abc1234`, never `defaced` or `facade1x`.
HEX_RE = re.compile(r'(?<![0-9a-z])(?=[0-9a-f]*[0-9])[0-9a-f]{7,40}(?![0-9a-z])', re.I)
# A comment without the lens marker (has_marker) that looks like a report (looks_problem): no lens report, named so;
# but one that holds an open finding still blocks (Review.report_problem, issue #865 round 1).
NOT_LENS = 'not a lens report'
NO_MARKER = 'no lens marker (no line starts with `lens:`, and no `read at` or lens field names a sha)'
# report_problem's kinds besides NOT_LENS: a lens report (with the marker) that is not one valid read; a comment without
# the marker that holds an open finding. Both block.
BROKEN = 'broken lens report'
HELD = 'no lens marker, open finding'
# How a lens fixes a report without the marker, for the reasons (the queue posts them through no_lens_text).
REPOST = ('post a NEW comment whose first line is `lens: <name> · reviewer: <who> · read at: <sha>` (editing the '
          'marker into an old comment does not count)')
# REPOST as the queue posts it (no_lens_text): the header described, not written, so the queue's comment never looks
# like a lens report, and nothing in it is garbled by the cleaning.
REPOST_PLAIN = ('post a NEW comment whose first line is the lens header as the format doc writes it (`lens`, a colon, '
                'the lens name, the reviewer and the full sha it read); editing the marker into an old comment does '
                'not count')
# The one way out of a comment without the marker that holds an open finding (kind HELD), in its reason and in the head
# check's: it holds until then (or until it is edited so it holds no open finding, which is the same as deleting it).
# Lens-free as written (no `lens:`): the queue posts it.
HELD_WAY_OUT = 'delete the old one or edit it to start with `not a lens` and a colon'
OK_CONCLUSIONS = ('SUCCESS', 'SKIPPED', 'NEUTRAL')
STRANGER_SCAN = 4096   # characters of a post that does not count read to decide whether to log it
# A report whose lens marker or header shows only once the text is folded as GitHub renders it (Review.lookalike_problem,
# review_judge.fold: look-alike Cyrillic or Greek letters, zero-width and other format characters, HTML references,
# backslash escapes): a broken report, never a read and never silent (issue #1005). Keyed by its comment, so a new
# comment alone does not clear it: its reason gives the held reasons' way out too.
LOOKALIKE = ('reads as a lens report only with its look-alike letters, invisible characters, HTML references or backslash '
             f'escapes read as GitHub shows them (post a NEW comment in plain letters, and {HELD_WAY_OUT})')

# The Unicode version every rule here, the shared vectors and T3's port (pyText.ts) were checked against: the vectors'
# py_unicode table lists the code points it assigns. On a Python with another Unicode, text with a code point the two
# assign otherwise, that a rule reads, is refused (unicode_check), as T3 refuses it (pyUnicodeCheck; issue #1005).
PY_UNICODE = '15.0.0'
UNIDATA = unicodedata.unidata_version
_ASSIGNED = None   # (starts, ends) of the table, read once, and only on a Python whose Unicode is not PY_UNICODE
_PAST_SAFE = re.compile('[\u0370-\U0010ffff]')


class UnicodeDrift(Exception):
    """Text with code points this Python's Unicode and PY_UNICODE assign otherwise: the rules may read it otherwise than
    T3 and the vectors do. Not a ValueError, so no caller's except clause takes it for bad input: the gate refuses."""

    def __init__(self, code_points):
        self.code_points = code_points
        super().__init__(f'Unicode {UNIDATA} is not the rules\' {PY_UNICODE} and they read these code points '
                         f'otherwise: {", ".join(code_points)} (regenerate py_unicode and pyUnicode.ts together)')


def py_assigned():
    """(starts, ends) of the code points PY_UNICODE assigns, from the shared vectors (py_unicode)."""
    global _ASSIGNED
    if _ASSIGNED is None:
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'review.vectors.json'),
                  encoding='utf-8') as f:
            table = json.load(f)['py_unicode']
        if table['version'] != PY_UNICODE:
            raise UnicodeDrift([f'the table holds Unicode {table["version"]}'])
        starts, ends = [], []
        for part in table['assigned'].split():
            a, _, b = part.partition('-')
            starts.append(int(a, 16))
            ends.append(int(b or a, 16))
        _ASSIGNED = (starts, ends)
    return _ASSIGNED


def _reads_otherwise(ch):
    """A rule reads the code point: a letter, number, mark, format character or space, or NFKC or case changes it."""
    cat = unicodedata.category(ch)
    return cat[0] in 'LNMZ' or cat == 'Cf' or nfkc(ch) != ch or ch.lower() != ch or ch.upper() != ch


def unicode_check(text):
    """Raise UnicodeDrift when this Python's Unicode is not PY_UNICODE and the text holds a code point only one of the
    two assigns that a rule reads (always when only PY_UNICODE assigns it), as pyText.pyUnicodeCheck does: none on the
    gate's own Python."""
    if UNIDATA == PY_UNICODE or not _PAST_SAFE.search(text or ''):
        return
    starts, ends = py_assigned()
    drift = set()
    for ch in set(text):
        cp = ord(ch)
        i = bisect.bisect_right(starts, cp) - 1
        listed, here = i >= 0 and cp <= ends[i], unicodedata.category(ch) != 'Cn'
        if listed != here and (listed or _reads_otherwise(ch)):
            drift.add(cp)
    if drift:
        raise UnicodeDrift([f'U+{cp:04X}' for cp in sorted(drift)])


def py_repr(text):
    """repr(text) as the gate's Python (PY_UNICODE) writes it, on any Python, as T3's pyText.repr does. Python's repr
    escapes what is not printable in the runner's own Unicode, so a symbol only a newer Unicode assigns (U+1FAE9 in
    Unicode 16) would show as itself there and as `\\U0001fae9` on the gate's Python: the same head would get another
    reason. A code point PY_UNICODE does not assign is escaped; one only PY_UNICODE assigns is refused (UnicodeDrift),
    since this Python cannot tell whether the gate's prints it. Code points both assign print alike (none changed
    printability from Unicode 13 to 16)."""
    out = repr(text)
    if UNIDATA == PY_UNICODE or not _PAST_SAFE.search(text):
        return out
    unicode_check(text)
    starts, ends = py_assigned()

    def shown(ch):
        cp = ord(ch)
        i = bisect.bisect_right(starts, cp) - 1
        if cp < 0x370 or (i >= 0 and cp <= ends[i]):
            return ch
        return f'\\u{cp:04x}' if cp < 0x10000 else f'\\U{cp:08x}'
    return ''.join(map(shown, out))


def fold_text(text):
    """review_judge.fold, line by line: the text as GitHub renders it, for the lens marker, the look-alike check and the
    queue's own text (settled). A line end an HTML reference writes (`&#10;`, `&#13;`, `&#x2028;`) reads as a space,
    as GitHub shows it (a space in prose; in inline code it is not decoded at all), never as a new line: a valid report
    that quotes one before header-like text in inline code is no look-alike (T3: lensComment.foldText)."""
    import review_judge   # noqa: PLC0415 - review_judge imports this module
    parts = LINE_END_RE.split(text or '')
    parts[::2] = [LINE_END_RE.sub(' ', review_judge.fold(part)) for part in parts[::2]]
    return ''.join(parts)


# The reader reads one line of a comment many times (both ways, per rule; the findings rules again): each pure step
# remembers its answers, up to MEMO_CHARS characters of text in and out, so a 64 KB line that NFKC writes 18 times as
# long is normalised once per way, not dozens of times (issue #1005: 5.5 s for one such line).
MEMO_CHARS = 1 << 22


def memo(fn):
    """fn(text, flag) remembered by (text, flag); the memory is emptied when it passes MEMO_CHARS."""
    cache, size = {}, [0]

    def remembered(text, flag=False):
        key = (text, flag)
        got = cache.get(key)
        if got is None:
            got = fn(text, flag)
            size[0] += len(text) + len(got)
            if size[0] > MEMO_CHARS:
                cache.clear()
                size[0] = len(text) + len(got)
            cache[key] = got
        return got
    remembered.__doc__ = fn.__doc__
    return remembered


_TAG_OPEN = re.compile(r'</?[A-Za-z]')


def _strip_tags(text):
    """re.sub(r'</?[A-Za-z][^>]*>', '', text) in linear time: each tag runs to the first `>` after its start (a `<` inside
    a quoted attribute stays inside the tag, as GitHub renders it). No `>` left: no later tag can close either."""
    out, pos = [], 0
    for m in _TAG_OPEN.finditer(text):
        if m.start() < pos:
            continue
        end = text.find('>', m.end())
        if end < 0:
            break
        out.append(text[pos:m.start()])
        pos = end + 1
    out.append(text[pos:])
    return ''.join(out)


def _strip_links(text):
    """re.sub(r'!?\\[([^\\]]*)\\]\\([^)]*\\)', r'\\1', text) in linear time. Every `[` before a `]` shares that `]`; no `]`
    or no `)` left: no later link can close either."""
    out, pos, i = [], 0, text.find('[')
    while i >= 0:
        close = text.find(']', i + 1)
        if close < 0:
            break
        if text[close + 1:close + 2] != '(':
            i = text.find('[', close + 1)
            continue
        end = text.find(')', close + 2)
        if end < 0:
            break
        start = i - 1 if i > pos and text[i - 1] == '!' else i
        out += [text[pos:start], text[i + 1:close]]
        pos = end + 1
        i = text.find('[', pos)
    out.append(text[pos:])
    return ''.join(out)

# The earlier, narrower forms (a tag holds no `<`, a link text no bracket, its target no paren). Each line is read both
# ways (lens_problem): either way can show a header the other hides (`lens<a title="<">: ...` only the source's way,
# `<lens: ... read at: <sha></b>` only this way), so a comment counts only when both read it alike.
_TAG_NARROW = re.compile(r'</?[A-Za-z][^<>]*>')
_LINK_NARROW = re.compile(r'!?\[([^\[\]]*)\]\([^()]*\)')


def clean_inline(text, narrow=False):
    """Markdown that can hide a word, gone: HTML tags (`<b>`, also a `<name>` placeholder), links `[x](y)` -> x, `*` and
    backticks, `|` -> space, `_` at a word edge (`_lens_` -> lens; `pr_queue` stays). narrow: the narrower tag and link
    forms (_TAG_NARROW, _LINK_NARROW)."""
    # The source's regexes `</?[A-Za-z][^>]*>` and `!?\[([^\]]*)\]\([^)]*\)`, as linear scans: the regexes took time
    # that grows with the square of the text (an unclosed `[` x 64 KB took minutes), and the earlier fix ([^<>],
    # [^\[\]], [^()]) changed the answers: `lens<a title="<">: x · read at<a title="<">: <sha>` renders as a lens header
    # but read as none, so a stale lens went unseen.
    text = _LINK_NARROW.sub(r'\1', _TAG_NARROW.sub('', text)) if narrow else _strip_links(_strip_tags(text))
    text = re.sub(r'[*`]', '', text).replace('|', ' ')
    return re.sub(r'(?<![^\W_])_+|_+(?![^\W_])', '', text)


# NFKC reads the first NFKC_CAP characters of each line, and the rest of a longer line as written: far longer than any
# header, label or field, and NFKC writes some characters 18 times as long (U+FDFA), so a 64 KB line of them grew to
# 1.2 M characters that every rule read again (issue #1005: 5.5 s for one line). The same cap in T3 (pyText.nfkc).
NFKC_CAP = 4096
LINE_END_RE = re.compile('(\r\n|[\n\r\v\f\x1c-\x1e\x85\u2028\u2029])')   # str.splitlines' line ends


def nfkc(text):
    """The text in NFKC (up to NFKC_CAP characters of each line): a compatibility form reads as the plain one it renders
    like (`：` U+FF1A and `﹕` U+FE55 as `:`, full-width letters and digits as ASCII). Without it a header written with
    one was neither a header, nor the marker, nor a look-alike, so the comment silently counted for nothing (#989)."""
    if len(text) <= NFKC_CAP:
        return unicodedata.normalize('NFKC', text)
    return ''.join(part if i % 2 else unicodedata.normalize('NFKC', part[:NFKC_CAP]) + part[NFKC_CAP:]
                   for i, part in enumerate(LINE_END_RE.split(text)))


@memo
def norm_line(line, narrow=False):
    """One line as lens_problem and lens_header read it: nfkc, clean_inline, then any leading quote markers, list
    markers (`-` `+` `•` `1.` `1)`, a task box `[x]`; `*` is gone already), heading marks and `~~~` fences stripped.
    Markdown structure (opens_plain, fences, quotes) is still read on the raw line, as GitHub renders it."""
    return LEADING_MARKERS_RE.sub('', clean_inline(nfkc(line), narrow), count=1).strip()


# Every leading marker in one match (issue #72: one re.sub per marker took 0.3-0.7 s for a 64 KB line of them). The same
# answer as stripping `^\s*<marker>\s*` until nothing changes: after one, the next starts at a non-blank.
LEADING_MARKERS_RE = re.compile(
    r'^\s*(?:(?:>|[-+•](?=\s|$)|\d{1,9}[.)](?=\s|$)|#{1,6}(?=\s|$)|~{3,}|\[[ xX]\](?=\s|$))\s*)*')


def looks_heading(line):
    """A Markdown heading (as GitHub renders one: an ASCII `#` to `######` and a space or tab, after at most 3 spaces, on
    the raw line) whose text holds the word lens, read in NFKC (`## Ｌｅｎｓ code`)."""
    m = HEADING_START_RE.match(line)
    return bool(m and LENS_WORD_RE.search(nfkc(line[m.end():])))


def opens_plain(line):
    """The line is no code block, quote or fence (at most 3 leading spaces): only such a first line is a header."""
    return not re.match(r' {4}|\t|[ ]{0,3}(>|`{3}|~{3})', line)


def _strip_word_tail(word, can_empty):
    """Strip trailing Markdown emphasis (`*_``) and attached `-rN`/`_rN` round markers in one O(len) pass. When
    can_empty is False (the only remaining word), never strip an attached marker down to an empty stem."""
    end = len(word)
    while end > 0:
        if word[end - 1] in '*_`':
            end -= 1
            continue
        j = end
        while j > 0 and word[j - 1].isdecimal():
            j -= 1
        if j < end and j >= 2 and word[j - 1] == 'r' and word[j - 2] in '-_' and (can_empty or j > 2):
            end = j - 2
            continue
        break
    return word[:end]


def lens_key(name):
    """One key per lens across rounds: the whole name, only case and whitespace normalised, minus a trailing round
    marker (`r2`, `-r2`, `_r2`, `re-check`, `lens`) and Markdown emphasis around it. Everything else is the lens's
    identity: 'data-integrity (DI-1)' and 'data-integrity (DI-2)' are different lenses; 'data-integrity DI-1 r2' =
    'Data-integrity DI-1'."""
    # The old loop (join the words, strip `*_\`` from both ends, drop one trailing ` <marker>`, until nothing changes)
    # copied the whole name per pass: minutes for a 64 KB name of 13 K markers. Strip leading emphasis on the left end
    # first, then strip the right end word by word, so each word is scanned at most once (O(N) even when leading
    # emphasis words precede a long digit run).
    unicode_check(name)
    words = name.lower().split()
    lo, hi = 0, len(words)
    while lo < hi:
        words[lo] = words[lo].lstrip('*_`')
        if words[lo]:
            break
        lo += 1
    while lo < hi:
        words[hi - 1] = _strip_word_tail(words[hi - 1], hi - lo >= 2)
        if not words[hi - 1]:
            hi -= 1
            continue
        if hi - lo >= 2 and re.fullmatch(r'r\d+|lens|re-?check', words[hi - 1]):
            hi -= 1
            continue
        return ' '.join(words[lo:hi])
    return 'unnamed'


def names_a_lens(name):
    """A header's name names a lens: it has a letter or digit, is no `<...>` template placeholder and is more than a
    round marker (`r4`, `-r4`, `re-check`). Otherwise two such headers would share one key and the newer read would
    stand for both."""
    key = lens_key(name)
    return bool(re.search(r'[^\W_]', key)) and not re.search(r'<[^<>]*>', name) \
        and not re.fullmatch(r'unnamed|-?r\d+|lens|re-?check', key)


def lens_header(body, narrow=False):
    """(name, sha or None) of a comment's lens header, or None. The header is the first non-blank line, if it opens
    plain and its normalised form is a `lens: <name> ...` line whose name names a lens."""
    unicode_check(body)
    first = next((line for line in (body or '').splitlines() if line.strip()), '')
    if not opens_plain(first):
        return None
    line = norm_line(first, narrow)
    m = LENS_RE.match(line)
    if not m:
        return None
    rest = m.group(1)
    field = FIELD_RE.search(rest)
    name = rest[:field.start()] if field else rest
    if not names_a_lens(name):
        return None
    at = READ_AT_RE.search(line)
    return name, (at.group(1).lower() if at else None)


# A fence as GitHub (GFM) reads one: an opening line is 3+ backticks or tildes after at most 3 spaces, and a backtick
# fence's info string holds no backtick (```` ```x``` ```` is inline code, no fence). Only a line of the same character,
# at least as long, with nothing but blanks after it closes the fence (```` ```js ```` inside an open fence is code). An
# unclosed fence runs to the end of the comment. Issue #303: a line with an info string closed the fence, and a
# backtick line with a backtick after it opened one, so lines GitHub shows as code were read as quotes or plain text,
# and plain lines as code.
FENCE_OPEN_RE = re.compile(r' {0,3}(?:(`{3,})[^`]*|(~{3,}).*)')
FENCE_CLOSE_RE = re.compile(r' {0,3}(`{3,}|~{3,})[ \t]*')


def fence_step(fence, line):
    """(the fence open after this line or None, whether the line belongs to a fence), given the fence open before it."""
    if fence:
        m = FENCE_CLOSE_RE.fullmatch(line)
        return (None if m and m.group(1)[0] == fence[0] and len(m.group(1)) >= len(fence) else fence), True
    m = FENCE_OPEN_RE.fullmatch(line)
    return (m.group(1) or m.group(2), True) if m else (None, False)


def plain_lines(body, blank=False):
    """The comment's lines outside fenced blocks (fence_step), 4-space/tab indented blocks and quotes. blank: every
    other line is an empty one in its place, so the lines keep their places and paragraphs."""
    out, fence = [], None
    for line in (body or '').splitlines():
        fence, fenced = fence_step(fence, line)
        if not fenced and line.strip() and not re.match(r' {4}|\t|[ ]{0,3}>', line):
            out.append(line)
        elif blank:
            out.append('')
    return out


def unquoted_lines(body):
    """The comment's lines except those of a `>` quote (at most 3 leading spaces) outside a fence: a `>` in a fenced or
    indented block is code, and the line stays."""
    out, fence = [], None
    for line in (body or '').splitlines():
        fence, fenced = fence_step(fence, line)
        if not fenced and re.match(r' {0,3}>', line):
            continue
        out.append(line)
    return out


def header_line(line):
    """A normalised line that is a lens header with a hex `read at`. A `<sha>` template line is none."""
    return bool(LENS_RE.match(line) and READ_AT_RE.search(line))


def loose_header(line):
    """A normalised line with a lens field (at its start or after other text) naming any hex sha after it, however
    the read is written (`read at commit X`, `reviewed at: X`, `read_at: X`, a commit URL, `(X)`). The field is
    `lens` and a colon, or an `=`, `—` or `–` (issue #77; never `-`: no_lens_text writes `lens -`). Never a valid read;
    lens_problem flags it."""
    m = re.search(r'\blens\s*[:=—–](.*)', re.sub(r'\bnot\s+a\s+lens\s*:', ' ', line, flags=re.I), re.I)   # opt-out: no field
    return bool(m and HEX_RE.search(m.group(1)))


def marker_line(line):
    """A normalised line that carries the lens marker: it starts with the lens field (`lens:`, also `lens=`, `lens —`,
    `lens –`: FIELD_START_RE), holds a lens field naming a hex sha anywhere (loose_header), or names a read, `read at`
    and a hex sha (READ_AT_RE): what says "a lens" or "read this commit"."""
    return bool(FIELD_START_RE.match(line) or READ_AT_RE.search(line)) or loose_header(line)


def has_marker(body):
    """The comment carries the lens marker (COMMENTS.md, "The lens marker"): one of its lines, in a code block or quote
    too, read either way (clean_inline narrow or not), is a marker_line. Only such a comment is a lens report: one
    that is not exactly one valid read blocks (lens_problem); without the marker, a comment is no lens report however
    much it looks like one (not_lens_reports), unless it holds an open finding (Review.report_problem). Every line lens_problem flags as a header line, a lens field with a
    sha or a first-line `lens:` is a marker line, so every comment with such a problem carries the marker. The text is
    read as written and folded as GitHub renders it (fold_text): `lеns:` with a Cyrillic `е` carries it too (#1005)."""
    body = body or ''
    unicode_check(body)
    return _marked(body) or ((folded := fold_text(body)) != body and _marked(folded))


def _marked(body):
    """has_marker on the text as written."""
    lines = body.splitlines()
    return any(marker_line(norm_line(line, narrow)) for narrow in (False, True) for line in lines)


def no_lens_text(text, keep_markdown=False):
    """Text that can never count as a lens read, name a lens or look like a lens report (lens_problem), for anything
    the queue quotes into a comment (gh errors): no `read at`, no lens field (`lens:`, `lens=`, `lens —`, `lens –`),
    no `safe to merge`. keep_markdown: the
    queue's own advice (a command in backticks, a `<sha>` placeholder) stays as written when, read without its markdown
    either way (clean_inline narrow or not), it holds none of these; otherwise it is cleaned like any other text. A
    REPOST in the text (a held reason) is posted as REPOST_PLAIN, as written, when the whole stays free of them. The
    text is folded first, as the reader folds it (settled): `lens：` and `lеns:` are lens fields there too (issues #989,
    #1005)."""
    text = settled(text)
    if REPOST in text:
        out = REPOST_PLAIN.join(no_lens_text(part, keep_markdown) for part in text.split(REPOST))
        if _lens_free(out):
            return out
    if keep_markdown and _lens_free(text):   # the reader cleans the text as written once, either way
        return text
    plain = clean_inline(text)
    # Cleaned text is cleaned AGAIN by the reader, and nested markup (`lens<<a>b>=`, `lens[[](z)](w)=`) left by one
    # pass would turn into a field on the second (issue #303). So the `<` `>` `[` `]` one pass left become blanks: with
    # none of them, another pass (either way) changes nothing.
    return _no_lens_forms(re.sub(r'[<>\[\]]', ' ', plain))


def settled(text):
    """The text folded (fold_text) until folding changes it no more, so the reader, folding it again, reads it as
    written. Folding once can leave work for a second pass (`&amp;#108;` is `&#108;`, then `l`): after 4 passes, `&`
    and `\\` become blanks, so nothing is decoded again, and the rest settles in at most 3 more."""
    for i in range(8):
        folded = fold_text(text)
        if folded == text:
            break
        text = folded if i < 3 else re.sub(r'[&\\]', ' ', folded)
    return text


def _lens_free(text):
    """No lens form no_lens_text names in the text read without its markdown either way (clean_inline narrow or not)."""
    return all(_no_lens_forms(clean_inline(text, narrow)) == clean_inline(text, narrow) for narrow in (False, True))


def _no_lens_forms(text):
    """The text with every lens form no_lens_text names rewritten."""
    out = re.sub(r'\bread([\s-]*)at\b', r'read\1@', text, flags=re.I)
    out = re.sub(r'\bsafe(\s+)to(\s+)merge\b', r'safe\1to\2land', out, flags=re.I)
    return re.sub(r'\blens(\s*)[:=—–]', r'lens\1-', out, flags=re.I)   # every field form loose_header reads


def check_state(c):
    """'ok', 'running' or the failing result's name, for one statusCheckRollup item: a CheckRun (status/conclusion) or a
    commit StatusContext (state). Only an unfinished check is running: TIMED_OUT, CANCELLED, STARTUP_FAILURE,
    ACTION_REQUIRED, STALE... are failing, never 'running'."""
    if c.get('__typename') == 'StatusContext' or 'conclusion' not in c:
        st = (c.get('state') or '').upper()
        return 'running' if st in ('', 'PENDING', 'EXPECTED') else 'ok' if st == 'SUCCESS' else st
    concl = (c.get('conclusion') or '').upper()
    return 'running' if not concl else 'ok' if concl in OK_CONCLUSIONS else concl


def latest_checks(rollup):
    """The newest item per check (workflow + name, or status context). The rollup lists every run of a check on the
    head: a run cancelled because a newer one replaced it stays in it, and must not outvote that newer run. An item that
    has not started yet counts as the newest."""
    newest = {}
    for c in rollup or []:
        key = (c.get('__typename'), c.get('workflowName') or '', c.get('name') or c.get('context') or '')
        when = c.get('startedAt') or '9999'
        if key not in newest or when >= newest[key][0]:
            newest[key] = (when, c)
    return [c for _, c in newest.values()]


class Review:
    """The rules that read a PR's comments, with the project's bot logins and override comment (config.py)."""

    def __init__(self, bot_logins, override_prefix, override_association, lens_associations, log=print):
        self.bots = tuple(b.lower() for b in bot_logins)
        self.override_re = re.compile(re.escape(override_prefix) + r' ([0-9a-f]{40}):')
        self.override_association = override_association
        self.lens_associations = tuple(lens_associations)
        self.log, self.logged = log, set()

    def is_bot(self, post):
        """A configured bot login, a login ending in `[bot]` (GitHub's REST API), or an author whose type is Bot
        (`is_bot` true, or GraphQL's `__typename` Bot). `gh pr view --json comments,reviews` gives only the login, and
        without the `[bot]` suffix, so for comments only bot_logins (and the author associations) keep bots out; a
        review gets its author type from REVIEW_FLAGS (review_post)."""
        author = post.get('author') or {}
        login = (author.get('login') or '').lower()
        return login in self.bots or login.endswith('[bot]') or author.get('is_bot') is True \
            or author.get('__typename') == 'Bot'

    def counts(self, post):
        """The comment or review takes part in the review at all: GitHub records its author with one of the configured
        lens associations. Everyone else's posts are ignored entirely: a stranger's lens-looking comment neither
        vouches for a head nor blocks one. Hidden (minimized) posts of these authors still take part, as lenses that
        read nothing (lens_entries): hiding old rounds is routine, and must not make a reviewed PR look unreviewed."""
        return post.get('authorAssociation') in self.lens_associations

    @staticmethod
    def hidden(post):
        """Hidden (minimized). A review's isMinimized comes from REVIEW_FLAGS (lens_posts), never from gh pr view."""
        return post.get('isMinimized') is True

    def override_sha(self, post):
        """The sha a valid override comment vouches for, else None. Text proves nothing, so only what GitHub itself
        records counts: written by an account with the configured author association, never edited since
        (includesCreatedEdit false) and not hidden. A missing includesCreatedEdit counts as not valid."""
        if post.get('authorAssociation') != self.override_association or post.get('includesCreatedEdit') is not False \
                or self.hidden(post):
            return None
        m = self.override_re.match(post.get('body') or '')
        return m.group(1) if m else None

    def report_problem(self, post):
        """(why, kind) for a comment that looks like a lens report but is not one valid read (looks_problem); (None,
        None) for a valid read or a comment that does not look like a report. The one rule of issue #865: it blocks,
        as a NO_HEADER entry with why as its reason, when it carries the lens marker (has_marker: kind BROKEN), or when
        it does not but holds an open finding, a blocker or major line that is not none or a NOT SAFE verdict as
        review_judge.read_findings reads them (kind HELD: a real report with a broken header must not pass because an
        older read of that lens is clean). Without the marker and with no open finding it is no lens report (kind
        NOT_LENS): named, never blocking. A comment that is a report only once folded as GitHub renders it
        (lookalike_problem) blocks as BROKEN: never a read, never silent (issue #1005)."""
        problem = self.looks_problem(post)
        body = post.get('body') or ''
        if not problem:
            lookalike = self.lookalike_problem(body)
            return (lookalike, BROKEN) if lookalike else (None, None)
        if has_marker(body):
            return problem, BROKEN
        import review_judge   # noqa: PLC0415 - review_judge imports this module
        found = review_judge.findings(body, unmarked=True)   # no header: the title line and NOT SAFE prose count
        if found:
            return (f'{NO_MARKER}, but it holds an open {found[0][0]}: {REPOST}, and {HELD_WAY_OUT}; it looks like one: '
                    f'{problem}'), HELD
        return f'{NO_MARKER}; it looks like one: {problem}', NOT_LENS

    def lens_problem(self, post):
        """Why a comment that looks like a lens report blocks (report_problem kind BROKEN or HELD), or None: it is one
        valid read, it does not look like a report, or it is no lens report (not_lens_report)."""
        why, kind = self.report_problem(post)
        return why if kind in (BROKEN, HELD) else None

    def not_lens_report(self, post):
        """Why a comment that looks like a lens report is none (no lens marker and no open finding: report_problem
        kind NOT_LENS), for the summary; None when it is a lens report (valid or not), blocks, or does not look like
        one."""
        why, kind = self.report_problem(post)
        return why if kind == NOT_LENS else None

    def looks_problem(self, post):
        """Why a comment that looks like a lens report is not one valid lens read (None: it is one, or it does not look
        like a lens report), with or without the lens marker. An override comment never counts. Every line is read
        normalised, in code blocks and quotes too. Two or more header lines, a first-line header that names no lens, or
        a header line that is not the first plain line: flagged, and `not a lens:` cannot clear it (the text holds
        EMBEDDED). Read both ways (clean_inline narrow or not): flagged when either way flags it, or when the two read
        different headers."""
        body = post.get('body') or ''
        unicode_check(body)
        if self.override_re.match(body):
            return None
        problem = self.read_problem(body) or self.read_problem(body, narrow=True)
        if problem is None and lens_header(body) != lens_header(body, narrow=True):
            first = next((line for line in body.splitlines() if line.strip()), '')
            return (f'its first line reads as a different lens header, or as one and as none, depending on how its HTML '
                    f'tags and links are read; starts with {py_repr(first.strip()[:60])}')
        return problem

    def lookalike_problem(self, body):
        """Why a comment that, as written, is one valid read or no report at all, is a report only once folded as
        GitHub renders it (fold_text), or None (issue #1005). It is one when the folded text has a first-line header
        and the text as written has none, or none of the same sha (a zero-width space in `lens`, `lеns:` with a
        Cyrillic `е`, `&#108;ens:`), or when the folded text carries the lens marker and looks_problem flags it (a hidden second
        header). The folded text is read for this only: never for a read or a round."""
        folded = fold_text(body)
        if folded == body or self.override_re.match(body):
            return None
        heads = [(lens_header(body, narrow), lens_header(folded, narrow)) for narrow in (False, True)]
        if all((raw is None) == (read is None) and (raw is None or raw[1] == read[1]) for raw, read in heads) \
                and not (_marked(folded) and self.looks_problem({'body': folded})):
            return None
        first = next((line for line in body.splitlines() if line.strip()), '')
        return f'{LOOKALIKE}, starts with {py_repr(first.strip()[:60])}'

    def read_problem(self, body, narrow=False):
        """lens_problem's rules with one way of reading tags and links (clean_inline)."""
        def norm(line):
            return norm_line(line, narrow)
        lines = body.splitlines()
        first = next((line for line in lines if line.strip()), '')
        normed, start = [norm(line) for line in lines], f'starts with {py_repr(first.strip()[:60])}'
        at = next((i for i, line in enumerate(lines) if line.strip()), 0)
        # a header line, or (after the first line) a line starting with a lens field in a form FIELD_START_RE reads and
        # a sha in any form (a second lens's loosely written read behind a valid header). Only at the line start:
        # `lens:` in mid-line is often a mention.
        headers = sum(header_line(line)
                      or (i > at and bool((m := FIELD_START_RE.match(line)) and HEX_RE.search(m.group(1))))
                      for i, line in enumerate(normed))
        if headers > 1:
            return f'{EMBEDDED} {headers} times (post one comment per lens), {start}'
        if lens_header(body, narrow):
            return None
        if opens_plain(first) and LENS_RE.match(norm(first)):
            return f'its first-line header names no lens (a placeholder, a round or nothing), {start}'
        if headers:
            return f'{EMBEDDED} that is not its first plain line (a later line, a code block, quote or table), {start}'
        if any(loose_header(line) for line in normed):
            return f'{EMBEDDED} (a lens line with a sha not written `read at: <sha>`), {start}'
        if opens_plain(first) and NOT_A_LENS_RE.match(norm(first)):
            if any(READ_AT_RE.search(norm(line)) for line in unquoted_lines(body)):
                return f'{OPT_OUT_READ}, {start}'
            return None
        plain = plain_lines(body)
        if sum(bool(FIELD_LINE_RE.match(norm(line))) for line in plain) >= 2:   # fields of a headerless report
            return start
        if any(READ_AT_RE.search(line) for line in normed) or any(LOOKS_RE.search(norm(line)) for line in plain) \
                or any(looks_heading(line) for line in plain[:TOP_LINES]):
            return start
        import review_judge   # noqa: PLC0415 - review_judge imports this module
        if review_judge.reads_safe_to_merge(body, narrow):   # `safe to merge` hard-wrapped in one paragraph (#888)
            return start
        return None

    @staticmethod
    def review_post(review, flags):
        """A review with the flags the caller read for it (REVIEW_FLAGS), never the ones gh pr view printed: gh does not
        fetch includesCreatedEdit or isMinimized for reviews and prints its defaults (false). No flags read for it: not
        unedited (includesCreatedEdit None, FLAGS_UNREAD), so it reads nothing and is no override."""
        own = flags.get(review.get('id')) if isinstance(flags, dict) and isinstance(review.get('id'), str) else None
        post = {**review, 'includesCreatedEdit': None, 'isMinimized': None, UNREAD: True}
        if isinstance(own, dict) and isinstance(own.get('includesCreatedEdit'), bool) \
                and isinstance(own.get('isMinimized'), bool):
            post.update(includesCreatedEdit=own['includesCreatedEdit'], isMinimized=own['isMinimized'])
            del post[UNREAD]
            if isinstance(own.get('url'), str) and own['url']:
                post['url'] = own['url']
            author = own.get('author') if isinstance(own.get('author'), dict) else {}
            if author.get('__typename'):   # GitHub's own author type: a Bot is a bot whatever its login
                post['author'] = {**(review.get('author') or {}), '__typename': author['__typename']}
        return post

    def lens_posts(self, pr):
        """[(when, index, post)] of the PR's comments, reviews and inline review comments (REVIEW_COMMENTS), bots
        skipped, in chronological (when, index) order (ties break by list index: comments, then reviews, then inline
        comments). Reviews carry the flags read for them (review_post). Every rule reads all three alike: an inline
        comment can be a lens read, a lens that read nothing, or an override, and resolving its thread changes nothing
        (a resolved thread is not a hidden comment)."""
        flags = pr.get(REVIEW_FLAGS)
        posts = [(c.get('createdAt') or '', c) for c in pr.get('comments') or []]
        posts += [(r.get('submittedAt') or '', self.review_post(r, flags)) for r in pr.get('reviews') or []]
        posts += [(c.get('createdAt') or '', c) for c in pr.get(REVIEW_COMMENTS) or []]
        return sorted(((when, i, post) for i, (when, post) in enumerate(posts) if not self.is_bot(post)),
                      key=lambda p: (p[0], p[1]))

    def lens_entries(self, pr):
        """{lens key: ((when, index), sha or None, why or None)}: lens_scan's entries without their posts."""
        return {k: v[:3] for k, v in self.lens_scan(pr)[0].items()}

    def lens_scan(self, pr):
        """(entries, history). entries: {lens key: ((when, index), sha or None, why or None, post)}: each lens's NEWEST
        header, from the posts that count (counts). A comment that blocks (lens_problem: a lens report, one with the
        lens marker, that is not one valid read, or one without the marker that holds an open finding) is an entry of
        its own, keyed by the comment, with no sha: a correct new post of that lens does not replace it, and hiding it
        does not clear it. It reads nothing until it is deleted, its first line is edited to `not a lens: ...` with no
        lens header line left in it, or a newer override covers it (NO_HEADER_WAY_OUT). A
        lens comment edited after posting (includesCreatedEdit not false: GitHub records that it changed, not what) or
        hidden (minimized) reads nothing until that lens posts a new comment; so does a review whose flags were not read
        (FLAGS_UNREAD). A lens-looking post that does not count is logged (log only, never a comment), so a wrong
        lens_author_associations shows in the run. review_judge.judge_rounds reads the newest report's findings from the
        entry's post. history: [(lens name, sha or None)] of EVERY counted post with a valid lens header, in
        chronological (when, index) order, older rounds and edited or hidden ones too (review_judge.judge_rounds counts
        the rounds by it: hiding an old round must not lower the count). A comment that looks like a report but carries
        no lens marker is no entry and no history (not_lens_reports), unless it holds an open finding: then it is such
        an entry (report_problem)."""
        return self.scan_posts(pr)[:2]

    def not_lens_reports(self, pr):
        """[(where, why)] of the counted posts that look like a lens report but carry no lens marker and hold no open
        finding (report_problem), in chronological (when, index) order: no lens report, so neither a read nor a block;
        the head check names each in its summary."""
        return self.scan_posts(pr)[2]

    def unmarked_held(self, pr):
        """[(where, why)] of the counted posts without the lens marker that block because they hold an open finding
        (report_problem), in chronological (when, index) order: each is also a NO_HEADER entry of lens_scan. The head
        check puts the fix (REPOST) first in its reason when there is one."""
        return self.scan_posts(pr)[3]

    def round_history(self, pr):
        """lens_scan's history with each post's body: [(lens name, sha or None, body or None)], body None when the post
        reads nothing (edited, hidden, flags unread): its findings cannot be trusted. review_judge.fix_rounds counts the
        fix rounds by it (a read counts when the round before it had a blocker or major)."""
        return self.scan_posts(pr)[4]

    def scan_posts(self, pr):
        """(entries, history, not lens reports, unmarked held, round history): lens_scan, not_lens_reports,
        unmarked_held and round_history in one pass. Each comment that is not a lens report is logged once per
        Review."""
        found, history, notes, held, said = {}, [], [], [], []
        for when, i, post in self.lens_posts(pr):
            where = post.get('url') or f'by {(post.get("author") or {}).get("login") or "?"} at {when or "?"}'
            if not self.counts(post):   # the author first: a stranger's text is only ever read in part, for the log
                head = {**post, 'body': (post.get('body') or '')[:STRANGER_SCAN]}
                if where in self.logged:
                    continue
                try:
                    what = 'a lens-looking post' if self.looks_problem(head) or lens_header(head['body']) else None
                except UnicodeDrift as e:   # only logged: a post that does not count never reads or blocks
                    what = f'a post this Python reads otherwise ({", ".join(e.code_points)})'
                if what:
                    self.logged.add(where)
                    association = post.get('authorAssociation')
                    self.log(f'ignored {what} {where}: '
                             f'{"author association " + association if association else "no author association"} '
                             f'is not one of lens_author_associations ({", ".join(self.lens_associations)})')
                continue
            problem, kind = self.report_problem(post)
            if kind == NOT_LENS:
                notes.append((where, problem))
                if ('not', where) not in self.logged:
                    self.logged.add(('not', where))
                    self.log(f'{NOT_LENS} ({where}): {problem}')
                continue
            if kind == HELD:
                held.append((where, problem))
            header = None if problem else lens_header(post.get('body') or '')
            if problem:
                hidden = ', hidden' if self.hidden(post) else ''
                found[f'{NO_HEADER} ({where}, {problem}{hidden})'] = ((when, i), None, None, post)
                continue
            if not header:
                continue
            history.append(header)
            key = lens_key(header[0])
            why = FLAGS_UNREAD if post.get(UNREAD) else HIDDEN if self.hidden(post) \
                else EDITED if post.get('includesCreatedEdit') is not False else None
            said.append((*header, None if why else post.get('body') or ''))
            if key not in found or (when, i) >= found[key][0]:
                found[key] = ((when, i), None, why, post) if why else ((when, i), header[1], None, post)
        return found, history, notes, held, said

    def lens_reads(self, pr):
        """{lens key: (sha, gap, override)}: what each lens of lens_entries counts as reading, the one rule reviewed_head
        and the head-check action (../head-check) both use. sha: the full 40-hex sha it read, or the newest override's
        sha when that override is newer than the lens's newest read (override is then that sha too); None when it reads
        nothing, and gap then says why (edited, hidden, a short sha, no sha). Empty: no lens comments."""
        found = self.lens_entries(pr)
        overrides = [((when, i), sha) for when, i, post in self.lens_posts(pr) for sha in [self.override_sha(post)]
                     if sha]
        newest = max(overrides) if overrides else None
        reads = {}
        for k, (at, sha, why) in found.items():
            if newest and at < newest[0]:
                reads[k] = (newest[1], None, newest[1])
            elif FULL_SHA.fullmatch(sha or ''):
                reads[k] = (sha, None, None)
            else:
                reads[k] = (None, why or (f'{sha[:12]}: {SHORT}' if sha else 'no sha: no single commit of this PR'), None)
        return reads

    def reviewed_head(self, pr):
        """(reviewed, sha, why). Not reviewed (no lens comments): (False, None, ...). Reviewed: the one full 40-hex sha
        every lens's newest read names. A shorter read names nothing: the queue can only match a prefix against the
        commits GitHub lists now, and after a force-push a new commit can be made to share the prefix of the dropped
        one that was read. A full sha need not be a commit of the PR now (a rebase or force-push drops the read
        commit; GitHub keeps it, and the queue compares content). An override covers each lens whose newest read is
        older than it (lens_reads). Lenses that name different commits, a short sha or none: sha None."""
        reads = self.lens_reads(pr)
        if not reads:
            return False, None, 'no lens comments'
        shas = {sha for sha, _, _ in reads.values()}
        if len(shas) == 1 and None not in shas:
            return True, shas.pop(), 'every lens read it'
        listed = ', '.join(f'{k} {sha[:12] if sha else "(" + gap + ")"}' for k, (sha, gap, _) in sorted(reads.items()))
        return True, None, f'the lenses did not all read one head: {listed}'
