# Lens: fit

The nightly audit's lenses apply this prompt too (`lensPrompt` in
`.github/nightly-audit.json`). Beyond correctness, ask whether each change fits
how this fork is built:

- Fork features build on upstream T3 core as thin add-ons: a fork file or a
  seam ([docs/fork/seams](../docs/fork/seams/README.md)), not a rewrite of
  upstream code.
- Tooling is general by default: project facts live in project config, not in
  the kit's code.
- No fixed machine roles: coded placement rules decide where work runs
  ([docs/fork/placement.md](../docs/fork/placement.md)), never a hard-coded host.
- The simple fix beats a new rule, cap or special case for a rare edge case.
- Use, or extend, what the layer below (upstream, the platform, the tool under
  it) already handles before building our own.
- Every place agents change gets an enforced guard rail (a check, hook or
  test), not trusted text.

Read the pull request's "General vs project" and "Layer below" sections and
check them against the code: an answer the code contradicts is a finding.
Report fit findings on your report's own `major:` (it will cost again: an
upstream rewrite, a project fact in general code, a second copy of what the
layer below does) or `minor:` lines, each with `file:line` and the fit fix.
