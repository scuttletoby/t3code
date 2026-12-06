# `projectOverride.reviewRulesRepo`

Default: not set, which leaves the machine as upstream's. Decided in [#1731](https://github.com/scuttletoby/t3code/issues/1731).

The GitHub repository, as `owner/name`, that `lens_start`, `lens_report` and `lens_arm` act on when
the project's workspace has no GitHub remote: for example a notes or orchestration folder whose code
lives in another repository. It is a project-only key (there is no server-wide value) and is separate
from `reviewRules`, so setting it keeps the review rules the project already uses. Set it in the
settings file:

```json
"projectSettingsOverrides": { "<project id>": { "reviewRulesRepo": "owner/name" } }
```

- **No remote:** the tools use this repository. The workspace is not read as a checkout of it.
- **A remote naming the same repository** (any case): used as before.
- **A remote naming another repository:** all three tools refuse and name both, until the person
  removes the remote or changes this value. Neither one is picked, so a remote added to the folder
  later (by an agent, say) cannot turn the lenses, reports or auto-merge arming to another repository.
- **Not set:** as before: the remote is used, and without one the tools refuse and say how to set this.

The value follows GitHub's names: an owner of 1 to 39 letters, digits or `-` that does not start with
`-`, and a name of 1 to 100 letters, digits, `.`, `_` or `-` that is not `.` or `..` and does not end
`.git`. A save of a new value that is not one is refused. A hand-edited bad value is kept as written,
the tools refuse for that project and the server log names the project and this key; the project's
review rules are not touched. A renamed or unreachable repository fails each read as GitHub answers
it. The pacing exemption reads issue labels in the same repository (none on a disagreement), and the
armed pull request sweep files a project without a remote under it. A project save that leaves this
key out (an older client) keeps it; `null` clears it. The settings panel shows it in that project only.
