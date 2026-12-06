"""turn_end_guard.owed: does the final reply of a turn name work still owed?

A turn can end with a reply such as "I still need to send this to the reviewer" and nothing that will bring the
agent back to do it. The guard reads the reply and finds such a phrase; guard.judge then blocks the stop once when
nothing live (a ledger line with a wake, a live wait, an arm process) could wake the thread for it.

The phrase list is small on purpose: a false block costs a turn, a miss only costs what the ledger check already
covers. Not read: fenced code, `inline code`, quoted lines (`>`), and an owner block: from a heading at a line's
start such as "Still waiting on you:" (OWNER_HEADINGS, or the project's `ownerHeadings`) over its list (list items,
their indented continuations, blank lines) to the first plain paragraph or next heading (that list is the owner's to
answer, so the owner is its wake; "Waiting on you: none" with text after the colon is only its own line), and
indented code. A question (a sentence ending in "?" that opens with a question word: "Do I still need to rebase
#14?") is never a promise, but the agent's own "Next: I'll merge #12?" is. A phrase does not count when a negation
governs it (shortly before it in its clause, with only small words between: "nothing still to do", "I don't think I
still need to", but not "No CI yet, so I still need to push" or "Once CI is no longer red I still need to"), under
"if"/"whether", when it is reported with its sayer ("Yesterday I said I'll merge it next"; "As planned I'll" is a
promise) or inside double quotes. "owed" counts only as "still owed", "is/are owed" or a line led by "Owed:" with
something after it ("Owed: none" is nothing), and TODO only at the start of a line or list item.
"""
import json, os, re

TAIL = 4 << 20              # the transcript's last bytes read for the reply when the event does not carry it
REPLY_MAX = 64 << 10        # the reply's last characters judged

PHRASES = (
    re.compile(r'\b(?:I|we)(?: still|\'ll still| will still) (?:need|have) to\b', re.I),
    re.compile(r'\bstill (?:need|have) to (?:send|do|finish|merge|push|post|open|write|fix|run|check|review|'
               r'ask|tell|update|file|reply|answer|rebase|land|deliver)\b', re.I),
    re.compile(r'\bstill to[ -]?do\b', re.I),
    re.compile(r'\bnext[,:]? (?:I\'ll|I will|we\'ll|we will)\b', re.I),
    # "I'll merge it next." / "I'll do X next, then Y": `next` ends its clause ("next week" is a date, not owed work)
    re.compile(r'\b(?:I\'ll|I will|we\'ll|we will)\b[^.!?\n]{1,80}?\bnext(?=\s*(?:[.!?:;,)]|$))', re.I | re.M),
    # "still owed", "is owed", "Owed: <something>": not a report ("owed items closed", "he owed me a reply")
    re.compile(r'\b(?:still|is|are) owed\b|^\W*owed\s*:\s*(?!(?:none|nothing|n/?a)\b|[-\u2014.]*\s*$)\S', re.I),
    # upper case only, leading its line or list item: "Removed the TODO" is a report
    re.compile(r'^\s*(?:[-*+]\s+|\d+[.)]\s+)?(?:\[ \]\s*)?TODO\b'),
)
NEGATION = re.compile(r"\b(?:nothing|none|no longer|no more|not|no|never)\b|n't\b", re.I)
NEGATION_WORDS = 5          # a negation counts only this many words before the phrase, in its clause, and only
# with nothing but these between them ("nothing I still need to", "I don't think I still need to", but not "once CI
# is no longer red I still need to")
NEGATION_GLUE = frozenset({'is', 'are', 'was', 'were', 'be', 'that', 'there', 'think', 'believe', 'guess', 'suppose',
                           'expect', 'sure', 'really', 'actually', 'anything', 'something', 'else', 'left', 'more',
                           'much', 'which', 'what', 'i', 'we'})
