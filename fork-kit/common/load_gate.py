"""Load-gate rule for briefs, shared by rule-guard (agent-guards) and the slot filler (#2387).

Work is gated only on the machine's capacity check (`t3-capacity`, heavy's slice): a brief that tells its agent to
wait for, or start only on, a load condition of its own (the load average, an idle machine, an amount of free
memory) adds a second gate that disagrees with the first, so it is refused where briefs enter: delegate_task and the
other start tools (rule-guard) and every slot-filler item (its item check, which `slot-filler add` runs too).

A condition word (only, unless, until, when, if, while, once, wait for, as long as) followed in the same clause by a
load term is a gate. A load term alone is not ("the memory pressure reader", "page load"): a brief may be about such
code. Quoted text is not judged (a code span or a fenced block), so a brief can still name a phrase it is about.
"""
import re

RULE = 'Gate work only on the capacity check, never on a load condition of your own'
_COND = r'(?:only|unless|until|till|once|when(?:ever)?|if|while|as long as|wait(?:s|ing)?(?:\s+(?:for|until|till))?)'
_GAP = r'[^.;:!?\n]{0,40}?'     # the rest of the clause between the condition and the term
_CMP = (r'(?:below|under|above|over|beneath|less than|more than|lower than|higher than|at least|at most|low|high|'
        r'<=?|>=?)')
_MACHINE = r'(?:the\s+)?(?:machine|host|system|computer|box|fleet|cpu|cores?)(?:\'s)?'
_SIZE = r'\d+(?:[.,]\d+)?\s*(?:[kmgt]i?b|[mg])\s+'
_FREE = r'(?:is\s+|are\s+)?(?:free|available|spare)\b'
_DISK = r'(?:disk(?: space)?|storage|space)\b'
_DISK_AMOUNT = re.compile(
    rf'\b(?:{_SIZE}{_FREE} (?:on (?:the )?)?{_DISK}|{_DISK} (?:has |is |with )?(?:{_CMP} )?{_SIZE}{_FREE})', re.I)
_TERMS = (
    rf'load\s*averages?|loadavg|/proc/(?:loadavg|pressure|meminfo)|memavailable',
    rf'(?:(?:system|cpu|machine|host)(?:\'s)?\s+)?load\s+(?:is\s+|gets\s+|goes\s+|drops\s+|falls\s+|stays\s+)?{_CMP}',
    rf'{_MACHINE}\s+(?:is|are|gets?|becomes?|goes|to\s+be|to\s+get|to\s+go|to\s+become)\s+'
    r'(?:idle|quiet|calm|free|not\s+busy|less\s+busy|unloaded|busy|loaded|under\s+load)',
    rf'(?:free|available|spare|unused)\s+(?:memory|ram|cpus?|cores?){_GAP}{_CMP}',
    rf'(?:memory|ram|cpu|io)\s+(?:pressure|usage|use)\s+(?:is\s+)?{_CMP}',
    rf'(?:memory|ram)\s+(?:is\s+|gets\s+|runs\s+)?(?:low|tight|short|scarce)',
    rf'{_SIZE}(?:of\s+)?(?:ram\s+|memory\s+)?{_FREE}',
)
GATE = re.compile(rf'\b{_COND}\b{_GAP}(?:\b|(?=/))(?:{"|".join(_TERMS)})', re.I)
QUOTED = re.compile(r'```.*?(?:```|$)|`[^`\n]*`', re.S)


def found(text):
    """The first load condition in `text` (its words, spaces folded), or None. Code spans and fences are skipped."""
    if not isinstance(text, str):
        return None
    text = ' '.join(QUOTED.sub(' ', text).split())
    # Mask just the disk reading so a memory gate in the same clause still matches at its original distance.
    m = GATE.search(_DISK_AMOUNT.sub(lambda match: ' ' * len(match[0]), text))
    return text[m.start():m.end()] if m else None


def refusal(what, phrase):
    """The one-paragraph refusal; its first sentence is the rule."""
    return (f'{RULE}. Refused: {what} gates its work on "{phrase}". The machine\'s capacity rule is the one gate: '
            'run a build or test run through `heavy`, which waits for room itself (a server or agent outside heavy: '
            '`t3-capacity <MB> && <command>`; on NOT OK do lighter work and check again on the next wake). Take the '
            'condition out of the brief and start '
            'it again; a brief that only describes code which reads the load quotes that phrase in a code span.')
