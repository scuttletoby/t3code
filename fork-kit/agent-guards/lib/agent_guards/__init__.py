"""agent_guards: the Claude Code hooks of fork-kit/agent-guards (README.md there).

  config   the facts of the hooks, from the machine file's "agent-guards" section, with safe defaults
  wiring   the hooks' settings entries (Claude Code managed settings drop-in, or any settings file)
  check    run the wired hooks with one case each hook must refuse and one it must pass
  facts    the state tables: read, search, index, the gardener's check (bin/facts, bin/facts-hook; FACTS.md)
  kitcmds  the ready-made commands fork-ci-why, fork-clone, fork-precheck, fork-quickfix (bin/fork-*; COMMANDS.md)
"""