CONDITION = re.compile(r'\b(?:if|whether|unless)\s+(?:(?:I|we)\s+)?$', re.I)    # "if I still need to": no promise
CLAUSE_END = re.compile(r'[.;:!?,()\u2014]|\s-\s|\b(?:so|but|and|because|then|while)\b', re.I)
# reported only with someone saying it: "Yesterday I said I'll ...", "the reviewer wrote ...", but not "As planned"
REPORTED = re.compile(r'\b(?:I|we|you|he|she|they|it|who|someone|\w+er|\w+or)\s+(?:had\s+|have\s+|already\s+|just\s+|'
                      r'also\s+)?(?:said|wrote|promised|told|mentioned|claimed|planned|meant|thought|noted|asked)\b',
                      re.I)
QUOTES = re.compile(r'["\u201c\u201d]')
# the headings of a list that is the owner's to answer (matched whole, any case, bold, a `#` heading or plain)
OWNER_HEADINGS = ('Still waiting on you', 'Waiting on you', 'Open questions for you')
FENCE = re.compile(r'^\s*(```|~~~)')
# a heading ends an owner block: a `#` heading, a line in bold only (`**Next:**`), or a short plain line, not a list
# item, that ends in a colon ("Next steps:")
HEADING = re.compile(r'^\s*#{1,6}\s|^\s*(?:\*\*|__)[^*_\n]+:?(?:\*\*|__)\s*:?\s*$'
                     r'|^(?![ \t]*(?:[-*+]|\d+[.)])\s)[ \t]{0,3}\S[^\n]{0,78}:\s*$')
INLINE_CODE = re.compile(r'`[^`\n]*`')
LIST_ITEM = re.compile(r'^\s*(?:[-*+]|\d+[.)])\s')
INDENTED_CODE = re.compile(r'^(?: {4}|\t)')
CONTINUATION = re.compile(r'^(?: {2,}|\t)\S')    # a list item's next paragraph, indented under it
# a question: its sentence ends in "?" and opens with a question word ("Do I still need to ...?"); the agent's own
# "Next: I'll merge #12?" or "I still need to merge #12 - ok?" is a promise
SENTENCE_START = re.compile(r'(?:^|[.!?:;]\s+|\s-\s)[\s*_>(\[\]-]*', re.M)
SENTENCE_END = re.compile(r'[.!?](?=[\s*_)"\'\u201d]|$)')
QUESTION_WORD = re.compile(r'(?:do|does|did|should|shall|can|could|will|would|must|may|might|am|is|are|was|were|have|'
                           r'has|had|what|what\'s|why|how|when|where|which|who|whether|any|anything|ok|okay)\b',
                           re.I)


def owner_heading(headings=None):
    """The pattern of an owner block's heading: at a line's start (plain, in bold, as a `#` heading or as a list
    item), and then a colon or the line's end ("Still waiting on you to merge" is no heading, nor is "Merged #12.
    Waiting on you: nothing.", which is a sentence)."""
    words = [' '.join(h.split()).rstrip(':').strip() for h in (OWNER_HEADINGS if headings is None else headings)]
    alts = '|'.join(re.escape(w).replace(r'\ ', r'\s+') for w in words if w)
    if not alts:
        return None
    return re.compile(rf'^\s*(?:#{{1,6}}\s+|[-*+]\s+)?[*_]{{0,3}}(?:{alts})[*_]{{0,3}}\s*(?::|$)', re.I)


