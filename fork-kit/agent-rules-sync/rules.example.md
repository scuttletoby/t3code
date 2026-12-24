<!-- The one source of rules for every coding agent. Edit here only; agent-rules-sync writes it into each
     provider's global instruction file on every machine. One-line comments like this one are left out. -->

## Root causes only

Fix the root cause, never a short-term workaround. If unsure what the root is, find it first.

## New agent tooling is cross-provider

Anything that guides or guards agents (rules, hooks, guards, skills, settings) reaches every provider from day one.

<!-- only machines=build-server -->

## This machine's capacity

Run builds through `heavy`, which waits for room itself; check free memory before a test server.
<!-- /only -->

<!-- only providers=claude -->

## Claude-only detail

Only for Claude Code, for example a hook it has and the others do not.
<!-- /only -->
