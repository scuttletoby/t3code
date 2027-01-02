# `projectOverride.piFolderLimit`

Default: not set, which leaves the machine as upstream's. Decided in [#3229](https://github.com/scuttletoby/t3code/issues/3229).

A project's own [`server.piFolderLimit`](server.piFolderLimit.md). It replaces the server's value for
that project, stricter or looser. When another project has one of its folders, the strictest of them counts. Not set: the project uses the server's. A project save that leaves
this key out (an older client) keeps the stored value; only `null` for the key clears it. A wrong value
stops Pi in every project.