def judged_lines(text, headings=None):
    """The reply's lines the phrase check reads: no code, no quotes, no owner block (from its heading over list
    items, their indented continuations and blank lines, to the first other line or a heading), no question."""
    out, fence, owner, code, in_list, blank = [], None, False, False, False, True
    start = owner_heading(headings)
    for line in text.splitlines():
        was_blank, blank = blank, not line.strip()
        if code or (INDENTED_CODE.match(line) and was_blank and not in_list and fence is None and not blank):
            code = blank or bool(INDENTED_CODE.match(line))     # indented code runs on through blank lines
            if code:
                continue
        if LIST_ITEM.match(line):
            in_list = True
        elif not blank and len(line) - len(line.lstrip()) < 2:
            in_list = False                                     # a paragraph or heading ends the list
        m = FENCE.match(line)
        if fence is not None:
            if m and m.group(1) == fence:
                fence = None
            continue
        if m:
            fence = m.group(1)
            continue
        h = start.match(line) if start else None
        if h:
            # "Waiting on you: none" is the whole answer, on its line; a heading alone heads the list below it
            owner = not line[h.end():].strip(' \t*_')
            continue
        if owner:
            if not HEADING.search(line) and (blank or LIST_ITEM.match(line) or CONTINUATION.match(line)):
                continue
            owner = False                       # a heading or the first plain paragraph ends the owner block
        if line.lstrip().startswith('>'):
            continue
        out.append(INLINE_CODE.sub(' ', line))
    return out


def owed_phrase(text, headings=None):
    """The first line of `text` that names work still owed, or None. `headings`: the owner block headings (None:
    OWNER_HEADINGS)."""
    if not isinstance(text, str) or not text.strip():
        return None
    for line in judged_lines(text[-REPLY_MAX:], headings):
        for phrase in PHRASES:
            if any(promised(line, m) for m in phrase.finditer(line)):
                return line.strip()
    return None


def promised(line, m):
    """Whether the phrase matched at `m` is a promise: no negation governs it (one of the last NEGATION_WORDS words
    of its clause before it with only NEGATION_GLUE words after it, or a word inside it), it is not reported ("I
    said I'll ..."), not a condition ("if I still need to"), not inside quotes and not a question."""
    before = line[:m.start()]
    clause = CLAUSE_END.split(before)[-1]
    if NEGATION.search(m.group(0)) or negated(clause.split()[-NEGATION_WORDS:]):
        return False
    return not (REPORTED.search(clause) or CONDITION.search(before) or len(QUOTES.findall(before)) % 2
                or question(line, m))


def negated(words):
    """Whether a negation governs what follows `words`: a negation word with only NEGATION_GLUE words after it."""
    for word in reversed(words):
        if NEGATION.search(word):
            return True
        if word.strip('.,;:!?*_()"\'').lower() not in NEGATION_GLUE:
            return False
    return False


def question(line, m):
    """Whether the phrase at `m` sits in a question: its sentence ends in "?" and opens with a question word."""
    end = SENTENCE_END.search(line, m.end())
    if end is None or end.group(0) != '?':
        return False
    start = [s.end() for s in SENTENCE_START.finditer(line, 0, m.start() + 1) if s.end() <= m.start()]
    return bool(QUESTION_WORD.match(line, start[-1] if start else 0))


def final_reply(event):
    """The text of the turn's final reply: the event's `last_assistant_message` (Claude Code sets it on Stop), else
    the text of the assistant entries after the transcript's last user entry (a prompt, a tool result or a
    blocked stop's reason). '' when there is none or it cannot be read."""
    msg = event.get('last_assistant_message')
    if isinstance(msg, str):
        return msg
    path = event.get('transcript_path')
    if not isinstance(path, str) or not path:
        return ''
    try:
        with open(path, 'rb') as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - TAIL))
            lines = f.read().splitlines()
    except OSError:
        return ''
    parts = []
    for raw in reversed(lines):
        try:
            entry = json.loads(raw)
        except ValueError:
            continue                                # a cut first line, or a line being written
        if not isinstance(entry, dict):
            continue
        kind = entry.get('type')
        if kind == 'user':
            break
        if kind != 'assistant':
            continue                                # system notes, summaries, attachments
        content = (entry.get('message') or {}).get('content') if isinstance(entry.get('message'), dict) else None
        if isinstance(content, str):
            parts.append(content)
        elif isinstance(content, list):
            parts.append('\n'.join(b['text'] for b in content if isinstance(b, dict) and b.get('type') == 'text'
                                   and isinstance(b.get('text'), str)))
    return '\n'.join(reversed([p for p in parts if p]))
