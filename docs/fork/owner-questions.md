# Owner questions and decision briefs

Fork only. How an agent asks the owner for a decision, so the owner can trust the advice and answer fast. Where
questions go (the issue, the label, the answer comment) is the owner-question rule in the
[owner-questions action](../../fork-ci/actions/owner-questions/README.md); this page is what a question says.

## Owner question

Ask a direct question ending in a question mark. Use one issue per question, titled `Owner question: <the question>?`. The body has these parts, in this order, each a line
that starts with its label and a colon (bold or a heading is fine):

- **Recommendation:** the option you would pick, and how sure you are (sure, fairly sure, a guess). It comes first,
  before the options.
- Context, if the owner needs it: a few lines, each fact with its evidence (a `file:line`, a run link, a command's
  output) or marked as an estimate.
- **Options:** a list of two or more options. Each names its cost: usage, time, risk, size of the change, or what it
  gives up.
- **If no answer:** what happens when the owner never answers, and from when (the default, or that the work waits).
- **Not checked:** what you did not check, and what would change the recommendation.
- **Quick yes:** optional. Write `yes` only for a choice that can be undone and is not about money, keys, access, design
  or anything public. The question then goes in the **Quick yes** group of Waiting on you, where one press can accept
  several recommendations after showing each answer. Without this line it is in **Needs your thought**.

Write the recommendation's first line so that it can stand alone as the answer, as it is posted without its
"(sure)". Write **If no answer** so that it reads on after "Until then".

### Keeping the waiting list current

- For a reversible technical choice, the orchestrator decides and writes the choice on the work issue. Leave the
  owner label off. If already listed, mark the issue as a `Reversible technical choice` for triage. Once settled,
  record e.g. `Waiting list: no open question. Orchestrator decision: keep one queue.`
- When the owner answers in chat, immediately record the actual answer on the issue, e.g.
  `Owner decision (in chat): yes, use the smaller plan.` The issue event runs the label action.
- When the owner defers, include the event that will bring it back, e.g.
  `Owner decision: parked until #42 ships.` The orchestrator restores the label at that event. A pause grants no
  permission to build. A bare “later” needs clarification and stays visible. The answer box warns before
  posting a comment that will leave a question on the list.
- After verifying that no question remains on a roadmap or duplicate, write `Waiting list: no open question.`
  A missing question mark, a checked box, or the word “approved” alone only calls for a check.
- Restore the label to ask again. Reopen a closed issue first. The daily
  [gardener](../../fork-kit/gardener/README.md) can flag changed premises and old machine prompts for review.

<!-- example -->

```markdown
**Recommendation:** option 1 (fairly sure).

The nightly job takes 40 minutes (`<run link>`); about half of it is the cold build (estimate, from two runs).

**Options:**

1. Cache the build between nightly runs. Cost: one small PR and about 2 GB of cache space.
2. Leave it as it is. Cost: 20 minutes of runner time every night.

**If no answer:** option 2 (nothing changes).

**Not checked:** whether the cache survives a toolchain update.
```

### The template check

The owner-questions action checks each waiting question against this template and names the parts it lacks in the
job summary (a Template column), the log (`template: owner/repo#N lacks ...`) and the `incomplete` output. It only
reports: it never fails the step, never labels or comments for it, and an answered question is not checked. Input
`template: off` turns it off. The parts it names:

| Part                   | Lacking when                                                                  |
| ---------------------- | ----------------------------------------------------------------------------- |
| `recommendation`       | no `Recommendation:` line with text after it (on its line or below)           |
| `recommendation first` | the `Options:` part comes before the `Recommendation:` line                   |
| `options`              | fewer than two list items under `Options:` (sub-items belong to their option) |
| `option costs`         | an option whose text (sub-items too) does not say `cost` or `costs`           |
| `if no answer`         | no `If no answer:` part with text                                             |
| `not checked`          | no `Not checked:` part with text                                              |
| `quick yes`            | a `Quick yes:` line that says neither yes nor no (leaving it out is fine)     |

Text in a code block (fenced, or indented 4 spaces or a tab) is not read, so a quoted template does not count. An
option holds the lines below it up to the next option; the list ends at a blank line followed by text that is not
indented under an option, so a paragraph after the list gives no option its cost. A heading that is no part ends the
part before it. The cases are in [`template-cases.json`](../../fork-ci/actions/owner-questions/template-cases.json). Whether a fact
carries its evidence is not checked by code.

## Decision brief

For a big decision (architecture, money, an irreversible step), the owner question links a decision brief: an issue
comment or a doc with these parts.

- **Decision:** what is decided, in one sentence, and when it is needed.
- **Recommendation:** the pick and how sure you are.
- **Options:** each with its cost, its risk and how it is undone (or that it cannot be).
- **Evidence:** each claim of fact with its `file:line`, run link or command output; anything without one is marked
  as an estimate.
- **Not checked:** what you did not check and what would change the pick.
- **Second opinion:** the pick of an agent that saw the evidence but not your recommendation, and every point where
  it disagrees. A disagreement is shown, never dropped.
- **If no answer:** what happens when the owner never answers.
