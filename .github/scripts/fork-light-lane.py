#!/usr/bin/env python3
"""Is a pull request on the owner's light lane (owner 12-18)? Prints light=true or light=false, also to GITHUB_OUTPUT.

The owner's own pull requests block only on build and typecheck, the tests of the changed code and the secret scan;
the repository is public, so that lane is the owner's only. A pull request is light when both
- its author is trusted (author_id), and
- whoever pushed its head commit is trusted: on a synchronize event the event's sender (the pusher); on any other
  event (opened, reopened, edited, labeled) and on a head run, the newest push of that commit to the pull request's
  branch in the repository activity list (the sender of those events is whoever opened, edited or labeled), which
  fork-light-lane.sh, its entry point, looks up and passes as --pusher-id (fork scripts reach GitHub only from shell
  behind fork-gh-guard.sh).
Trusted: the repository owner's account (owner_id), or one of the owner's App bots in bot_ids of
.github/fork-light-lane.json, read from a commit the pull request cannot change (--config-ref: the base commit, or
the base branch's copy that pull_request_target checks out). Accounts are matched by their numeric ids, which no
one else can take (a login can be renamed and re-registered).

Never fails: anything it cannot read means not light, so the run checks everything. A config it cannot read (missing
at that commit, as on the pull request that adds it, or broken) trusts no bot, only the owner: the owner is always
trusted, and fork-checks.yml's check job skips the owner's own push by its if: alone, so the owner's own push must be
light here too (else fork_ci_result would require a check that never ran).
Run through fork-light-lane.sh by fork-tests.yml (the changes job: the pull request run, and the resolve step of a
head run) and fork-checks.yml (the check job, on events other than the owner's own push). Test:
fork-contracts.test.py (light-owner).

Usage: fork-light-lane.sh --config-ref REF --repo OWNER/NAME --owner-id ID --author-id ID --action ACTION
       --sender-id ID --head-sha SHA --branch NAME   (it adds --pusher-id ID, empty when not found)
       With --ask the script only prints ask when its decision needs the pusher, and writes no output.
"""
import argparse
import json
import os
import re
import subprocess
import sys

CONFIG = '.github/fork-light-lane.json'
# Events whose sender pushed the head commit (GitHub's pull_request synchronize): no lookup needed.
SENDER_PUSHED = {'synchronize'}


def bot_ids(config_ref):
    """The bot ids of the config at config_ref, or None when it cannot be read or is not a list of positive ids."""
    try:
        text = subprocess.run(['git', 'show', f'{config_ref}:{CONFIG}'], capture_output=True, text=True,
                              check=True, timeout=60).stdout
        ids = json.loads(text)['bot_ids']
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError) as e:
        print(f'::warning::fork-light-lane: cannot read {CONFIG} at {config_ref} ({e}): no bot is trusted', file=sys.stderr)
        return None
    if not isinstance(ids, list) or not all(type(i) is int and i > 0 for i in ids):
        print(f'::warning::fork-light-lane: {CONFIG} bot_ids is not a list of account ids: no bot is trusted', file=sys.stderr)
        return None
    return set(ids)


def decide(owner_id, bots, author_id, action, sender_id, pusher):
    """(light, why). pusher: a function returning the head commit's pusher id (or None), called only when needed."""
    trusted = {owner_id, *(bots or ())}
    if author_id not in trusted:
        unread = ' (the bot list could not be read)' if bots is None else ''
        return False, f'author {author_id} is not the owner or an owner bot{unread}'
    who = sender_id if action in SENDER_PUSHED else pusher()
    if who is None:
        return False, "the head commit's push was not found"
    if who not in trusted:
        unread = ' (the bot list could not be read)' if bots is None else ''
        return False, f'the head commit was pushed by {who}, not the owner or an owner bot{unread}'
    return True, 'the owner or an owner bot wrote and pushed it'


def as_id(value):
    return int(value) if re.fullmatch(r'[1-9][0-9]*', value or '') else None


def main(argv):
    p = argparse.ArgumentParser()
    for name in ('config-ref', 'repo', 'owner-id', 'author-id', 'action', 'sender-id', 'head-sha', 'branch',
                 'pusher-id'):
        p.add_argument(f'--{name}', default='')
    p.add_argument('--ask', action='store_true')
    a = p.parse_args(argv)
    asked = []

    def pusher():
        asked.append(True)
        return as_id(a.pusher_id)
    owner_id = as_id(a.owner_id)
    sha_ok = re.fullmatch(r'[0-9a-f]{40}', a.head_sha or '') is not None
    if owner_id is None or not a.config_ref or not a.repo or not sha_ok or not a.branch:
        light, why = False, 'an input is missing'
    else:
        light, why = decide(owner_id, bot_ids(a.config_ref), as_id(a.author_id), a.action, as_id(a.sender_id),
                            pusher)
    if a.ask:
        # fork-light-lane.sh's question: does the decision need the head commit's pusher? Prints ask if so.
        if asked:
            print('ask')
        return 0
    line = f'light={"true" if light else "false"}'
    print(f'{line} ({why})')
    if os.environ.get('GITHUB_OUTPUT'):
        with open(os.environ['GITHUB_OUTPUT'], 'a', encoding='utf-8') as f:
            f.write(line + '\n')
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
