# `projectOverride.folderLimit`

Default: not set, which means anywhere. Decided in [#3229](https://github.com/scuttletoby/t3code/issues/3229).

Whether agents working in this project may use files outside it: `"anywhere"` or `"only"` (only the
project). **Nothing reads it yet, so it limits nothing**, and its control in the apps is hidden.

- **Not set or `null`:** anywhere, as without the setting.
- **A value this version does not know:** reads as `"only"`, never as no limit.
- **An older app** that saves the project's other settings leaves this one as it is.
